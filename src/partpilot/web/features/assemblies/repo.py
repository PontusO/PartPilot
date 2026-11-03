"""Read queries for assemblies (list + single-level BOM detail + where-used)."""

from __future__ import annotations

from ...core.db import Database
from ...core import HomeStat, recent_entries


def summary(db: Database) -> dict:
    with db.connect() as conn:
        # Retired assemblies are out of every count: they are hidden from the list by default.
        n = conn.execute(
            "SELECT COUNT(*) FROM parts WHERE kind = 'ASSY' AND retired_at IS NULL").fetchone()[0]
        lines = conn.execute(
            "SELECT COUNT(*) FROM bom_lines b JOIN parts p ON p.id = b.parent_id "
            "WHERE p.retired_at IS NULL").fetchone()[0]
        empty = conn.execute(
            "SELECT COUNT(*) FROM parts p WHERE p.kind = 'ASSY' AND p.retired_at IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM bom_lines b WHERE b.parent_id = p.id)"
        ).fetchone()[0]
    return {"assemblies": n, "lines": lines, "empty": empty}


def list_assemblies(db: Database, search: str | None = None,
                    include_retired: bool = False) -> list[dict]:
    like = f"%{search}%" if search else None
    with db.connect() as conn:
        rows = conn.execute(
            # Collapse versions to one row per group: the current (released) version, or the lowest-id
            # one if none released yet. Un-versioned assemblies (the common case) are unaffected.
            """SELECT p.id, p.part_no, p.value, p.rev, p.total_qty, p.external_price, p.version_status,
                      p.retired_at,
                      (SELECT COUNT(*) FROM parts g
                       WHERE COALESCE(g.version_group_id, g.id) = COALESCE(p.version_group_id, p.id))
                          AS version_count,
                      (SELECT COUNT(*) FROM bom_lines b WHERE b.parent_id = p.id) AS line_count,
                      (SELECT COUNT(*) FROM bom_lines b WHERE b.child_id = p.id) AS used_in
               FROM parts p
               WHERE p.kind = 'ASSY'
                 AND (:retired = 1 OR p.retired_at IS NULL)
                 AND p.id = (SELECT x.id FROM parts x
                             WHERE COALESCE(x.version_group_id, x.id) = COALESCE(p.version_group_id, p.id)
                             ORDER BY (x.version_status = 'released') DESC, x.id LIMIT 1)
                 AND (:s IS NULL OR p.part_no LIKE :like OR p.value LIKE :like
                      OR p.description LIKE :like)
               ORDER BY p.part_no""",
            {"s": search, "like": like, "retired": 1 if include_retired else 0},
        ).fetchall()
    out = [dict(r) for r in rows]
    for r in out:
        r["retired"] = bool(r.get("retired_at"))
    return out


