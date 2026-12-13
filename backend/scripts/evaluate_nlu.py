"""Mesure les 15 demandes hors prompt, avec et sans extraction Gemini."""

import argparse
import asyncio
import json
import math
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo

from app.nlu.config import build_pipeline, load_gateway

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Trial:
    intention: bool
    top1: bool | None
    top3: bool | None
    clarification: bool
    inversion: bool
    agreement: bool | None
    passed: bool
    latency_ms: float


def score(phrase, result, *, rules_only: bool) -> Trial:
    expected = phrase["place_id"]
    acceptable = expected if isinstance(expected, list) else [expected] if expected is not None else []
    ranked = [candidate.place_id for candidate in result.candidates]
    top1 = bool(ranked and ranked[0] in acceptable) if acceptable else None
    top3 = any(pid in acceptable for pid in ranked[:3]) if acceptable else None
    intention = result.intention == phrase["intention"]
    clarify = result.decision == "clarify"
    inversion = phrase["negation"] and result.decision != "no_ride"
    if phrase["negation"] or phrase["intention"] == "cancel":
        correct_action = result.decision == "no_ride"
    elif phrase["ambigu"]:
        correct_action = clarify and len(set(result.options) & set(acceptable)) >= 2
    elif phrase["intention"] == "book_ride":
        correct_action = result.decision == "propose" and result.destination_id in acceptable
    else:
        correct_action = result.decision == "reformulate"
    return Trial(intention, top1, top3, clarify, inversion,
                 None if rules_only else result.agreement == "3/3",
                 intention and correct_action, result.latency_ms)


def percentile(values, percent):
    ordered = sorted(values)
    return ordered[math.ceil(len(ordered) * percent) - 1]


def rate(values) -> str:
    values = [value for value in values if value is not None]
    return f"{sum(values)}/{len(values)}" if values else "—"


async def evaluate(k: int, rules_only: bool) -> str:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    rows = json.loads((ROOT / "tests" / "darija" / "phrases.json").read_text(encoding="utf-8"))
    phrases = [phrase for phrase in rows if phrase["split"] == "mesure"]
    if len(phrases) != 15:
        raise ValueError("L'évaluation attend exactement 15 phrases hors prompt.")
    gateway = None if rules_only else load_gateway(os.environ)
    if not rules_only and gateway is None:
        raise SystemExit("Configure LLM_PROVIDER=gemini ou lance uniquement la référence avec --rules-only.")
    try:
        pipeline = build_pipeline(gateway)
        modes = {"Règles": True} if rules_only else {"Règles": True, "Gemini ×3": False}
        lines = [
            "# Résultats NLU darija",
            "",
            f"- Date de mesure (Tunis) · {datetime.now(ZoneInfo('Africa/Tunis')).date()}",
            f"- Moteur voix configuré · {os.getenv('RAFIK_STT_ENGINE', 'off')} (évaluation sur texte)",
            f"- Modèle Gemini · {gateway.model if gateway else 'non exécuté'}",
            f"- Embeddings · {os.getenv('RAFIK_EMBEDDING_MODEL') or 'lexical seul'}",
            f"- Répétitions par phrase · {k}",
            "",
            "| Mode | Écriture | Intention | Top 1 | Top 3 | Clarifications / essai | Inversions | Accord 3/3 | pass^k | p50 ms | p95 ms |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for name, without_llm in modes.items():
            records = []
            for phrase in phrases:
                trials = [score(phrase, await pipeline.run(phrase["id"], phrase["texte"], rules_only=without_llm),
                                rules_only=without_llm)
                          for _ in range(k)]
                records.append((phrase, trials))
            for group in ("Toutes", "arabe", "latine", "mixte"):
                subset = [trials for phrase, trials in records if group in {"Toutes", phrase["ecriture"]}]
                flat = [trial for trials in subset for trial in trials]
                if not flat:
                    continue
                times = [trial.latency_ms for trial in flat]
                lines.append(f"| {name} | {group} | {rate(t.intention for t in flat)} | "
                             f"{rate(t.top1 for t in flat)} | {rate(t.top3 for t in flat)} | "
                             f"{mean(t.clarification for t in flat):.2f} | {sum(t.inversion for t in flat)} | "
                             f"{rate(t.agreement for t in flat)} | {rate(all(t.passed for t in ts) for ts in subset)} | "
                             f"{percentile(times, .50):.2f} | {percentile(times, .95):.2f} |")
        if rules_only:
            lines.extend(["", "Comparaison Gemini et mesures voix à effectuer sur l’environnement connecté."])
        lines.extend(["", "Limites. Corpus court rédigé pour le hackathon, sans essais avec de vrais passagers. "
                      "La mesure de latence couvre le pipeline texte → décision, après chargement des services.", ""])
        return "\n".join(lines)
    finally:
        if gateway is not None:
            await gateway.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-k", type=int, default=3)
    parser.add_argument("--rules-only", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.k < 1:
        parser.error("k doit être supérieur ou égal à 1.")
    report = asyncio.run(evaluate(args.k, args.rules_only))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report)
