# Rafik — contexte pour Claude Code

## Projet

Hackathon IA et inclusion (Dauphine Tunis × EY, sujet PNUD), fin du code : dimanche 13/12 à 12 h.
Rafik : VTC inclusif pour personnes aveugles et malvoyantes en Tunisie.
3 rôles : passager (voix d'abord, vibrations, lecteur d'écran), chauffeur (audio, 1 bouton), proche de confiance (suivi, alertes).
Principe : « règles d'abord, IA ensuite ». Code déterministe pour le GPS, le prix, l'état de la course.
IA seulement pour comprendre la darija, décider dans l'imprévu (agents) et formuler.

## Stack

- mobile/ : React Native + Expo (TypeScript, expo-router), Zustand, WebSocket natif.
  expo-location, expo-sensors, expo-haptics, expo-speech, expo-audio, react-native-maps.
  Doit fonctionner dans Expo Go (pas de module natif nécessitant une compilation).
- backend/ : FastAPI, WebSocket, Pydantic, Shapely. Python 3.11.
- La reconnaissance vocale se fait côté backend (le mobile envoie l'audio).

## Architecture backend

Passerelle (Adapter) → règle d'urgence (sans LLM) → orchestrateur → 4 agents
(concierge vocal, gardien de trajet, dernier mètre, copilote du proche).
Les agents n'agissent que via des outils validés par Pydantic. Chaque action est écrite dans le journal (Command).
Bus d'événements en mémoire (Observer). Course = machine à états (State). Escalade = Chain of Responsibility.
Rejeu GPS pour la démo, avec déclenchement de déviation, panne et choc.

## Le contrat

shared/protocol.md décrit TOUS les messages WebSocket. backend/app/protocol.py et mobile/src/protocol.ts l'implémentent.
NE MODIFIE JAMAIS le contrat sans le signaler explicitement : il est partagé par toute l'équipe.

## Propriété des dossiers

- A : backend/app/core, backend/app/geo, shared/
- B : backend/app/agents
- C : backend/app/nlu, backend/tests/darija
- D : mobile/
  Ne modifie que les dossiers de la personne qui te parle, sauf demande explicite.

## Règles

- Réponds en français. Explique les choix techniques (je dois les défendre devant le jury).
- Petites étapes : une fonctionnalité qui tourne vaut mieux que trois à moitié faites.
- Aucune clé d'API dans le code : variables d'environnement (.env, jamais commité).
- Accessibilité mobile : accessibilityLabel et accessibilityRole sur chaque élément interactif,
  AccessibilityInfo.announceForAccessibility pour les annonces, cibles ≥ 64 px, jamais de silence.
- N'invente pas de statistiques ni de comportements de bibliothèques : si tu n'es pas sûr, dis-le.

## Commandes

- Backend : cd backend && uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
- Mobile : cd mobile && npx expo start (ajouter --tunnel si les téléphones ne voient pas l'ordinateur)
