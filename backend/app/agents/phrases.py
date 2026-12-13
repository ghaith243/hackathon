"""Catalogue FERMÉ des phrases dites par le concierge, le gardien (panne) et le dernier mètre (passager et chauffeur).

Chaque phrase a un identifiant stable, un texte français et des emplacements ({lieu}, {prix}, {minutes}…).
Le mobile joue l'enregistrement darija qui porte le même identifiant, et la synthèse vocale ne lit que
les emplacements. Aucun texte libre généré n'est jamais dit au passager :
- le prix et le lieu prononcés sont exactement ceux qui seront commandés (le « oui » porte sur ce qu'il a entendu) ;
- un catalogue fini peut être enregistré en darija, relu, et testé phrase par phrase ;
- une injection de prompt ne peut pas faire dire n'importe quoi à l'application.
"""

from __future__ import annotations

import string
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from .phrases_app_data import APP_PHRASES

MAX_SLOT_CHARS = 120
MILLIMES_PER_DINAR = 1000


class PhraseError(ValueError):
    """Phrase inconnue, ou emplacements manquants, en trop ou invalides."""


@dataclass(frozen=True)
class Phrase:
    id: str
    fr: str
    slots: frozenset[str]


@dataclass(frozen=True)
class SpokenPhrase:
    """Ce qui part vers le mobile : l'identifiant (enregistrement darija), les valeurs, le texte français."""

    phrase_id: str
    slots: Mapping[str, str]
    text: str


def _phrase(phrase_id: str, fr: str) -> Phrase:
    slots = frozenset(name for _, name, _, _ in string.Formatter().parse(fr) if name)
    return Phrase(phrase_id, fr, slots)


_CATALOGUE = (
    # Proposition : le tarif de A est « indicatif » tant que `confirmed` vaut False dans sa configuration.
    _phrase("ride_proposal", "Course vers {lieu}, {prix}. Un chauffeur arrive dans {minutes}. Confirmez-vous ?"),
    _phrase(
        "ride_proposal_indicative",
        "Course vers {lieu}, environ {prix}, tarif indicatif. Un chauffeur arrive dans {minutes}. Confirmez-vous ?",
    ),
    # Proposée par le proche (copilote) : le passager sait d'où vient la course, et reste seul à dire oui.
    _phrase("ride_proposal_relative",
            "Votre proche vous propose une course vers {lieu}, {prix}. Un chauffeur arrive dans {minutes}. Confirmez-vous ?"),
    _phrase(
        "ride_proposal_relative_indicative",
        "Votre proche vous propose une course vers {lieu}, environ {prix}, tarif indicatif. Un chauffeur arrive dans "
        "{minutes}. Confirmez-vous ?",
    ),
    _phrase("clarify_2", "J'ai trouvé deux lieux : {option_1}, ou {option_2}. Lequel voulez-vous ?"),
    _phrase("clarify_3", "J'ai trouvé trois lieux : {option_1}, {option_2}, ou {option_3}. Lequel voulez-vous ?"),
    _phrase("ride_confirmed", "C'est confirmé. {chauffeur} arrive dans {minutes}. Voiture : {voiture}."),
    _phrase("ride_declined", "D'accord, je ne commande pas cette course."),
    _phrase("nothing_ordered", "D'accord, je ne commande rien."),
    _phrase("proposal_expired", "Cette proposition n'est plus valable. Dites-moi où vous voulez aller."),
    _phrase("off_topic", "Je peux vous aider à commander une course. Où voulez-vous aller ?"),
    _phrase("reformulate", "Je n'ai pas bien compris. Pouvez-vous répéter votre destination ?"),
    _phrase(
        "no_driver",
        "Aucun chauffeur formé à l'accompagnement n'est libre pour le moment. Vous pouvez réessayer dans quelques minutes.",
    ),
    _phrase("no_location", "Je n'arrive pas à vous localiser. Vérifiez que la localisation est activée."),
    _phrase("ride_already_active", "Vous avez déjà une course en cours."),
    _phrase("cancel_question", "Voulez-vous annuler votre course ?"),
    _phrase("ride_cancelled", "Votre course est annulée."),
    _phrase("cancel_kept", "D'accord, votre course est maintenue."),
    _phrase("question_closed", "Cette question n'est plus valable. Dites-moi ce que vous souhaitez."),
    _phrase("nothing_to_cancel", "Vous n'avez pas de course en cours."),
    _phrase("service_unavailable", "Le service est momentanément indisponible. Réessayez dans un instant."),
    # Panne (gardien) : dites à voix haute, le chauffeur sait déjà puisque c'est lui qui l'a déclarée.
    _phrase("breakdown_replacing", "{ancien} signale une panne, je vous commande une autre voiture."),
    _phrase(
        "replacement_coming",
        "{nouveau} arrive dans {minutes}. Voiture : {voiture}. Le trajet avec {ancien} ne vous sera pas facturé.",
    ),
    _phrase("replacement_coming_pickup", "{nouveau} arrive dans {minutes}. Voiture : {voiture}. Le prix de votre course ne change pas."),
    _phrase(
        "replacement_unavailable",
        "Aucun chauffeur formé à l'accompagnement n'est libre pour le moment. Un opérateur s'occupe de vous.",
    ),
    # Dernier mètre : au passager (repère perceptible sans la vue) et au chauffeur (où est le passager, consignes).
    _phrase(
        "lm_passenger_guidance",
        "Votre voiture est à {distance}. Elle s'arrête devant {repere}, à {distance_repere} {direction} de vous : "
        "{indice}. Le chauffeur dira le mot « {code} ».",
    ),
    _phrase(
        "lm_passenger_no_landmark",
        "Votre voiture est à {distance}. Restez où vous êtes : le chauffeur vient vers vous et dira le mot « {code} ».",
    ),
    _phrase(
        "lm_passenger_new_landmark",
        "Autre repère : {repere}, à {distance_repere} {direction} de vous : {indice}. La voiture s'arrête là.",
    ),
    _phrase("lm_passenger_ringing", "Je fais sonner votre téléphone pour que le chauffeur vous entende. Restez où vous êtes."),
    _phrase("lm_passenger_wait", "Le chauffeur vous cherche. Restez où vous êtes, il dira le mot « {code} »."),
    _phrase(
        "lm_passenger_driver_coming",
        "Le chauffeur sort de la voiture et vient vers vous à pied. Restez où vous êtes, il dira le mot « {code} ».",
    ),
    _phrase("lm_found", "Parfait. Le chauffeur vous indique la portière. Bon trajet."),
    _phrase("lm_closed", "Le guidage vers la voiture est terminé."),
    _phrase("lm_unclear", "Je n'ai pas compris. Dites « je ne trouve pas la voiture » ou « j'ai trouvé la voiture »."),
    _phrase(
        "lm_driver_guidance",
        "Le passager est aveugle ou malvoyant. Il vous attend devant {repere}, à {distance} {direction} de vous. "
        "Arrêtez-vous là. Annoncez-vous à voix haute avec votre prénom et le mot « {code} », proposez votre bras "
        "sans le tirer, et indiquez la portière arrière droite, côté trottoir.",
    ),
    _phrase(
        "lm_driver_guidance_no_landmark",
        "Le passager est aveugle ou malvoyant. Il vous attend au point de prise en charge, à {distance} {direction} "
        "de vous. Annoncez-vous à voix haute avec votre prénom et le mot « {code} », proposez votre bras sans le "
        "tirer, et indiquez la portière arrière droite, côté trottoir.",
    ),
    _phrase(
        "lm_driver_new_landmark",
        "Le passager ne trouve pas la voiture. Rejoignez {repere}, à {distance} {direction} de vous, et annoncez-vous "
        "à voix haute avec le mot « {code} ».",
    ),
    _phrase(
        "lm_driver_ringing",
        "Le téléphone du passager sonne : écoutez et allez vers la sonnerie. Annoncez-vous à voix haute avec le mot "
        "« {code} ».",
    ),
    _phrase(
        "lm_driver_go_to_passenger",
        "Le passager ne trouve toujours pas la voiture. Garez-vous, sortez et allez vers lui à pied en disant le mot "
        "« {code} ». Proposez votre bras.",
    ),
)
# Phrases dites par l'application elle-même et questions de sûreté (français + darija : phrases_app_data.py).
_CATALOGUE += tuple(_phrase(phrase_id, fr) for phrase_id, (fr, _darija) in APP_PHRASES.items())
PHRASES: Mapping[str, Phrase] = MappingProxyType({p.id: p for p in _CATALOGUE})

