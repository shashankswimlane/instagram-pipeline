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
    ws.cell(row=2, column=wbk.COL["Upload Status"], value="Upcoming")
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
