"""Interface locale de C-05, sur le vrai serveur de courses et sa plateforme simulée."""

from pathlib import Path

from fastapi.responses import FileResponse

from app.agents.journal import DecisionJournal
from app.main import create_app
from app.protocol import Ident


def create_lab():
    journal = DecisionJournal()
    app = create_app(concierge_journal=journal)

    @app.get("/", include_in_schema=False)
    async def page():
        return FileResponse(Path(__file__).with_name("c05_lab.html"))

    @app.get("/c05/config")
    async def config():
        gateway = app.state.darija.gateway
        return {
            "model": gateway.model if gateway is not None else None,
            "audio": app.state.voice_engine is not None,
        }

    @app.get("/c05/trace/{course_id}")
    async def trace(course_id: Ident):
        for entry in reversed(journal.entries(course_id)):
            if entry.command.tool == "comprendre_demande":
                return {"status": entry.status, "result": entry.result}
        return None

    return app
