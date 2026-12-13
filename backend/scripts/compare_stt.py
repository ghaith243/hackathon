"""Compare les deux transcriptions sur dix fichiers réels fournis par l'équipe."""

import argparse
import asyncio
import os
from pathlib import Path
from time import perf_counter

from dotenv import load_dotenv

from app.nlu.config import build_stt, load_gateway
from app.nlu.stt.base import FORMATS, MAX_AUDIO_BYTES, AudioError, transcribe_audio

ROOT = Path(__file__).resolve().parents[1]


async def main(folder: Path) -> None:
    clips = sorted(path for path in folder.glob("*") if path.is_file() and path.suffix[1:].lower() in FORMATS)
    if len(clips) != 10:
        raise SystemExit(f"Il faut 10 enregistrements dans {folder}. Trouvés : {len(clips)}.")
    load_dotenv(ROOT / ".env")
    gateway = load_gateway(os.environ)
    try:
        engines = {name: build_stt({**os.environ, "RAFIK_STT_ENGINE": name}, gateway) for name in ("gemini", "groq")}
        for clip in clips:
            with clip.open("rb") as source:
                audio = source.read(MAX_AUDIO_BYTES + 1)
            for name, engine in engines.items():
                started = perf_counter()
                try:
                    result = await transcribe_audio(engine, audio, clip.suffix[1:].lower(), "ar-TN")
                    transcript = result.text
                except AudioError as exc:
                    transcript = f"ERREUR ({exc.status}) : {exc}"
                print(f"{clip.name}\t{name}\t{perf_counter() - started:.2f}s\t{transcript}")
    finally:
        if gateway is not None:
            await gateway.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio", type=Path, default=ROOT / "tests" / "darija" / "audio")
    asyncio.run(main(parser.parse_args().audio))
