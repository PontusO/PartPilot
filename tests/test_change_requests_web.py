from conftest import docx_text
from fastapi.testclient import TestClient

import partpilot.web.app as web_app
from partpilot.web.features.article_register import repo as ar_repo
from partpilot.web.features.article_register.codes import article_code
from partpilot.web.features.change_requests import repo as cr_repo
from partpilot.web.features.documents import repo as doc_repo


def _app(tmp_path):
    app = web_app.create_app(db_path=tmp_path / "p.db", data_dir=tmp_path / "data",
                             secret_key="test-secret")
    app.state.store.create_user("buyer", "pw", role="purchasing")
    app.state.store.create_user("wh", "pw", role="warehouse")
    app.state.store.create_user("boss", "pw", role="admin")
    return app


def _login(app, username):
    client = TestClient(app)
    client.post("/login", data={"username": username, "password": "pw"}, follow_redirects=False)
    return client


def _family(app, *, customer_prefix="06", product="GW motherboard", with_doc=True):
    db = app.state.database
    rn = ar_repo.next_running_no(db)
    ar_repo.create_entry(db, prefix="98", running_no=rn, suffix=1, product=product)
    ar_repo.create_entry(db, prefix="54", running_no=rn, suffix=1, product=f"{product} – Schematic")
    if customer_prefix:
        ar_repo.create_entry(db, prefix=customer_prefix, running_no=rn, suffix=1, product=product)
    sch = None
    if with_doc:
        sch = doc_repo.create_document(db, code=article_code("54", rn, 1), running_no=rn, prefix="54",
                                       title="Schematic", storage_kind="file")
        doc_repo.add_file_revision(db, sch, rev="B", filename="s.pdf", rel_path=f"{sch}/s.pdf",
                                   byte_size=1)
    return rn, sch


def _raise(client, rn, **over):
    data = {"running_no": rn, "date_raised": "2026-12-15", "raised_by": "Anna, Slice AB",
            "title": "Move J7 to the board edge", "requested_change": "Move J7 to the edge.",
            "priority": "normal"}
    data.update(over)
    return client.post("/change-requests/new", data=data, follow_redirects=False)


def test_get_form_prefills_from_family_and_user(tmp_path):
    app = _app(tmp_path)
    app.state.store.create_user("pontus", "pw", role="admin", full_name="Pontus Oldberg")
    rn, sch = _family(app)
    page = _login(app, "pontus").get(f"/change-requests/new?running_no={rn}&document_id={sch}").text
    assert article_code("60", rn, 1) in page and "GW motherboard" in page and "miThings" in page
    assert "Pontus Oldberg" in page and 'name="date_raised"' in page
    assert f'<option value="{sch}" selected' in page
    assert "Raise change request" in page


def test_get_form_unknown_family_is_404(tmp_path):
    app = _app(tmp_path)
    assert _login(app, "buyer").get("/change-requests/new?running_no=99999").status_code == 404