def get_assembly(db: Database, part_id: int, build_qty: int = 1) -> dict | None:
    """The assembly part, its direct BOM lines, and where it's used, priced for a build of
    ``build_qty`` boards. Each line carries the MATERIAL cost (``unit_cost``/``line_cost``, what we pay
    suppliers) and the LOADED cost (``loaded_unit``/``loaded_line`` = material × overhead — the true
    internal build cost); both are picked at the cost-tier for the quantity the build consumes
    (``qty_per × build_qty``), so raising the build volume re-prices the existing figures in place.
    Totals: ``total_cost`` (material) and ``loaded_total`` (loaded build cost = what the customer is
    charged for the parts). ``build_qty`` is echoed back on the returned dict. (Production cost + profit
    margin are priced outside PartPilot as a per-product 97- part, so no customer-price layer here.)"""
    from ..catalog import pricing
    from ..setup import repo as setup_repo

    build_qty = max(1, build_qty)
    overhead = setup_repo.get_default_markup(db)          # material -> loaded
    with db.connect() as conn:
        head = conn.execute(
            "SELECT * FROM parts WHERE id = ? AND kind = 'ASSY'", (part_id,)
        ).fetchone()
        if head is None:
            return None
        assembly = dict(head)
        assembly["retired"] = bool(assembly.get("retired_at"))
        lines = [dict(r) for r in conn.execute(
            """SELECT b.id, b.qty_per, b.refdes, b.line_no, b.comments,
                      c.id AS child_id, c.part_no AS child_part_no, c.value AS child_value,
                      c.kind AS child_kind, c.category AS child_category, c.retired_at AS child_retired_at,
                      c.unit_cost AS child_unit_cost, c.exclude_from_bom_cost AS exclude_from_bom_cost
               FROM bom_lines b JOIN parts c ON c.id = b.child_id
               WHERE b.parent_id = ?
               ORDER BY COALESCE(b.line_no, 1e9), b.id""",
            (part_id,),
        )]
        for ln in lines:
            qty_per = ln["qty_per"] or 0
            ln["exclude_from_bom_cost"] = bool(ln["exclude_from_bom_cost"])
            ln["child_retired"] = bool(ln.pop("child_retired_at"))
            # Price the child at the tier for the quantity this build consumes (qty_per × build_qty),
            # from the same basis as loaded, so material × overhead == loaded and both re-price with
            # the build volume without drifting when cost tiers are refreshed.
            need = qty_per * build_qty
            unit = pricing.rolled_cost_at(conn, ln["child_id"], need)
            ln["unit_cost"] = unit                       # material, per piece
            ln["line_cost"] = unit * qty_per if unit is not None else None
            loaded_unit = pricing.rolled_sell_price(conn, ln["child_id"], need, overhead)
            ln["loaded_unit"] = loaded_unit              # loaded (material × overhead), per piece
            ln["loaded_line"] = loaded_unit * qty_per if loaded_unit is not None else None
        assembly["lines"] = lines
        assembly["build_qty"] = build_qty
        # A line flagged exclude_from_bom_cost keeps its per-line figures (shown, marked) but is left
        # out of the assembly totals — e.g. a stencil's tooling cost shouldn't load the board cost.
        assembly["total_cost"] = sum(ln["line_cost"] for ln in lines
                                     if ln["line_cost"] is not None and not ln["exclude_from_bom_cost"])
        assembly["loaded_total"] = sum(ln["loaded_line"] for ln in lines
                                       if ln["loaded_line"] is not None and not ln["exclude_from_bom_cost"])
        assembly["used_in"] = [dict(r) for r in conn.execute(
            """SELECT p.id, p.part_no, p.value, b.qty_per
               FROM bom_lines b JOIN parts p ON p.id = b.parent_id
               WHERE b.child_id = ?
               ORDER BY p.part_no""",
            (part_id,),
        )]
    return assembly


