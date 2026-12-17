"""Similarity search over the catalog: each reel becomes a vector of its description.

Every reel is flattened into one text document (main subject, identified parameters, tags, theme, mood,
palette, setting, reason, category…). The documents and the query are turned into TF-IDF vectors — word
unigrams/bigrams plus character n-grams — and ranked by cosine similarity. The character n-grams let
"jewellery", "jewelry" and "jewellary" still find each other without an external model or network call.
"""
from __future__ import annotations

import logging
from typing import Any

import re

from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from . import workbook as wbk

log = logging.getLogger("catalog.search")

_WORD = re.compile(r"[a-z0-9]+")
# A query word counts as found in a reel when a reel word shares at least this much of its letter
# groups (so "jewellary" still finds "jewellery"); below it the word counts as not found.
FUZZY_MIN = 0.5


def _words(text: str) -> list[str]:
    return [w for w in _WORD.findall((text or "").lower()) if len(w) > 1]


def _grams(word: str) -> set[str]:
    w = f"#{word}#"
    return {w[i:i + 3] for i in range(len(w) - 2)}


def _word_match(word: str, doc_words: set[str], doc_grams: dict[str, set[str]]) -> float:
    if word in doc_words or (word.endswith("s") and word[:-1] in doc_words) or word + "s" in doc_words:
        return 1.0
    g = _grams(word)
    best = 0.0
    for other, og in doc_grams.items():
        if abs(len(other) - len(word)) > 3:
            continue
        best = max(best, 2 * len(g & og) / (len(g) + len(og)))
    return best if best >= FUZZY_MIN else 0.0


def coverage(query: str, doc: str) -> float:
    """How much of the query a reel actually contains, 0-1: the average over the query's words of
    1 (word present), a partial value for a close spelling, or 0 (absent). This is an absolute
    measure, so a query whose words appear in no reel scores 0 everywhere."""
    q = [w for w in _words(query) if w not in ENGLISH_STOP_WORDS] or _words(query)
    if not q:
        return 0.0
    doc_words = set(_words(doc))
    doc_grams = {w: _grams(w) for w in doc_words}
    return sum(_word_match(w, doc_words, doc_grams) for w in q) / len(q)


# How much each vector space contributes to the final score.
WORD_WEIGHT = 0.6
CHAR_WEIGHT = 0.4


def _join(value: Any) -> str:
    if isinstance(value, (list, tuple, set)):
        return " ".join(str(v) for v in value if v)
    return "" if value is None else str(value)


def document(rec: dict[str, Any], category: str = "", subcategory: str = "") -> str:
    """One reel as a single searchable text blob."""
    p = rec.get("params") or {}
    c = rec.get("classification") or {}
    prop = p.get("property") if isinstance(p.get("property"), dict) else {}
    pal = p.get("colour_palette") if isinstance(p.get("colour_palette"), dict) else {}
    parts = [
        c.get("primary_category") or category, c.get("subcategory") or subcategory,
        category, subcategory,
        p.get("main_subject"), p.get("content_type"), p.get("context"),
        _join(p.get("key_elements")), _join(p.get("theme")), _join(p.get("visual_aesthetic")),
        _join(p.get("mood")), _join(p.get("setting")), _join(p.get("text_and_audio_cues")),
        _join(c.get("supporting_tags")), _join(c.get("defining_matched")), _join(c.get("supporting_matched")),
        c.get("reason"), c.get("why_not"),
        _join(pal.get("dominant")), pal.get("overall"),
        _join(prop.get("type")), _join(prop.get("features")),
        rec.get("source"),
    ]
    return " ".join(str(x) for x in parts if x)


def rank(records: dict[str, dict[str, Any]], query: str, limit: int = 24) -> list[tuple[str, float, float]]:
    """Return (reel_id, similarity, match) for the most similar reels, best match first.

    similarity is the TF-IDF cosine (used to order reels with the same match); match is
    coverage(): the share of the query the reel really contains, which is what the board shows
    as "% match" and what the minimum-match cutoff applies to."""
    query = (query or "").strip()
    if not query or not records:
        return []

    ids: list[str] = []
    docs: list[str] = []
    for rid, rec in records.items():
        category, subcategory = wbk.final_category(rec)
        ids.append(rid)
        docs.append(document(rec, category, subcategory))

    scores = None
    for weight, kwargs in (
        (WORD_WEIGHT, {"ngram_range": (1, 2), "sublinear_tf": True, "stop_words": "english"}),
        (CHAR_WEIGHT, {"analyzer": "char_wb", "ngram_range": (3, 5), "sublinear_tf": True}),
    ):
        try:
            vectorizer = TfidfVectorizer(lowercase=True, min_df=1, **kwargs)
            matrix = vectorizer.fit_transform(docs + [query])
            part = cosine_similarity(matrix[-1], matrix[:-1]).ravel()
        except ValueError:
            # Query and documents share no vocabulary in this space (e.g. query is all stop words).
            part = None
        if part is None:
            continue
        scores = (part * weight) if scores is None else (scores + part * weight)

    if scores is None:
        return []

    ranked = [(ids[i], float(scores[i]), round(coverage(query, docs[i]), 4)) for i in range(len(ids))]
    ranked = [t for t in ranked if t[1] > 0.0]
    ranked.sort(key=lambda t: (t[2], t[1]), reverse=True)
    return ranked[:limit]
