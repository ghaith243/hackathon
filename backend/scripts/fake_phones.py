"""Faux téléphones : passager, chauffeur et proche joués par un script contre un serveur QUI TOURNE.

Sert à trois choses : vérifier le serveur sans attendre les applications, montrer à D et E l'ordre exact des messages
(chaque message reçu est affiché), et servir de démo de secours.

Depuis backend/, serveur lancé à côté (`python -m uvicorn app.main:app --port 8000`) :
    python -m scripts.fake_phones                       # tous les scénarios
    python -m scripts.fake_phones commande proche       # certains seulement
    python -m scripts.fake_phones --url ws://192.168.1.20:8000/ws

Scénarios : commande (le passager commande et dit oui), proche (le proche commande, le passager refuse),
alerte (détour de la voiture), approche (dernier mètre). Chaque scénario a sa propre course.
Rien n'est inventé : le script n'affiche que ce que le serveur envoie, et dit « ÉCHEC » si un message attendu manque.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import httpx
import websockets

WAIT_S = 20.0  # délai d'attente d'un message attendu (Gemini peut être lent)
START = (36.8065, 10.1815)  # avenue Habib Bourguiba (position du passager)
ROLES_FR = {"passenger": "passager", "driver": "chauffeur", "trusted_contact": "proche"}
_SHOWN = ("text", "spoken_text", "reason", "result", "level", "question_id", "phrase_id", "pattern", "code")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def summary(message: dict[str, Any]) -> str:
    parts = [f"{key}={str(message[key])[:110]!r}" for key in _SHOWN if message.get(key) not in (None, "")]
    if message.get("type") == "ride_proposal":
        parts.append(f"vers={message['dropoff'].get('label')!r} prix={message['price_millimes']} millimes")
    if message.get("choices"):
        parts.append("choix=" + "/".join(choice["id"] for choice in message["choices"]))
    return " ".join(parts)


class Phone:
    """Un téléphone : se connecte, lit tout ce qui arrive (affiché), attend un message précis."""

    def __init__(self, url: str, ride: str, role: str) -> None:
        self.url, self.ride, self.role = url, ride, role
        self.inbox: list[dict[str, Any]] = []
        self._ws: Any = None
        self._reader: asyncio.Task[None] | None = None
        self._arrived = asyncio.Event()

    async def __aenter__(self) -> Phone:
        self._ws = await websockets.connect(self.url)
        await self.send({"type": "join", "protocol_version": 1, "course_id": self.ride, "role": self.role,
                         "user_id": f"script-{self.role}"})
        self._reader = asyncio.create_task(self._read())
        await self.wait("joined")
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._reader is not None:
            self._reader.cancel()
        await self._ws.close()

    async def _read(self) -> None:
        async for raw in self._ws:
            message = json.loads(raw)
            self.inbox.append(message)
            if message.get("type") not in ("vehicle_position", "position"):  # les positions noieraient l'affichage
                print(f"    [{ROLES_FR[self.role]:9} <- {message.get('type')}] {summary(message)}")
            self._arrived.set()

    async def send(self, message: dict[str, Any]) -> None:
        if message["type"] not in ("join", "position"):
            print(f"    [{ROLES_FR[self.role]:9} -> {message['type']}] {summary(message)}")
        await self._ws.send(json.dumps(message, ensure_ascii=False))

    async def say(self, text: str, reply_to: str | None = None) -> None:
        await self.send({"type": "user_request", "modality": "text", "text": text, "reply_to": reply_to})

    async def position(self, lat: float, lon: float) -> None:
        await self.send({"type": "position", "lat": lat, "lon": lon, "ts": now()})

    async def wait(self, type_: str, check: Callable[[dict[str, Any]], bool] = lambda m: True,
                   timeout: float = WAIT_S) -> dict[str, Any] | None:
        """Premier message de ce type (non encore consommé) ; None si rien dans le délai."""
        deadline = time.monotonic() + timeout
        while True:
            for message in self.inbox:
                if message.get("type") == type_ and not message.get("_used") and check(message):
                    message["_used"] = True
                    return message
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self._arrived.clear()
            try:
                await asyncio.wait_for(self._arrived.wait(), remaining)
            except TimeoutError:
                return None

    def received(self, type_: str) -> list[dict[str, Any]]:
        return [m for m in self.inbox if m.get("type") == type_]


class Report:
    def __init__(self) -> None:
        self.lines: list[tuple[str, bool, str]] = []

    def check(self, scenario: str, ok: bool, what: str) -> bool:
        self.lines.append((scenario, ok, what))
        print(f"  {'OK   ' if ok else 'ÉCHEC'} {what}")
        return ok


# --------------------------------------------------------------------------- #
# Scénarios
# --------------------------------------------------------------------------- #


async def get_proposal(passenger: Phone, report: Report, scenario: str) -> dict[str, Any] | None:
    """Attend la proposition ; si le concierge demande de choisir un lieu (question cq-), prend le premier."""
    proposal = await passenger.wait("ride_proposal", timeout=WAIT_S)
    if proposal is None:
        question = await passenger.wait("guardian_question", lambda m: m["question_id"].startswith("cq-"), timeout=1)
        if question is not None:
            first = next(c for c in question["choices"] if c["id"] != "none")
            await passenger.send({"type": "passenger_answer", "question_id": question["question_id"],
                                  "choice_id": first["id"]})
            proposal = await passenger.wait("ride_proposal")
    report.check(scenario, proposal is not None, "le passager reçoit une proposition (ride_proposal)")
    return proposal


async def scenario_commande(url: str, http: httpx.AsyncClient, report: Report) -> None:
    name, ride = "commande", f"script-commande-{int(time.time())}"
    async with Phone(url, ride, "passenger") as passenger:
        await passenger.position(*START)  # obligatoire : le concierge part de là
        await passenger.say("Clinique Pasteur")
        proposal = await get_proposal(passenger, report, name)
        if proposal is None:
            return
        await passenger.send({"type": "ride_confirm", "proposal_id": proposal["proposal_id"], "accepted": True})
        state = await passenger.wait("ride_state", lambda m: m.get("state") == "driver_assigned")
        report.check(name, state is not None, "après le « oui », la course est créée (ride_state driver_assigned)")


async def scenario_proche(url: str, http: httpx.AsyncClient, report: Report) -> None:
    name, ride = "proche", f"script-proche-{int(time.time())}"
    async with Phone(url, ride, "passenger") as passenger, Phone(url, ride, "driver") as driver, \
            Phone(url, ride, "trusted_contact") as relative:
        await passenger.position(*START)
        await relative.say("commande-lui une course à la Clinique Pasteur")
        proposal = await get_proposal(passenger, report, name)
        if proposal is None:
            return
        report.check(name, proposal.get("spoken_text", "").startswith("Votre proche"),
                     "le passager sait que la course vient de son proche")
        sent = await relative.wait("trusted_alert")
        report.check(name, sent is not None,
                     "le proche est informé (trusted_alert) — sinon : RAFIK_SHARE_DEFAULT=always dans .env")
        await passenger.send({"type": "ride_confirm", "proposal_id": proposal["proposal_id"], "accepted": False})
        state = await passenger.wait("ride_state", timeout=3)
        report.check(name, state is None, "le refus ne crée aucune course")
        leaked = [m for m in passenger.inbox + driver.inbox if m.get("type") == "user_request"]
        report.check(name, not leaked, "le texte du proche n'est jamais relayé au passager ni au chauffeur")


async def scenario_alerte(url: str, http: httpx.AsyncClient, report: Report) -> None:
    name, ride = "alerte", f"script-alerte-{int(time.time())}"
    async with Phone(url, ride, "passenger") as passenger, Phone(url, ride, "driver") as driver, \
            Phone(url, ride, "trusted_contact") as relative:
        response = await http.post(f"/demo/{ride}/deviation")
        if not report.check(name, response.status_code == 200, f"déclencheur de démo « détour » (HTTP {response.status_code})"):
            return
        question = await passenger.wait("guardian_question", timeout=60)
        report.check(name, question is not None, "le passager reçoit une question de sûreté (guardian_question)")
        if question is None:
            return
        await passenger.send({"type": "passenger_answer", "question_id": question["question_id"], "choice_id": "help"})
        escalation = await driver.wait("escalation_update", timeout=30) or await relative.wait("trusted_alert", timeout=30)
        report.check(name, escalation is not None, "« j'ai besoin d'aide » fait monter l'escalade (chauffeur ou proche)")


async def scenario_approche(url: str, http: httpx.AsyncClient, report: Report) -> None:
    name, ride = "approche", f"script-approche-{int(time.time())}"
    async with Phone(url, ride, "passenger") as passenger, Phone(url, ride, "driver") as driver:
        response = await http.post(f"/demo/{ride}/approach")
        if not report.check(name, response.status_code == 200, f"déclencheur de démo « approche » (HTTP {response.status_code})"):
            return
        guidance = await passenger.wait("spoken", lambda m: m["phrase_id"].startswith("lm_passenger"), timeout=90)
        report.check(name, guidance is not None, "le passager est guidé vers la voiture (spoken lm_passenger_…)")
        to_driver = await driver.wait("spoken", lambda m: m["phrase_id"].startswith("lm_driver"), timeout=10)
        report.check(name, to_driver is not None, "le chauffeur reçoit ses consignes (spoken lm_driver_…)")
        if guidance is None:
            return
        await passenger.say("je ne trouve pas la voiture")
        help_ = await passenger.wait("spoken", lambda m: m["phrase_id"].startswith("lm_passenger"), timeout=10)
        report.check(name, help_ is not None, "« je ne trouve pas la voiture » : nouveau repère ou sonnerie")


SCENARIOS = {"commande": scenario_commande, "proche": scenario_proche, "alerte": scenario_alerte,
             "approche": scenario_approche}


async def main(url: str, chosen: list[str]) -> int:
    report = Report()
    base = url.replace("ws://", "http://").replace("wss://", "https://").rsplit("/ws", 1)[0]
    async with httpx.AsyncClient(base_url=base, timeout=10) as http:
        health = await http.get("/health")
        print(f"Serveur {base} : {health.json()}")
        for name in chosen:
            print(f"\n=== {name}")
            try:
                await SCENARIOS[name](url, http, report)
            except Exception as exc:  # noqa: BLE001 — un scénario en panne ne coupe pas les autres
                report.check(name, False, f"le scénario a planté : {type(exc).__name__}: {exc}")
    failed = [line for line in report.lines if not line[1]]
    print(f"\n{len(report.lines) - len(failed)}/{len(report.lines)} vérifications réussies")
    return 1 if failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenarios", nargs="*", help=f"parmi : {', '.join(SCENARIOS)} (tous par défaut)")
    parser.add_argument("--url", default="ws://127.0.0.1:8000/ws")
    args = parser.parse_args()
    unknown = [name for name in args.scenarios if name not in SCENARIOS]
    if unknown:
        parser.error(f"scénario inconnu : {', '.join(unknown)} (choix : {', '.join(SCENARIOS)})")
    sys.exit(asyncio.run(main(args.url, args.scenarios or list(SCENARIOS))))
