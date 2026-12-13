"""Voix darija de Rafik : phrase du catalogue fermé → audio WAV, avec mémoire et délai maximal.

« Règles d'abord, IA ensuite » appliqué à la parole :
- CE QUI est dit est décidé par les règles (catalogue fermé + valeurs contrôlées, phrases_darija.render_darija) ;
- Gemini ne fait que PRONONCER ce texte ;
- sans audio à temps (Gemini lent, en panne, quota épuisé), on répond « indisponible » et le téléphone dit la
  phrase avec sa propre voix : jamais de silence, et la sûreté ne dépend jamais de Gemini.

Mémoire : chaque texte synthétisé est gardé (borne `max_entries`), et aussi sur disque (`cache_dir`) : un
redémarrage ne redépense pas le quota, et une phrase déjà dite repart instantanément. Les phrases sans valeur
variable (consignes, boutons) sont préparées au démarrage, au rythme permis par le quota (Gemini répond 429 au-delà
de quelques appels par minute : mesuré le 13/12/2026).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from .llm.base import LLMError
from .llm.gemini_tts import DEFAULT_MODEL, DEFAULT_VOICE, GeminiSpeech
from .phrases import PHRASES
from .phrases_darija import render_darija, speakable_ids

logger = logging.getLogger("rafik.speech")

# Mesuré le 13/12/2026 : 2 à 5,4 s par phrase. Au-delà, le téléphone parle avec sa propre voix.
DEFAULT_TIMEOUT_S = 8.0
DEFAULT_MAX_ENTRIES = 512
DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[2] / ".voice_cache"  # backend/.voice_cache (non commité)
QUOTA_RETRY_DELAY_S = 30.0  # préparation : attente après un « 429 » (limite par minute)
QUOTA_ATTEMPTS = 3
QUOTA_STATUS = 429


class SpeechUnavailable(Exception):
    """Pas d'audio à temps : le téléphone dit la phrase lui-même."""


class Synthesizer(Protocol):
    async def synthesize(self, text: str) -> bytes: ...
    async def aclose(self) -> None: ...


def prewarm_ids() -> tuple[str, ...]:
    """Phrases sans valeur variable et libellés de choix : identiques à chaque fois, donc préparables à l'avance."""
    return tuple(i for i in speakable_ids() if i not in PHRASES or not PHRASES[i].slots)


