"""Text and pattern features (regex, name normalization, Arabic normalization).

Owner: Scraping & text lead. Every function here is tested in tests/test_text_features.py
"""
from __future__ import annotations

import re
import unicodedata

# ----------------------------------------------------------------- scores
# Wikipedia uses an en dash (–) between goals; some editors type a hyphen or em dash.
SCORE_RE = re.compile(r"^\s*(\d{1,2})\s*[–—\-−]\s*(\d{1,2})\s*$")
FOOTNOTE_RE = re.compile(r"\[[^\]]*\]")  # [a], [1], [note 2]


def strip_footnotes(text: str) -> str:
    """'2–0[a]' -> '2–0'"""
    if text is None:
        return ""
    return FOOTNOTE_RE.sub("", str(text)).strip()


def has_footnote(text: str) -> bool:
    return bool(FOOTNOTE_RE.search(str(text or "")))


def parse_score(text: str) -> tuple[int, int] | None:
    """'2–1' -> (2, 1); '2–0[a]' -> (2, 0); '' or 'P–P' -> None"""
    m = SCORE_RE.match(strip_footnotes(text))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


# ----------------------------------------------------------------- team names
STOP_TOKENS = {"fc", "sc", "afc", "cf", "club", "sporting", "the", "al", "el", "football", "sports"}
TOKEN_FIXES = {"utd": "united", "nottm": "nottingham", "nott'm": "nottingham", "&": "and"}


def strip_accents(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def normalize_team_name(name: str) -> str:
    """Key used for matching only (never shown to users).
    'Al-Ahly SC' -> 'ahly' ; 'Man United' -> 'man united' ; 'Brighton & Hove Albion' -> 'brighton and hove albion'
    """
    if name is None:
        return ""
    s = strip_accents(str(name)).lower()
    s = strip_footnotes(s)
    s = s.replace("’", "'")
    tokens = re.split(r"[\s\-_.,()/]+", s)
    out = []
    for t in tokens:
        t = TOKEN_FIXES.get(t, t)
        t = re.sub(r"[^a-z0-9& ]", "", t)  # drop apostrophes and other symbols
        t = TOKEN_FIXES.get(t, t)
        if t and t not in STOP_TOKENS:
            out.append(t)
    return " ".join(out)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", normalize_team_name(text)).strip("_")


# ----------------------------------------------------------------- Arabic
ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
ARABIC_DIACRITICS = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]")
TATWEEL = "\u0640"
BIDI_MARKS = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")  # invisible left/right-to-left marks


def has_arabic(text: str) -> bool:
    return bool(ARABIC_RE.search(str(text or "")))


def normalize_arabic(text: str) -> str:
    """Remove invisible direction marks, diacritics and tatweel, unify alef forms, yaa and taa marbuta.
    'النَّادي الأهلـــي' -> 'النادي الاهلي'
    """
    s = BIDI_MARKS.sub("", str(text or ""))
    s = ARABIC_DIACRITICS.sub("", s)
    s = s.replace(TATWEEL, "")
    s = re.sub("[إأآٱ]", "ا", s)
    s = s.replace("ى", "ي").replace("ة", "ه")
    return re.sub(r"\s+", " ", s).strip()


def split_alternates(text: str) -> list[str]:
    """TheSportsDB packs several names in one cell: 'Arsenal Football Club, AFC, Arsenal FC'"""
    if not text or not isinstance(text, str):
        return []
    return [p.strip() for p in re.split(r"[,،;/]", text) if p.strip()]


def arabic_name(alternates: str) -> str | None:
    """First Arabic name packed inside the alternates cell, normalized."""
    for part in split_alternates(alternates):
        if has_arabic(part):
            return normalize_arabic(part)
    return None
