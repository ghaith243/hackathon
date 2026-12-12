@echo off
rem Lance le backend Rafik pour la demo (Windows). Double-clic ou : backend\run_demo.bat [port]
rem Port par defaut : 8000.
setlocal
cd /d "%~dp0"
set "PORT=%~1"
if not defined PORT set "PORT=8000"

rem --- 1. Python 3.11 ou plus recent ---
set "PY="
for %%C in (python py) do (
  if not defined PY (
    %%C -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul && set "PY=%%C"
  )
)
if not defined PY (
  echo ERREUR : Python 3.11 ou plus recent est introuvable. Installez-le depuis https://www.python.org/downloads/
  echo Pensez a cocher "Add python.exe to PATH" pendant l'installation.
  pause
  exit /b 1
)

rem --- 2. Environnement virtuel et dependances (une seule fois) ---
if not exist ".venv\Scripts\python.exe" (
  echo Creation de l'environnement virtuel [.venv]...
  %PY% -m venv .venv || goto :fail
)
".venv\Scripts\python.exe" -c "import fastapi, uvicorn, shapely" >nul 2>nul
if errorlevel 1 (
  echo Installation des dependances [premiere fois, quelques minutes]...
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
)

rem --- 3. Fichier .env ---
if not exist ".env" (
  copy /y ".env.example" ".env" >nul
  echo Fichier .env cree a partir de .env.example [valeurs par defaut].
)

rem --- 4. Adresse a donner aux telephones ---
echo.
echo Backend Rafik : http://localhost:%PORT%/health   [doit repondre {"status":"ok"}]
echo Adresse IPv4 de cet ordinateur sur le reseau local :
ipconfig | findstr /i "IPv4"
echo Tunnel HTTPS pour les telephones [autre terminal] : cloudflared tunnel --url http://localhost:%PORT%
echo Ctrl+C pour arreter.
echo.

rem Pas de --reload : un rechargement en pleine demo effacerait l'etat des courses [tout est en memoire].
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port %PORT% --env-file .env
if errorlevel 1 goto :fail
exit /b 0

:fail
echo.
echo Le lancement a echoue : lisez le message ci-dessus, puis la section "Si ca ne marche pas" du README.
pause
exit /b 1
