"""Nettoyage du GPS d'un vrai téléphone (A-12) : ignorer l'imprécis, ne pas croire un saut isolé.

Un GPS de téléphone fait des sauts (tunnel, immeubles, premier point après un réveil). Sans filtre, UN seul point
aberrant à 2 km déclencherait `route_deviation` et une alerte au proche : fausse alerte, donc perte de confiance.
Le rejeu GPS de démo, lui, est propre et n'a pas besoin de ce filtre.

Règles, toutes déterministes (aucun LLM) et paramétrables :
  1. précision annoncée pire que `max_accuracy_m` → point ignoré ;
  2. horodatage antérieur ou égal au dernier point accepté → ignoré (ordre inversé, doublon) ;
  3. vitesse impliquée par rapport au dernier point accepté supérieure à `max_speed_mps` → SAUT : le point est
     mis en attente. Il n'est accepté que si `confirm_positions` points consécutifs sont cohérents entre eux
     (le véhicule s'est vraiment déplacé : trou de réseau, tunnel). Un saut ISOLÉ est donc écarté.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from .replay import haversine_m


class FilterError(ValueError):
    """Paramètre de filtrage invalide."""


@dataclass(frozen=True, kw_only=True)
class GpsFilterConfig:
    max_accuracy_m: float = 50.0  # PROVISOIRE : au-delà, le point est trop flou pour un seuil de 300 m
    max_speed_mps: float = 70.0  # ≈ 250 km/h : plus vite, ce n'est pas une voiture en ville
    confirm_positions: int = 3  # points consécutifs cohérents pour accepter un saut

    def __post_init__(self) -> None:
        if not (math.isfinite(self.max_accuracy_m) and self.max_accuracy_m > 0):
            raise FilterError("max_accuracy_m doit être un nombre fini > 0")
        if not (math.isfinite(self.max_speed_mps) and self.max_speed_mps > 0):
            raise FilterError("max_speed_mps doit être un nombre fini > 0")
        if isinstance(self.confirm_positions, bool) or not isinstance(self.confirm_positions, int) or self.confirm_positions < 2:
            raise FilterError("confirm_positions doit être un entier >= 2")


class Verdict(StrEnum):
    ACCEPTED = "accepted"
    IMPRECISE = "imprecise"
    OUT_OF_ORDER = "out_of_order"
    JUMP = "jump"  # saut en attente de confirmation ou isolé


@dataclass
class _Point:
    lat: float
    lon: float
    ts: datetime


@dataclass
class GpsFilter:
    """Filtre d'UNE course. `accept` retourne le verdict ; seuls les points ACCEPTED vont au moniteur."""

    config: GpsFilterConfig = field(default_factory=GpsFilterConfig)
    _anchor: _Point | None = field(default=None, init=False, repr=False)
    _pending: list[_Point] = field(default_factory=list, init=False, repr=False)

    def reset(self) -> None:
        self._anchor = None
        self._pending.clear()

    def accept(self, lat: float, lon: float, ts: datetime, accuracy_m: float | None = None) -> Verdict:
        cfg = self.config
        if accuracy_m is not None and accuracy_m > cfg.max_accuracy_m:
            return Verdict.IMPRECISE
        point = _Point(lat, lon, ts)
        if self._anchor is None:
            self._anchor = point
            return Verdict.ACCEPTED
        if ts <= self._anchor.ts:
            return Verdict.OUT_OF_ORDER
        if self._plausible(self._anchor, point):
            self._anchor = point
            self._pending.clear()
            return Verdict.ACCEPTED
        # Saut : on le garde en attente tant qu'il reste cohérent avec les points en attente.
        if self._pending and ts > self._pending[-1].ts and self._plausible(self._pending[-1], point):
            self._pending.append(point)
        else:
            self._pending = [point]
        if len(self._pending) >= cfg.confirm_positions:
            self._anchor = point  # le véhicule s'est vraiment déplacé
            self._pending.clear()
            return Verdict.ACCEPTED
        return Verdict.JUMP

    def _plausible(self, a: _Point, b: _Point) -> bool:
        seconds = (b.ts - a.ts).total_seconds()
        if seconds <= 0:
            return False
        return haversine_m((a.lat, a.lon), (b.lat, b.lon)) / seconds <= self.config.max_speed_mps