# Libellés des choix fixes d'une question (enregistrés en darija eux aussi).
CHOICE_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "none": "Aucun de ces lieux", "yes": "Oui, annuler", "no": "Non, garder la course",
        "found": "J'ai trouvé la voiture", "lost": "Je ne trouve pas la voiture",
    }
)


def render(phrase_id: str, **slots: str) -> SpokenPhrase:
    """Remplit une phrase du catalogue. Refuse toute phrase inconnue et tout emplacement manquant ou en trop."""
    phrase = PHRASES.get(phrase_id)
    if phrase is None:
        raise PhraseError(f"phrase inconnue : {phrase_id!r}")
    given = frozenset(slots)
    if given != phrase.slots:
        missing, extra = sorted(phrase.slots - given), sorted(given - phrase.slots)
        raise PhraseError(f"{phrase_id} : emplacements manquants {missing}, en trop {extra}")
    for name, value in slots.items():
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_SLOT_CHARS:
            raise PhraseError(f"{phrase_id} : valeur invalide pour {{{name}}}")
    return SpokenPhrase(phrase_id, MappingProxyType(dict(slots)), phrase.fr.format(**slots))


def format_price(millimes: int) -> str:
    """14500 -> « 14 dinars 500 » ; 14000 -> « 14 dinars » ; 500 -> « 500 millimes »."""
    if isinstance(millimes, bool) or not isinstance(millimes, int) or millimes < 0:
        raise PhraseError(f"prix invalide : {millimes!r}")
    dinars, rest = divmod(millimes, MILLIMES_PER_DINAR)
    if dinars == 0:
        return f"{rest} millimes"
    unit = "dinar" if dinars == 1 else "dinars"
    return f"{dinars} {unit}" if rest == 0 else f"{dinars} {unit} {rest}"


def format_minutes(minutes: int) -> str:
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
        raise PhraseError(f"durée invalide : {minutes!r}")
    if minutes == 0:
        return "moins d'une minute"
    return "1 minute" if minutes == 1 else f"{minutes} minutes"
