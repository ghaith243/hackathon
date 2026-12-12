"""A-09 · Estimation du prix d'une course, entièrement pilotée par un fichier de configuration.

    prix = prise en charge + prix au km × distance + prix à la minute × durée

Principes :
- AUCUNE valeur métier dans ce fichier : tout vient de `backend/config/pricing_<pays>.json`.
  Le fichier est relu à CHAQUE appel (pas de cache) : changer une valeur change le prix tout de suite.
- Argent exact : montants entiers dans l'unité mineure de la devise (millime pour le TND, comme le
  contrat v1). Le calcul passe par `Decimal`, jamais par des flottants, et n'arrondit qu'UNE fois, sur le total.
  Arrondir au millime est une convention d'unité (le millime est indivisible), pas une règle métier.
- La prime d'assistance est un paramètre SÉPARÉ : elle sort dans son propre champ et n'est jamais
  ajoutée à `price`, le prix payé par le passager.
- Valeurs non officielles : `confirmed` vaut False dans le fichier de la Tunisie et le résultat le recopie,
  pour que l'agent puisse annoncer un tarif « indicatif ».
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

# backend/app/core/pricing.py -> backend/config
CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

_COUNTRY_RE = re.compile(r"[a-z]{2}")
_CURRENCY_RE = re.compile(r"[A-Z]{3}")

_AMOUNT_KEYS = ("pickup_fee", "price_per_km", "price_per_minute", "assistance_premium")
_REQUIRED_KEYS = frozenset({"country", "currency", "confirmed", *_AMOUNT_KEYS})
_OPTIONAL_KEYS = frozenset({"source", "notes"})

# Seule devise dont l'unité mineure est le millime du contrat v1.
_MILLIME_CURRENCY = "TND"


class PricingError(ValueError):
    """Configuration tarifaire absente ou invalide."""


@dataclass(frozen=True, slots=True)
class PricingConfig:
    """Contenu validé d'un fichier `pricing_<pays>.json` (montants en unité mineure)."""

    country: str
    currency: str
    pickup_fee: int
    price_per_km: int
    price_per_minute: int
    assistance_premium: int
    confirmed: bool
    source: str | None = None
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class PriceEstimate:
    """Résultat d'une estimation.

    `price` : ce que paie le passager (unité mineure). `assistance_premium` : prime d'assistance,
    séparée, JAMAIS incluse dans `price`. `confirmed` False = tarif indicatif, à ne pas présenter
    comme officiel.
    """

    price: int
    assistance_premium: int
    currency: str
    confirmed: bool

    @property
    def price_millimes(self) -> int:
        """Prix au format du contrat v1 (`price_millimes`). Uniquement pour une devise en millimes."""
        if self.currency != _MILLIME_CURRENCY:
            raise PricingError(f"la devise {self.currency} n'est pas exprimée en millimes")
        return self.price


def _check_amount(key: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PricingError(f"{key} doit être un entier (unité mineure), reçu {value!r}")
    if value < 0:
        raise PricingError(f"{key} ne peut pas être négatif, reçu {value!r}")
    return value


def _check_text(key: str, value: Any) -> str:
    if not isinstance(value, str):
        raise PricingError(f"{key} doit être une chaîne, reçu {value!r}")
    return value


def parse_config(raw: Any, pays: str) -> PricingConfig:
    """Valide un dictionnaire de configuration. Strict : clé manquante, inconnue ou mal typée = erreur."""
    if not isinstance(raw, dict):
        raise PricingError("la configuration tarifaire doit être un objet JSON")
    keys = set(raw)
    missing = _REQUIRED_KEYS - keys
    if missing:
        raise PricingError(f"clés manquantes : {sorted(missing)}")
    unknown = keys - _REQUIRED_KEYS - _OPTIONAL_KEYS
    if unknown:
        raise PricingError(f"clés inconnues : {sorted(unknown)}")

    country = _check_text("country", raw["country"])
    if country.lower() != pays.lower():
        raise PricingError(f"le fichier est pour le pays {country!r}, pas {pays!r}")
    currency = _check_text("currency", raw["currency"])
    if not _CURRENCY_RE.fullmatch(currency):
        raise PricingError(f"currency doit être un code à 3 lettres majuscules, reçu {currency!r}")
    if not isinstance(raw["confirmed"], bool):
        raise PricingError(f"confirmed doit être un booléen, reçu {raw['confirmed']!r}")

    amounts = {key: _check_amount(key, raw[key]) for key in _AMOUNT_KEYS}
    source = _check_text("source", raw["source"]) if "source" in raw else None
    notes = _check_text("notes", raw["notes"]) if "notes" in raw else None
    return PricingConfig(
        country=country,
        currency=currency,
        confirmed=raw["confirmed"],
        source=source,
        notes=notes,
        **amounts,
    )


def load_pricing(pays: str, config_dir: Path | None = None) -> PricingConfig:
    """Lit et valide `pricing_<pays>.json`. Le code pays est contrôlé : il fabrique un nom de fichier."""
    if not isinstance(pays, str) or not _COUNTRY_RE.fullmatch(pays.lower()):
        raise PricingError(f"code pays invalide : {pays!r} (2 lettres attendues)")
    path = (config_dir if config_dir is not None else CONFIG_DIR) / f"pricing_{pays.lower()}.json"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PricingError(f"aucun tarif configuré pour le pays {pays!r} ({path.name} introuvable)") from None
    except OSError as exc:
        raise PricingError(f"lecture impossible de {path.name} : {exc}") from exc
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PricingError(f"{path.name} n'est pas un JSON valide : {exc}") from exc
    return parse_config(raw, pays)


def _quantity(name: str, value: Any) -> Decimal:
    """Convertit une distance ou une durée en Decimal exact. Refuse booléens, NaN, infinis, négatifs."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} doit être un nombre, reçu {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{name} doit être fini, reçu {value!r}")
    if value < 0:
        raise ValueError(f"{name} ne peut pas être négatif, reçu {value!r}")
    return Decimal(str(value))


def estimate_price(
    distance_km: float,
    duree_min: float,
    pays: str,
    *,
    config_dir: Path | None = None,
) -> PriceEstimate:
    """Estime le prix d'une course d'après le fichier de configuration du pays.

    Lève `ValueError` si distance ou durée sont invalides, `PricingError` (sous-classe de
    `ValueError`) si la configuration du pays est absente ou invalide.
    """
    distance = _quantity("distance_km", distance_km)
    duree = _quantity("duree_min", duree_min)
    cfg = load_pricing(pays, config_dir)
    total = Decimal(cfg.pickup_fee) + Decimal(cfg.price_per_km) * distance + Decimal(cfg.price_per_minute) * duree
    price = int(total.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return PriceEstimate(
        price=price,
        assistance_premium=cfg.assistance_premium,
        currency=cfg.currency,
        confirmed=cfg.confirmed,
    )
