"""Writes the single reel-categorization workbook and reads manual corrections back from it.

Sheets: Master Reel Database, Parameter-to-Category Mapping, Category Master, Classification Rules,
Dashboard & Mood Board Index, Update Log. The yellow columns/cells are for people to edit; every
other value is regenerated from the catalog on each update.
"""
from __future__ import annotations

import io
import logging
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import taxonomy as tx

log = logging.getLogger("catalog.workbook")

S_MASTER = "Master Reel Database"
S_MAP = "Parameter-to-Category Mapping"
S_CATS = "Category Master"
S_RULES = "Classification Rules"
S_DASH = "Dashboard & Mood Board Index"
S_LOG = "Update Log"

FONT = "Arial"
F_BASE = Font(name=FONT, size=10)
F_HEAD = Font(name=FONT, size=10, bold=True, color="FFFFFF")
F_TITLE = Font(name=FONT, size=14, bold=True)
F_BOLD = Font(name=FONT, size=10, bold=True)
F_LINK = Font(name=FONT, size=10, color="0563C1", underline="single")
F_NOTE = Font(name=FONT, size=9, italic=True, color="666666")
FILL_HEAD = PatternFill("solid", fgColor="2F3E46")
FILL_EDIT = PatternFill("solid", fgColor="FFF2CC")
FILL_EDIT_HEAD = PatternFill("solid", fgColor="BF8F00")
FILL_REVIEW = PatternFill("solid", fgColor="FCE4D6")
FILL_BAND = PatternFill("solid", fgColor="F3F6F4")
THIN = Border(bottom=Side(style="thin", color="D9D9D9"))
WRAP = Alignment(wrap_text=True, vertical="top")
TOP = Alignment(vertical="top")

# (header, width, key)  key = field read from the flattened row dict
MASTER_COLS = [
    ("Reel ID", 15, "reel_id"), ("Reel Link", 30, "link"), ("Thumbnail", 11, "thumb"),
    ("Source", 16, "source"), ("Publish State", 13, "upload_status"), ("Main Subject", 38, "main_subject"),
    ("Identified Parameters", 42, "identified"), ("Primary Category", 22, None), ("Subcategory", 22, None),
    ("Supporting Tags", 26, "tags"), ("Occasion", 16, "occasion"), ("Format", 18, "format"),
    ("Product Advertised", 26, "product"), ("Visual Aesthetic", 22, "aesthetic"), ("Mood", 20, "mood"),
    ("Classification Reason", 55, "reason"), ("Confidence Score", 11, "confidence"),
    ("Processing Status", 14, "status"), ("Date Added", 17, "date_added"),
    ("Review Flags", 34, "flags"), ("Content Type", 13, "content_type"), ("Key Elements", 30, "key_elements"),
    ("Theme", 20, "theme"), ("Setting", 20, "setting"), ("Colour Palette", 26, "palette"),
    ("Context", 20, "context"), ("Property Details", 26, "property"),
    ("Why Not Other Categories", 45, "why_not"), ("Engine Category", 22, "engine_cat"),
    ("Engine Subcategory", 22, "engine_sub"), ("Manual Primary Category", 22, "manual_cat"),
    ("Manual Subcategory", 22, "manual_sub"), ("Reviewer Notes", 30, "notes"),
    ("Parameter Source", 24, "mode"), ("Last Updated", 17, "updated_at"),
]
EDITABLE = {"Publish State", "Manual Primary Category", "Manual Subcategory", "Reviewer Notes"}
COL = {h: i + 1 for i, (h, _, _) in enumerate(MASTER_COLS)}


def L(header: str) -> str:
    return get_column_letter(COL[header])


def _join(v: Any) -> str:
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v if x)
    return "" if v is None else str(v)


