# Pipeline darija Rafik

## Test visuel du concierge C‑05

Depuis le dossier `backend` du clone `hackathon-rafik-c`, lancer le serveur local avec la configuration Gemini de l’export voisin.

```powershell
..\..\hackathon-feat-agents\backend\.venv\Scripts\python.exe -m uvicorn app.nlu.c05_lab:create_lab --factory --env-file ..\..\hackathon-feat-agents\backend\.env --host 127.0.0.1 --port 8015
```

Ouvrir [le banc C‑05](http://127.0.0.1:8015/), choisir « Clinique Pasteur » ou « el 3iyada », puis envoyer la phrase. Le panneau de diagnostic indique le nombre de réponses Gemini valides, la latence et la décision du pipeline. Le formulaire audio apparaît si un moteur de transcription est configuré. La position de départ est simulée à Tunis.

## Interface de test locale

Depuis `backend`, lancez le banc d’essai dans PowerShell.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.nlu.lab:app --env-file .env --host 127.0.0.1 --port 8001
```

Ouvrez <http://127.0.0.1:8001>. La page accepte un fichier audio ou un enregistrement au micro. Les moteurs de transcription disponibles dépendent de la configuration Gemini et Groq dans `.env`. L’analyse de texte passe directement par Gemini et restitue les étapes de la demande dans l’ordre. Les boutons Écouter lisent la transcription ou la réponse avec Gemini TTS, puis avec une voix locale compatible si Gemini TTS est indisponible. `RAFIK_TTS_MODEL` permet de choisir un autre modèle de synthèse si nécessaire. Le journal affiche le statut HTTP du fournisseur lorsqu’il est disponible. Le banc d’essai fonctionne indépendamment du serveur des courses sur le port 8000.

Depuis `backend`, lancer `python -m uvicorn app.main:app --env-file .env`. L'API voix accepte un multipart `audio` et les champs facultatifs `langue` (`ar-TN` par défaut) et `reply_to`. FFprobe vérifie la durée. FFmpeg décode en PCM WAV mono à 16 kHz. L'endpoint appelle le moteur configuré et renvoie `text` et `confidence` (nulle pour les moteurs qui ne donnent pas de confiance).

| Configuration | Effet |
|---|---|
| `RAFIK_STT_ENGINE=gemini` | Transcription via la passerelle B, avec `LLM_PROVIDER=gemini`, `LLM_MODEL` et `LLM_API_KEY` |
| `RAFIK_STT_ENGINE=groq` | Whisper via Groq avec `GROQ_API_KEY` |
| `RAFIK_STT_ENGINE=off` | Le REST voix indique le repli clavier et favoris |
| `RAFIK_EMBEDDING_MODEL` | Modèle local ou en cache. Si renseigné, installez `sentence-transformers>=3,<6` et `faiss-cpu` dans l'environnement du backend. |

Exemple d'envoi sous Windows avec un échantillon de moins de 30 secondes.

```powershell
curl.exe -F "audio=@clip.m4a" -F "langue=ar-TN" http://127.0.0.1:8000/rides/demo/voice
```

Le prototype DerjaVoice-Web fournit la consigne Gemini et le choix Groq Whisper. L'API Gemini est appelée par la passerelle B, qui impose les délais et les nouvelles tentatives. Le WAV constitue ici un format commun. [Gemini audio](https://docs.cloud.google.com/gemini/platform/models/capabilities/audio-understanding) · [Groq STT](https://console.groq.com/docs/speech-to-text)

## Raccords d'équipe

- Le serveur construit `app.state.darija` au démarrage. Les demandes texte sur `/ws` et les transcriptions de la route REST passent par la garde d'urgence puis par l'orchestrateur de B. La route REST renvoie la transcription, et le concierge répond sur la connexion WebSocket du passager pour la même course.
- L'outil `comprendre_demande` utilise le pipeline darija et le concierge résout les lieux dans le même catalogue. Pour recevoir une proposition chiffrée, le passager transmet d'abord sa position sur `/ws`. La réservation passe par le simulateur après `ride_confirm`.
- Fournir les fonctions asynchrones `favorites(course_id)` et `geocode(query)` à `build_pipeline` pour brancher les données passager et A-12. Le fournisseur géospatial A-12 doit borner la recherche au Grand Tunis et porter le cache. Son annuaire doit aussi savoir résoudre les identifiants externes avant de proposer une course.

## Choix techniques

L'arabizi désigne ici la transcription en alphabet latin avec des chiffres tels que `3` pour ع et `7` pour ح. Le glossaire résout les variantes fréquentes. La translittération des mots inconnus reste approximative. Les règles coûtent un calcul local, se rejouent à l'identique et laissent une trace vérifiable.

Le score lexical compare la graphie à des variantes du catalogue. L'embedding compare les variantes sous forme de vecteurs. FAISS cherche les voisins par produit scalaire sur des vecteurs normalisés. RRF combine les rangs, ce qui évite de comparer directement les scores d'échelles différentes. Une demande de catégorie sans nom garde les lieux de cette catégorie à égalité, sauf si un favori correspond.

Les poids de BGE-M3 occupent environ 2,27 Go. Multilingual E5 Small est une option pour le CPU avec des poids d'environ 471 Mo. Qualité et latence de ces modèles restent à mesurer sur le corpus tunisien. Le chargement exige un cache local et ne déclenche aucun téléchargement. [BGE-M3](https://huggingface.co/BAAI/bge-m3/blob/694b61558aea4ae2512ed8d0e189d5cf8adc2259/model.safetensors) · [E5 Small](https://huggingface.co/intfloat/multilingual-e5-small)

La règle exploite l'accord sur l'intention et la destination. Trois sorties identiques constituent un signal observable, avec la possibilité d'une erreur commune. Calibrer la marge et les seuils sur un jeu distinct des quinze phrases réservées à la mesure. Le cas dégradé propose une question avec deux ou trois options quand elles existent.

## Mesure

Depuis `backend`, lancer `python -m scripts.evaluate_nlu --rules-only` pour la référence locale, ou `python -m scripts.evaluate_nlu --output ../docs/resultats_nlu.md` après configuration de Gemini. `pass^k` compte une phrase réussie seulement quand ses `k` essais réussissent. Le p50 est la médiane empirique et le p95 est le seuil sous lequel se situent au moins 95 % des latences observées avec la méthode du rang supérieur.
