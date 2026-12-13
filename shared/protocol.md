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

### `demo_trigger` — déclencher un scénario de démo

Commande pour l'écran de démo : elle s'applique à la course de la connexion et **n'est jamais relayée** à la salle
(les autres clients ne voient que les conséquences). Équivalent HTTP : `POST /demo/{ride_id}/{scenario}`.
Si la démo est désactivée côté serveur, la réponse est `error` `forbidden`.

| Champ | Type | |
|---|---|---|
| `scenario` | `"approach"` \| `"deviation"` \| `"breakdown"` \| `"shock"` \| `"reset"` | voir ci-dessous |

- `approach` : la course repart à `driver_en_route` et le véhicule rejoue un trajet d'approche vers le point de prise en charge ; le serveur publie `driver_approaching` (distance_m) sous 50 m. Trajet fictif en attendant celui de F.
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
| `ts` | horodatage | |

```json
{"type": "agent_trace", "agent": "guardian", "action": "tool_call", "tool": "ask_passenger", "args": {"question_id": "q-17"}, "result": "sent", "ts": "2026-12-13T09:50:12Z"}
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