# Stored values are Uploaded/Upcoming. The sheet shows Published/Scheduled, which cannot be mistaken
# for "this file was uploaded to the app" now that a Source column sits next to it.
PUBLISH_LABEL = {"Uploaded": "Published", "Upcoming": "Scheduled"}
PUBLISH_VALUE = {v: k for k, v in PUBLISH_LABEL.items()}


def publish_label(rec: dict[str, Any]) -> str:
    raw = (rec.get("manual") or {}).get("upload_status") or rec.get("upload_status") or ""
    return PUBLISH_LABEL.get(raw, raw)


def source_label(rec: dict[str, Any]) -> str:
    """Where the reel came from: Instagram DM, Inbox folder or Upload (a link alone implies DM)."""
    src = (rec.get("source") or "").strip()
    if src:
        return src
    return "Instagram DM" if "instagram.com/reel/" in (rec.get("link") or "") else "Upload"


def flatten(rec: dict[str, Any]) -> dict[str, Any]:
    p = rec.get("params") or {}
    c = rec.get("classification") or {}
    m = rec.get("manual") or {}
    prop = p.get("property") or {}
    pal = p.get("colour_palette") or {}
    prop_txt = ""
    if isinstance(prop, dict) and prop.get("type"):
        prop_txt = prop["type"] + (f" ({_join(prop.get('features'))})" if prop.get("features") else "")
    identified = ""
    if c:
        identified = "Defining: " + (_join(c.get("defining_matched")) or "-")
        if c.get("supporting_matched"):
            identified += " | Supporting: " + _join(c.get("supporting_matched"))
    reason = c.get("reason", "")
    if m.get("category"):
        reason = f"Manually corrected (engine said {c.get('primary_category')} > {c.get('subcategory')}). " + reason
    return {
        "reel_id": rec.get("reel_id"), "link": rec.get("link") or "", "thumb": rec.get("thumb_url") or "",
        "source": source_label(rec), "upload_status": publish_label(rec),
        "main_subject": p.get("main_subject", ""), "identified": identified,
        "tags": _join(c.get("supporting_tags")), "occasion": _join(p.get("occasion")), "format": _join(p.get("format")),
        "product": p.get("product_advertised", ""), "aesthetic": _join(p.get("visual_aesthetic")),
        "mood": _join(p.get("mood")), "reason": reason,
        "confidence": c.get("confidence") if c else None,
        "status": rec.get("processing_status", ""), "date_added": rec.get("date_added", ""),
        "flags": "; ".join(c.get("flags") or []) or (rec.get("error") or ""),
        "content_type": p.get("content_type", ""), "key_elements": _join(p.get("key_elements")),
        "theme": _join(p.get("theme")), "setting": _join(p.get("setting")),
        "palette": ", ".join(filter(None, [_join(pal.get("dominant")), pal.get("overall", "")])) if isinstance(pal, dict) else _join(pal),
        "context": p.get("context", ""), "property": prop_txt, "why_not": c.get("why_not", ""),
        "engine_cat": c.get("primary_category", ""), "engine_sub": c.get("subcategory", ""),
        "manual_cat": m.get("category", ""), "manual_sub": m.get("subcategory", ""), "notes": m.get("notes", ""),
        "mode": p.get("_mode", ""), "updated_at": rec.get("updated_at", ""),
    }


def final_category(rec: dict[str, Any]) -> tuple[str, str]:
    m, c = rec.get("manual") or {}, rec.get("classification") or {}
    if m.get("category"):
        return m["category"], m.get("subcategory") or c.get("subcategory", "")
    return c.get("primary_category", ""), c.get("subcategory", "")


def _header(ws, row: int, headers: list[str], widths: list[int] | None = None, editable: set[str] = frozenset()) -> None:
    for i, h in enumerate(headers, 1):
        cell = ws.cell(row=row, column=i, value=h)
        cell.font, cell.alignment = F_HEAD, Alignment(wrap_text=True, vertical="center")
        cell.fill = FILL_EDIT_HEAD if h in editable else FILL_HEAD
        if widths:
            ws.column_dimensions[get_column_letter(i)].width = widths[i - 1]
    ws.row_dimensions[row].height = 30


