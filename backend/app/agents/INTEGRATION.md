# Agents de Rafik : ce que chaque écran envoie et reçoit (pour D et E)

Le contrat complet est dans `shared/protocol.md`. Cette fiche dit seulement **ce que les agents attendent des écrans**,
dans l'ordre réellement observé sur le serveur (script `backend/scripts/fake_phones.py`, voir la fin).

## Règles communes

- Premier message : `join` (`course_id`, `role` = `passenger` | `driver` | `trusted_contact`). Réponse : `joined`.
- Une question arrive toujours en `guardian_question` avec des boutons (`choices`). On répond par
  `passenger_answer` (`question_id`, `choice_id`) **ou** à la voix par `user_request` avec `reply_to` = `question_id`.
  Le préfixe de `question_id` dit qui pose la question (l'écran n'a rien à router, le serveur le fait) :

  | Préfixe | Qui | Boutons |
  |---|---|---|
  | `q-…` | superviseur de sûreté (A) | `ok` / `help` |
  | `cq-…` | concierge (choix d'un lieu, annulation) | un id de lieu par lieu, `none` ; ou `yes` / `no` |
  | `lm-…` | dernier mètre | `found` / `lost` |

- `spoken` : une phrase à **dire à voix haute**. `phrase_id` vient d'un catalogue fermé (enregistrement darija s'il
  existe), sinon lire `text` par la synthèse vocale. Ne jamais rester silencieux.
- `device_cue` : signal physique du téléphone du passager, sans texte. `ring` = faire sonner fort (le chauffeur le
  cherche à l'oreille) ; `alert_shared` / `help_coming` = vibration discrète.
- `agent_trace` : décisions des agents, pour le **panneau de trace** (E). Ne pas les lire à voix haute.

## Passager (D)

1. **Envoyer sa position dès la connexion** (`position`, `ts` croissant). Sans elle, le concierge ne peut pas
   proposer de course (il ne sait pas d'où partir).
2. Demande : `user_request` en texte, ou la voix par `POST /rides/{course_id}/voice` (multipart `audio`, voir
   `app/nlu/README.md`) : la transcription repasse par le serveur, la réponse arrive sur la WebSocket.
3. Réponses possibles du concierge :
   - `ride_proposal` (lieu, prix, minutes, `spoken_text` à lire) → le passager répond `ride_confirm`
     (`proposal_id`, `accepted` true/false). **Rien n'est commandé sans ce message du passager.**
     Si `spoken_text` commence par « Votre proche vous propose… », la course vient du proche ; même réponse.
   - `guardian_question` `cq-…` : plusieurs lieux possibles, choisir un bouton.
   - `agent_trace` avec `action` = `say` : phrase du concierge (« C'est confirmé… », « Pouvez-vous préciser ? »).
4. Après le oui : `ride_state` (`driver_assigned`, puis `driver_en_route`…).
5. Sûreté : `guardian_question` `q-…` (« Tout va bien ? ») → boutons `ok` / `help`. Bouton d'urgence : `distress`
   (jamais relayé, rien ne revient à l'écran : c'est voulu, l'alerte est silencieuse).
6. Dernier mètre (voiture à moins de 50 m) : `spoken` `lm_passenger_…` (repère, direction, mot code) puis
   `guardian_question` `lm-…`. « Je ne trouve pas la voiture » (bouton `lost`, ou à la voix) → nouveau repère, puis
   `device_cue` `ring`, puis le chauffeur vient à pied.

## Chauffeur (E)

- Positions GPS : `position` avec `ts` croissant (un point daté dans le passé est ignoré).
- Dernier mètre : `spoken` `lm_driver_…` (où est le passager, le mot code à dire, proposer son bras, portière
  arrière droite). Panne : `driver_declaration` (`kind` = `breakdown`) ; le remplaçant est géré par le gardien.
- Sûreté : `escalation_update` (`level` N2 = on appelle le chauffeur) ; répondre par `escalation_ack`.

## Proche (E)

- Commander pour le passager : `user_request` en **texte** (« commande-lui une course à la Clinique Pasteur »).
  Ce texte n'est jamais montré au passager ni au chauffeur.
- Réponses du copilote : `trusted_alert` `level` = `info` (« proposition envoyée », « acceptée », « refusée »,
  « remplacée », ou une question si plusieurs lieux sont possibles : répondre par un nouveau message).
- Alertes de sûreté : `trusted_alert` `warning` / `critical` et `escalation_update` (N3) ; répondre `escalation_ack`.
- **Partage** : par défaut (`alert_only`), le proche ne reçoit RIEN tant qu'il n'y a pas d'alerte, y compris les
  réponses du copilote. Pour la démo : `RAFIK_SHARE_DEFAULT=always` dans `backend/.env`.

## Tester sans les applications

Serveur lancé (`cd backend` puis `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`), puis :

```
python -m scripts.fake_phones                 # commande, proche, alerte, approche
python -m scripts.fake_phones approche        # un seul scénario
```

Chaque message reçu par chaque rôle est affiché dans l'ordre : c'est la référence de ce que vos écrans recevront.
