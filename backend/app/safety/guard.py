"""Garde d'urgence (A-08) : reconnaît une urgence, SANS LLM, avant tout routage.

Elle ne décide ni du niveau d'alerte (matrice `core/alerts.py`) ni de l'escalade (superviseur) : elle RECONNAÎT.
`check_message` s'applique aux messages entrants (appelée en premier par `main.handle_message`, avant le relais et
avant l'orchestrateur de B), `check_event` aux événements du bus. Une urgence va directement au superviseur : celui-ci
est abonné aux événements `distress_received`, `shock_suspected` et `driver_declared` ; un mot-clé d'aide est donc
converti en `distress_received` par `main`, sans passer par un agent.

Choix assumé : mieux vaut une fausse alerte qu'une alerte manquée (« ce n'est pas une urgence » déclenche aussi ;
le superviseur interroge ensuite le passager). Les mots-clés viennent de `config/safety.json` (français, arabe,
arabizi) ; la partie darija est à faire valider par un locuteur.

Limite connue : un message VOCAL n'a pas de texte tant que la transcription (C) n'a pas tourné ; elle devra appeler
`check_text` sur le texte obtenu.

Note : la normalisation du texte reproduit volontairement `agents/emergency.py` (dossier de B) pour que la sûreté
ne dépende d'aucun module d'agent ; B peut remplacer sa règle par celle-ci (même forme : `check_event`, `check_message`).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

UrgencyKind = Literal["distress", "accident", "shock", "help_keyword"]

_ALIFS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ـ": ""})
_NOT_WORD = re.compile(r"[^\w]+")


def normalize(text: str) -> str:
    """Minuscules, sans accents ni diacritiques arabes ni caractères invisibles, ponctuation → espace. Chiffres gardés (arabizi)."""
    decomposed = unicodedata.normalize("NFKD", text.lower().translate(_ALIFS))
    cleaned = "".join(c for c in decomposed if unicodedata.category(c) not in ("Mn", "Cf"))
    return " ".join(_NOT_WORD.sub(" ", cleaned.replace("_", " ")).split())


@dataclass(frozen=True)
class Urgency:
    """Ce qui part au superviseur : jamais le texte du passager, seulement le type et la source."""

    ride_id: str
    kind: UrgencyKind
    source: str  # ex. « event:distress_received », « message:user_request »
    silent: bool  # alerte silencieuse : ni le passager ni le chauffeur n'en sont informés


class EmergencyGuard:
    def __init__(self, keywords: Iterable[str] = (), *, shock_threshold_g: float = 3.0) -> None:
        self._keywords = frozenset(k for k in (normalize(k) for k in keywords) if k)
        self._shock_threshold_g = shock_threshold_g

    # ------------------------------------------------------------------ texte

    def has_help_keyword(self, text: str | None) -> bool:
        if not text:
            return False
        padded = f" {normalize(text)} "
        return any(f" {keyword} " in padded for keyword in self._keywords)

    def check_text(self, ride_id: str, text: str | None, *, source: str = "text") -> Urgency | None:
        """Texte libre (saisi, ou transcription d'une voix)."""
        if self.has_help_keyword(text):
            return Urgency(ride_id, "help_keyword", source, silent=True)
        return None

    # ------------------------------------------------------------------ messages et événements

    def check_message(self, ride_id: str, sender_role: Any, message: Any) -> Urgency | None:
        """Message client entrant. `sender_role` est accepté pour la forme (même signature que la règle de B)."""
        kind = getattr(message, "type", "")
        if kind == "distress":
            return Urgency(ride_id, "distress", "message:distress", silent=True)
        if kind == "driver_declaration" and getattr(message, "kind", None) == "accident":
            return Urgency(ride_id, "accident", "message:driver_declaration", silent=False)
        if kind == "impact_hint" and getattr(message, "magnitude_g", 0) >= self._shock_threshold_g:
            return Urgency(ride_id, "shock", "message:impact_hint", silent=False)
        return self.check_text(ride_id, getattr(message, "text", None), source=f"message:{kind}")

    def check_event(self, event: Any) -> Urgency | None:
        kind = getattr(event, "type", "")
        ride_id = getattr(event, "ride_id", "")
        if kind == "distress_received":
            return Urgency(ride_id, "distress", "event:distress_received", silent=True)
        if kind == "shock_suspected":
            return Urgency(ride_id, "shock", "event:shock_suspected", silent=False)
        if kind == "driver_declared" and getattr(event, "kind", None) == "accident":
            return Urgency(ride_id, "accident", "event:driver_declared", silent=False)
        return None