def _style_body(ws, first: int, last: int, ncols: int, wrap_cols: set[int] = frozenset()) -> None:
    for r in range(first, last + 1):
        for c in range(1, ncols + 1):
            cell = ws.cell(row=r, column=c)
            if not (cell.font.underline or cell.font.bold):
                cell.font = F_BASE
            cell.alignment = WRAP if c in wrap_cols else TOP
            cell.border = THIN


# ============================================================================ harvest
def harvest(path: Path) -> dict[str, Any]:
    """Manual edits in the existing workbook: per-reel corrections and category approvals."""
    out: dict[str, Any] = {"reels": {}, "categories": {}}
    if not path.is_file():
        return out
    try:
        wb = load_workbook(path, data_only=True, read_only=True)
    except Exception as exc:  # noqa: BLE001 - a broken workbook must not stop updates
        log.warning("Could not read manual edits from %s: %s", path.name, exc)
        return out
    try:
        if S_MASTER in wb.sheetnames:
            rows = wb[S_MASTER].iter_rows(values_only=True)
            head = [str(h or "").strip() for h in next(rows, [])]
            idx = {h: i for i, h in enumerate(head)}
            if "Reel ID" in idx:
                for row in rows:
                    rid = row[idx["Reel ID"]] if idx["Reel ID"] < len(row) else None
                    if not rid:
                        continue
                    get = lambda h: (str(row[idx[h]]).strip() if h in idx and idx[h] < len(row) and row[idx[h]] is not None else "")
                    publish = get("Publish State") or get("Upload Status")  # older workbooks used the old header
                    out["reels"][str(rid)] = {"upload_status": PUBLISH_VALUE.get(publish, publish),
                                              "category": get("Manual Primary Category"),
                                              "subcategory": get("Manual Subcategory"), "notes": get("Reviewer Notes")}
        if S_CATS in wb.sheetnames:
            rows = wb[S_CATS].iter_rows(values_only=True)
            head = [str(h or "").strip() for h in next(rows, [])]
            idx = {h: i for i, h in enumerate(head)}
            if {"Primary Category", "Subcategory", "Status"} <= set(idx):
                for row in rows:
                    cat, sub = row[idx["Primary Category"]], row[idx["Subcategory"]]
                    if not cat or not sub:
                        continue
                    out["categories"][tx.key(str(cat), str(sub))] = {
                        "category": str(cat).strip(), "subcategory": str(sub).strip(),
                        "status": str(row[idx["Status"]] or "").strip(),
                        "description": str(row[idx["Description"]] or "").strip() if "Description" in idx else ""}
    finally:
        wb.close()
    return out


# ============================================================================ write
def _thumb_image(static_dir: Path, thumb_url: str, width: int = 70) -> XLImage | None:
    if not thumb_url or not thumb_url.startswith("/static/"):
        return None
    path = static_dir / thumb_url.removeprefix("/static/")
    if not path.is_file():
        return None
    try:
        from PIL import Image
        im = Image.open(path).convert("RGB")
        h = int(im.height * width / im.width)
        im = im.resize((width * 2, h * 2))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        buf.seek(0)
        img = XLImage(buf)
        img.width, img.height = width, h
        return img
    except Exception:  # noqa: BLE001
        return None


def write(path: Path, data: dict[str, Any], static_dir: Path, base_url: str) -> None:
    records = sorted(data["records"].values(), key=lambda r: r.get("date_added", ""))
    cats = [c for c in data["taxonomy"]]
    wb = Workbook()
    _master(wb.active, records, base_url)
    _mapping(wb.create_sheet(S_MAP), records, cats)
    _category_master(wb.create_sheet(S_CATS), cats, len(records))
    _rules(wb.create_sheet(S_RULES))
    _dashboard(wb.create_sheet(S_DASH), records, cats, static_dir, base_url)
    _log(wb.create_sheet(S_LOG), data.get("log") or [])
    wb.calculation.fullCalcOnLoad = True
    tmp = path.with_name(path.stem + ".writing.xlsx")
    wb.save(tmp)
    tmp.replace(path)  # raises PermissionError while Excel holds the file open


