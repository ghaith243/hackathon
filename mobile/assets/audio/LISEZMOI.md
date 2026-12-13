# Enregistrements darija (F)

Une phrase du catalogue de B (`backend/app/agents/phrases.py`) = un ou plusieurs fichiers ici.
Les parties variables (lieu, prix, minutes, code…) ne sont PAS enregistrées : la synthèse vocale les dit.

- Phrase sans partie variable : `<id>.m4a` (ex. `ride_declined.m4a`).
- Phrase avec parties variables : un fichier par morceau fixe, numéroté dans l'ordre à partir de 1.
  « Course vers {lieu}, {prix}. Un chauffeur arrive dans {minutes}. Confirmez-vous ? »
  → `ride_proposal_1` « Course vers », `ride_proposal_3` « Un chauffeur arrive dans », `ride_proposal_4` « Confirmez-vous ? »
  (le morceau 2, « , », n'est que de la ponctuation : pas de fichier).
- Libellés des choix : `choice_<id>.m4a` (ex. `choice_lost.m4a`).

Formats acceptés : m4a, mp3, wav. Après chaque ajout :

    cd mobile && node scripts/sync-audio.mjs --manquants

Le script met à jour la liste lue par l'application et affiche les morceaux qui manquent encore.
Une phrase dont un seul morceau manque est dite entièrement en français.
