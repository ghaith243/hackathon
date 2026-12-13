# Protocole WebSocket Rafik — version 1

> **Contrat partagé par toute l'équipe.** Toute modification doit être signalée explicitement.
> Implémentations : `backend/app/protocol.py` (Pydantic, source de vérité de la validation)
> et `mobile/src/protocol.ts` (TypeScript). Les trois fichiers doivent rester synchronisés.

Endpoint : `ws://<hôte>:8000/ws`

## 1. Conventions

| Règle | Détail |
|---|---|
| Format | Un message = un objet JSON **plat** avec un champ `type`. Pas d'enveloppe. |
| Noms de champs | `snake_case`, identiques côté Python et TypeScript. |
| Une connexion = une course | Le premier message doit être `join`. Avant, tout autre message reçoit `error` (`not_joined`). |
| Horodatages | ISO 8601 **UTC avec fuseau** : `"2026-12-13T09:41:07Z"`. Un horodatage sans fuseau est refusé. |
| Prix | **Entiers en millimes** (1 TND = 1000 millimes). Jamais de flottant. |
| Coordonnées | `lat` ∈ [-90, 90], `lon` ∈ [-180, 180], degrés décimaux WGS84. |
| Champs optionnels | **Absents** quand ils sont vides (jamais `null` envoyé par le serveur). |
| Champs inconnus | Refusés par le backend (`invalid_message`) : une faute de frappe ne passe pas en silence. |
| Audio | Base64 dans le JSON (`audio_b64`, ≤ 2 000 000 caractères ≈ 1,5 Mo) + `audio_format` (`m4a`, `wav`, `mp3`, `webm`). |
| Capteurs | Le mobile envoie des **faits** (position, magnitude d'un choc), jamais une décision. La décision (« accident ») est prise par la règle d'urgence côté backend. |
| Taille max d'un message | 2 500 000 octets, sinon `error` (`payload_too_large`). |

### Types communs

```jsonc
// Role
"passenger" | "driver" | "trusted_contact"

// RideState (machine à états de la course, pilotée par le backend)
"requested" | "driver_assigned" | "driver_en_route" | "driver_arrived" | "picked_up"
| "in_progress" | "arrived" | "cancelled" | "replacement_pending"

// Place
{ "lat": 36.8065, "lon": 10.1815, "label": "Avenue Habib Bourguiba" }   // label optionnel
```

### Sens de circulation et relais

- Les messages **mobile → backend** sont validés, puis (squelette actuel) **relayés tels quels à tous les clients de la
  même course, expéditeur compris**. Le serveur ajoute `sender_role` (rôle de l'expéditeur, pris de la connexion).
  Un `sender_role` envoyé par un client est **écrasé** : on ne fait jamais confiance à l'expéditeur pour cela.
- Les messages **backend → mobile** sont émis par le serveur (orchestrateur, agents, règle d'urgence). Un client qui en
  envoie un reçoit `error` (`invalid_message`).
- Un mobile doit donc savoir lire **les deux familles** (`IncomingMessage` en TypeScript).
- **TODO (vie privée)** : le squelette relaie tout à tout le monde dans la course, y compris la position du passager
  vers le proche de confiance, sans filtrage. Le routage par rôle viendra avec l'orchestrateur.

### Qui peut envoyer quoi (vérifié par le serveur, sinon `error` `forbidden`)

| `type` | passenger | driver | trusted_contact |
|---|:-:|:-:|:-:|
| `join`, `user_request` | ✅ | ✅ | ✅ |
| `position`, `impact_hint` | ✅ | ✅ | ❌ |
| `ride_confirm`, `passenger_answer` | ✅ | ❌ | ❌ |
| `driver_declaration` | ❌ | ✅ | ❌ |
| `distress` | ✅ | ❌ | ❌ |
| `share_settings` | ✅ | ❌ | ❌ |
| `contact_code_request` | ✅ | ❌ | ❌ |
| `contact_revoke` | ✅ | ❌ | ❌ |
| `escalation_ack` | ❌ | ✅ | ✅ |
| `demo_trigger` | ✅ | ✅ | ✅ |

---

## 2. Mobile → backend

### `join` — rejoindre une course avec un rôle

| Champ | Type | |
|---|---|---|
| `type` | `"join"` | |
| `protocol_version` | entier | doit valoir `1`, sinon `error` `unsupported_version` |
| `course_id` | chaîne `[A-Za-z0-9_-]{1,64}` | |
| `role` | `Role` | |
| `user_id` | chaîne `[A-Za-z0-9_-]{1,64}` | |
| `display_name` | chaîne ≤ 80 | optionnel |
| `pair_token` | chaîne 16 à 128 caractères, facultatif (ajout A-14) | jeton durable remis par `POST /pairing`. **Exigé du rôle `trusted_contact`** quand l'appariement est actif (`RAFIK_PAIRING=1`), et valable seulement pour les courses de SON passager ; sinon `error` `forbidden` puis fermeture. Ignoré pour les autres rôles. Le `user_id` du passager doit rester le même d'une course à l'autre (c'est ce qui le relie à son proche). |

```json
{"type": "join", "protocol_version": 1, "course_id": "course-demo-1", "role": "passenger", "user_id": "u-passager-1", "display_name": "Sami"}
```

### `position` — envoyer une position

| Champ | Type | |
|---|---|---|
| `lat`, `lon` | nombres | |
| `accuracy_m` | nombre ≥ 0 | optionnel |
| `speed_mps` | nombre ≥ 0 | optionnel, mètres par seconde |
| `heading_deg` | nombre [0, 360) | optionnel |
| `ts` | horodatage | instant de la mesure |

```json
{"type": "position", "lat": 36.8065, "lon": 10.1815, "accuracy_m": 8.5, "speed_mps": 11.2, "heading_deg": 90, "ts": "2026-12-13T09:41:07Z"}
```

### `user_request` — demande vocale ou texte

| Champ | Type | |
|---|---|---|
| `modality` | `"voice"` \| `"text"` | |
| `text` | chaîne ≤ 500 | **obligatoire** si `modality = "text"` |
| `audio_b64`, `audio_format` | chaîne, format | **obligatoires** si `modality = "voice"` (la reconnaissance vocale est côté backend) |
| `lang_hint` | chaîne ≤ 10 | optionnel, ex. `"ar-TN"` (darija), `"fr-TN"` |
| `reply_to` | chaîne | optionnel : `question_id` d'un `guardian_question` auquel cette demande répond (réponse parlée) |

```json
{"type": "user_request", "modality": "voice", "audio_b64": "UklGRiQAAABXQVZF...", "audio_format": "m4a", "lang_hint": "ar-TN"}
```
```json
{"type": "user_request", "modality": "text", "text": "Je veux aller à la gare de Tunis", "lang_hint": "fr-TN"}
```

### `ride_confirm` — confirmer (ou refuser) une proposition de course

| Champ | Type | |
|---|---|---|
| `proposal_id` | chaîne | celui du `ride_proposal` |
| `accepted` | booléen | `false` = refus |

```json
{"type": "ride_confirm", "proposal_id": "prop-42", "accepted": true}
```

### `driver_declaration` — déclaration du chauffeur

| Champ | Type | |
|---|---|---|
| `kind` | `"traffic"` (bouchon) \| `"detour"` \| `"breakdown"` (panne) \| `"accident"` | |
| `details` | chaîne ≤ 300 | optionnel |

```json
{"type": "driver_declaration", "kind": "detour", "details": "Route barrée avenue de la Liberté"}
```

### `impact_hint` — indice de choc (accéléromètre)

| Champ | Type | |
|---|---|---|
| `magnitude_g` | nombre > 0 | accélération mesurée, en g. C'est une mesure brute, pas un verdict. |
| `ts` | horodatage | |

```json
{"type": "impact_hint", "magnitude_g": 4.7, "ts": "2026-12-13T09:52:31Z"}
```

### `passenger_answer` — réponse (touche ou texte) à une question du gardien

Une réponse **parlée** passe par `user_request` avec `reply_to`.

| Champ | Type | |
|---|---|---|
| `question_id` | chaîne | celui du `guardian_question` |
| `choice_id` | chaîne | `id` d'un des `choices` |
| `text` | chaîne ≤ 300 | réponse libre. Au moins un de `choice_id` / `text` est obligatoire. |

```json
{"type": "passenger_answer", "question_id": "q-17", "choice_id": "ok"}
```

### `distress` — bouton d'urgence du passager

Réservé au **passager**. Le serveur publie `distress_received` sur le bus interne (le superviseur de sûreté alerte
alors le proche de confiance) et **ne relaie JAMAIS ce message** : ni au chauffeur, ni au proche, ni en écho à
l'expéditeur. Le chauffeur ne doit pas apprendre qu'une alerte silencieuse a été lancée. Il n'y a pas d'accusé de
réception dans la v1 : le téléphone du passager ne reçoit rien en retour.

| Champ | Type | |
|---|---|---|
| `lat`, `lon` | nombres | optionnels, **ensemble ou pas du tout** (sinon `invalid_message`). Sans eux, le serveur utilise la dernière position connue du véhicule. |

```json
{"type": "distress"}
{"type": "distress", "lat": 36.8065, "lon": 10.1815}
```

### `share_settings` — réglage de partage avec le proche (ajout A-01b)

Réservé au **passager**. Le serveur applique ce choix à **chaque message destiné au proche de confiance** (position,
état de la course, alertes, trace) et ne relaie jamais ce message. Réglage par défaut : `RAFIK_SHARE_DEFAULT`
(sinon `config/safety.json`, `alert_only`).

| Champ | Type | |
|---|---|---|
| `mode` | `"always"` \| `"alert_only"` \| `"never"` | `always` : le proche suit le trajet ; `alert_only` : il ne reçoit rien tant qu'aucune alerte n'est ouverte ; `never` : il ne reçoit rien du tout, l'escalade passe alors du chauffeur (N2) directement à l'opérateur (N4) |
| `share_position` | booléen, défaut `true` | le proche voit-il la position du véhicule quand le partage est ouvert ? |

```json
{"type": "share_settings", "mode": "alert_only", "share_position": true}
```

### `contact_code_request` — demander le code à donner au proche (ajout A-14)

Réservé au **passager**. Réponse : `contact_code`, **au passager seul** (jamais relayé). Sans appariement actif : `error` `forbidden`.

| Champ | Type | |
|---|---|---|
| `type` | `"contact_code_request"` | |
| `renew` | booléen, défaut `false` | `false` : répète le code encore valable ; `true` : un nouveau code remplace l'ancien |

### `contact_revoke` — retirer ses proches de confiance (ajout A-14)

Réservé au **passager**, jamais relayé. Tous ses proches liés perdent leur accès : jetons annulés, connexions déjà ouvertes fermées (code WebSocket 1008), code encore valable annulé. Réponse : `spoken` `contact_revoked` au passager seul (« Vos proches de confiance ont été retirés. » ou « Aucun proche n'était lié. »). Un nouveau code est nécessaire pour en relier un.

```json
{"type": "contact_revoke"}
```

### `escalation_ack` — accusé du chauffeur ou du proche (ajout A-01b)

Réservé au **chauffeur** (réponse à l'appel N2) et au **proche** (réponse à l'alerte N3). Le serveur le transmet au
superviseur de sûreté, qui ne le relaie pas. Un accusé du chauffeur ne clôt jamais une situation « verrouillée »
(éloignement, choc, détresse) ; celui du proche, oui.

| Champ | Type | |
|---|---|---|
| `false_alarm` | booléen, défaut `false` | le proche signale une fausse alerte (information de trace) |

```json
{"type": "escalation_ack"}
{"type": "escalation_ack", "false_alarm": true}
```

### `demo_trigger` — déclencher un scénario de démo

Commande pour l'écran de démo : elle s'applique à la course de la connexion et **n'est jamais relayée** à la salle
(les autres clients ne voient que les conséquences). Équivalent HTTP : `POST /demo/{ride_id}/{scenario}`.
Si la démo est désactivée côté serveur, la réponse est `error` `forbidden`.

| Champ | Type | |
|---|---|---|
| `scenario` | `"approach"` \| `"start"` \| `"deviation"` \| `"breakdown"` \| `"shock"` \| `"reset"` | voir ci-dessous |

- `approach` : la course repart à `driver_en_route` et le véhicule rejoue un trajet d'approche vers le point de prise en charge ; le serveur publie `driver_approaching` (distance_m) sous 50 m. Trajet fictif en attendant celui de F.
- `start` (ajout B) : « Démarrer la course » du chauffeur. Après `approach` : `driver_arrived` → `picked_up` → `in_progress`, puis rejeu du trajet normal ; sinon équivalent à `reset`.
- Fin de rejeu (ajout B) : l'approche terminée fait passer la course à `driver_arrived` ; le trajet normal terminé (sans détour, panne ni choc) la fait passer à `arrived`.
- `deviation` : le véhicule bascule sur un trajet qui s'écarte de l'itinéraire puis de la destination.
- `breakdown` : le véhicule s'arrête et une `driver_declaration` de type `breakdown` est émise (côté chauffeur).
- `shock` : un `impact_hint` fort est émis (côté passager) et le véhicule s'arrête.
- `reset` : la course revient à son début (nouvelle course à `requested`, rejeu depuis le premier point).

Un scénario déjà actif n'est pas rejoué (utiliser `reset`). Un premier déclencheur sur une course sans démo la démarre.

```json
{"type": "demo_trigger", "scenario": "deviation"}
```

---

## 3. Backend → mobile

### `joined` — acquittement du `join`

| Champ | Type | |
|---|---|---|
| `course_id` | chaîne | |
| `role` | `Role` | |
| `state` | `RideState` | état courant de la course |

```json
{"type": "joined", "course_id": "course-demo-1", "role": "passenger", "state": "requested"}
```

### `contact_code` — code d'appariement du proche (ajout A-14)

Envoyé au **passager seul**, en réponse à `contact_code_request`. Le mobile le lit à voix haute chiffre par chiffre (par groupes de trois) et propose de le partager (SMS, WhatsApp… par le partage du système).

| Champ | Type | |
|---|---|---|
| `type` | `"contact_code"` | |
| `code` | chaîne de 6 chiffres | |
| `expires_in_s` | entier ≥ 1 | 900 (15 min) pour un nouveau code |

### `ride_proposal` — proposition de course à confirmer

| Champ | Type | |
|---|---|---|
| `proposal_id` | chaîne | |
| `pickup`, `dropoff` | `Place` | |
| `price_millimes` | entier ≥ 0 | calculé par du code déterministe |
| `eta_min` | entier ≥ 0 | minutes avant l'arrivée du chauffeur |
| `expires_at` | horodatage | |
| `spoken_text` | chaîne | phrase prête à être lue à voix haute (« jamais de silence ») |

```json
{"type": "ride_proposal", "proposal_id": "prop-42", "pickup": {"lat": 36.8065, "lon": 10.1815, "label": "Avenue Habib Bourguiba"}, "dropoff": {"lat": 36.851, "lon": 10.2272, "label": "Aéroport Tunis-Carthage"}, "price_millimes": 14500, "eta_min": 6, "expires_at": "2026-12-13T09:46:00Z", "spoken_text": "Course vers l'aéroport, 14 dinars 500, chauffeur dans 6 minutes. Confirmez-vous ?"}
```

### `ride_state` — changement d'état de la course

| Champ | Type | |
|---|---|---|
| `state` | `RideState` | nouvel état |
| `previous_state` | `RideState` | optionnel |
| `reason` | chaîne ≤ 200 | optionnel, code court (ex. `driver_breakdown`) |
| `ts` | horodatage | |

```json
{"type": "ride_state", "state": "replacement_pending", "previous_state": "in_progress", "reason": "driver_breakdown", "ts": "2026-12-13T09:52:32Z"}
```

### `vehicle_position` — position du véhicule

Émise **par le serveur** (rejeu GPS de démo ; plus tard, position GPS filtrée). À ne pas confondre avec `position`,
qui est un fait envoyé par un téléphone. Un client qui envoie `vehicle_position` reçoit `error` `invalid_message`.

| Champ | Type | |
|---|---|---|
| `lat`, `lon` | nombres | |
| `speed_mps` | nombre ≥ 0 | optionnel, mètres par seconde |
| `heading_deg` | nombre [0, 360) | optionnel, cap (0 = nord) |
| `ts` | horodatage | instant de l'émission |

```json
{"type": "vehicle_position", "lat": 36.80712, "lon": 10.18241, "speed_mps": 10.0, "heading_deg": 62.5, "ts": "2026-12-13T09:41:07Z"}
```

### `guardian_question` — question du gardien de trajet au passager

| Champ | Type | |
|---|---|---|
| `question_id` | chaîne | |
| `trigger` | `"route_deviation"` \| `"unexpected_stop"` \| `"impact"` \| `"breakdown"` \| `"other"` | |
| `text` | chaîne | lue à voix haute |
| `choices` | liste de `{id, label}` (1 à 4) | boutons / réponses rapides |
| `timeout_s` | entier > 0 | sans réponse, la chaîne d'escalade continue |

```json
{"type": "guardian_question", "question_id": "q-17", "trigger": "unexpected_stop", "text": "La voiture est arrêtée depuis deux minutes. Tout va bien ?", "choices": [{"id": "ok", "label": "Oui, tout va bien"}, {"id": "help", "label": "Non, j'ai besoin d'aide"}], "timeout_s": 20}
```

### `trusted_alert` — alerte au proche de confiance

| Champ | Type | |
|---|---|---|
| `level` | `"info"` \| `"warning"` \| `"critical"` | |
| `text` | chaîne | message déjà formulé |
| `position` | `Place` | optionnel |
| `ts` | horodatage | |

```json
{"type": "trusted_alert", "level": "critical", "text": "Un choc a été détecté et Sami n'a pas répondu. Dernière position connue ci-jointe.", "position": {"lat": 36.8102, "lon": 10.1947}, "ts": "2026-12-13T09:52:55Z"}
```

### `spoken` — phrase à dire à voix haute (ajout B, dernier mètre)

Envoyé à **un seul rôle** (passager ou chauffeur), jamais relayé aux autres. Le mobile joue l'enregistrement darija
de `phrase_id` s'il existe, sinon il lit `text` par synthèse vocale (« jamais de silence »).

| Champ | Type | |
|---|---|---|
| `phrase_id` | identifiant (`[A-Za-z0-9_-]`, ≤ 64) | phrase du catalogue fermé (backend/app/agents/phrases.py) |
| `text` | chaîne 1 à 400 | texte français complet |
| `slots` | objet chaîne → chaîne (≤ 120) | optionnel : valeurs variables (lieu, durée, mot code…) |

```json
{"type": "spoken", "phrase_id": "lm_driver_guidance", "text": "Le passager attend devant la pharmacie, à 30 mètres au nord-est. Annoncez-vous avec le mot « jasmin », proposez votre bras, indiquez la portière arrière droite.", "slots": {"repere": "la pharmacie", "code": "jasmin"}}
```

### `device_cue` — signal physique du téléphone du passager (ajout B)

Envoyé **au passager seul**. Aucun texte : le téléphone sonne ou vibre.

| Champ | Type | |
|---|---|---|
| `pattern` | `"ring"` (sonner pour être repéré à l'oreille par le chauffeur) \| `"alert_shared"` (vibration : son proche et un opérateur suivent le trajet) \| `"help_coming"` (vibration : de l'aide arrive) | |
| `duration_s` | entier 1 à 30 | optionnel (sonnerie) |

```json
{"type": "device_cue", "pattern": "ring", "duration_s": 10}
```

### `agent_trace` — ligne de trace d'un agent

Reflet du journal (Command) : chaque action d'agent y est écrite.

| Champ | Type | |
|---|---|---|
| `agent` | `"emergency_rule"` \| `"orchestrator"` \| `"concierge"` \| `"guardian"` \| `"last_meter"` \| `"trusted_copilot"` | |
| `action` | chaîne ≤ 100 | |
| `tool` | chaîne ≤ 100 | optionnel : outil Pydantic appelé |
| `args` | objet | optionnel, arguments de l'outil |
| `result` | chaîne ≤ 500 | optionnel |
| `rule` | chaîne ≤ 100 | optionnel (A-01b) : règle appliquée |
| `tools` | liste de chaînes | optionnel (A-01b) : outils appelés |
| `model` | chaîne ≤ 100 | optionnel (A-01b) : modèle utilisé, « aucun » pour une règle sans LLM |
| `confirmation` | `"requested"` \| `"granted"` \| `"refused"` \| `"not_applicable"` | optionnel (A-01b) |
| `ts` | horodatage | |

```json
{"type": "agent_trace", "agent": "guardian", "action": "tool_call", "tool": "ask_passenger", "args": {"question_id": "q-17"}, "result": "sent", "ts": "2026-12-13T09:50:12Z"}
```

### `escalation_update` — état de l'escalade de sûreté (ajout A-01b)

Envoyé au maillon prévenu : passager (N1, question vocale), chauffeur (N2, appel audio), proche (N3, alerte et
position, **sous réserve de `share_settings`**). L'opérateur humain (N4) est joint par l'API `/operator/…`, pas par ce
message. Une alerte silencieuse (`distress`) n'est jamais envoyée au passager ni au chauffeur.

| Champ | Type | |
|---|---|---|
| `level` | `"N1"` \| `"N2"` \| `"N3"` \| `"N4"` | maillon de la chaîne |
| `status` | `"open"` \| `"closed"`, défaut `open` | `closed` : incident clos par l'opérateur |
| `reason` | chaîne ≤ 300 | raison factuelle, en une phrase, produite par la matrice de décision |
| `mode` | `"normal"` \| `"degraded"` | `degraded` : pas d'avis du gardien (LLM) dans les 8 s, escalade par minuteries seules |
| `ts` | horodatage | |

```json
{"type": "escalation_update", "level": "N2", "status": "open", "reason": "La destination s'éloigne depuis 5 positions consécutives.", "mode": "degraded", "ts": "2026-12-13T09:52:40Z"}
```

### `last_meter_guidance` — guidage du dernier mètre (ajout A-01b)

Au passager et au chauffeur, quand le chauffeur approche (événement `driver_approaching`, sous 200 m puis sous 50 m).

| Champ | Type | |
|---|---|---|
| `distance_m` | nombre ≥ 0 | |
| `direction` | `"ahead"` \| `"behind"` \| `"left"` \| `"right"` | optionnel |
| `landmark` | chaîne ≤ 120 | optionnel, repère (« devant la pharmacie ») |
| `sound_code` | chaîne ≤ 40 | optionnel, code sonore à dire avant de monter |
| `ts` | horodatage | |

```json
{"type": "last_meter_guidance", "distance_m": 42.0, "direction": "ahead", "landmark": "devant la pharmacie", "sound_code": "soleil", "ts": "2026-12-13T09:44:10Z"}
```

### `action_confirmation_request` — confirmation d'une action gardée (ajout A-01b)

Au passager seul. Le passager répond par **`ride_confirm` dont `proposal_id` est ce `request_id`** (pas de nouveau
message client : compatibilité avec la v1). Sans réponse avant `expires_at`, rien n'est exécuté.

| Champ | Type | |
|---|---|---|
| `request_id` | chaîne | |
| `action` | chaîne 1–60 | ex. `commander`, `annuler` |
| `summary` | chaîne 1–300 | résumé lisible, lu à voix haute |
| `expires_at` | horodatage | |

```json
{"type": "action_confirmation_request", "request_id": "req-7", "action": "annuler", "summary": "Annuler la course vers l'aéroport ?", "expires_at": "2026-12-13T09:46:00Z"}
```

### `error` — message refusé

| Champ | Type | |
|---|---|---|
| `code` | `"invalid_json"` \| `"invalid_message"` \| `"not_joined"` \| `"already_joined"` \| `"unsupported_version"` \| `"forbidden"` \| `"payload_too_large"` | |
| `message` | chaîne | explication lisible |
| `detail` | chaîne | optionnel : premiers champs fautifs (jamais la valeur reçue) |

La connexion **reste ouverte** après une erreur.

```json
{"type": "error", "code": "invalid_message", "message": "Message invalide", "detail": "lat: Input should be less than or equal to 90"}
```


## 3 bis. Lien permanent passager ↔ proche de confiance (ajout A-14, HTTP + WebSocket)

Le passager peut être aveugle : il ne doit pas avoir à retransmettre un code à chaque course. Le code ne sert donc qu'**une seule fois**, pour LIER le proche ; ensuite l'application du proche rejoint seule chaque course du passager.

**Mise en place (une fois, avec l'aide d'une personne qui voit, ou au téléphone avec le proche)**
1. Le passager envoie `contact_code_request` et reçoit `contact_code` (6 chiffres, valable 15 minutes, utilisable une seule fois). Il le dicte ou le partage (partage du système).
2. Le proche le saisit : `POST /pairing`, corps `{"code": "482913", "contact_id": "…", "name": "Maman"}` (`contact_id` : identifiant fixe de son téléphone, `Ident` ; `name` facultatif ; espaces dans le code tolérés). Réponse `200` : `{"token": "…", "link_id": "…"}`. Le téléphone du proche garde le `token`. Le passager entend `spoken` `contact_paired` (« Votre proche est connecté. »).

**Ensuite, à chaque course, sans rien saisir**
3. Le passager rejoint sa course (`join`, avec son `user_id` habituel). L'application du proche interroge `GET /links/active` (en-tête `X-Contact-Token: <token>`) : réponse `200` `{"rides": [{"course_id": "…"}]}`, uniquement les courses de SON passager dont le passager est connecté (liste vide sinon). `401` : lien retiré ou jeton inconnu (le téléphone doit oublier son jeton).
4. Le proche envoie `join` (`role: "trusted_contact"`, `pair_token` = le `token`) pour chaque course listée.

**Retrait**
- Le passager : `contact_revoke` (tous ses proches). Le proche : `DELETE /links` avec `X-Contact-Token` → `{"left": true|false}`.

**Erreurs et garde-fous** : `POST /pairing` → `404` code inconnu, expiré, déjà utilisé, faux, ou plafond de proches atteint (réponse unique, pour ne rien révéler) ; `429` trop d'essais ratés (5 par appelant sur 5 minutes, plus un plafond global) ; `404` aussi si l'appariement est désactivé. Au plus 3 proches par passager ; un proche qui se ré-apparie (même `contact_id`) remplace son ancien lien. Le serveur ne garde que des empreintes SHA-256 du jeton (le code n'est jamais écrit en base) ; les liens survivent à un redémarrage (table `rafik.trusted_links`). Désactiver : `RAFIK_PAIRING=0` (le proche rejoint alors avec la `course_id` seule, comme avant).

**Limite assumée (prototype)** : pas de comptes. Les identifiants (`user_id` du passager, `contact_id` du proche) ne sont pas authentifiés : le lien évite que n'importe qui rejoigne une course, ce n'est pas une authentification forte. Le proche ne reçoit les alertes que si son application est ouverte (notifications push = feuille de route ; sinon l'escalade N3 échoue et passe à l'opérateur N4).

---

## 4. API HTTP de l'opérateur humain (N4) et réglages serveur (ajout A-13, hors WebSocket)

L'opérateur n'a pas de téléphone dans la salle : il lit une file d'incidents. **Aucune IA ne clôt un incident.**

| Route | Effet |
|---|---|
| `GET /operator/incidents` (`?open_only=true`) | liste des incidents : `ride_id`, `level` (`alert`\|`emergency`), `reason`, `silent`, `mode` (`normal`\|`degraded`), `position`, `status`, `opened_at`, `closed_by`… |
| `POST /operator/incidents/{ride_id}/close` | clôture par l'opérateur : `{"ride_id": "...", "status": "closed"}` ; `404` si aucun incident ouvert, `409` si le superviseur est désactivé |

Si `RAFIK_OPERATOR_TOKEN` est défini, ces routes exigent l'en-tête `X-Operator-Token` (`401` sinon). Sans lui, elles sont ouvertes :
**hackathon uniquement**. À la clôture, les maillons déjà prévenus reçoivent `escalation_update` avec `status: "closed"`.

Réglages serveur (`backend/config/safety.json`, valeurs PROVISOIRES tant que `confirmed` est `false`) :
`RAFIK_SAFETY_CONFIG` change le fichier ; `RAFIK_SHARE_DEFAULT` (`always`\|`alert_only`\|`never`) change le partage par défaut.
**Par défaut `alert_only` : en démo, le proche ne voit donc la course qu'à partir d'une alerte** ; mettre `always` pour qu'il la suive.
Quel que soit le mode, `joined` et `error` arrivent toujours au proche (ils ne portent aucune donnée de la course).

Persistance (PostgreSQL, `RAFIK_DATABASE_URL`) : courses, incidents opérateur et réglages de partage survivent à un
redémarrage. **Un incident ouvert reste ouvert** : il réapparaît dans `GET /operator/incidents` avec une note « Repris
après redémarrage du backend » (les minuteries N1 à N3 d'avant l'arrêt ne sont pas rejouées). Les incidents clos sont
conservés `operator.incident_retention_days` jours (30 par défaut, `safety.json`), jamais un incident ouvert. Les
positions GPS successives ne sont JAMAIS stockées. Base absente ou coupée : le service continue en mémoire.

## 5. Voix darija de Rafik : `POST /speech` (ajout B, hors WebSocket)

Aucun message WebSocket ne change. Pour une phrase du catalogue fermé (`spoken`, ou phrase retrouvée depuis le texte
d'une `ride_proposal`, d'une question, d'une trace `say`), le mobile peut demander l'audio darija au serveur :

```
POST /speech   {"phrase_id": "ride_proposal", "slots": {"lieu": "Clinique Pasteur", "prix": "7 dinars 642", "minutes": "2 minutes"}}
```

Même chose en `GET /speech?phrase_id=…&slots=<objet JSON encodé>` : un lecteur audio joue l'adresse directement (c'est ce que fait l'appli).

| Réponse | Sens |
|---|---|
| `200` `audio/wav` | la phrase dite en darija (mêmes valeurs que le texte français : prix et lieu inchangés) |
| `404` | `phrase_id` inconnu du catalogue (`backend/app/agents/phrases.py`) ; libellés de boutons : `choice_<id>` |
| `422` | valeurs refusées (manquantes, en trop, > 120 caractères) ou texte libre |
| `503` | voix darija désactivée ou pas d'audio en 8 s : le mobile lit `text` avec sa propre voix (« jamais de silence ») |

Phrases de l'appli elle-même (accueil, erreurs, dernier mètre, états) et questions de sûreté : ajoutées au catalogue (`backend/app/agents/phrases_app_data.py`), identifiants `app_*` et `safety_*` ; l'appli retrouve la phrase par son texte. Le serveur ne fait que PRONONCER (Gemini TTS) le texte darija écrit à l'avance (`backend/app/agents/phrases_darija.py`,
à faire relire) : aucun texte libre n'est accepté. Activation : `RAFIK_TTS_ENGINE=gemini` dans `backend/.env`.

## 6. Salle de contrôle de la démo : `/salle` (ajout B, hors WebSocket, seulement si `RAFIK_DEMO` actif)

Page projetée en classe (`http://<PC>:8000/salle`) : carte OpenStreetMap (Leaflet, tuiles chargées depuis internet), escalade N1 → N4,
décisions des agents, boutons des scénarios. Elle rejoint la course par `/ws` comme deux clients ordinaires (`driver` et
`trusted_contact`, `user_id` `salle-…`) : **aucun message WebSocket nouveau**. Le bouton « le chauffeur fait un détour » envoie le
`driver_declaration` normal par la connexion chauffeur de la salle.

| Route | Réponse |
|---|---|
| `GET /salle` | la page HTML |
| `GET /salle/routes` | `{planned, deviated, approach: [[lat, lon], …], pickup, destination: [lat, lon], landmarks: [{name, lat, lon}]}` (trajets FICTIFS de la démo) |
| `GET /salle/etat/{ride_id}` | `{mode: "normal" \| "degraded", level: "none" \| "info" \| "watch" \| "alert" \| "emergency", ai_on: bool}` (lecture seule) |
| `GET /salle/ia` | `{on: bool}` |
| `POST /salle/ia` | corps `{on: bool}` (champ en trop : `422`) : `false` coupe l'IA, `true` la rallume |

« Couper l'IA » : chaque appel LLM qui décide (`chat`, `generate_json`) échoue comme une vraie panne (`LLMUnavailableError`) ; la
transcription de la voix n'est pas coupée. Pas d'authentification : hackathon uniquement (`RAFIK_DEMO=0` retire ces routes).
