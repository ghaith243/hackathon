"""Version darija (lettres arabes) du catalogue fermé de phrases.py, pour la voix de Rafik.

PREMIER JET À FAIRE RELIRE par un locuteur tunisien : le sens est fixé par le texte français de phrases.py, ce
fichier n'en est que la traduction. Chaque phrase garde EXACTEMENT les mêmes emplacements ({lieu}, {prix}…) :
le prix et le lieu prononcés restent ceux qui seront commandés.

Les valeurs arrivent formatées en français (format_price, format_minutes, distances et directions du dernier
mètre) : `darija_value` dit les nombres, unités et directions en darija. Les noms propres (lieux, repères,
chauffeurs, voitures) restent tels quels : un Tunisien les dit aussi en français.
"""

from __future__ import annotations

import re
import string
from collections.abc import Mapping
from types import MappingProxyType

from .phrases import CHOICE_LABELS, PHRASES, PhraseError, render
from .phrases_app_data import APP_PHRASES, CHOICE_TEXT_DARIJA

CHOICE_PREFIX = "choice_"

_DARIJA = {
    "ride_proposal": "كورسة لـ {lieu}، {prix}. الشيفور يوصل بعد {minutes}. موافق؟",
    "ride_proposal_indicative": "كورسة لـ {lieu}، تقريبًا {prix}، السوم تقريبي. الشيفور يوصل بعد {minutes}. موافق؟",
    "ride_proposal_relative": "قريبك يقترح عليك كورسة لـ {lieu}، {prix}. الشيفور يوصل بعد {minutes}. موافق؟",
    "ride_proposal_relative_indicative":
        "قريبك يقترح عليك كورسة لـ {lieu}، تقريبًا {prix}، السوم تقريبي. الشيفور يوصل بعد {minutes}. موافق؟",
    "clarify_2": "لقيت جوج بلايص: {option_1}، ولا {option_2}. آنا وحدة تحب؟",
    "clarify_3": "لقيت ثلاثة بلايص: {option_1}، {option_2}، ولا {option_3}. آنا وحدة تحب؟",
    "ride_confirmed": "باهي، تأكّدت. {chauffeur} يوصل بعد {minutes}. الكرهبة: {voiture}.",
    "ride_declined": "باهي، ما نعملش الكورسة هاذي.",
    "nothing_ordered": "باهي، ما نعمل حتى شي.",
    "proposal_expired": "الاقتراح هذا ما عادش صالح. قلّي وين تحب تمشي.",
    "off_topic": "نجم نعاونك تعمل كورسة. وين تحب تمشي؟",
    "reformulate": "ما فهمتكش مليح. تنجم تعاود وين تحب تمشي؟",
    "no_driver": "حتى شيفور متكوّن في المرافقة موش فاضي توّا. عاود بعد شوية دقايق.",
    "no_location": "ما نجمتش نعرف وينك. ثبّت اللي الموقع مشعول في التليفون.",
    "ride_already_active": "عندك كورسة ماشية توّا.",
    "cancel_question": "تحب تبطّل الكورسة؟",
    "ride_cancelled": "الكورسة تبطّلت.",
    "cancel_kept": "باهي، الكورسة متاعك ماشية.",
    "question_closed": "السؤال هذا ما عادش صالح. قلّي آش تحب.",
    "nothing_to_cancel": "ما عندكش كورسة توّا.",
    "service_unavailable": "السيرفيس موش خدّام توّا. عاود بعد شوية.",
    "breakdown_replacing": "{ancien} قال اللي كرهبتو فيها بان، توّا نطلبلك كرهبة أخرى.",
    "replacement_coming": "{nouveau} يوصل بعد {minutes}. الكرهبة: {voiture}. الطريق مع {ancien} ما تخلّصوش.",
    "replacement_coming_pickup": "{nouveau} يوصل بعد {minutes}. الكرهبة: {voiture}. سوم الكورسة ما يتبدّلش.",
    "replacement_unavailable": "حتى شيفور متكوّن في المرافقة موش فاضي توّا. واحد من الفريق باش يتلهّى بيك.",
    "lm_passenger_guidance":
        "الكرهبة متاعك على {distance}. باش توقف قدّام {repere}، على {distance_repere} {direction} منك: {indice}. "
        "الشيفور باش يقول الكلمة «{code}».",
    "lm_passenger_no_landmark":
        "الكرهبة متاعك على {distance}. ابقى في بلاصتك: الشيفور جايك وباش يقول الكلمة «{code}».",
    "lm_passenger_new_landmark":
        "علامة أخرى: {repere}، على {distance_repere} {direction} منك: {indice}. الكرهبة توقف غادي.",
    "lm_passenger_ringing": "باش نخلّي تليفونك يرنّ باش الشيفور يسمعك. ابقى في بلاصتك.",
    "lm_passenger_wait": "الشيفور يلوّج عليك. ابقى في بلاصتك، باش يقول الكلمة «{code}».",
    "lm_passenger_driver_coming":
        "الشيفور هبط من الكرهبة وجايك على ساقيه. ابقى في بلاصتك، باش يقول الكلمة «{code}».",
    "lm_found": "مزيان. الشيفور باش يورّيك الباب. طريق السلامة.",
    "lm_closed": "التوجيه للكرهبة وفى.",
    "lm_unclear": "ما فهمتكش. قول «ما لقيتش الكرهبة» ولا «لقيت الكرهبة».",
    "lm_driver_guidance":
        "الراكب ما يشوفش ولا نظرو ضعيف. يستنّى فيك قدّام {repere}، على {distance} {direction} منك. أوقف غادي. "
        "قدّم روحك بصوت عالي باسمك وبالكلمة «{code}»، اعطيه ذراعك من غير ما تجبدو، وورّيه الباب اللوراني "
        "على اليمين، من جيهة التروتوار.",
    "lm_driver_guidance_no_landmark":
        "الراكب ما يشوفش ولا نظرو ضعيف. يستنّى فيك في بلاصة الركوب، على {distance} {direction} منك. "
        "قدّم روحك بصوت عالي باسمك وبالكلمة «{code}»، اعطيه ذراعك من غير ما تجبدو، وورّيه الباب اللوراني "
        "على اليمين، من جيهة التروتوار.",
    "lm_driver_new_landmark":
        "الراكب ما لقاش الكرهبة. امشي لـ {repere}، على {distance} {direction} منك، وقدّم روحك بصوت عالي "
        "بالكلمة «{code}».",
    "lm_driver_ringing": "تليفون الراكب يرنّ: اسمع وامشي جيهة الرنّة. قدّم روحك بصوت عالي بالكلمة «{code}».",
    "lm_driver_go_to_passenger":
        "الراكب مازال ما لقاش الكرهبة. اركن، اهبط وامشيلو على ساقيك وانت تقول الكلمة «{code}». اعطيه ذراعك.",
}
_DARIJA.update({phrase_id: darija for phrase_id, (_fr, darija) in APP_PHRASES.items()})
DARIJA: Mapping[str, str] = MappingProxyType(_DARIJA)

