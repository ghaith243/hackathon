# Rafik — contexte pour Claude Code

## Projet

Hackathon IA et inclusion (Dauphine Tunis × EY, sujet PNUD). Fin du code : dimanche 13/12 à 12 h.
Vision pitchée : un compagnon vocal multi-agents pour le quotidien des personnes aveugles.
Prototype : uniquement le module MOBILITÉ (VTC inclusif pour personnes aveugles et malvoyantes en Tunisie).
3 rôles : passager (voix d'abord, vibrations, lecteur d'écran), chauffeur (audio, un bouton), proche de confiance.
Principe : « règles d'abord, IA ensuite ». La sûreté ne dépend JAMAIS de la disponibilité du LLM.

## Stack

- mobile/ : React Native + Expo (TypeScript, expo-router), Zustand, WebSocket natif.
  expo-audio (enregistrement), expo-speech, expo-haptics, expo-location, expo-sensors, react-native-maps.
  Doit fonctionner dans Expo Go. La voix est envoyée au backend (pas de Web Speech API dans Expo).
- backend/ : FastAPI, WebSocket, Pydantic v2, Shapely, SQLite, FAISS. Python 3.11.
- LLM : [Gemini — À CONFIRMER], toujours via la Passerelle LLM.

## Architecture backend (voir docs/architecture/\*.svg)

1. Passerelle canaux (Adapter) : WebSocket + REST, voix en entrée et en sortie.
2. Garde d'urgence (règles, sans LLM) : s'applique aux messages ET aux événements. Urgence → Superviseur de sûreté.
3. Routeur / orchestrateur : table de routage DÉTERMINISTE ; LLM seulement si le message est ambigu.
4. Agents (LLM) : concierge vocal (jamais de commande sans confirmation), copilote du proche,
   dernier mètre (déclenché par « approche »), gardien de trajet (boucle ReAct, avis en ≤ 8 s).
5. Superviseur de sûreté (sans LLM) : minuteries d'escalade, escalade Chain of Responsibility
   passager (T1) → chauffeur (T2) → proche (T3) → opérateur humain. Il demande un avis au gardien.
   Avis absent à temps ou LLM indisponible → mode dégradé : message préenregistré + escalade selon les minuteries.
   RÈGLE D'OR : l'IA peut accélérer l'escalade ou choisir la formulation, JAMAIS l'annuler.
6. Passerelle d'outils validés (Pydantic) :
   - outils de lecture : chercher_lieu, estimer_prix, reperes_proches, etat_course, comprendre_demande ;
   - outils d'action gardés : commander, annuler, demander_au_passager, appeler_chauffeur, alerter_proche
     → confirmation requise et droits par agent.
7. Passerelle LLM (Strategy) : TOUS les appels LLM passent par elle (délai max, nouvelle tentative, repli).
8. Services déterministes : Géo (écart, arrêt, approche ; Shapely, OSRM), cycle de vie de la course (State),
   calcul du prix (paramétrable, Tunisie), attribution du chauffeur (proximité + label), rejeu GPS (démo + déviation),
   contrôle du partage (consentement du passager).
9. Bus d'événements (Observer) : écart, arrêt prolongé, approche, message.
10. Réponses vocales : phrases préenregistrées en darija + synthèse vocale des parties variables.
11. Adaptateurs plateformes (Adapter) : VTC, livraison, e-commerce. MVP : simulateur de course. Jamais de scraping.
12. Journal des décisions (Command) : entrée, règle, agent, outils, modèle, confirmation → panneau de trace en démo.
    Données : SQLite (courses, journal), FAISS (lieux), favoris du passager.

## Pipeline d'intention darija (un seul appel LLM logique)

1. Voix → texte : côté backend (moteur interchangeable). Repli : clavier, favoris.
2. Normalisation PAR RÈGLES (aucun LLM) : glossaire darija → français, translittération arabizi (3, 7, 9…).
3. Candidats lieux : bge-m3 dense + recherche lexicale, favoris + Nominatim, fusion RRF → top 5.
   Le LLM ne peut pas inventer un lieu : il choisit parmi ces candidats (par id).
4. Extraction LLM ×3 en parallèle via la passerelle : JSON contraint {intention, destination (id), heure, manque}.
5. Règle de décision : accord 3/3 ET marge de score > seuil → 1 option ; sinon 2–3 options.
6. Confirmation du passager : rien n'est commandé sans ce « oui ».
   Mesures (~20 phrases) : intention correcte, top 3, clarifications, inversions de sens, pass^k, latence p50/p95.

## Le contrat

shared/protocol.md décrit TOUS les messages WebSocket ; backend/app/protocol.py et mobile/src/protocol.ts l'implémentent.
NE MODIFIE JAMAIS le contrat sans le signaler explicitement.

## Propriété des dossiers

- A : backend/app/core, backend/app/geo, backend/app/safety, shared/
- B : backend/app/agents, backend/app/llm
- C : backend/app/nlu, backend/tests/darija
- D : mobile/app/(passager), mobile/src
- E : mobile/app/(chauffeur), mobile/app/(proche), mobile/app/trace.tsx, mobile/app/demo.tsx
- F : docs/, decks
  Ne modifie que les dossiers de la personne qui te parle, sauf demande explicite.

## Règles

- Réponds en français. Explique les choix techniques : je dois les défendre devant le jury.
- Petites étapes. Montre le plan avant d'écrire du code.
- Aucune clé d'API dans le code : .env (jamais commité), .env.example avec les noms.
- Accessibilité mobile : accessibilityLabel et accessibilityRole partout, annonces au lecteur d'écran,
  cibles ≥ 64 px, jamais de silence.
- N'invente ni statistique ni comportement de bibliothèque : si tu n'es pas sûr, dis-le.

## Commandes

- Backend : cd backend && uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
- Mobile : cd mobile && npx expo start (ajouter --tunnel si les téléphones ne voient pas l'ordinateur)