class SpeechService:
    def __init__(
        self, synthesizer: Synthesizer, *, timeout_s: float = DEFAULT_TIMEOUT_S,
        max_entries: int = DEFAULT_MAX_ENTRIES, cache_dir: Path | None = None, voice_key: str = "",
        retry_delay_s: float = QUOTA_RETRY_DELAY_S,
    ) -> None:
        self._synth = synthesizer
        self.timeout_s = timeout_s
        self._max_entries = max_entries
        self._cache_dir = cache_dir
        self._voice_key = voice_key  # modèle + voix + style : changer de voix ne ressert pas les anciens fichiers
        self._retry_delay_s = retry_delay_s
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self._pending: dict[str, asyncio.Task[bytes]] = {}

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> SpeechService | None:
        """RAFIK_TTS_ENGINE=gemini l'active (clé : LLM_API_KEY). Absent ou « off » : pas de voix darija serveur."""
        engine = env.get("RAFIK_TTS_ENGINE", "").strip().lower()
        if engine in ("", "off"):
            return None
        if engine != "gemini":
            raise ValueError("RAFIK_TTS_ENGINE doit valoir off ou gemini.")
        api_key = env.get("LLM_API_KEY", "").strip()
        if not api_key:
            raise ValueError("RAFIK_TTS_ENGINE=gemini nécessite LLM_API_KEY.")
        synth = GeminiSpeech(
            api_key=api_key,
            model=env.get("RAFIK_TTS_MODEL", "").strip() or DEFAULT_MODEL,
            voice=env.get("RAFIK_TTS_VOICE", "").strip() or DEFAULT_VOICE,
        )
        cache_dir = Path(env.get("RAFIK_TTS_CACHE_DIR", "").strip() or DEFAULT_CACHE_DIR)
        return cls(synth, cache_dir=cache_dir, voice_key=f"{synth.model}|{synth.voice}|{synth.style}")

    @property
    def cached(self) -> int:
        return len(self._cache)

    async def audio(self, phrase_id: str, slots: Mapping[str, str]) -> bytes:
        """WAV de la phrase. PhraseError si elle est hors catalogue ; SpeechUnavailable sans audio à temps."""
        text = render_darija(phrase_id, slots)  # contrôle AVANT tout appel : rien hors catalogue n'est synthétisé
        if (audio := self._remembered(text)) is not None:
            return audio
        task = self._pending.get(text) or self._start(text)
        try:
            # shield : si le délai expire, la synthèse continue et remplira la mémoire pour la prochaine fois.
            return await asyncio.wait_for(asyncio.shield(task), timeout=self.timeout_s)
        except asyncio.TimeoutError:
            raise SpeechUnavailable(f"{phrase_id} : pas d'audio en {self.timeout_s} s") from None
        except LLMError as exc:
            raise SpeechUnavailable(f"{phrase_id} : {exc}") from None

    async def prewarm(self) -> None:
        """Prépare les phrases fixes, une par une (sans rafale vers le fournisseur). N'échoue jamais."""
        ready = 0
        for phrase_id in prewarm_ids():
            text = render_darija(phrase_id, {})
            if self._remembered(text) is not None:
                ready += 1
                continue
            if await self._prepare(phrase_id, text):
                ready += 1
        logger.info("voix darija : %d/%d phrases fixes prêtes", ready, len(prewarm_ids()))

    async def aclose(self) -> None:
        for task in list(self._pending.values()):
            task.cancel()
        await self._synth.aclose()

    async def _prepare(self, phrase_id: str, text: str) -> bool:
        """Une phrase de la préparation : après un « 429 », attend que la limite par minute se libère."""
        for attempt in range(QUOTA_ATTEMPTS):
            try:
                await (self._pending.get(text) or self._start(text))
                return True
            except LLMError as exc:
                if exc.status_code != QUOTA_STATUS or attempt == QUOTA_ATTEMPTS - 1:
                    logger.warning("voix darija : préparation de %s impossible (%s)", phrase_id, exc)
                    return False
                await asyncio.sleep(self._retry_delay_s)
        return False

    def disk_path(self, text: str) -> Path | None:
        if self._cache_dir is None:
            return None
        digest = hashlib.sha256(f"{self._voice_key}\n{text}".encode()).hexdigest()[:32]
        return self._cache_dir / f"{digest}.wav"

    def _remembered(self, text: str) -> bytes | None:
        audio = self._cache.get(text)
        if audio is None:
            audio = self._read_disk(text)
            if audio is not None:
                self._keep(text, audio)
        else:
            self._cache.move_to_end(text)
        return audio

    def _read_disk(self, text: str) -> bytes | None:
        path = self.disk_path(text)
        try:
            audio = path.read_bytes() if path is not None and path.is_file() else None
        except OSError:
            return None
        return audio if audio is not None and audio[:4] == b"RIFF" else None  # fichier abîmé : on régénère

    def _write_disk(self, text: str, audio: bytes) -> None:
        path = self.disk_path(text)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(audio)
            temporary.replace(path)  # jamais de fichier à moitié écrit
        except OSError as exc:
            logger.warning("voix darija : mémoire disque indisponible (%s)", type(exc).__name__)

    def _keep(self, text: str, audio: bytes) -> None:
        self._cache[text] = audio
        self._cache.move_to_end(text)
        while len(self._cache) > self._max_entries:
            self._cache.popitem(last=False)

    def _start(self, text: str) -> asyncio.Task[bytes]:
        task = asyncio.create_task(self._synthesize(text))
        self._pending[text] = task
        return task

    async def _synthesize(self, text: str) -> bytes:
        try:
            audio = await self._synth.synthesize(text)
        finally:
            self._pending.pop(text, None)
        self._keep(text, audio)
        self._write_disk(text, audio)
        return audio
