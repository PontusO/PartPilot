from conftest import docx_text
from partpilot.web.features.change_requests.form_fill import (
    CR_TEMPLATE, BaselineDoc, ChangeRequestForm, fill_change_request)


def _form(**over):
    base = dict(cr_number="60-00123-2", date_raised="2026-12-15", project="Slice VB",
                customer="Slice", raised_by="Anna Kund, Slice AB", ilabs_contact="Pontus Oldberg",
                priority="normal", decision_needed_by="2027-01-15", contract_reference="SOW-7",
                title="Move J7 to the board edge",
                baseline_docs=[BaselineDoc("54-00123-1", "B", "sheet 3", "Slice VB schematic")],
                baseline_today="J7 sits 12 mm in.", requested_change="Move J7 to the edge.",
                reason_benefit="Cable routing.", consequence="Enclosure redesign.",
                attachments_note="photo.jpg")
    base.update(over)
    return ChangeRequestForm(**base)


def test_template_is_rev_c():
    assert CR_TEMPLATE.name.endswith("RevC.docx") and CR_TEMPLATE.exists()


def test_head_and_section_1_are_filled():
    t = docx_text(fill_change_request(_form()))
    for s in ["60-00123-2", "2026-12-15", "Slice VB", "Anna Kund, Slice AB", "Pontus Oldberg",
              "SOW-7", "Move J7 to the board edge", "54-00123-1", "sheet 3", "Slice VB schematic",
              "J7 sits 12 mm in.", "Move J7 to the edge.", "Cable routing.",
              "Enclosure redesign.", "photo.jpg"]:
        assert s in t, s
    assert "Name and company" not in t           # hint replaced
    assert "CR number: 60-00123-2" in t           # header underscores replaced
    assert "Rev C." in t and "Rev B." not in t    # footer names the template revision
    assert "☑ Normal" in t and "☐ Urgent" in t and "☑ Raised" in t


def test_urgent_ticks_urgent_only():
    t = docx_text(fill_change_request(_form(priority="urgent")))
    assert "☑ Urgent" in t and "☐ Normal" in t


def test_three_baseline_docs_add_a_row():
    docs = [BaselineDoc(f"54-00123-{i}", "A", None) for i in (1, 2, 3)]
    t = docx_text(fill_change_request(_form(baseline_docs=docs)))
    assert all(d.code in t for d in docs)


def test_blank_optional_fields_leave_cells_empty_not_none():
    t = docx_text(fill_change_request(_form(customer=None, consequence=None, baseline_docs=[])))
    assert "None" not in t


def test_control_characters_are_stripped():
    t = docx_text(fill_change_request(_form(title="Move\x0bJ7\x00")))
    assert "MoveJ7" in t


def test_baseline_title_fills_first_column():
    import io
    import docx
    docs = [BaselineDoc("54-00123-1", "B", "sheet 3", "Slice VB schematic"),
            BaselineDoc("55-00123-1", "A", None, "Slice VB layout")]
    d = docx.Document(io.BytesIO(fill_change_request(_form(baseline_docs=docs))))
    table = next(t for t in d.tables if t.rows[0].cells[0].text.strip() == "Baseline document affected")
    rows = [[c.text for c in r.cells] for r in table.rows[1:3]]
    assert rows == [["Slice VB schematic", "54-00123-1", "B", "sheet 3"],
                    ["Slice VB layout", "55-00123-1", "A", ""]]


def test_head_carries_the_cr_revision_and_its_date():
    import io
    import docx
    head = docx.Document(io.BytesIO(fill_change_request(_form()))).tables[0]
    assert [c.text for c in head.rows[0].cells] == ["CR number", "60-00123-2", "Date raised", "2026-12-15"]
    assert [c.text for c in head.rows[1].cells] == ["Revision", "A", "Revision date", "2026-12-15"]
    head = docx.Document(io.BytesIO(fill_change_request(
        _form(revision="B", revision_date="2027-01-20")))).tables[0]
    assert [c.text for c in head.rows[1].cells] == ["Revision", "B", "Revision date", "2027-01-20"]
