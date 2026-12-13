"""Règle d'urgence : déterministe, instantanée, SANS LLM. Appelée avant tout routage.

Elle ne décide pas du niveau d'alerte ni de l'escalade : c'est le rôle du superviseur de sûreté (A),
qui s'appuie sur sa matrice d'alertes. Elle se contente de reconnaître une urgence et de la signaler.

Choix assumé : mieux vaut une fausse alerte qu'une alerte manquée. « Ce n'est pas une urgence »
déclenche aussi : le superviseur et la question au passager rattrapent l'erreur ensuite.

Limite connue : un message VOCAL n'a pas encore de texte ici. Les mots-clés seront vérifiés
quand la transcription (pipeline de C) produira le texte.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal

EmergencyKind = Literal["distress", "panic_button", "help_keyword"]

# Événements du bus de A qui sont, par définition, des urgences.
EMERGENCY_EVENT_TYPES: dict[str, EmergencyKind] = {"distress_received": "distress"}

# Futurs messages client d'urgence. NOMS À CONFIRMER avec A lors de leur ajout au contrat.
EMERGENCY_MESSAGE_TYPES: dict[str, EmergencyKind] = {"emergency_button": "panic_button", "distress": "distress"}

# Formes NORMALISÉES (voir normalize). Liste courte et prudente :
# la partie darija est À VALIDER par C (normalisation darija) et par des locuteurs.
HELP_KEYWORDS: frozenset[str] = frozenset(
    {
        # français
        "aidez moi", "aide moi", "au secours", "a l aide", "urgence", "secours",
        # darija en arabizi (chiffres conservés : 3 = ع, 7 = ح, 9 = ق)
        "3awnouni", "3awenouni", "3awni", "3awenni", "ya 3bed rabbi", "ya 3bad rabbi", "najda", "ennajda",
        # darija / arabe en écriture arabe (après normalisation des alifs et du ta marbuta)
        "عاونوني", "عاوني", "النجده", "نجده", "ساعدوني", "يا عباد الله",
        # anglais
        "help",
    }
)

_ALIFS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ـ": ""})
_NOT_WORD = re.compile(r"[^\w]+")


@dataclass(frozen=True)
class EmergencySignal:
    """Ce qui part au superviseur. Jamais le texte du passager : seulement le type et la source."""

    course_id: str
    kind: EmergencyKind
    source: str  # ex. "event:distress_received", "message:user_request"
    sender_role: str | None = None


def normalize(text: str) -> str:
    """Minuscules, sans accents ni signes diacritiques, ponctuation -> espace. Les chiffres restent (arabizi)."""
    decomposed = unicodedata.normalize("NFKD", text.lower().translate(_ALIFS))
    # Mn : accents et voyelles courtes arabes. Cf : caractères invisibles (ZWNJ, ZWJ, LRM/RLM, trait d'union
    # conditionnel) qu'insèrent souvent les claviers arabes ou le copier-coller : ils couperaient un mot-clé.
    without_marks = "".join(c for c in decomposed if unicodedata.category(c) not in ("Mn", "Cf"))
    return " ".join(_NOT_WORD.sub(" ", without_marks.replace("_", " ")).split())


class EmergencyRule:
    def __init__(self, keywords: frozenset[str] = HELP_KEYWORDS) -> None:
        self._keywords = frozenset(normalize(k) for k in keywords)

    def check_event(self, event: Any) -> EmergencySignal | None:
        kind = EMERGENCY_EVENT_TYPES.get(getattr(event, "type", ""))
        if kind is None:
            return None
        return EmergencySignal(course_id=event.ride_id, kind=kind, source=f"event:{event.type}")

    def check_message(self, course_id: str, sender_role: str, message: Any) -> EmergencySignal | None:
        message_type = getattr(message, "type", "")
        kind = EMERGENCY_MESSAGE_TYPES.get(message_type)
        # Mot d'aide : de quelqu'un QUI EST DANS LA VOITURE (passager, ou chauffeur : mieux vaut une fausse alerte, choix
        # de A). Pas du proche : « aide-moi à commander une course pour maman » est une demande au copilote, pas une
        # détresse sur la course du passager (elle déclencherait une alerte silencieuse et ferait taire le gardien).
        if kind is None and str(sender_role) != "trusted_contact" and self.has_help_keyword(getattr(message, "text", None)):
            kind = "help_keyword"
        if kind is None:
            return None
        return EmergencySignal(
            course_id=course_id, kind=kind, source=f"message:{message_type}", sender_role=sender_role
        )

    def has_help_keyword(self, text: str | None) -> bool:
        if not text:
            return False
        padded = f" {normalize(text)} "
        return any(f" {keyword} " in padded for keyword in self._keywords)