def _master(ws, records: list[dict[str, Any]], base_url: str) -> None:
    ws.title = S_MASTER
    _header(ws, 1, [h for h, _, _ in MASTER_COLS], [w for _, w, _ in MASTER_COLS], EDITABLE)
    ws.freeze_panes = "B2"
    for i, rec in enumerate(records, 2):
        row = flatten(rec)
        for h, _, k in MASTER_COLS:
            if k is None:
                continue
            ws.cell(row=i, column=COL[h], value=row[k] if row[k] != "" else None)
        # final category = manual correction when present, else the engine's choice
        mc, ec, ms, es = (f"{L('Manual Primary Category')}{i}", f"{L('Engine Category')}{i}",
                          f"{L('Manual Subcategory')}{i}", f"{L('Engine Subcategory')}{i}")
        ws.cell(row=i, column=COL["Primary Category"], value=f'=IF({mc}<>"",{mc},{ec})')
        ws.cell(row=i, column=COL["Subcategory"], value=f'=IF({mc}<>"",IF({ms}<>"",{ms},{es}),{es})')
        if row["link"]:
            c = ws.cell(row=i, column=COL["Reel Link"])
            c.hyperlink = row["link"] if row["link"].startswith("http") else base_url + row["link"]
        if row["thumb"]:
            c = ws.cell(row=i, column=COL["Thumbnail"], value="view")
            c.hyperlink = base_url + row["thumb"]
    last = max(2, len(records) + 1)
    wrap = {COL[h] for h in ("Main Subject", "Identified Parameters", "Classification Reason", "Supporting Tags",
                              "Review Flags", "Why Not Other Categories", "Key Elements", "Colour Palette", "Reviewer Notes")}
    _style_body(ws, 2, last, len(MASTER_COLS), wrap)
    for i, rec in enumerate(records, 2):
        for h in EDITABLE:
            ws.cell(row=i, column=COL[h]).fill = FILL_EDIT
        if rec.get("processing_status") in ("Needs Review", "Failed"):
            ws.cell(row=i, column=COL["Processing Status"]).fill = FILL_REVIEW
            ws.cell(row=i, column=COL["Review Flags"]).fill = FILL_REVIEW
        for h in ("Reel Link", "Thumbnail"):
            if ws.cell(row=i, column=COL[h]).hyperlink:
                ws.cell(row=i, column=COL[h]).font = F_LINK
        ws.cell(row=i, column=COL["Confidence Score"]).number_format = "0%"
        for h in ("Primary Category", "Subcategory"):
            ws.cell(row=i, column=COL[h]).font = F_BOLD
    ws.auto_filter.ref = f"A1:{get_column_letter(len(MASTER_COLS))}{last}"
    dv = DataValidation(type="list", formula1='"Published,Scheduled"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"{L('Publish State')}2:{L('Publish State')}5000")
    notes = {
        "Source": "Where the reel came from: Instagram DM, Inbox folder (reel_catalog/inbox) or Upload (this app).",
        "Publish State": "Editable: Published (already live on Instagram) or Scheduled (planned). Your value is kept on every update.",
        "Manual Primary Category": "Editable: type a category here to correct the engine. Kept on every update and wins over the engine.",
        "Manual Subcategory": "Editable: the subcategory for your manual correction.",
        "Reviewer Notes": "Editable: free notes, kept on every update.",
        "Primary Category": "Formula: Manual Primary Category if filled, else Engine Category.",
        "Confidence Score": "Engine certainty adjusted by the rule check (defining match x3, supporting x1). Below 65% = Needs Review.",
        "Identified Parameters": "Defining parameters decided the category; supporting parameters strengthened it.",
    }
    for h, text in notes.items():
        ws.cell(row=1, column=COL[h]).comment = Comment(text, "Reel engine")


def _mapping(ws, records: list[dict[str, Any]], cats: list[dict[str, Any]]) -> None:
    ws["A1"], ws["A1"].font = "Parameter-to-Category Mapping", F_TITLE
    ws["A2"] = ("Defining parameters decide a category (importance High, rule-check weight 3). Supporting parameters "
                "strengthen it (Medium, weight 1). Descriptive parameters only describe the reel (Low, weight 0). "
                "'Observed in reels' lists the parameters actually found in reels assigned here.")
    ws["A2"].font, ws["A2"].alignment = F_NOTE, WRAP
    ws.merge_cells("A2:H2")
    ws.row_dimensions[2].height = 42
    heads = ["Primary Category", "Subcategory", "Defining Parameters (High)", "Supporting Parameters (Medium)",
             "Descriptive Parameters (Low)", "Observed in Reels (most common)", "Reels", "Status"]
    _header(ws, 4, heads, [24, 24, 42, 42, 30, 42, 8, 11])
    observed: dict[str, Counter] = defaultdict(Counter)
    for rec in records:
        cat, sub = final_category(rec)
        p = rec.get("params") or {}
        for e in (p.get("key_elements") or []) + (p.get("theme") or []):
            observed[tx.key(cat, sub)][str(e).lower()] += 1
    r = 5
    for c in sorted(cats, key=lambda c: (c["status"] != tx.APPROVED, c["category"], c["subcategory"])):
        if c.get("status") == "Rejected":
            continue
        k = tx.key(c["category"], c["subcategory"])
        vals = [c["category"], c["subcategory"], ", ".join(c["defining"]), ", ".join(c["supporting"]),
                ", ".join(c.get("descriptive") or []), ", ".join(f"{e} ({n})" for e, n in observed[k].most_common(6)),
                f"=COUNTIFS('{S_MASTER}'!${L('Primary Category')}:${L('Primary Category')},A{r},'{S_MASTER}'!${L('Subcategory')}:${L('Subcategory')},B{r})",
                c["status"]]
        for j, v in enumerate(vals, 1):
            ws.cell(row=r, column=j, value=v or None)
        r += 1
    _style_body(ws, 5, r - 1, 8, {3, 4, 5, 6})
    ws.freeze_panes = "C5"
    ws.auto_filter.ref = f"A4:H{max(5, r - 1)}"
    r += 1
    ws.cell(row=r, column=1, value="Global descriptive parameters (never decide a category on their own)").font = F_BOLD
    ws.cell(row=r + 1, column=1, value=", ".join(tx.DESCRIPTIVE_PARAMETERS)).font = F_BASE


def _category_master(ws, cats: list[dict[str, Any]], n: int) -> None:
    heads = ["Primary Category", "Subcategory", "Description", "Status", "Source", "Date Added", "Reels"]
    _header(ws, 1, heads, [24, 24, 60, 12, 36, 17, 8], {"Status", "Description"})
    ordered = sorted(cats, key=lambda c: (c["status"] != tx.APPROVED, c["category"], c["subcategory"]))
    for r, c in enumerate(ordered, 2):
        vals = [c["category"], c["subcategory"], c.get("description"), c.get("status"), c.get("source"), c.get("added") or None,
                f"=COUNTIFS('{S_MASTER}'!${L('Primary Category')}:${L('Primary Category')},A{r},'{S_MASTER}'!${L('Subcategory')}:${L('Subcategory')},B{r})"]
        for j, v in enumerate(vals, 1):
            ws.cell(row=r, column=j, value=v)
    last = max(2, len(ordered) + 1)
    _style_body(ws, 2, last, 7, {3, 5})
    for r, c in enumerate(ordered, 2):
        ws.cell(row=r, column=3).fill = FILL_EDIT
        ws.cell(row=r, column=4).fill = FILL_REVIEW if c["status"] == tx.PROPOSED else FILL_EDIT
    dv = DataValidation(type="list", formula1='"Approved,Proposed,Rejected"', allow_blank=False)
    ws.add_data_validation(dv)
    dv.add(f"D2:D{last + 200}")
    ws["D1"].comment = Comment("Editable: set a Proposed category to Approved (or Rejected). Read back on every update.", "Reel engine")
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = f"A1:G{last}"


def _rules(ws) -> None:
    ws["A1"], ws["A1"].font = "Classification Rules", F_TITLE
    _header(ws, 3, ["Rule", "Description"], [34, 110])
    r = 4
    for name, text in tx.RULES:
        ws.cell(row=r, column=1, value=name)
        ws.cell(row=r, column=2, value=text)
        r += 1
    _style_body(ws, 4, r - 1, 2, {2})
    r += 1
    ws.cell(row=r, column=1, value="Overlapping categories").font = F_TITLE
    r += 1
    _header(ws, r, ["When torn between", "and", "Decide by"])
    ws.column_dimensions["C"].width = 70
    r += 1
    start = r
    for a, b, how in tx.OVERLAPS:
        ws.cell(row=r, column=1, value=a)
        ws.cell(row=r, column=2, value=b)
        ws.cell(row=r, column=3, value=how)
        r += 1
    _style_body(ws, start, r - 1, 3, {2, 3})
    r += 1
    ws.cell(row=r, column=1, value="Pipeline").font = F_TITLE
    steps = ["1. A new reel arrives (Instagram DM, upload in the web app, or a file dropped in reel_catalog/inbox).",
             "2. The shot analysis extracts keyframes, motion, colours, OCR text and the transcript.",
             "3. Parameter identification: one contact sheet of keyframes + the analysis notes go to the Groq vision model.",
             "4. Category assignment: a text model maps the parameters onto this taxonomy and rules.",
             "5. Rule check: defining (x3) and supporting (x1) matches adjust the confidence and flag disagreements.",
             "6. The record is added or updated here (one row per reel, no duplicates), counts and the mood board refresh."]
    for s in steps:
        r += 1
        ws.cell(row=r, column=1, value=s).font = F_BASE


def _dashboard(ws, records: list[dict[str, Any]], cats: list[dict[str, Any]], static_dir: Path, base_url: str) -> None:
    m = f"'{S_MASTER}'!"
    pc, sc = f"{m}${L('Primary Category')}:${L('Primary Category')}", f"{m}${L('Subcategory')}:${L('Subcategory')}"
    ws.column_dimensions["A"].width = 30
    for col, w in zip("BCDEFGH", [26, 12, 14, 14, 14, 30, 30]):
        ws.column_dimensions[col].width = w
    ws["A1"], ws["A1"].font = "Reel Categorization Dashboard", F_TITLE
    ws["A2"] = "Open the live mood board"
    ws["A2"].hyperlink, ws["A2"].font = base_url + "/moodboard", F_LINK
    ws["C2"] = "Yellow cells in Master Reel Database and Category Master are editable; everything else is regenerated."
    ws["C2"].font = F_NOTE

    kpis = [("Total reels", f"=COUNTA({m}$A:$A)-1"),
            ("Published reels", f'=COUNTIF({m}${L("Publish State")}:${L("Publish State")},"Published")'),
            ("Scheduled reels", f'=COUNTIF({m}${L("Publish State")}:${L("Publish State")},"Scheduled")'),
            ("From Instagram DM", f'=COUNTIF({m}${L("Source")}:${L("Source")},"Instagram DM")'),
            ("Uploaded here", f'=COUNTIF({m}${L("Source")}:${L("Source")},"Upload")'),
            ("Needs review", f'=COUNTIF({m}${L("Processing Status")}:${L("Processing Status")},"Needs Review")'),
            ("Categories in use", None)]
    used = {final_category(r)[0] for r in records if final_category(r)[0]}
    r = 4
    for label, f in kpis:
        ws.cell(row=r, column=1, value=label).font = F_BOLD
        ws.cell(row=r, column=2, value=f if f else len(used)).font = Font(name=FONT, size=12, bold=True)
        r += 1
    ws.cell(row=r, column=1, value="Categories in use is counted by the engine at the last update.").font = F_NOTE

    # category distribution (formulas) + chart
    r += 2
    ws.cell(row=r, column=1, value="Category-wise reel count").font = F_TITLE
    r += 1
    _header(ws, r, ["Primary Category", "Reels"])
    top_cats = sorted({c["category"] for c in cats if c["status"] != "Rejected"} | used)
    first = r + 1
    for i, cat in enumerate(top_cats):
        ws.cell(row=first + i, column=1, value=cat)
        ws.cell(row=first + i, column=2, value=f'=COUNTIF({pc},A{first + i})')
    last = first + len(top_cats) - 1
    _style_body(ws, first, last, 2)
    chart = BarChart()
    chart.type, chart.style, chart.roundedCorners = "bar", 10, False
    chart.title = "Reels per category"
    chart.add_data(Reference(ws, min_col=2, min_row=first - 1, max_row=last), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=1, min_row=first, max_row=last))
    chart.legend = None
    chart.x_axis.delete = False
    chart.y_axis.delete = False
    chart.height, chart.width = 7.5, 15
    ws.add_chart(chart, f"D{first - 1}")

    r = max(last, first + 14) + 2
    ws.cell(row=r, column=1, value="Subcategory distribution").font = F_TITLE
    r += 1
    _header(ws, r, ["Primary Category", "Subcategory", "Reels", "Status"])
    s0 = r + 1
    subs = sorted({(c["category"], c["subcategory"], c["status"]) for c in cats if c["status"] != "Rejected"})
    for i, (cat, sub, st) in enumerate(subs):
        rr = s0 + i
        ws.cell(row=rr, column=1, value=cat)
        ws.cell(row=rr, column=2, value=sub)
        ws.cell(row=rr, column=3, value=f"=COUNTIFS({pc},A{rr},{sc},B{rr})")
        ws.cell(row=rr, column=4, value=st)
    _style_body(ws, s0, s0 + len(subs) - 1, 4)
    r = s0 + len(subs) + 1

    # most common parameters (engine-computed)
    ws.cell(row=r, column=1, value="Most common parameters").font = F_TITLE
    ws.cell(row=r, column=3, value="Counted by the engine across all reels at the last update.").font = F_NOTE
    r += 1
    groups = {"Key Elements": "key_elements", "Theme": "theme", "Visual Aesthetic": "visual_aesthetic", "Mood": "mood", "Setting": "setting",
              "Occasion": "occasion", "Format": "format"}
    heads = []
    for g in groups:
        heads += [g, "#"]
    _header(ws, r, heads)
    counters = {g: Counter(str(x).lower() for rec in records for x in ((rec.get("params") or {}).get(k) or [])) for g, k in groups.items()}
    for i in range(10):
        for j, g in enumerate(groups):
            mc = counters[g].most_common(10)
            if i < len(mc):
                ws.cell(row=r + 1 + i, column=2 * j + 1, value=mc[i][0])
                ws.cell(row=r + 1 + i, column=2 * j + 2, value=mc[i][1])
    _style_body(ws, r + 1, r + 10, 10)
    for j in range(len(groups)):
        ws.column_dimensions[get_column_letter(2 * j + 1)].width = max(ws.column_dimensions[get_column_letter(2 * j + 1)].width or 0, 22)
        ws.column_dimensions[get_column_letter(2 * j + 2)].width = 6
    r += 12

    # mood board index: representative thumbnails per subcategory
    ws.cell(row=r, column=1, value="Mood Board Index").font = F_TITLE
    ws.cell(row=r, column=3, value="Up to 3 representative reels per subcategory (highest confidence first).").font = F_NOTE
    r += 1
    _header(ws, r, ["Category > Subcategory", "Common parameters", "Thumbnail 1", "Thumbnail 2", "Thumbnail 3", "Theme & aesthetic", "Reel links"])
    ws.column_dimensions["C"].width = ws.column_dimensions["D"].width = ws.column_dimensions["E"].width = 14
    by_sub: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        cat, sub = final_category(rec)
        if cat:
            by_sub[(cat, sub)].append(rec)
    r += 1
    for (cat, sub), recs in sorted(by_sub.items()):
        recs = sorted(recs, key=lambda x: -((x.get("classification") or {}).get("confidence") or 0))
        summ = summarize(recs)
        ws.cell(row=r, column=1, value=f"{cat} > {sub}").font = F_BOLD
        ws.cell(row=r, column=2, value=", ".join(summ["common"])).font = F_BASE
        ws.cell(row=r, column=6, value=summ["theme_line"]).font = F_BASE
        ws.cell(row=r, column=7, value="\n".join(x.get("link") or x["reel_id"] for x in recs[:6])).font = F_BASE
        tallest = 40
        for j, rec in enumerate(recs[:3]):
            img = _thumb_image(static_dir, rec.get("thumb_url") or "")
            if img is not None:
                ws.add_image(img, f"{get_column_letter(3 + j)}{r}")
                tallest = max(tallest, img.height)
        for c in range(1, 8):
            ws.cell(row=r, column=c).alignment = WRAP
            ws.cell(row=r, column=c).border = THIN
        ws.row_dimensions[r].height = tallest * 0.78
        r += 1


