"""Reel categorization engine.

Step 1 (parameters): reuse the finished shot analysis (per-shot descriptions, OCR, transcript,
measured palette) plus ONE contact-sheet image of the reel's keyframes, and ask the Groq vision
model for the nine categorization parameters.

Step 2 (category): a text-only Groq call maps those parameters onto the taxonomy, naming the
defining/supporting parameters it used and why it rejected the runner-up.

Step 3 (rule check): a deterministic score (defining match x3, supporting x1) re-checks the
pick, adjusts the confidence and flags disagreements for review.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any, Optional

from groq import Groq
from shot_analysis.groq_keys import make_client

from . import taxonomy as tx

log = logging.getLogger("catalog.engine")

VISION_MODEL = os.getenv("CATALOG_VISION_MODEL", "qwen/qwen3.8-27b")
TEXT_MODEL = os.getenv("CATALOG_TEXT_MODEL", "openai/gpt-oss-120b")
REVIEW_BELOW = float(os.getenv("CATALOG_REVIEW_BELOW", "0.65"))
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)

PARAM_SYSTEM = """You identify the categorization parameters of ONE short social-media reel (Instagram).
You get a contact sheet of its keyframes (in time order, left to right, top to bottom) and notes from an earlier
shot-by-shot analysis (descriptions, on-screen text from OCR, the audio transcript and measured colours).
Only report what is visible, written on screen or said. Never guess a brand, product, property type or place that
is not shown; leave such fields empty. Do not add features (pool, garden, interiors) that the notes do not mention. Keep every list short (at most 6 items) and use plain, lower-case terms.
Return ONLY a JSON object with exactly these keys:
{
 "main_subject": "one short sentence: what the reel is primarily about",
 "product_advertised": "the product or service being sold or promoted, e.g. saree collection, 3 BHK flats, perfume, smartphone, hotel stay; empty if the reel sells nothing. A building, place or person that is only shown, toured or admired is NOT a product; property counts only with sale or rent signals",
 "content_type": "one of: Fashion, Beauty, Property, Interior, Architecture, Automotive, Technology, Food, Travel, Health, Kids, Toys, Product, Event, Sports, Entertainment, Education, Other",
 "key_elements": ["concrete things that define the subject, e.g. saree, perfume bottle, villa, swimming pool"],
 "theme": ["e.g. traditional, modern, luxury, festive, minimal, vintage"],
 "visual_aesthetic": ["e.g. cinematic, premium, elegant, rustic, contemporary, broadcast"],
 "mood": ["e.g. calm, aspirational, festive, sophisticated, energetic, tense"],
 "setting": ["e.g. indoor, outdoor, residential, natural, urban, studio, stadium"],
 "colour_palette": {"dominant": ["2-4 colour names"], "overall": "short phrase, e.g. warm earthy tones"},
 "context": "e.g. wedding, festival, product showcase, property listing, city / travel vlog, sports highlight, film trailer. Say property listing ONLY if sale or rent signals are shown or said (price, BHK, project name, builder, site visit, contact); a creator touring or admiring a building is a travel or architecture context",
 "property": {"type": "flat / apartment / villa / penthouse / tower / office ... or empty if not property", "features": ["interiors, garden, balcony, swimming pool, architecture ..."]},
 "occasion": ["the occasion the reel is themed around, only if shown or said: Diwali, Wedding, Holi, Eid, Christmas, Navratri, Raksha Bandhan, Valentine's Day, New Year, Birthday, Sale ...; empty list if none"],
 "format": ["1-2 reel formats: Product Showcase, Haul, Unboxing, Tutorial, Review, Testimonial, Walkthrough, Lookbook, Brand Film, Behind The Scenes, Comparison, Launch, Vlog"],
 "text_and_audio_cues": ["brand names, captions, project names or spoken words that matter for the category"],
 "uncertain": "what cannot be determined from the reel, or empty"
}"""

CLASSIFY_SYSTEM = """You assign ONE reel to ONE category of a content taxonomy and explain why.
Rules (follow strictly):
{rules}