def get_assembly_for_export(
    db: Database, part_id: int, *, build_qty: int = 1, default_markup: float = 1.30,
    identity_lookup=None,
) -> dict | None:
    """Like :func:`get_assembly` but enriched for the customer-facing xlsx export: each line also
    carries manufacturer and MPN, description, the part's best supplier unit price (default
    supplier if flagged, else the cheapest), and — priced at ``build_qty`` — the LOADED cost of the part
    (``loaded_unit`` per piece and ``loaded_line`` per board = material × overhead). That loaded cost
    is what the customer is charged for the parts — the manufacturing margin (profit) lives on the
    build, not on the parts, so it is NOT applied here. ``loaded_total`` is the product's per-board
    loaded parts cost at that volume. Used only by the export route.

    Manufacturer / MPN: a part that has neither of its own (generic parts that several equivalent
    makers satisfy) is identified live through its **default** supplier — the offer flagged default,
    never another offer — when ``identity_lookup(supplier_name, supplier_pno)`` is given (see
    ``catalog.cost_refresh.fetch_offer_identity``). It returns ``(manufacturer, mpn)`` from the
    distributor for exactly that order code, or ``None``, in which case the columns stay blank. The
    result is not written back to the part. Every line also carries ``default_supplier_name`` /
    ``default_supplier_pno`` (the sheet's Supplier column); when the distributor could not identify
    the part — not Digi-Key/Mouser (e.g. LCSC), unknown order code, lookup failed — a blank Mfr P/N
    takes the default supplier's order code so the line is still orderable from the sheet."""
    from ..catalog import pricing
    with db.connect() as conn:
        head = conn.execute(
            "SELECT * FROM parts WHERE id = ? AND kind = 'ASSY'", (part_id,)
        ).fetchone()
        if head is None:
            return None
        assembly = dict(head)
        lines = [dict(r) for r in conn.execute(
            """SELECT b.id, b.qty_per, b.refdes, b.line_no, b.comments,
                      c.id AS child_id, c.part_no AS child_part_no, c.value AS child_value,
                      c.description AS child_description, c.kind AS child_kind,
                      c.category AS child_category,
                      c.mfr_name AS child_mfr_name, c.mfr_pno AS child_mfr_pno,
                      ds.name AS default_supplier_name, dps.supplier_pno AS default_supplier_pno,
                      c.unit_cost AS child_unit_cost,
                      c.exclude_from_bom_cost AS exclude_from_bom_cost,
                      (SELECT ps.price_per_uom / NULLIF(ps.qty_per_uom, 0)
                         FROM part_suppliers ps
                        WHERE ps.part_id = c.id
                          AND ps.price_per_uom IS NOT NULL
                        ORDER BY ps.is_default DESC,
                                 ps.price_per_uom / NULLIF(ps.qty_per_uom, 0) ASC
                        LIMIT 1) AS child_supplier_price
               FROM bom_lines b JOIN parts c ON c.id = b.child_id
               -- The offer flagged default (only that one): the distributor asked who makes the
               -- part when the part itself names no manufacturer / MPN.
               LEFT JOIN part_suppliers dps ON dps.id = (
                    SELECT x.id FROM part_suppliers x
                     WHERE x.part_id = c.id AND x.is_default = 1
                     ORDER BY x.id LIMIT 1)
               LEFT JOIN contacts ds ON ds.id = dps.supplier_id
               WHERE b.parent_id = ?
               ORDER BY COALESCE(b.line_no, 1e9), b.id""",
            (part_id,),
        )]
        identity_cache: dict = {}        # (supplier, pno) -> result; a part used twice asks once
        for ln in lines:
            qty_per = ln["qty_per"] or 0
            ln["exclude_from_bom_cost"] = bool(ln["exclude_from_bom_cost"])
            _fill_identity_from_default_supplier(ln, identity_lookup, identity_cache)
            need = qty_per * build_qty          # total quantity of this child the build consumes
            # Material at the SAME cost-tier / volume basis as the on-screen BOM (and as the sell
            # price below), so material → loaded → sell stay proportional across the export.
            unit = pricing.rolled_cost_at(conn, ln["child_id"], need)
            ln["unit_cost"] = unit
            ln["line_cost"] = unit * qty_per if unit is not None else None
            # Loaded cost of this child at that quantity (material × overhead) — what the customer is
            # charged for the parts. No manufacturing margin here (profit is on the build, not parts).
            loaded_unit = pricing.rolled_sell_price(conn, ln["child_id"], need, default_markup)
            ln["loaded_unit"] = loaded_unit
            ln["loaded_line"] = loaded_unit * qty_per if loaded_unit is not None else None
        assembly["lines"] = lines
        assembly["build_qty"] = build_qty
        # Exclude flagged lines (e.g. stencils) from the roll-up totals, matching the on-screen BOM.
        assembly["total_cost"] = sum(ln["line_cost"] for ln in lines
                                     if ln["line_cost"] is not None and not ln["exclude_from_bom_cost"])
        # Per-board loaded parts cost = sum of the direct lines' loaded contributions — each
        # `loaded_line` already rolled up its child's sub-tree, so no second full-BOM walk needed.
        assembly["loaded_total"] = sum(ln["loaded_line"] for ln in lines
                                       if ln["loaded_line"] is not None and not ln["exclude_from_bom_cost"])
    return assembly


