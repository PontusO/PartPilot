import pytest

from partpilot.web.core import FeatureRegistry
from partpilot.web.core.db import Database
from partpilot.web.features.article_register import feature as article_register_feature
from partpilot.web.features.article_register import repo as ar_repo
from partpilot.web.features.article_register.codes import article_code
from partpilot.web.features.catalog import feature as catalog_feature
from partpilot.web.features.change_requests import feature as change_requests_feature
from partpilot.web.features.change_requests import repo
from partpilot.web.features.contacts import feature as contacts_feature
from partpilot.web.features.documents import feature as documents_feature
from partpilot.web.features.documents import repo as doc_repo


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "a.db")
    reg = FeatureRegistry()
    reg.register(catalog_feature, contacts_feature, article_register_feature, documents_feature,
                 change_requests_feature)
    database.apply_migrations(reg)
    return database


def _family(db, *, customer_prefix="06", product="GW motherboard"):
    rn = ar_repo.next_running_no(db)
    ar_repo.create_entry(db, prefix="98", running_no=rn, suffix=1, product=product)
    ar_repo.create_entry(db, prefix="54", running_no=rn, suffix=1, product=f"{product} – Schematic")
    if customer_prefix:
        ar_repo.create_entry(db, prefix=customer_prefix, running_no=rn, suffix=1, product=product)
    sch = doc_repo.create_document(db, code=article_code("54", rn, 1), running_no=rn, prefix="54",
                                   title="Schematic", storage_kind="file")
    doc_repo.add_file_revision(db, sch, rev="B", filename="s.pdf", rel_path=f"{sch}/s.pdf", byte_size=1)
    return rn, sch


def test_next_cr_code_counts_within_family(db):
    rn, _ = _family(db)
    assert repo.next_cr_code(db, rn) == article_code("60", rn, 1)
    ar_repo.create_entry(db, prefix="60", running_no=rn, suffix=1, product="CR")
    assert repo.next_cr_code(db, rn) == article_code("60", rn, 2)


def test_family_context_project_and_customer(db):
    rn, _ = _family(db)
    ctx = repo.family_context(db, rn)
    assert ctx == {"running_no": rn, "project": "GW motherboard", "customer": "miThings"}
    rn2, _ = _family(db, customer_prefix=None)
    assert repo.family_context(db, rn2)["customer"] is None
    assert repo.family_context(db, 99999) is None


def test_baseline_candidates_exclude_retired_and_crs(db):
    rn, sch = _family(db)
    cands = repo.baseline_candidates(db, rn)
    assert [c["code"] for c in cands] == [article_code("54", rn, 1)]
    assert cands[0]["current_rev"] == "B"
    doc_repo.set_retired(db, sch, True)
    assert repo.baseline_candidates(db, rn) == []


def test_create_get_list_and_blockers(db):
    rn, sch = _family(db)
    code = repo.next_cr_code(db, rn)
    ar_repo.create_entry(db, prefix="60", running_no=rn, suffix=1, product="Move J7")
    cr_doc = doc_repo.create_document(db, code=code, running_no=rn, prefix="60", title="Move J7",
                                      storage_kind="file", doc_type="change request")
    cr_id = repo.create_change_request(
        db, document_id=cr_doc,
        head={"raised_by": "Anna, Slice", "ilabs_contact": "PO", "customer": "miThings",
              "project": "GW motherboard", "priority": "urgent", "decision_needed_by": "2027-01-15",
              "contract_reference": None, "date_raised": "2026-12-15"},
        section1={"baseline_today": "a", "requested_change": "b", "reason_benefit": None,
                  "consequence": None, "attachments_note": None},
        baseline=[{"document_id": sch, "baseline_rev": "B", "section": "sheet 3"}])
    got = repo.get_for_document(db, cr_doc)
    assert got["id"] == cr_id and got["status"] == "raised" and got["priority"] == "urgent"
    assert got["baseline"] == [{"document_id": sch, "code": article_code("54", rn, 1),
                                "title": "Schematic", "baseline_rev": "B", "section": "sheet 3"}]
    rows = repo.list_register(db)
    assert len(rows) == 1 and rows[0]["code"] == code and rows[0]["project"] == "GW motherboard"
    assert repo.blocking_change_requests(db, sch) == [code]
    assert repo.blocking_change_requests(db, cr_doc) == []
    doc_repo.delete_document(db, cr_doc)                 # cascade
    assert repo.get_for_document(db, cr_doc) is None
    assert repo.blocking_change_requests(db, sch) == []


def test_feature_is_registered_after_documents():
    from partpilot.web.app import FEATURES
    names = [f.name for f in FEATURES]
    assert names.index("change_requests") > names.index("documents")
