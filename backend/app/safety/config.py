"""Configuration de la sûreté, lue dans `config/safety.json` (A-08) : minuteries, seuils, partage par défaut, mots-clés.

Rien de réglable n'est codé en dur dans la logique : changer une valeur du fichier change le comportement (comme
pour le tarif, A-09). Le fichier est validé strictement : une clé inconnue ou une valeur absurde est une ERREUR au
démarrage, jamais une sûreté qui se désactive en silence.

Variables d'environnement :
  - RAFIK_SAFETY_CONFIG : chemin d'un autre fichier de configuration ;
  - RAFIK_SHARE_DEFAULT : `always` | `alert_only` | `never`, remplace `sharing.default_mode` (utile pour la démo,
    où l'écran du proche doit suivre la course sans attendre un réglage du passager).

Toutes les valeurs livrées sont PROVISOIRES (`confirmed: false`) : elles ne viennent d'aucune source.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.escalation import EscalationDelays
from ..geo.approach import ApproachConfig
from ..geo.filtering import GpsFilterConfig
from ..geo.monitor import MonitorConfig
from .supervisor import SupervisorConfig

logger = logging.getLogger("rafik.safety.config")

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
DEFAULT_PATH = CONFIG_DIR / "safety.json"
SHARE_MODES = ("always", "alert_only", "never")

_SECTIONS = {
    "escalation": {"passenger_s", "driver_s", "contact_s"},
    "supervisor": {"advice_timeout_s", "stop_check_s"},
    "monitor": {
        "deviation_threshold_m", "deviation_clear_ratio", "deviation_confirm_positions", "moving_away_streak",
        "moving_away_min_delta_m", "stop_speed_mps", "stop_duration_s",
    },
    "approach": {"early_trigger_m", "trigger_m", "rearm_margin_m"},
    "gps_filter": {"max_accuracy_m", "max_speed_mps", "confirm_positions"},
    "sharing": {"default_mode"},
    "operator": {"incident_retention_days"},
}
_TOP_LEVEL = {"confirmed", "notes", "shock_threshold_g", "help_keywords", *_SECTIONS}


class SafetyConfigError(ValueError):
    """Fichier de configuration de sûreté invalide."""


@dataclass(frozen=True)
class SafetySettings:
    supervisor: SupervisorConfig = field(default_factory=SupervisorConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    approach: ApproachConfig = field(default_factory=ApproachConfig)
    gps_filter: GpsFilterConfig = field(default_factory=GpsFilterConfig)
    shock_threshold_g: float = 3.0
    default_share_mode: str = "alert_only"
    incident_retention_days: int = 30  # durée de conservation des incidents CLOS (jamais un incident ouvert)
    help_keywords: tuple[str, ...] = ()
    confirmed: bool = False


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise SafetyConfigError(f"« {name} » doit être un objet")
    unknown = set(value) - _SECTIONS[name]
    if unknown:
        raise SafetyConfigError(f"« {name} » : clé(s) inconnue(s) {sorted(unknown)}")
    return value


def parse_settings(raw: Any) -> SafetySettings:
    """Valide un dictionnaire (le contenu du JSON) et fabrique les objets de configuration."""
    if not isinstance(raw, dict):
        raise SafetyConfigError("la configuration de sûreté doit être un objet JSON")
    unknown = set(raw) - _TOP_LEVEL
    if unknown:
        raise SafetyConfigError(f"clé(s) inconnue(s) : {sorted(unknown)}")
    try:
        escalation = EscalationDelays(**_section(raw, "escalation"))
        supervisor = SupervisorConfig(delays=escalation, **_section(raw, "supervisor"))
        monitor = MonitorConfig(**_section(raw, "monitor"))
        approach = ApproachConfig(**_section(raw, "approach"))
        gps_filter = GpsFilterConfig(**_section(raw, "gps_filter"))
    except SafetyConfigError:
        raise
    except (TypeError, ValueError) as exc:
        raise SafetyConfigError(f"valeur invalide : {exc}") from exc

    shock = raw.get("shock_threshold_g", 3.0)
    if isinstance(shock, bool) or not isinstance(shock, (int, float)) or not shock > 0:
        raise SafetyConfigError("shock_threshold_g doit être un nombre > 0")

    mode = _section(raw, "sharing").get("default_mode", "alert_only")
    if mode not in SHARE_MODES:
        raise SafetyConfigError(f"sharing.default_mode doit être l'un de {SHARE_MODES}, pas {mode!r}")

    retention = _section(raw, "operator").get("incident_retention_days", 30)
    if isinstance(retention, bool) or not isinstance(retention, int) or retention < 1:
        raise SafetyConfigError("operator.incident_retention_days doit être un entier >= 1")

    keywords = raw.get("help_keywords", [])
    if not isinstance(keywords, list) or not all(isinstance(k, str) and k.strip() for k in keywords):
        raise SafetyConfigError("help_keywords doit être une liste de chaînes non vides")
    confirmed = raw.get("confirmed", False)
    if not isinstance(confirmed, bool):
        raise SafetyConfigError("confirmed doit être un booléen")
    return SafetySettings(
        supervisor=supervisor,
        monitor=monitor,
        approach=approach,
        gps_filter=gps_filter,
        shock_threshold_g=float(shock),
        default_share_mode=mode,
        incident_retention_days=retention,
        help_keywords=tuple(keywords),
        confirmed=confirmed,
    )


def load_settings(path: Path | str | None = None) -> SafetySettings:
    """Charge `config/safety.json` (ou RAFIK_SAFETY_CONFIG, ou `path`). Fichier absent : valeurs par défaut du code,
    avec un avertissement dans les journaux. Fichier présent mais invalide : `SafetyConfigError`."""
    chosen = Path(path) if path is not None else Path(os.environ.get("RAFIK_SAFETY_CONFIG") or DEFAULT_PATH)
    try:
        text = chosen.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.warning("configuration de sûreté absente (%s) : valeurs par défaut du code", chosen)
        settings = SafetySettings()
    else:
        try:
            settings = parse_settings(json.loads(text))
        except json.JSONDecodeError as exc:
            raise SafetyConfigError(f"{chosen.name} : JSON invalide ({exc.msg})") from exc
    override = os.environ.get("RAFIK_SHARE_DEFAULT", "").strip()
    if override:
        if override not in SHARE_MODES:
            raise SafetyConfigError(f"RAFIK_SHARE_DEFAULT doit être l'un de {SHARE_MODES}, pas {override!r}")
        settings = SafetySettings(**{**settings.__dict__, "default_share_mode": override})
    if not settings.confirmed:
        logger.info("sûreté : valeurs de configuration PROVISOIRES (confirmed=false)")
    return settings
