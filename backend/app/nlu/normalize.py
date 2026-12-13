"""Nettoyage, translittération et indices déterministes, sans réseau."""

import json
import re
import unicodedata
from pathlib import Path

from pydantic import BaseModel

from . import arabizi

DATA = Path(__file__).with_name("data")
_ARABIC = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي", "ـ": ""})
_TOKEN = re.compile(r"\d{1,2}[:h]\d{2}(?!\w)|\d{1,2}h(?!\w)|[^\W_]+", re.UNICODE)
_NEGATION = re.compile(r"\b(?:ma|ما)\s+(?:(?:[\w]+)\s+){0,2}[\w]+(?:ch|sh|ش)\b|\b(?:ma|ما)\s+\w+\s+(?:ch|sh|ش)\b")
_CLOCK = re.compile(r"(?<!\w)([01]?\d|2[0-3])(?:[:h]([0-5]\d)|h)(?!\w)")
_LATIN_NO = re.compile(r"^\s*la(?:[,!.;?]|\s+(?:nheb|n7eb|nemchi|mouch)\b)", re.IGNORECASE)
_FRENCH = {"clinique", "banque", "la banque", "hôpital", "hopital", "gare de tunis", "maintenant", "demain", "demain matin", "ce soir", "non", "annule", "annuler", "la"}


class NormalizedRequest(BaseModel):
    raw: str
    normalized_ar: str
    normalized_latin: str
    keywords_fr: list[str]
    place_keywords: list[str]
    negation: bool
    time_hint: str | None = None
    cancel_hint: bool = False
    information_hint: bool = False
    ride_hint: bool = False
    transformations: list[str]


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().translate(_ARABIC)
    text = "".join(
        str(unicodedata.decimal(char)) if char.isdecimal() else char
        for char in text
        if not (unicodedata.category(char) == "Mn" and "ARABIC" in unicodedata.name(char, ""))
    )
    return " ".join(_TOKEN.findall(text))


def _load_glossary() -> tuple[dict, int]:
    entries = json.loads((DATA / "glossary.json").read_text(encoding="utf-8"))
    aliases = {
        tuple(clean(variant).split()): entry
        for entry in entries
        for variant in [entry["latin"], entry["arabic"], *entry["variants"]]
    }
    return aliases, max(map(len, aliases))


_ALIASES, _MAX_ALIAS = _load_glossary()


def normalize(raw: str) -> NormalizedRequest:
    cleaned = clean(raw)
    trace = ["nettoyage Unicode, casse et ponctuation"] if cleaned != raw else []
    tokens = cleaned.split()
    latin, arabic, keywords, places = [], [], [], []
    negation = bool(_NEGATION.search(cleaned))
    if negation:
        trace.append("négation discontinue")
    if _LATIN_NO.search(raw):
        negation = True
        trace.append("refus initial en arabizi")
    clock = _CLOCK.search(cleaned)
    time_hint = f"{int(clock[1]):02d}:{clock[2] or '00'}" if clock else None
    cancel = info = ride = False
    index = 0
    while index < len(tokens):
        for width in range(min(_MAX_ALIAS, len(tokens) - index), 0, -1):
            parts = tuple(tokens[index:index + width])
            entry = _ALIASES.get(parts)
            if entry:
                break
        phrase = " ".join(parts)
        index += width
        # « la » peut être un article français. « non » et « لا » sont explicites.
        article = phrase == "la" and len(tokens) > width and phrase != cleaned
        if entry and not article:
            latin.append(phrase if phrase in _FRENCH else entry["latin"])
            arabic.append(phrase if phrase in _FRENCH and phrase != "la" else clean(entry["arabic"]))
            trace.append(f"glossaire : {phrase} → {entry['latin']}")
            if keyword := entry.get("keyword"):
                keywords.append(keyword)
                if entry.get("place"):
                    places.append(keyword)
                ride |= keyword in {"aller", "je veux"}
            time_hint = time_hint or entry.get("time")
            negation |= bool(entry.get("negation"))
            cancel |= bool(entry.get("cancel"))
            info |= bool(entry.get("information"))
        elif arabizi.is_arabizi(phrase):
            latin.append(arabizi.harmonize(phrase))
            arabic.append(arabizi.to_arabic(phrase))
            trace.append(f"arabizi : {phrase} → {arabic[-1]}")
        else:
            latin.append(arabizi.to_latin(phrase))
            arabic.append(phrase)
            if latin[-1] != phrase:
                trace.append(f"arabe → latin : {phrase} → {latin[-1]}")
    if time_hint:
        trace.append(f"indice d'heure : {time_hint}")
    return NormalizedRequest(
        raw=raw, normalized_ar=" ".join(arabic), normalized_latin=" ".join(latin),
        keywords_fr=list(dict.fromkeys(keywords)), place_keywords=list(dict.fromkeys(places)),
        negation=negation, time_hint=time_hint, cancel_hint=cancel, information_hint=info,
        ride_hint=ride, transformations=trace,
    )
