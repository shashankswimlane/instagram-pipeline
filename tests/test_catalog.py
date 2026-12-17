"""Offline tests for the reel catalog: rule check, workbook round trip, dedupe and manual edits."""
from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from catalog import taxonomy as tx
from catalog import workbook as wbk
from catalog.engine import finalize, rule_scores
from catalog.service import CatalogService

VILLA = {"main_subject": "a luxury villa with a private swimming pool", "content_type": "Property",
         "key_elements": ["villa", "swimming pool", "garden"], "theme": ["luxury"], "visual_aesthetic": ["cinematic"],
         "mood": ["aspirational"], "setting": ["outdoor"], "context": "property tour",
         "property": {"type": "villa", "features": ["swimming pool", "garden"]}, "measured_palette_hex": ["#ffffff"]}


def test_rule_check_prefers_defining_parameters():
    top = rule_scores(VILLA, tx.seed())[0]
    assert (top["category"], top["subcategory"]) == ("Real Estate", "Villas")
    assert "villa" in top["defining"]


def test_finalize_flags_a_disagreeing_llm_pick():
    llm = {"primary_category": "Home & Architecture", "subcategory": "Landscaping", "fits_existing": True, "confidence": 0.7}
    out = finalize(VILLA, llm, tx.seed())
    assert out["needs_review"] and any("Rule check prefers Real Estate > Villas" in f for f in out["flags"])
    assert out["confidence"] < 0.7


def test_finalize_proposes_a_new_category_instead_of_forcing():
    params = dict(VILLA, main_subject="a cricket match", key_elements=["cricket bat", "stadium"], property={})
    llm = {"primary_category": "Sports", "subcategory": "Cricket", "fits_existing": False, "confidence": 0.9,
           "new_category": {"primary_category": "Sports", "subcategory": "Cricket", "description": "Cricket", "defining": ["Cricket"]}}
    out = finalize(params, llm, tx.seed())
    assert out["proposal"]["category"] == "Sports" and out["needs_review"]


class _History:
    def entries(self):
        return []

    def get(self, _):
        return None

    def add_upload(self, *a):
        pass


def _service(tmp_path: Path) -> CatalogService:
    (tmp_path / "static").mkdir()
    (tmp_path / "uploads").mkdir()
    return CatalogService(tmp_path / "cat", tmp_path / "static", tmp_path / "uploads", tmp_path / "none.db", "x",
                          analysis=lambda: None, history=_History())


def test_workbook_round_trip_keeps_manual_edits_and_one_row_per_reel(tmp_path):
    svc = _service(tmp_path)
    cls = finalize(VILLA, {"primary_category": "Real Estate", "subcategory": "Villas", "fits_existing": True, "confidence": 0.9}, svc.store.categories)
    cls.pop("proposal")
    svc.store.upsert("ABC", link="https://www.instagram.com/reel/ABC/", upload_status="Uploaded", params=VILLA,
                     classification=cls, processing_status="Categorized", source="Instagram DM")
    assert svc.sync_workbook()
    wb = load_workbook(svc.workbook_path)
    assert wb.sheetnames[:5] == [wbk.S_MASTER, wbk.S_MAP, wbk.S_CATS, wbk.S_RULES, wbk.S_DASH]
    ws = wb[wbk.S_MASTER]
    ws.cell(row=2, column=wbk.COL["Manual Primary Category"], value="Real Estate")
    ws.cell(row=2, column=wbk.COL["Manual Subcategory"], value="Luxury Properties")
    ws.cell(row=2, column=wbk.COL["Publish State"], value="Scheduled")
    wb.save(svc.workbook_path)

    svc.store.upsert("ABC", processing_status="Categorized")  # the same reel processed again
    assert svc.sync_workbook()
    rec = svc.store.records["ABC"]
    assert rec["manual"]["category"] == "Real Estate" and rec["manual"]["subcategory"] == "Luxury Properties"
    assert rec["manual"]["upload_status"] == "Upcoming" and rec["processing_status"] == "Reviewed"
    ws = load_workbook(svc.workbook_path)[wbk.S_MASTER]
    assert ws.max_row == 2  # no duplicate row
    assert ws.cell(row=2, column=wbk.COL["Manual Subcategory"]).value == "Luxury Properties"
    assert list((svc.dir / "backups").glob("*.xlsx"))  # the edited copy was kept


def test_proposed_category_can_be_approved_in_the_workbook(tmp_path):
    svc = _service(tmp_path)
    svc.store.add_proposal({"category": "Sports", "subcategory": "Cricket", "description": "", "defining": ["cricket"],
                            "supporting": [], "descriptive": []}, "R1")
    svc.sync_workbook()
    wb = load_workbook(svc.workbook_path)
    ws = wb[wbk.S_CATS]
    row = next(r for r in range(2, ws.max_row + 1) if ws.cell(row=r, column=2).value == "Cricket")
    ws.cell(row=row, column=4, value="Approved")
    wb.save(svc.workbook_path)
    svc.sync_workbook()
    assert svc.store.category("Sports", "Cricket")["status"] == "Approved"


def test_search_hides_matches_under_60_percent(tmp_path, monkeypatch):
    from catalog import search as sim

    svc = _service(tmp_path)
    for rid in ("A", "B", "C"):
        svc.store.upsert(rid, params=VILLA, classification={"primary_category": "Real Estate", "subcategory": "Villas"})
    monkeypatch.setattr(sim, "rank", lambda records, q, limit: [("A", 0.5, 1.0), ("B", 0.31, 0.62), ("C", 0.29, 0.58)])
    out = svc.search("villa")
    assert [r["id"] for r in out["results"]] == ["A", "B"]  # C is a 58% match
    assert out["hidden_below_min"] == 1 and out["results"][1]["match"] == 0.62