def test_raise_creates_document_side_rows_and_docx_revision(tmp_path):
    app = _app(tmp_path)
    client = _login(app, "buyer")
    rn, sch = _family(app)
    r = _raise(client, rn, baseline_document_id=[str(sch)], baseline_rev=["B"],
               baseline_section=["sheet 3"], baseline_today="J7 sits 12 mm in.", priority="urgent")
    assert r.status_code == 303
    doc_id = int(r.headers["location"].rsplit("/", 1)[1])
    doc = doc_repo.get_document(app.state.database, doc_id)
    assert doc["code"] == article_code("60", rn, 1) and doc["prefix"] == "60"
    assert doc["doc_type"] == "change request" and doc["storage_kind"] == "file"
    rev = doc["revisions"][0]
    assert rev["rev"] == "A" and rev["filename"].endswith(".docx")
    assert rev["content_type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    blob = (tmp_path / "data" / "documents" / rev["rel_path"]).read_bytes()
    t = docx_text(blob)
    assert article_code("60", rn, 1) in t and "sheet 3" in t and "☑ Urgent" in t
    assert "Schematic" in t                       # baseline document title fills the first column
    cr = cr_repo.get_for_document(app.state.database, doc_id)
    assert cr["raised_by"] == "Anna, Slice AB" and cr["baseline"][0]["baseline_rev"] == "B"
    assert ar_repo.next_suffix(app.state.database, "60", rn) == 2


def test_raise_with_no_documents_in_family(tmp_path):
    app = _app(tmp_path)
    client = _login(app, "buyer")
    rn, _ = _family(app, with_doc=False)
    r = _raise(client, rn)
    assert r.status_code == 303
    assert cr_repo.get_for_document(app.state.database,
                                    int(r.headers["location"].rsplit("/", 1)[1]))["baseline"] == []


def test_hostile_title_yields_safe_filename(tmp_path):
    app = _app(tmp_path)
    client = _login(app, "buyer")
    rn, _ = _family(app)
    r = _raise(client, rn, title="Move J7 / connector: edge?")
    doc = doc_repo.get_document(app.state.database, int(r.headers["location"].rsplit("/", 1)[1]))
    fn = doc["revisions"][0]["filename"]
    assert fn.endswith(".docx") and "/" not in fn and ":" not in fn and "?" not in fn


def test_validation_errors_allocate_nothing(tmp_path):
    app = _app(tmp_path)
    client = _login(app, "buyer")
    rn, _ = _family(app)
    for bad in ({"title": ""}, {"requested_change": ""}, {"raised_by": ""}):
        r = _raise(client, rn, **bad)
        assert r.status_code == 400
    assert ar_repo.next_suffix(app.state.database, "60", rn) == 1
    assert cr_repo.list_register(app.state.database) == []


def test_baseline_from_other_family_or_retired_or_cr_is_rejected(tmp_path):
    app = _app(tmp_path)
    client = _login(app, "buyer")
    rn, sch = _family(app)
    rn2, sch2 = _family(app)
    assert _raise(client, rn, baseline_document_id=[str(sch2)], baseline_rev=["A"],
                  baseline_section=[""]).status_code == 400
    doc_repo.set_retired(app.state.database, sch, True)
    assert _raise(client, rn, baseline_document_id=[str(sch)], baseline_rev=["A"],
                  baseline_section=[""]).status_code == 400
    doc_repo.set_retired(app.state.database, sch, False)
    first = _raise(client, rn)
    cr_doc = int(first.headers["location"].rsplit("/", 1)[1])
    assert _raise(client, rn, baseline_document_id=[str(cr_doc)], baseline_rev=["A"],
                  baseline_section=[""]).status_code == 400
    assert ar_repo.next_suffix(app.state.database, "60", rn) == 2


def test_suffix_is_recomputed_at_submit(tmp_path):
    app = _app(tmp_path)
    client = _login(app, "buyer")
    rn, _ = _family(app)
    page = client.get(f"/change-requests/new?running_no={rn}").text
    assert article_code("60", rn, 1) in page
    ar_repo.create_entry(app.state.database, prefix="60", running_no=rn, suffix=1, product="other user")
    r = _raise(client, rn)
    assert r.headers["location"]
    doc = doc_repo.get_document(app.state.database, int(r.headers["location"].rsplit("/", 1)[1]))
    assert doc["code"] == article_code("60", rn, 2)


def test_warehouse_cannot_raise(tmp_path):
    app = _app(tmp_path)
    rn, _ = _family(app)
    assert _login(app, "wh").get(f"/change-requests/new?running_no={rn}").status_code == 403
    assert _raise(_login(app, "wh"), rn).status_code == 403


def test_document_page_offers_raise_button_and_cr_page_shows_panel(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, sch = _family(app)
    sch_page = client.get(f"/documents/{sch}").text
    assert f'href="/change-requests/new?running_no={rn}&document_id={sch}"' in sch_page
    assert "Raise change request" in sch_page
    r = _raise(client, rn, baseline_document_id=[str(sch)], baseline_rev=["B"], baseline_section=["sheet 3"], priority="urgent")
    cr_page = client.get(r.headers["location"]).text
    assert "Change request" in cr_page and "Anna, Slice AB" in cr_page and "Raised" in cr_page
    assert article_code("54", rn, 1) in cr_page and "sheet 3" in cr_page
    assert "Urgent" in cr_page
    assert "Raise change request" not in cr_page          # a CR is not itself a baseline


def test_family_and_list_pages_offer_entry_points(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    assert f"/change-requests/new?running_no={rn}" in client.get(f"/article-register/{rn}").text
    assert 'href="/change-requests"' in client.get("/documents").text


def test_deleting_a_baseline_document_is_blocked_but_cr_delete_cascades(tmp_path):
    app = _app(tmp_path); buyer = _login(app, "buyer"); boss = _login(app, "boss")
    rn, sch = _family(app)
    r = _raise(buyer, rn, baseline_document_id=[str(sch)], baseline_rev=["B"], baseline_section=[""])
    cr_doc = int(r.headers["location"].rsplit("/", 1)[1])
    blocked = boss.post(f"/documents/{sch}/delete", follow_redirects=False)
    assert blocked.status_code == 400 and article_code("60", rn, 1) in blocked.text
    assert doc_repo.get_document(app.state.database, sch) is not None
    assert boss.post(f"/documents/{cr_doc}/delete", follow_redirects=False).status_code == 303
    assert cr_repo.get_for_document(app.state.database, cr_doc) is None
    assert boss.post(f"/documents/{sch}/delete", follow_redirects=False).status_code == 303


def test_register_lists_crs_with_columns_and_links(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, sch = _family(app)
    # The real form posts the prefilled project; the _raise helper does not, so pass it.
    r = _raise(client, rn, decision_needed_by="2027-01-15", project="GW motherboard")
    cr_doc = int(r.headers["location"].rsplit("/", 1)[1])
    page = client.get("/change-requests").text
    for s in [article_code("60", rn, 1), "Move J7 to the board edge", "GW motherboard",
              "Anna, Slice AB", "2026-12-15", "Raised", "2027-01-15", f'href="/documents/{cr_doc}"']:
        assert s in page, s
    assert "Raise change request" in page
    doc_repo.set_retired(app.state.database, cr_doc, True)
    assert article_code("60", rn, 1) not in client.get("/change-requests").text
    assert article_code("60", rn, 1) in client.get("/change-requests?retired=1").text


def test_register_start_redirects_to_family_form(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    r = client.post("/change-requests/start", data={"running_no": rn}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/change-requests/new?running_no={rn}"
    assert client.post("/change-requests/start", data={"running_no": 99999}, follow_redirects=False).status_code == 400


def test_register_readable_by_warehouse(tmp_path):
    app = _app(tmp_path)
    assert _login(app, "wh").get("/change-requests").status_code == 200


def _unallocated(app, rn):
    db = app.state.database
    assert ar_repo.next_suffix(db, "60", rn) == 1
    assert cr_repo.list_register(db) == []


def test_duplicate_baseline_document_is_rejected(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, sch = _family(app)
    r = _raise(client, rn, baseline_document_id=[str(sch), str(sch)], baseline_rev=["A", "A"],
               baseline_section=["sheet 1", "sheet 3"])
    assert r.status_code == 400
    assert "List each affected document once; put several sections in one row." in r.text
    _unallocated(app, rn)


def test_long_title_is_rejected_without_allocation(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    r = _raise(client, rn, title="x" * 240)
    assert r.status_code == 400 and "Keep the title to 150 characters." in r.text
    _unallocated(app, rn)


def test_bad_date_is_rejected(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    r = _raise(client, rn, decision_needed_by="15/01/2027")
    assert r.status_code == 400 and "Dates must be YYYY-MM-DD." in r.text
    _unallocated(app, rn)
    assert _raise(client, rn, date_raised="nope").status_code == 400
    _unallocated(app, rn)


def test_cr_is_recognised_after_doc_type_edit(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, _ = _family(app)
    r = _raise(client, rn)
    cr_doc = int(r.headers["location"].rsplit("/", 1)[1])
    doc_repo.update_document(app.state.database, cr_doc, title="Move J7 to the board edge",
                             doc_type="something else", notes=None)
    assert "Change request" in client.get(f"/documents/{cr_doc}").text
    assert article_code("60", rn, 1) in client.get("/change-requests").text


def test_class_60_is_closed_server_side(tmp_path):
    app = _app(tmp_path); boss = _login(app, "boss")
    db = app.state.database
    rn, _ = _family(app)
    ar_repo.create_entry(db, prefix="60", running_no=rn, suffix=5, product="x")
    r = boss.post("/documents/new", data={"code": article_code("60", rn, 5), "title": "t",
                                          "storage_kind": "link", "external_url": "http://x"})
    assert r.status_code == 400 and "raised from a document or family page" in r.text
    r = boss.post("/article-register/product", data={"product": "P", "prefixes": ["98", "60"]})
    assert r.status_code == 400 and "not allocated here" in r.text
    r = boss.post("/article-register/templates/new", data={
        "name": "T60", "line_prefix": ["98", "60"], "line_suffix": ["1", "1"],
        "line_label": ["a", "b"]}, follow_redirects=False)
    assert r.status_code == 303
    t = ar_repo.get_template(db, [x for x in ar_repo.list_templates(db) if x["name"] == "T60"][0]["id"])
    assert [ln["prefix"] for ln in t["lines"]] == ["98"]


def test_baseline_document_page_lists_linked_change_requests(tmp_path):
    app = _app(tmp_path); client = _login(app, "buyer")
    rn, sch = _family(app)
    assert "Change requests</h2>" not in client.get(f"/documents/{sch}").text
    r = _raise(client, rn, baseline_document_id=[str(sch)], baseline_rev=["B"], baseline_section=["sheet 3"])
    cr_doc = int(r.headers["location"].rsplit("/", 1)[1])
    page = client.get(f"/documents/{sch}").text
    assert "Change requests</h2>" in page
    assert f'<a href="/documents/{cr_doc}">{article_code("60", rn, 1)}</a>' in page
    assert "Move J7 to the board edge" in page and "sheet 3" in page and "Raised" in page
    assert "Change requests</h2>" not in client.get(f"/documents/{cr_doc}").text   # a CR lists none
