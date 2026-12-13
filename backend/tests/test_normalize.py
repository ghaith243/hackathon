import json
from pathlib import Path

from app.nlu.normalize import normalize

CORPUS = Path(__file__).with_name("darija") / "phrases.json"


def test_all_corpus_negations_and_time_hints():
    for phrase in json.loads(CORPUS.read_text(encoding="utf-8")):
        result = normalize(phrase["texte"])
        assert result.negation == phrase["negation"], phrase["id"]
        assert result.time_hint == phrase["heure"], phrase["id"]


def test_glossary_equivalence_and_french():
    assert normalize("3iyada").place_keywords == normalize("عِيَادَة").place_keywords == ["clinique"]
    mixed = normalize("N7eb aller à la CLINIQUE Pasteur à 14h30.")
    assert "aller à la clinique pasteur" in mixed.normalized_ar
    assert "aller à la clinique pasteur" in mixed.normalized_latin
    assert mixed.time_hint == "14:30"
    assert not mixed.negation
    assert normalize("la").negation
    assert normalize("ma nemchi ch").negation