def test_search_match_is_absolute_so_gibberish_finds_nothing(tmp_path):
    svc = _service(tmp_path)
    svc.store.upsert("A", params=VILLA, classification={"primary_category": "Real Estate", "subcategory": "Villas"})
    assert svc.search("zqxvbnmplk")["count"] == 0
    assert svc.search("asdf")["count"] == 0
    hit = svc.search("villa")
    assert hit["count"] == 1 and hit["results"][0]["match"] == 1.0
    assert svc.search("vila")["count"] == 1  # a close spelling still counts


def test_taxonomy_revision_retires_lifestyle_once(tmp_path):
    """A catalog saved before the product-first revision gets the new categories, and the old
    Lifestyle ones are retired (not deleted) exactly once."""
    import json as _json
    from catalog import taxonomy as tx
    from catalog.store import CatalogStore

    old = [dict(c) for c in tx.seed() if c["category"] != "Other"]
    old.append({"category": "Lifestyle & Experiences", "subcategory": "Travel", "description": "x", "defining": ["travel"],
                "supporting": [], "descriptive": [], "status": "Approved", "source": "Seed taxonomy", "added": ""})
    path = tmp_path / "catalog.json"
    path.write_text(_json.dumps({"records": {}, "taxonomy": old, "log": []}), encoding="utf-8")

    st = CatalogStore(path)
    assert st.category("Lifestyle & Experiences", "Travel")["status"] == "Rejected"
    assert st.category("Other", "No Product")["status"] == "Approved"
    assert st.category("Travel & Hospitality", "Destinations") is not None
    assert st.data["skip_category_harvest"] is True

    st.category("Lifestyle & Experiences", "Travel")["status"] = "Approved"  # a user re-approves it later
    st.save()
    assert CatalogStore(path).category("Lifestyle & Experiences", "Travel")["status"] == "Approved"


def test_occasion_and_format_tags_are_normalised():
    from catalog import taxonomy as tx
    assert tx.clean_tags(["diwali", "None", "wedding"], tx.OCCASIONS) == ["Diwali", "Wedding"]
    assert tx.clean_tags("unboxing, product showcase", tx.FORMATS) == ["Unboxing", "Product Showcase"]


def test_bucket_change_from_board_survives_until_the_workbook_shows_it(tmp_path):
    from catalog import workbook as wbk
    svc = _service(tmp_path)
    svc.store.upsert("A", params=VILLA, processing_status="Needs Review",
                     classification={"primary_category": "Real Estate", "subcategory": "Villas", "flags": ["x"]})
    svc.sync_workbook()  # workbook exists with an empty Manual column
    target = next(b for b in svc.buckets() if b["status"] == "Approved" and b["subcategory"] != "Villas")
    try:
        svc.set_manual("A", target["category"], target["subcategory"], "")
    except ValueError:
        pass
    else:
        raise AssertionError("a reason is required")
    tile = svc.set_manual("A", target["category"], target["subcategory"], "It is a hotel, not a villa")
    assert tile["status"] == "Reviewed" and tile["manual"] and tile["engine_pick"] == "Real Estate > Villas"
    svc._apply_manual()  # the old workbook (empty Manual column) must not undo the board change
    assert wbk.final_category(svc.store.records["A"]) == (target["category"], target["subcategory"])
    assert svc.sync_workbook()
    assert wbk.harvest(svc.workbook_path)["reels"]["A"]["category"] == target["category"]
    assert svc.store.records["A"]["manual"]["notes"] == "It is a hotel, not a villa"
    svc._apply_manual()
    assert wbk.final_category(svc.store.records["A"])[0] == target["category"]


def test_approve_locks_the_bucket_and_approves_a_proposed_category(tmp_path):
    from catalog import workbook as wbk
    svc = _service(tmp_path)
    svc.store.add_proposal({"category": "Sports & Recreation", "subcategory": "Cricket Highlights",
                            "description": "match clips", "defining": ["cricket"], "supporting": ["stadium"]}, "A")
    flag = "Proposed category (Sports & Recreation > Cricket Highlights) awaits approval"
    for rid in ("A", "B"):
        svc.store.upsert(rid, params=VILLA, processing_status="Needs Review",
                         classification={"primary_category": "Sports & Recreation", "subcategory": "Cricket Highlights",
                                         "flags": [flag], "needs_review": True})
    svc.sync_workbook()
    tile = svc.approve("A")
    assert tile["approved"] and tile["status"] == "Reviewed"
    assert svc.store.category("Sports & Recreation", "Cricket Highlights")["status"] == "Approved"
    assert svc.store.records["B"]["processing_status"] == "Categorized"  # same category, no longer waiting
    svc._apply_manual()  # the old sheet (category still Proposed, Manual column empty) must not undo it
    assert svc.store.category("Sports & Recreation", "Cricket Highlights")["status"] == "Approved"
    assert svc.store.records["A"]["processing_status"] == "Reviewed"
    assert svc.sync_workbook()
    svc._apply_manual()
    assert wbk.final_category(svc.store.records["A"]) == ("Sports & Recreation", "Cricket Highlights")
    assert svc.store.records["A"]["manual"]["notes"].startswith("Approved")
