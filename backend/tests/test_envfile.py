"""Lecture de `.env` par l'application (A) : sans écraser l'environnement, sans rien lire à l'import des tests."""

from __future__ import annotations

import logging
import sys

from app.core.envfile import load_env_file


def test_missing_variables_are_loaded_and_existing_ones_are_never_overwritten(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("RAFIK_DATABASE_URL=postgresql://u:p@h/db\nRAFIK_DEMO=1\n", encoding="utf-8")
    environ = {"RAFIK_DEMO": "0"}  # déjà défini (shell ou --env-file) : il gagne
    assert load_env_file(env_file, environ) == ["RAFIK_DATABASE_URL"]
    assert environ == {"RAFIK_DEMO": "0", "RAFIK_DATABASE_URL": "postgresql://u:p@h/db"}


def test_a_missing_file_does_nothing(tmp_path):
    environ: dict[str, str] = {}
    assert load_env_file(tmp_path / "absent.env", environ) == [] and environ == {}


def test_a_file_saved_with_a_bom_and_windows_line_endings_is_read(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_bytes("\ufeffRAFIK_DEMO_SPEED=5\r\nRAFIK_DEMO=1\r\n".encode("utf-8"))
    environ: dict[str, str] = {}
    load_env_file(env_file, environ)
    assert environ == {"RAFIK_DEMO_SPEED": "5", "RAFIK_DEMO": "1"}  # ni BOM dans le nom, ni \r dans la valeur


def test_only_variable_names_are_logged_never_the_values(tmp_path, caplog):
    env_file = tmp_path / ".env"
    env_file.write_text("RAFIK_DATABASE_URL=postgresql://u:MOT-DE-PASSE-SECRET@h/db\n", encoding="utf-8")
    with caplog.at_level(logging.DEBUG):
        load_env_file(env_file, {})
    assert "RAFIK_DATABASE_URL" in caplog.text and "MOT-DE-PASSE-SECRET" not in caplog.text


def test_importing_app_main_neither_reads_dotenv_nor_builds_the_application():
    import app.main as main

    assert "app" not in vars(main)  # construite seulement quand uvicorn la demande : pas de base touchée par les tests
    assert callable(main.create_app) and "app.main" in sys.modules