CHOICE_LABELS_DARIJA: Mapping[str, str] = MappingProxyType({
    "none": "حتى بلاصة منهم",
    "yes": "إيه، بطّل",
    "no": "لا، خلّي الكورسة",
    "found": "لقيت الكرهبة",
    "lost": "ما لقيتش الكرهبة",
})

_DIRECTIONS = {
    "au nord": "في جيهة الشمال",
    "au nord-est": "في جيهة الشمال الشرقي",
    "à l'est": "في جيهة الشرق",
    "au sud-est": "في جيهة الجنوب الشرقي",
    "au sud": "في جيهة الجنوب",
    "au sud-ouest": "في جيهة الجنوب الغربي",
    "à l'ouest": "في جيهة الغرب",
    "au nord-ouest": "في جيهة الشمال الغربي",
}
_PRICE = re.compile(r"^(\d+) dinars? (\d+)$")
_DINARS = re.compile(r"^(\d+) dinars?$")
_MILLIMES = re.compile(r"^(\d+) millimes$")
_MINUTES = re.compile(r"^(\d+) minutes?$")
_METERS = re.compile(r"^(\d+) mètres?$")


def darija_slot_names(template: str) -> frozenset[str]:
    return frozenset(name for _, name, _, _ in string.Formatter().parse(template) if name)


def darija_value(name: str, value: str) -> str:
    """Nombres, unités et directions formatés en français → darija. Le reste (noms propres) ne change pas."""
    text = value.strip()
    if name == "prix":
        if match := _PRICE.match(text):
            return f"{match[1]} دينار و{match[2]} مليم"
        if match := _DINARS.match(text):
            return f"{match[1]} دينار"
        if match := _MILLIMES.match(text):
            return f"{match[1]} مليم"
    elif name == "minutes":
        if text == "moins d'une minute":
            return "أقل من دقيقة"
        if match := _MINUTES.match(text):
            return "دقيقة" if match[1] == "1" else f"{match[1]} دقايق"
    elif name in ("distance", "distance_repere"):
        if match := _METERS.match(text):
            return f"{match[1]} متر"
    elif name == "direction":
        return _DIRECTIONS.get(text, text)
    elif name.startswith("choix_"):
        return CHOICE_TEXT_DARIJA.get(text.replace("’", "'"), text)  # un lieu proposé reste tel quel
    return text


def render_darija(phrase_id: str, slots: Mapping[str, str]) -> str:
    """Le texte darija d'une phrase du catalogue fermé, ou d'un libellé de choix (`choice_<id>`).

    Les contrôles sont ceux de `render` (phrase connue, emplacements exacts, valeurs bornées) : rien d'autre
    qu'une phrase du catalogue ne peut être prononcé.
    """
    if phrase_id.startswith(CHOICE_PREFIX):
        choice = phrase_id[len(CHOICE_PREFIX):]
        if choice not in CHOICE_LABELS_DARIJA or slots:
            raise PhraseError(f"libellé de choix inconnu ou avec valeurs : {phrase_id!r}")
        return CHOICE_LABELS_DARIJA[choice]
    render(phrase_id, **dict(slots))  # lève PhraseError si la phrase ou les valeurs sont refusées
    return DARIJA[phrase_id].format(**{name: darija_value(name, value) for name, value in slots.items()})


def speakable_ids() -> tuple[str, ...]:
    """Tout ce que la voix sait dire : les phrases du catalogue, puis les libellés de choix."""
    return (*PHRASES, *(CHOICE_PREFIX + choice for choice in CHOICE_LABELS))
