import io
import shutil
import subprocess
import wave

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.nlu.stt.base import Transcription


def _wav(seconds: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * (8000 * seconds))
    return buffer.getvalue()


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg requis")
def test_voice_endpoint_and_duration_limit(tmp_path):
    forwarded = []

    class FakeSTT:
        async def transcribe(self, audio_bytes, langue):
            with wave.open(io.BytesIO(audio_bytes), "rb") as wav:
                assert wav.getnchannels() == 1 and wav.getframerate() == 16000
            assert langue == "ar-TN"
            return Transcription(text="نحب نمشي للمرسى")

    async def dispatch(ride_id, role, request):
        forwarded.append((ride_id, role, request.text))

    app = create_app(voice_engine=FakeSTT(), dispatch_voice=dispatch)
    m4a = tmp_path / "clip.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "wav", "-i", "pipe:0", "-c:a", "aac", str(m4a)],
                   input=_wav(1), check=True)
    with TestClient(app) as client:
        assert app.state.darija is not None
        response = client.post("/rides/demo/voice", files={"audio": ("clip.m4a", m4a.read_bytes(), "audio/mp4")})
        assert response.status_code == 200, response.text
        assert response.json()["text"] == "نحب نمشي للمرسى"
        response = client.post("/rides/demo/voice", files={"audio": ("clip.wav", _wav(31), "audio/wav")})
        assert response.status_code == 413
    assert forwarded == [("demo", "passenger", "نحب نمشي للمرسى")]
