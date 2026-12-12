#!/usr/bin/env bash
# Lance le backend Rafik pour la démo (Linux, macOS, ou Git Bash sous Windows).
# Usage : ./run_demo.sh [port]      (depuis n'importe quel dossier ; port par défaut : 8000)
set -euo pipefail
cd "$(dirname "$0")"
PORT="${1:-8000}"

# --- 1. Python 3.11 ou plus récent ---
PY=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "ERREUR : Python 3.11 ou plus récent est introuvable. Installez-le depuis https://www.python.org/downloads/" >&2
  exit 1
fi

# --- 2. Environnement virtuel et dépendances (une seule fois) ---
if [ ! -d .venv ]; then
  echo "Création de l'environnement virtuel (.venv)..."
  "$PY" -m venv .venv
fi
if [ -x .venv/bin/python ]; then VENV_PY=".venv/bin/python"; else VENV_PY=".venv/Scripts/python.exe"; fi
if ! "$VENV_PY" -c "import fastapi, uvicorn, shapely" >/dev/null 2>&1; then
  echo "Installation des dépendances (première fois, quelques minutes)..."
  "$VENV_PY" -m pip install -r requirements.txt
fi

# --- 3. Fichier .env ---
if [ ! -f .env ]; then
  cp .env.example .env
  echo "Fichier .env créé à partir de .env.example (valeurs par défaut)."
fi

# --- 4. Adresse à donner aux téléphones ---
IP=""
if command -v hostname >/dev/null 2>&1; then IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"; fi
if [ -z "$IP" ] && command -v ipconfig >/dev/null 2>&1; then IP="$(ipconfig getifaddr en0 2>/dev/null || true)"; fi
echo
echo "Backend Rafik : http://localhost:$PORT/health   (doit répondre {\"status\":\"ok\"})"
[ -n "$IP" ] && echo "Adresse sur le réseau local : ws://$IP:$PORT/ws"
echo "Tunnel HTTPS pour les téléphones (autre terminal) : cloudflared tunnel --url http://localhost:$PORT"
echo "Ctrl+C pour arrêter."
echo

# Pas de --reload : un rechargement en pleine démo effacerait l'état des courses (tout est en mémoire).
exec "$VENV_PY" -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --env-file .env
