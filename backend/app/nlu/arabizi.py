"""Translittération approximative des mots identifiés comme arabizi."""

import re

DIGITS = {"2": "ء", "3": "ع", "5": "خ", "7": "ح", "8": "غ", "9": "ق"}
GROUPS = {"ch": "ش", "sh": "ش", "gh": "غ", "kh": "خ", "dh": "ذ", "th": "ث"}
LETTERS = {
    "a": "ا", "b": "ب", "c": "ك", "d": "د", "e": "", "f": "ف", "g": "ڨ", "h": "ه",
    "i": "ي", "j": "ج", "k": "ك", "l": "ل", "m": "م", "n": "ن", "o": "و", "p": "پ",
    "q": "ق", "r": "ر", "s": "س", "t": "ت", "u": "و", "v": "ڤ", "w": "و", "x": "كس",
    "y": "ي", "z": "ز",
}
ARABIC = {
    "ا": "a", "ب": "b", "ت": "t", "ث": "th", "ج": "j", "ح": "7", "خ": "kh", "د": "d",
    "ذ": "dh", "ر": "r", "ز": "z", "س": "s", "ش": "ch", "ص": "s", "ض": "dh", "ط": "t",
    "ظ": "dh", "ع": "3", "غ": "gh", "ف": "f", "ق": "9", "ك": "k", "ل": "l", "م": "m",
    "ن": "n", "ه": "h", "و": "w", "ي": "y", "ء": "2", "ئ": "2", "ؤ": "2",
    "ڨ": "g", "ڤ": "v", "پ": "p",
}
_PARTS = re.compile(r"ch|sh|gh|kh|dh|th|.")
_ARABIZI = re.compile(r"(?=[a-z235789]*[a-z])(?=[a-z235789]*[235789])[a-z235789]+")


def is_arabizi(token: str) -> bool:
    return bool(_ARABIZI.fullmatch(token))


def to_arabic(token: str) -> str:
    return "".join(GROUPS.get(part, DIGITS.get(part, LETTERS.get(part, part))) for part in _PARTS.findall(token))


def to_latin(token: str) -> str:
    return "".join(ARABIC.get(char, char) for char in token)


def harmonize(token: str) -> str:
    return token.replace("sh", "ch").replace("5", "kh").replace("8", "gh")
