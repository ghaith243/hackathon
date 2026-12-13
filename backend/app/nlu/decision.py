"""Décision déterministe à partir des indices et des tirages validés."""

from collections import Counter
from typing import Literal

from pydantic import BaseModel

from .candidates import Candidate
from .extract import SAMPLES, Extraction, Intention
from .normalize import NormalizedRequest

Action = Literal["propose", "clarify", "no_ride", "reformulate"]


class Decision(BaseModel):
    decision: Action
    intention: Intention | None
    destination_id: str | None = None
    options: list[str]
    agreement: str | None
    margin: float
    reason: str


def decide(
    request: NormalizedRequest, candidates: list[Candidate], draws: tuple[Extraction | None, ...],
    *, margin_threshold: float, degraded: bool = False, rules_only: bool = False,
) -> Decision:
    counts = Counter((draw.intention, draw.destination_id) for draw in draws if draw is not None)
    pair, votes = counts.most_common(1)[0] if counts else ((None, None), 0)
    _, destination = pair
    intentions = Counter(draw.intention for draw in draws if draw is not None)
    intent, intent_votes = intentions.most_common(1)[0] if intentions else (None, 0)
    intent = intent if intent_votes > SAMPLES // 2 else None
    if request.cancel_hint:
        intent = "cancel"
    elif request.negation and intent != "cancel":
        intent = "other"
    elif rules_only:
        intent = "ask_info" if request.information_hint else "book_ride" if request.ride_hint else "other"

    margin = candidates[0].margin if candidates else 0.0
    options = [candidate.place_id for candidate in candidates[:3]]
    common = {"intention": intent, "agreement": None if degraded or rules_only else f"{votes}/{SAMPLES}", "margin": margin}
    if request.negation or intent == "cancel":
        return Decision(decision="no_ride", options=[], reason="Refus ou annulation détecté.", **common)
    if not options or intent in {"ask_info", "other"}:
        return Decision(decision="reformulate", options=[], reason="Pas de destination crédible ou demande hors réservation.", **common)
    if intent == "book_ride" and margin > margin_threshold and (
        rules_only or (votes == SAMPLES and destination == options[0])
    ):
        return Decision(decision="propose", destination_id=options[0], options=options[:1],
                        reason="La destination en tête dépasse le seuil de marge.", **common)
    if len(options) < 2:
        return Decision(decision="reformulate", options=[],
                        reason="Une seule option subsiste sans accord suffisant.", **common)
    reason = "Extraction indisponible, choix parmi les lieux trouvés." if degraded else "Destination ou accord insuffisamment distinct."
    return Decision(decision="clarify", options=options, reason=reason, **common)
