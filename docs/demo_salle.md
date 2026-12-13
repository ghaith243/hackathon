# Démo en classe : scénario forcé (≈ 6 min)

## Préparer (10 min avant)

1. `backend/.env` : `LLM_PROVIDER=gemini`, `LLM_API_KEY`, `RAFIK_DEMO=1`, `RAFIK_TTS_ENGINE=gemini`.
2. Serveur (PowerShell, dans `backend`) :
   `$env:RAFIK_DEMO_SPEED = '5'; $env:RAFIK_SHARE_DEFAULT = 'always'; python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`
   Attendre « voix darija : N/N phrases fixes prêtes ».
3. Projecteur : `http://<IP du PC>:8000/salle`, course `course-demo-1`. Vérifier le badge « En direct » et la carte.
4. Téléphone passager (Expo Go) sur la même course. Téléphone chauffeur si disponible (sinon la salle joue le chauffeur).
5. Internet obligatoire : tuiles OpenStreetMap + Gemini. Sans tuiles, les tracés restent visibles sur fond vide.

## Les actes

| # | Geste | Ce que la classe voit | Ce qu'on dit |
|---|---|---|---|
| 1 | Passager : « نحب نمشي لباستور », puis « إيه » | Journal : concierge → `comprendre_demande` (3 extractions, accord 3/3) → proposition → course | « Le LLM choisit parmi des lieux réels, il ne peut pas en inventer. Rien n'est commandé sans le oui. » |
| 2 | **① Approche** | Voiture en approche sur la carte ; dernier mètre : repère, code sonore, phrases en darija | « Le dernier mètre, c'est là que les personnes aveugles perdent leur VTC. » |
| 3 | **Remise à zéro** | Trace verte qui suit l'itinéraire bleu | « Le suivi est fait par des règles géométriques, sans IA. » |
| 4 | **② Chauffeur : « je fais un détour »** | Gardien de trajet (LLM) : étape 1…n, outils `get_route_status`, `get_driver_declaration`, `get_alert_level`, `tell_passenger`, conclusion | « L'IA enquête avec des outils validés et explique au passager. Elle a 8 s. » |
| 5 | **Remise à zéro**, puis **③ Détour non annoncé**, ne pas répondre | Trace ROUGE hors itinéraire ; N1 → N2 → N3 → N4 s'allument avec leurs minuteries ; incident opérateur | « Personne n'a prévenu : la chaîne d'escalade part seule. » |
| 6 | **Couper l'IA** (badge rouge), Remise à zéro, ② puis ③ | ② : « LLM indisponible : mode dégradé » ; ③ : **la même escalade, aux mêmes minutes** | « Règle d'or : l'IA peut accélérer, jamais annuler. Sans IA, la sûreté marche pareil. » |
| 7 | **Rallumer l'IA**, **Choc** (bonus) | Garde d'urgence : urgence immédiate, incident ouvert | « Un choc : on n'attend personne. » |

Toujours rallumer l'IA à la fin.

## Limites à dire honnêtement

- Trajets et repères **fictifs** (interpolés dans Tunis centre), pas un itinéraire OSRM réel.
- Le rouge de la carte est un calcul d'affichage (> 120 m de l'itinéraire) ; la vraie détection est celle du moniteur serveur (seuil 300 m).
- Le détour sur la carte est rejoué : pas de vrai GPS de voiture.
- Les minuteries d'escalade (20 / 30 / 60 s) sont **provisoires**, non validées (`config/safety.json`, `confirmed: false`).
- Si Gemini dépasse 8 s, le gardien passe tout seul en mode dégradé : c'est le comportement voulu, pas une panne de la démo.
- Les phrases libres du gardien (`tell_passenger`) sont en français : elles ne sont pas dans le catalogue darija préenregistré.