Taxonomy (category > subcategory | status | DEFINING parameters | supporting parameters):
{taxonomy}

The category is the PRODUCT OR SERVICE being advertised (product_advertised), never the occasion or the format:
a Diwali ad for clothes is Fashion, a Diwali ad for flats is Real Estate, a phone unboxing is Technology & Gadgets.
Occasions (Diwali, wedding, festivals) and formats (haul, unboxing, tutorial) are tags, not categories. A reel that sells
no product or service (a wedding film, event coverage, a personal vlog) is Other > No Product.
Decide from the main subject and the defining parameters. Visual aesthetic, mood, colours and setting are only
descriptive. Pick exactly one primary category and one subcategory from the taxonomy. If NO approved or proposed
subcategory has a defining match, set fits_existing to false and propose a new category (a broad primary category
and one subcategory, named like the existing ones: a reusable content type such as "Cricket" or "Film & Trailers",
not a one-off format) instead of forcing a wrong one. A building, tower or skyline shown without sale or rent signals is
Home & Architecture (or Travel when the point is visiting the place), not Real Estate.
Return ONLY a JSON object:
{{
 "primary_category": "", "subcategory": "",
 "fits_existing": true,
 "defining_parameters_matched": ["reel parameters that decided it"],
 "supporting_parameters_matched": ["content parameters that strengthen it (elements, features, context); never aesthetic, mood or colour words"],
 "supporting_tags": ["2-5 short secondary tags, e.g. Luxury, Swimming Pool, Festive"],
 "classification_reason": "1-2 sentences: main subject + which parameters made this the category",
 "why_not_others": "1 sentence: the closest other category and why it lost",
 "runner_up": "category > subcategory",
 "confidence": 0.0,
 "new_category": {{"primary_category": "", "subcategory": "", "description": "", "defining": [], "supporting": []}}
}}
new_category is null when fits_existing is true. confidence is 0-1: how certain you are that the main subject belongs
in the chosen (or proposed) category. Use below 0.6 only when the reel is ambiguous or the evidence is thin, not merely
because the category is new."""


class EngineError(RuntimeError):
    pass


def _strip(text: str) -> str:
    return _THINK_RE.sub("", text or "").strip()


def parse_json(text: str) -> dict[str, Any]:
    text = _strip(text)
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    candidate = fenced.group(1) if fenced else text[text.find("{"): text.rfind("}") + 1]
    value = json.loads(candidate)
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


# ----------------------------------------------------------------------------- evidence
def _shot_note(shot: dict[str, Any]) -> dict[str, Any]:
    d = shot.get("description") or {}
    vp = d.get("video_prompt") or {}
    scene = vp.get("scene") or {}
    prod = d.get("product") or {}
    note = {
        "t": f"{(shot.get('shot') or {}).get('start_s', '')}-{(shot.get('shot') or {}).get('end_s', '')}s",
        "subject": vp.get("subject") or d.get("subject"),
        "action": vp.get("action") or d.get("action"),
        "setting": scene.get("setting") if isinstance(scene, dict) else scene,
        "product": {k: prod.get(k) for k in ("type", "details", "emphasis") if prod.get(k)} or None,
        "summary": d.get("summary"),
        "on_screen_text": ((shot.get("measurements") or {}).get("on_screen_text") or [])[:5],
    }
    return {k: (v[:260] if isinstance(v, str) else v) for k, v in note.items() if v}


def measured_palette(result: dict[str, Any], top: int = 6) -> list[str]:
    counts: Counter = Counter()
    for shot in result.get("shots") or []:
        pal = (((shot.get("measurements") or {}).get("visual") or {}).get("palette") or [])
        for i, hexv in enumerate(pal[:5]):
            counts[hexv] += 5 - i
    return [h for h, _ in counts.most_common(top)]


def build_evidence(result: dict[str, Any], max_shots: int = 8) -> dict[str, Any]:
    shots = result.get("shots") or []
    if len(shots) > max_shots:  # keep the token cost flat for long reels: evenly spaced shots
        step = len(shots) / max_shots
        shots = [shots[int(i * step)] for i in range(max_shots)]
    audio = result.get("audio") or {}
    overview = (result.get("recreation_prompt") or "").split("2. SHOT")[0][:700]
    return {
        "duration_s": (result.get("video") or {}).get("duration_s"),
        "shot_count": len(result.get("shots") or []),
        "logos_or_watermarks": result.get("persistent_text") or [],
        "transcript": (audio.get("transcript") or "")[:400],
        "music": audio.get("energy"),
        "measured_palette_hex": measured_palette(result),
        "overview": overview,
        "shots": [_shot_note(s) for s in shots],
    }


def keyframe_paths(result: dict[str, Any], static_dir: Path, limit: int = 6) -> list[Path]:
    """The middle keyframe of evenly spaced shots, as files on disk."""
    shots = result.get("shots") or []
    if not shots:
        return []
    picks = shots if len(shots) <= limit else [shots[int(i * len(shots) / limit)] for i in range(limit)]
    out = []
    for s in picks:
        urls = s.get("keyframe_urls") or []
        if not urls:
            continue
        rel = urls[len(urls) // 2]
        path = static_dir / rel.removeprefix("/static/")
        if path.is_file():
            out.append(path)
    return out


def contact_sheet(paths: list[Path], tile_w: int = 240) -> Optional[str]:
    """One JPEG grid of the keyframes (base64): Groq prices each image, so one sheet beats six images."""
    if not paths:
        return None
    from PIL import Image

    tiles = []
    for p in paths:
        try:
            im = Image.open(p).convert("RGB")
        except OSError:
            continue
        h = int(im.height * tile_w / im.width)
        tiles.append(im.resize((tile_w, h)))
    if not tiles:
        return None
    cols = 3 if len(tiles) > 4 else min(len(tiles), 2) if len(tiles) > 1 else 1
    rows = (len(tiles) + cols - 1) // cols
    th = max(t.height for t in tiles)
    sheet = Image.new("RGB", (cols * tile_w + (cols - 1) * 4, rows * th + (rows - 1) * 4), "white")
    for i, t in enumerate(tiles):
        sheet.paste(t, ((i % cols) * (tile_w + 4), (i // cols) * (th + 4)))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


# ----------------------------------------------------------------------------- engine
class CategorizationEngine:
    def __init__(self, api_key: str, static_dir: Path) -> None:
        if not api_key:
            raise EngineError("GROQ_API_KEY is not configured")
        self._client = make_client(api_key)
        self._static = static_dir

    def _call(self, model: str, messages: list[dict[str, Any]], max_tokens: int, **extra: Any) -> str:
        last: Exception | None = None
        for attempt in range(1, 6):
            try:
                resp = self._client.chat.completions.create(
                    model=model, messages=messages, max_completion_tokens=max_tokens, temperature=0.1, **extra)
                return _strip(resp.choices[0].message.content or "")
            except Exception as exc:  # noqa: BLE001 - retried below
                last = exc
                msg = str(exc).lower()
                status = getattr(exc, "status_code", None)
                if status == 429 and "per day" in msg:
                    raise EngineError(f"Groq daily quota exhausted for {model}") from exc
                wait = 20 * attempt if status == 429 else 3 * attempt
                log.warning("Groq %s failed (attempt %d): %s; retrying in %ss", model, attempt, str(exc)[:200], wait)
                time.sleep(wait)
        raise EngineError(f"Groq {model} failed: {last}")

    def identify_parameters(self, result: dict[str, Any]) -> dict[str, Any]:
        evidence = build_evidence(result)
        sheet = contact_sheet(keyframe_paths(result, self._static))
        content: list[dict[str, Any]] = [{"type": "text", "text": "Analysis notes:\n" + json.dumps(evidence, ensure_ascii=False)}]
        if sheet:
            content.insert(0, {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{sheet}"}})
        messages = [{"role": "system", "content": PARAM_SYSTEM}, {"role": "user", "content": content}]
        mode = "vision + analysis notes" if sheet else "analysis notes only"
        try:
            text = self._call(VISION_MODEL, messages, 1500)
            params = self._parse_or_retry(VISION_MODEL, messages, text)
        except (EngineError, ValueError) as exc:
            # The vision model shares its daily quota with the shot analysis. The analysis notes
            # already hold per-shot vision descriptions, so a text model can still read them.
            log.warning("Vision parameter step failed (%s); using %s on the analysis notes", exc, TEXT_MODEL)
            text_only = [{"role": "system", "content": PARAM_SYSTEM.replace(
                             "You get a contact sheet of its keyframes (in time order, left to right, top to bottom) and notes",
                             "You get notes")},
                         {"role": "user", "content": content[-1]["text"]}]
            text = self._call(TEXT_MODEL, text_only, 2500, response_format={"type": "json_object"})
            params = self._parse_or_retry(TEXT_MODEL, text_only, text)
            mode = "analysis notes only (vision quota exhausted)" if "quota" in str(exc) else "analysis notes only"
        params["_mode"] = mode
        params["occasion"] = tx.clean_tags(params.get("occasion"), tx.OCCASIONS)
        params["format"] = tx.clean_tags(params.get("format"), tx.FORMATS)
        described = sum(1 for sh in evidence["shots"] if sh.get("subject") or sh.get("summary"))
        # no image and no per-shot vision descriptions: only OCR, transcript and colours to go on
        params["_thin"] = (not mode.startswith("vision")) and described == 0
        params["measured_palette_hex"] = evidence["measured_palette_hex"]
        return params

    def _parse_or_retry(self, model: str, messages: list[dict[str, Any]], text: str) -> dict[str, Any]:
        try:
            return parse_json(text)
        except ValueError:
            text = self._call(model, messages + [{"role": "assistant", "content": text},
                                                 {"role": "user", "content": "Return only the JSON object."}], 2000)
            return parse_json(text)

    def classify(self, params: dict[str, Any], categories: list[dict[str, Any]]) -> dict[str, Any]:
        tax_lines = [
            f"- {c['category']} > {c['subcategory']} | {c['status']} | DEFINING: {', '.join(c['defining'])} | supporting: {', '.join(c['supporting'])}"
            for c in categories if c.get("status") != "Rejected"]
        # the confidence and manual-correction rules are applied after the model answers, not by it
        rules = "\n".join(f"{name}: {text}" for name, text in tx.RULES
                          if "Confidence" not in name and "Manual" not in name)
        system = CLASSIFY_SYSTEM.format(rules=rules, taxonomy="\n".join(tax_lines))
        public = {k: v for k, v in params.items() if not k.startswith("_") and k != "measured_palette_hex"}
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": "Reel parameters:\n" + json.dumps(public, ensure_ascii=False)}]
        text = self._call(TEXT_MODEL, messages, 2500, response_format={"type": "json_object"})
        return parse_json(text)


# ----------------------------------------------------------------------------- rule check
def haystack(params: dict[str, Any]) -> set[str]:
    prop = params.get("property") or {}
    parts = [params.get("main_subject", ""), params.get("product_advertised", ""), params.get("content_type", ""),
             params.get("context", ""),
             " ".join(params.get("key_elements") or []), " ".join(params.get("text_and_audio_cues") or []),
             prop.get("type", "") if isinstance(prop, dict) else "",
             " ".join(prop.get("features") or []) if isinstance(prop, dict) else ""]
    return tx.tokens(" ".join(str(p) for p in parts))


def rule_scores(params: dict[str, Any], categories: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hay = haystack(params)
    out = []
    for c in categories:
        if c.get("status") == "Rejected":
            continue
        d = [p for p in c["defining"] if tx.phrase_in(p, hay)]
        s = [p for p in c["supporting"] if tx.phrase_in(p, hay)]
        out.append({"category": c["category"], "subcategory": c["subcategory"], "score": 3 * len(d) + len(s),
                    "defining": d, "supporting": s})
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


def finalize(params: dict[str, Any], llm: dict[str, Any], categories: list[dict[str, Any]]) -> dict[str, Any]:
    """Combine the LLM decision with the rule check: final category, confidence, review flags."""
    by_key = {tx.key(c["category"], c["subcategory"]): c for c in categories}
    cat, sub = (llm.get("primary_category") or "").strip(), (llm.get("subcategory") or "").strip()
    flags: list[str] = []
    proposal = None
    known = by_key.get(tx.key(cat, sub))
    if llm.get("fits_existing") is False or known is None:
        nc = llm.get("new_category") or {}
        cat = (nc.get("primary_category") or cat or "Uncategorised").strip()
        sub = (nc.get("subcategory") or sub or "General").strip()
        known = by_key.get(tx.key(cat, sub))
        if known is None:
            proposal = {"category": cat, "subcategory": sub,
                        "description": nc.get("description") or llm.get("classification_reason", "")[:200],
                        "defining": [x.lower() for x in (nc.get("defining") or llm.get("defining_parameters_matched") or [])][:6],
                        "supporting": [x.lower() for x in (nc.get("supporting") or llm.get("supporting_parameters_matched") or [])][:6],
                        "descriptive": []}
    if known is not None:
        cat, sub = known["category"], known["subcategory"]
        if known.get("status") == tx.PROPOSED:
            flags.append(f"Proposed category ({cat} > {sub}) awaits approval")
        elif known.get("status") == "Rejected":
            flags.append(f"Engine picked a retired category ({cat} > {sub}); pick a current one")
    else:
        flags.append(f"New category suggested: {cat} > {sub}")

    try:
        conf = max(0.0, min(1.0, float(llm.get("confidence", 0.5))))
    except (TypeError, ValueError):
        conf = 0.5
    scores = rule_scores(params, categories)
    mine = next((s for s in scores if tx.key(s["category"], s["subcategory"]) == tx.key(cat, sub)), None)
    top = scores[0] if scores else None
    rule_note = "no defining parameter matched any approved category"
    if top and top["score"] > 0:
        rule_note = f"rule check top: {top['category']} > {top['subcategory']} (score {top['score']})"
    if known is not None and mine is not None:
        if mine["score"] >= 3 and (top is None or mine["score"] >= top["score"]):
            conf = min(1.0, conf + 0.05)
        elif top and top["score"] >= 3 and top["score"] > mine["score"] and \
                tx.key(top["category"], top["subcategory"]) != tx.key(cat, sub):
            conf -= 0.15
            flags.append(f"Rule check prefers {top['category']} > {top['subcategory']}")
        elif mine["score"] < 3:
            conf -= 0.05  # no defining keyword matched verbatim; the LLM matched it by meaning
    if params.get("_thin"):
        conf = min(conf, 0.5)
        flags.append("Thin evidence: no visual description was available (Groq vision quota); re-runs automatically")
    conf = round(max(0.0, min(1.0, conf)), 2)
    if conf < REVIEW_BELOW:
        flags.append(f"Low confidence ({int(conf * 100)}%)")
    return {
        "primary_category": cat, "subcategory": sub,
        "supporting_tags": [t for t in (llm.get("supporting_tags") or []) if isinstance(t, str)][:6],
        "defining_matched": llm.get("defining_parameters_matched") or [],
        "supporting_matched": llm.get("supporting_parameters_matched") or [],
        "reason": (llm.get("classification_reason") or "").strip(),
        "why_not": (llm.get("why_not_others") or "").strip(),
        "runner_up": llm.get("runner_up") or "",
        "llm_confidence": llm.get("confidence"),
        "confidence": conf,
        "rule_check": rule_note,
        "flags": flags,
        "needs_review": bool(flags),
        "proposal": proposal,
    }
