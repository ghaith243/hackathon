"""Lecture du fichier `backend/.env` par l'application elle-même (A).

Pourquoi : `uvicorn app.main:app` ne lit PAS `.env` sans l'option `--env-file`. Oublier cette option faisait tourner le
backend sans base de données, en silence. L'application lit donc `.env` toute seule quand uvicorn l'importe.

Règles :
- une variable DÉJÀ définie (shell, `--env-file`, service) n'est JAMAIS écrasée : elle l'emporte sur le fichier ;
- fichier absent : on ne fait rien ; on ne journalise que les NOMS des variables, jamais leurs valeurs (mots de passe) ;
- jamais appelée à l'import de `app.main` (cf. `__getattr__` de main.py) : les tests ne lisent donc jamais `.env`
  et ne se connectent jamais à la base de développement par accident.
"""

from __future__ import annotations

import logging
from pathlib import Path

from dotenv import dotenv_values

logger = logging.getLogger("rafik.env")

DEFAULT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def load_env_file(path: Path | str | None = None, environ: dict[str, str] | None = None) -> list[str]:
    """Charge les variables manquantes depuis le fichier. Retourne les NOMS des variables ajoutées."""
    import os

    target = os.environ if environ is None else environ
    chosen = Path(path) if path is not None else DEFAULT_ENV_FILE
    if not chosen.is_file():
        return []
    added: list[str] = []
    for key, value in dotenv_values(chosen, encoding="utf-8-sig").items():
        if value is None or key in target:
            continue
        target[key] = value
        added.append(key)
    if added:
        logger.info("variables lues depuis %s : %s", chosen.name, ", ".join(sorted(added)))
    return added