def _fill_identity_from_default_supplier(ln: dict, identity_lookup, cache: dict) -> None:
    """Fill a blank ``child_mfr_name`` / ``child_mfr_pno`` from the distributor's answer for the
    line's default-supplier order code. Only the blank field(s) are filled; a part's own values win.
    When there is no answer (no lookup, non-API supplier, unknown code, failure) a blank Mfr P/N
    falls back to the default supplier's order code; Manufacturer is never guessed."""
    has_mfr = bool((ln.get("child_mfr_name") or "").strip())
    has_mpn = bool((ln.get("child_mfr_pno") or "").strip())
    if has_mfr and has_mpn:
        return
    if not has_mfr:
        ln["child_mfr_name"] = None
    if not has_mpn:
        ln["child_mfr_pno"] = None
    name, pno = ln.get("default_supplier_name"), (ln.get("default_supplier_pno") or "").strip()
    found = None
    if identity_lookup is not None and name and pno:
        key = (name, pno)
        if key not in cache:
            cache[key] = identity_lookup(name, pno)
        found = cache[key]
    mfr, mpn = found if found else (None, None)
    if not has_mfr and mfr:
        ln["child_mfr_name"] = mfr
    if not has_mpn:
        ln["child_mfr_pno"] = mpn or pno or None


# ---- build-cost estimate (refresh distributor prices for what we'd buy, then roll up) ----

def _explode_to_leaves(conn, part_id: int, build_qty: float) -> dict:
    """Total quantity of each LEAF component consumed to build ``build_qty`` of ``part_id`` — a leaf
    used in several places is summed. Cycle-guarded via the visited-path set."""
    needs: dict = {}

    def walk(pid, qty, path):
        if pid in path:
            return
        row = conn.execute("SELECT kind FROM parts WHERE id = ?", (pid,)).fetchone()
        if row is None:
            return
        if row["kind"] != "ASSY":
            needs[pid] = needs.get(pid, 0.0) + qty
            return
        for c in conn.execute("SELECT child_id, qty_per FROM bom_lines WHERE parent_id = ?", (pid,)):
            walk(c["child_id"], qty * (c["qty_per"] or 0), path | {pid})

    walk(part_id, build_qty, frozenset())
    return needs


def refresh_bom_for_estimate(db: Database, part_id: int, build_qty: int) -> dict:
    """Re-query distributor cost tiers for the BOM's leaf components that are SHORT for this build
    (free stock < needed). Components with sufficient free stock (or unlimited) are left alone — we
    won't buy them — and non-distributor leaves are reported as skipped. Persists the refreshed cost
    tiers but NOT ``parts.unit_cost``. Returns a human-readable summary."""
    from ..catalog import cost_refresh

    build_qty = max(1, build_qty)
    clients = cost_refresh.build_clients()
    with db.connect() as conn:
        needs = _explode_to_leaves(conn, part_id, build_qty)
        info = {}
        for leaf_id in needs:
            r = conn.execute(
                "SELECT part_no, total_qty, total_alloc, unlimited_stock FROM parts WHERE id = ?",
                (leaf_id,)).fetchone()
            info[leaf_id] = dict(r) if r else None

    refreshed, in_stock, skipped, errors = [], [], [], []
    for leaf_id, needed in needs.items():
        r = info.get(leaf_id)
        if r is None:
            continue
        label = r["part_no"] or f"#{leaf_id}"
        if r["unlimited_stock"]:
            skipped.append(f"{label}: unlimited stock")
            continue
        free = (r["total_qty"] or 0) - (r["total_alloc"] or 0)
        if free >= needed:
            in_stock.append(f"{label}: {free:g} on hand ≥ {needed:g} needed")
            continue
        res = cost_refresh.refresh_cost_tiers(db, leaf_id, clients)   # refreshes cost tiers only
        if res["updated"]:
            refreshed.append(f"{label} ({needed:g} needed): {'; '.join(res['updated'])}")
        elif res["errors"]:
            errors.append(f"{label}: {'; '.join(res['errors'])}")
        else:
            skipped.append(f"{label}: {'; '.join(res['skipped']) or 'no distributor price'}")
    return {"refreshed": refreshed, "in_stock": in_stock, "skipped": skipped, "errors": errors}