def summarize(recs: list[dict[str, Any]]) -> dict[str, Any]:
    """Common parameters, theme line and palette for a group of reels (mood board + dashboard)."""
    elems, themes, aes, moods, pal = Counter(), Counter(), Counter(), Counter(), Counter()
    for rec in recs:
        p = rec.get("params") or {}
        elems.update(str(x).lower() for x in p.get("key_elements") or [])
        themes.update(str(x).lower() for x in p.get("theme") or [])
        aes.update(str(x).lower() for x in p.get("visual_aesthetic") or [])
        moods.update(str(x).lower() for x in p.get("mood") or [])
        for i, h in enumerate((p.get("measured_palette_hex") or [])[:3]):
            pal[h] += 3 - i
    pick = lambda c, n: [k for k, _ in c.most_common(n)]
    line = []
    if themes:
        line.append("Theme: " + ", ".join(pick(themes, 3)))
    if aes:
        line.append("Aesthetic: " + ", ".join(pick(aes, 3)))
    if moods:
        line.append("Mood: " + ", ".join(pick(moods, 3)))
    return {"common": pick(elems, 6), "themes": pick(themes, 4), "aesthetics": pick(aes, 4), "moods": pick(moods, 4),
            "palette": pick(pal, 5), "theme_line": " | ".join(line)}


def _log(ws, entries: list[dict[str, Any]]) -> None:
    _header(ws, 1, ["Time", "Action", "Reel", "Detail"], [19, 26, 18, 90])
    for r, e in enumerate(reversed(entries[-1000:]), 2):
        ws.cell(row=r, column=1, value=e.get("time"))
        ws.cell(row=r, column=2, value=e.get("action"))
        ws.cell(row=r, column=3, value=e.get("reel"))
        ws.cell(row=r, column=4, value=e.get("detail"))
    _style_body(ws, 2, max(2, len(entries[-1000:]) + 1), 4, {4})
    ws.freeze_panes = "A2"