def estimate_bom_cost(db: Database, part_id: int, build_qty: int,
                      default_markup: float = 1.30) -> dict:
    """Transient build estimate at ``build_qty``, the cost ladder at that volume:
      - ``material`` — supplier cost (``rolled_cost_at``, from cost tiers -> unit_cost),
      - ``loaded``   — material × overhead (``rolled_sell_price``), the internal build cost = what the
        customer is charged for the parts.
    Reads only; never writes ``parts.unit_cost``. Returns totals plus per-line
    ``{bom_line_id: {"material", "loaded"}}``."""
    from ..catalog import pricing

    build_qty = max(1, build_qty)
    per_line: dict = {}
    material_total = loaded_total = 0.0
    with db.connect() as conn:
        for ln in conn.execute(
            "SELECT b.id, b.child_id, b.qty_per, c.exclude_from_bom_cost AS exclude "
            "FROM bom_lines b JOIN parts c ON c.id = b.child_id WHERE b.parent_id = ?", (part_id,)):
            qty_per = ln["qty_per"] or 0
            need = qty_per * build_qty
            mat_unit = pricing.rolled_cost_at(conn, ln["child_id"], need)
            loaded_unit = pricing.rolled_sell_price(conn, ln["child_id"], need, default_markup)
            mat_line = mat_unit * qty_per if mat_unit is not None else None
            loaded_line = loaded_unit * qty_per if loaded_unit is not None else None
            per_line[ln["id"]] = {"material": mat_line, "loaded": loaded_line}
            if ln["exclude"]:            # flagged (e.g. stencil): shown per-line but not in the total
                continue
            if mat_line is not None:
                material_total += mat_line
            if loaded_line is not None:
                loaded_total += loaded_line
    return {"build_qty": build_qty, "material_total": material_total,
            "loaded_total": loaded_total, "per_line": per_line}


# ---- writes (add / delete BOM lines) ----

def parts_for_picker(db: Database, exclude_id: int) -> list[dict]:
    """Parts that can be added as a BOM child (excludes the assembly itself). Shows one entry per
    item — the current (released) version of each group — so a draft/superseded version isn't picked
    into a BOM by accident. (Pinning an explicit older version is a Phase 3 UI addition.)"""
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, part_no, value, kind, total_qty FROM parts p "
            "WHERE id != ? AND p.retired_at IS NULL "
            "AND p.id = (SELECT x.id FROM parts x "
            "            WHERE COALESCE(x.version_group_id, x.id) = COALESCE(p.version_group_id, p.id) "
            "            ORDER BY (x.version_status = 'released') DESC, x.id LIMIT 1) "
            "ORDER BY part_no",
            (exclude_id,),
        )]


def create_assembly(db: Database, part: dict) -> int:
    """Create a new assembly (a part with kind=ASSY). Its BOM is built on the detail page."""
    with db.connect() as conn:
        part_id = conn.execute(
            "INSERT INTO parts (part_no, value, description, category, rev, default_build_days, "
            "kind) VALUES (?, ?, ?, ?, ?, ?, 'ASSY')",
            (part["part_no"], part.get("value"), part.get("description"),
             part.get("category"), part.get("rev"), part.get("default_build_days")),
        ).lastrowid
        # A brand-new assembly is the sole, released version of its own group (see catalog.versions).
        conn.execute("UPDATE parts SET version_group_id = id WHERE id = ?", (part_id,))
        conn.commit()
        return part_id


def update_assembly(db: Database, part_id: int, part: dict) -> None:
    """Update an assembly's master fields (kind stays ASSY)."""
    with db.connect() as conn:
        conn.execute(
            "UPDATE parts SET part_no=?, value=?, description=?, category=?, rev=?, "
            "default_build_days=?, updated_at=datetime('now') WHERE id=? AND kind='ASSY'",
            (part["part_no"], part.get("value"), part.get("description"),
             part.get("category"), part.get("rev"), part.get("default_build_days"), part_id),
        )
        conn.commit()


def _table_exists(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def convert_to_component(db: Database, part_id: int) -> None:
    """Reclassify an assembly (kind=ASSY) as a plain component (kind=PART) — for fixing parts
    that were mis-entered as assemblies. Refuses if the part still has a BOM or any work order,
    so a real assembly can't be flipped by accident. Its stock, suppliers and where-used links
    (a component can be a BOM child) are all preserved; the assembly-only ``default_build_days``
    is cleared."""
    with db.connect() as conn:
        row = conn.execute("SELECT kind FROM parts WHERE id = ?", (part_id,)).fetchone()
        if row is None:
            raise ValueError("Part not found.")
        if row["kind"] != "ASSY":
            raise ValueError("This part is not an assembly.")

        lines = conn.execute(
            "SELECT COUNT(*) FROM bom_lines WHERE parent_id = ?", (part_id,)
        ).fetchone()[0]
        if lines:
            raise ValueError(
                f"This assembly still has {lines} BOM line(s) — remove them first, then convert.")

        if _table_exists(conn, "work_orders"):
            wos = conn.execute(
                "SELECT COUNT(*) FROM work_orders WHERE assembly_id = ?", (part_id,)
            ).fetchone()[0]
            if wos:
                raise ValueError(
                    f"This assembly is referenced by {wos} work order(s) — it can't be converted.")

        conn.execute(
            "UPDATE parts SET kind = 'PART', default_build_days = NULL, "
            "updated_at = datetime('now') WHERE id = ? AND kind = 'ASSY'",
            (part_id,),
        )
        conn.commit()


def add_bom_line(db: Database, parent_id: int, child_id: int, qty_per: float,
                 refdes: str | None) -> None:
    if child_id == parent_id:
        raise ValueError("An assembly can't contain itself.")
    with db.connect() as conn:
        child = conn.execute("SELECT part_no, retired_at FROM parts WHERE id = ?", (child_id,)).fetchone()
        if child is None:
            raise ValueError("Selected component was not found.")
        if child["retired_at"]:
            raise ValueError(f"{child['part_no']} is retired and cannot be added to a BOM.")
        next_no = conn.execute(
            "SELECT COALESCE(MAX(line_no), 0) + 1 FROM bom_lines WHERE parent_id = ?", (parent_id,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO bom_lines (parent_id, child_id, qty_per, refdes, line_no) "
            "VALUES (?, ?, ?, ?, ?)",
            (parent_id, child_id, qty_per or 1, refdes, next_no),
        )
        conn.commit()


def update_bom_line(db: Database, parent_id: int, line_id: int, qty_per: float,
                    refdes: str | None) -> None:
    """Update a single BOM line's quantity and reference designators (scoped to its parent)."""
    with db.connect() as conn:
        conn.execute(
            "UPDATE bom_lines SET qty_per = ?, refdes = ? WHERE id = ? AND parent_id = ?",
            (qty_per or 1, refdes, line_id, parent_id),
        )
        conn.commit()


def delete_bom_line(db: Database, parent_id: int, line_id: int) -> None:
    with db.connect() as conn:
        conn.execute(
            "DELETE FROM bom_lines WHERE id = ? AND parent_id = ?", (line_id, parent_id)
        )
        conn.commit()


# Home page entry label: part number, then the description (or the value for passives) cut to one
# line — some imported descriptions are whole webshop pages.
_HOME_LABEL = ("part_no || COALESCE(' ' || NULLIF(substr(TRIM(replace(replace(COALESCE(description, value), "
               "char(10), ' '), char(13), ' ')), 1, 80), ''), '')")


def home_stats(db: Database) -> list[HomeStat]:
    with db.connect() as conn:
        newest, edited = recent_entries(conn, table="parts", url="/assemblies/", label=_HOME_LABEL,
                                        where="kind = 'ASSY' AND retired_at IS NULL")
    return [HomeStat("Assemblies", summary(db)["assemblies"], "/assemblies",
                     newest=newest, edited=edited)]
