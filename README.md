# Rafik : lancer la démo

Rafik est un compagnon vocal pour les personnes aveugles. Le prototype couvre le module **Mobilité** : un VTC inclusif
(passager, chauffeur, proche de confiance). Ce document permet à n'importe quel membre de l'équipe de lancer la démo
sans aide. Contexte du projet : [CLAUDE.md](CLAUDE.md). Contrat des messages : [shared/protocol.md](shared/protocol.md).

> **Lisez d'abord le tableau « Où en est chaque étape »** (section 5). Certaines étapes de la démo dépendent de travaux
> qui ne sont pas encore dans le dépôt. Ce README ne prétend pas qu'elles marchent.

---

## 1. Ce qu'il faut avant de commencer

| Outil | Pourquoi | Vérifier |
|---|---|---|
| Python **3.11 ou plus récent** (testé en 3.13) | backend | `python --version` |
| Node.js (LTS) (testé en v24) | application mobile | `node --version` |
| **Expo Go** sur chacun des 3 téléphones | ouvrir l'application. Sa version doit gérer le SDK du projet (Expo 58). | Store de votre téléphone |
| **cloudflared** | tunnel HTTPS vers le backend | `cloudflared --version` |

Installer cloudflared : Windows `winget install --id Cloudflare.cloudflared`, macOS `brew install cloudflared`.
(Commandes non vérifiées sur votre machine : en cas d'échec, cherchez « install cloudflared ».)

Les 3 téléphones et l'ordinateur doivent avoir internet.

---

## 2. Lancer le backend

### Windows

```bat
cd backend
run_demo.bat
```

### Linux, macOS, ou Git Bash

```bash
cd backend
./run_demo.sh
```

Le script fait tout seul, dans l'ordre :

1. cherche Python 3.11+ ;
2. crée l'environnement `backend/.venv` et installe `requirements.txt` (la première fois seulement, quelques minutes) ;
3. crée `backend/.env` à partir de `backend/.env.example` s'il n'existe pas ;
4. affiche l'adresse de l'ordinateur et lance le serveur sur le port 8000.

**Laissez cette fenêtre ouverte.** `Ctrl+C` arrête le backend.

**Vérification :** ouvrez <http://localhost:8000/health> dans un navigateur. Vous devez lire `{"status":"ok"}`.

> Le backend garde tout **en mémoire** : si vous l'arrêtez, la course et la démo repartent de zéro.
> Il est lancé **sans `--reload`** exprès : un rechargement en pleine démo effacerait l'état.

### Le fichier `.env`

`backend/.env` est créé automatiquement. **Il n'est jamais commité** (il est dans `backend/.gitignore`).
Contenu actuel, aucune clé d'API n'est nécessaire :

| Variable | Valeur | Effet |
|---|---|---|
| `RAFIK_DEMO` | `1` (défaut) ou `0` | `0` désactive les déclencheurs de démo |
| `RAFIK_DEMO_SPEED` | `1` (défaut), `2` ou `5` | vitesse du rejeu GPS ; toute autre valeur empêche le démarrage |
| `RAFIK_SHARE_DEFAULT` | `alert_only` (défaut), `always` ou `never` | ce que le proche voit : `always` pour qu'il suive le trajet pendant la démo |
| `RAFIK_DATABASE_URL` | `postgresql://utilisateur:motdepasse@localhost:5432/rafik` | active la persistance PostgreSQL (courses, incidents, partage) ; absent : tout en mémoire. Contient un mot de passe : jamais commité |
| `RAFIK_OPERATOR_TOKEN` | (vide par défaut) | si défini, protège `/operator/incidents` (en-tête `X-Operator-Token`) |

Modifier `.env` demande de relancer le backend. Pour une démo courte, mettez `RAFIK_DEMO_SPEED=5`.

---

## 3. Ouvrir le tunnel HTTPS (pour les téléphones)

Dans **un second terminal** (le backend tourne dans le premier) :

```bash
cloudflared tunnel --url http://localhost:8000
```

Après quelques secondes, cloudflared affiche une adresse du type `https://xxxx-xxxx.trycloudflare.com`.

- **Recopiez-la** : c'est l'adresse publique de votre backend.
- **Elle change à chaque relance de cloudflared.** Si vous le relancez, refaites l'étape 4.
- Test : ouvrez `https://xxxx-xxxx.trycloudflare.com/health` **sur un téléphone** (en 4G ou sur un autre Wi-Fi si possible).
  Vous devez lire `{"status":"ok"}`.

L'adresse WebSocket à donner à l'application est la même, avec `wss://` au début et `/ws` à la fin :

```
https://xxxx-xxxx.trycloudflare.com   →   wss://xxxx-xxxx.trycloudflare.com/ws
```

*(À vérifier sur vos machines : que le tunnel transmet bien les WebSocket. Cloudflare le documente, mais je ne l'ai pas
testé ici.)*

---

## 4. Lancer l'application mobile

### 4.1 Régler l'adresse du backend

> **Convention à implémenter par D (`mobile/src`).** L'application mobile actuelle est encore le modèle Expo : elle ne lit
> pas d'adresse et ne se connecte à rien. La convention retenue est la variable d'environnement
> **`EXPO_PUBLIC_BACKEND_URL`**, qui contient l'adresse WebSocket **complète, `/ws` compris**. Tant que D ne l'a pas
> branchée, cette étape n'a aucun effet.

Dans le terminal où vous lancerez Expo (remplacez par **votre** adresse) :

```powershell
# PowerShell (Windows)
$env:EXPO_PUBLIC_BACKEND_URL = "wss://xxxx-xxxx.trycloudflare.com/ws"
```
```bat
:: Invite de commandes (Windows)
set EXPO_PUBLIC_BACKEND_URL=wss://xxxx-xxxx.trycloudflare.com/ws
```
```bash
# macOS, Linux, Git Bash
export EXPO_PUBLIC_BACKEND_URL="wss://xxxx-xxxx.trycloudflare.com/ws"
```

### 4.2 Démarrer Expo

```bash
cd mobile
npm install          # la première fois seulement
npx expo start
```

Si les téléphones ne trouvent pas l'ordinateur, relancez avec `npx expo start --tunnel`. Expo peut alors proposer
d'installer un paquet supplémentaire : acceptez.

Le **tunnel d'Expo** (qui sert l'application) et le **tunnel cloudflared** (qui sert le backend) sont deux choses
différentes : il faut les deux si le réseau est restrictif.

### 4.3 Les 3 téléphones

Un téléphone par rôle : **passager**, **chauffeur**, **proche de confiance**.

1. Ouvrez **Expo Go** (Android : scanner depuis Expo Go ; iPhone : scanner avec l'appareil photo).
2. Scannez le **QR code** affiché dans le terminal d'Expo.
3. Choisissez le rôle sur l'écran d'accueil de l'application *(à confirmer avec D et E : cet écran n'existe pas encore)*.
4. Les trois téléphones doivent rejoindre **la même course : `course-demo-1`** (identifiant repris du contrat).
   Si un téléphone est sur une autre course, il ne verra rien de la démo.

---

## 5. Où en est chaque étape (état au 12/12)

| Étape de la démo | Backend | Dépend de |
|---|---|---|
| Lancer le backend, `/health` | ✅ vérifié (dossier neuf, avec ces scripts) | |
| Rejoindre une course, reprise après coupure réseau | ✅ côté serveur : tests, et essai en direct d'une jointure en cours de course | D : reconnexion automatique du mobile (absente) |
| Position du véhicule qui avance sur le téléphone | ✅ côté serveur | D / E : affichage |
| Déviation, panne, choc (déclencheurs) | ✅ côté serveur, vérifié | D / E : réaction visible sur les téléphones |
| Dernier mètre : événement `driver_approaching` | ✅ publié sous 50 m (scénario `approach`, trajet fictif) | B (agent dernier mètre), D (voix) |
| Commande vocale | ❌ pas dans le backend | B (agents), D (voix) |
| **Alerte au proche** | ✅ le superviseur de sûreté est branché : déviation → question au passager → faute de réponse à temps, `trusted_alert` au proche. Bouton d'urgence (`distress`) : alerte directe, silencieuse. Délais PROVISOIRES | E (écran du proche), D (bouton d'urgence) |

Aujourd'hui, un scénario de démo fait avancer et dévier le véhicule et publie les événements de sécurité sur le bus du
backend ; le superviseur de sûreté les consomme (question au passager, alerte au proche), mais **aucun agent LLM ne
les consomme encore** : le gardien de trajet est absent, donc le superviseur travaille en mode dégradé (messages
préenregistrés, minuteries).

---

## 6. Dérouler la démo

Ordre prévu : **commande vocale → dernier mètre → déviation → alerte au proche → panne → choc.**
Panne et choc seulement si le temps le permet.

Les déclencheurs se lancent depuis un terminal (une ligne chacun). Sous **Windows PowerShell, écrivez `curl.exe`** :
`curl` seul est un autre outil.

| # | Étape | Ce que vous dites / faites | Commande |
|---|---|---|---|
| 1 | Commande vocale | Le passager dit sa destination ; le concierge demande confirmation. | *(à faire sur le téléphone, B + D)* |
| 2 | Dernier mètre | La voiture approche ; l'application guide le passager vers elle. | `curl.exe -X POST http://localhost:8000/demo/course-demo-1/approach` *(publie `driver_approaching` sous 50 m ; la voix reste à faire, B + D)* |
| 3 | **Déviation** | « Le chauffeur quitte l'itinéraire. » | `curl.exe -X POST http://localhost:8000/demo/course-demo-1/deviation` |
| 4 | **Alerte au proche** | Le proche reçoit l'alerte et la position. | *(suite de l'étape 3 : attendre l'expiration de la question ; voir section 5)* |
| 5 | Panne | « La voiture tombe en panne. » | `curl.exe -X POST http://localhost:8000/demo/course-demo-1/breakdown` |
| 6 | Choc | « Un choc est détecté. » | `curl.exe -X POST http://localhost:8000/demo/course-demo-1/shock` |
| ↺ | Recommencer | La course revient à son début. | `curl.exe -X POST http://localhost:8000/demo/course-demo-1/reset` |

La réponse de chaque commande ressemble à :

```json
{"ride_id":"course-demo-1","scenario":"deviation","applied":true,"replay_state":"running","ride_state":"in_progress"}
```

- `"applied": true` : le scénario vient de démarrer. `"applied": false` : **il était déjà actif**, rien n'a changé.
  Pour le rejouer, faites d'abord `reset`.
- Sans démo en cours, le premier déclencheur la démarre.
- La course dure environ **2 minutes à vitesse 1** (84 points toutes les 1,5 s), et l'arrêt prolongé est détecté après
  **3 minutes d'arrêt du véhicule**. En vitesse `5` (`RAFIK_DEMO_SPEED=5`), tout est cinq fois plus court.
  *(Durées déduites du code, pas chronométrées.)*
- **Avant la présentation : un `reset` puis une répétition complète.** Entre deux passages, refaites un `reset`.

Le contrat permet aussi à n'importe quel téléphone de déclencher ces scénarios (message `demo_trigger`, sans terminal) ;
il faut pour cela un bouton dans l'application *(E : écran de démo, pas encore là)*.

### Voir ce que reçoit un téléphone, sans téléphone (dépannage)

```bash
cd backend
.venv/Scripts/python -m websockets ws://localhost:8000/ws      # macOS/Linux : .venv/bin/python
```

Collez ensuite : `{"type":"join","protocol_version":1,"course_id":"course-demo-1","role":"passenger","user_id":"test"}`.
Vous voyez `joined`, puis `ride_state` et `vehicle_position` si une démo est en cours.

---

## 7. Si ça ne marche pas

Les trois problèmes que je juge les plus probables (jugement, pas statistique).

### 1) Le téléphone n'atteint pas l'ordinateur

*Symptômes :* QR code qui ne charge pas, page blanche, « connexion impossible ».
Causes habituelles : le Wi-Fi isole les appareils entre eux (réseaux publics, salles de conférence) ; le pare-feu
Windows bloque Python ou Node.

- Passez par les **tunnels** : `npx expo start --tunnel` pour l'application, `cloudflared` pour le backend (section 3).
- Au premier lancement, Windows demande d'autoriser Python et Node : **cliquez sur « Autoriser »** (réseaux privés).
- Test rapide : le téléphone ouvre-t-il `https://…trycloudflare.com/health` ? Si oui, le backend est joignable.

### 2) L'application s'ouvre mais rien ne bouge

Le téléphone est connecté à Expo mais pas au backend, ou pas à la même course.

- **Adresse fausse** : elle doit commencer par `wss://` (pas `https://`) et finir par `/ws`. Exemple :
  `wss://xxxx-xxxx.trycloudflare.com/ws`.
- **Adresse périmée** : l'adresse cloudflared change à chaque relance. Recopiez la nouvelle, puis **relancez
  `npx expo start`** (la variable est lue au démarrage).
- **Mauvaise course** : les trois téléphones et les commandes `curl` doivent utiliser `course-demo-1`.
- **Démo désactivée** : si `.env` contient `RAFIK_DEMO=0`, la commande `curl` répond `404 Not Found`, et depuis un
  téléphone `forbidden`. Remettez `RAFIK_DEMO=1`, puis relancez le backend.
- **Rien n'a été déclenché** : le véhicule n'avance que si une démo a été démarrée (un premier déclencheur suffit).
- Dernier recours, **le scénario est bloqué dans un mauvais état** : `reset`, ou relancez le backend (tout est en mémoire).

### 3) Le backend ne démarre pas

- **Port 8000 déjà utilisé** (cas réel rencontré pendant la rédaction : un autre backend tournait déjà). Message :
  *« une seule utilisation de chaque adresse de socket… »*. Fermez l'autre programme, **ou** choisissez un autre port :
  `run_demo.bat 8001` (ou `./run_demo.sh 8001`). Utilisez alors `8001` partout : `curl`, `cloudflared tunnel --url http://localhost:8001`.
- **Python introuvable** : installez Python 3.11+ en cochant « Add python.exe to PATH » (Windows), puis relancez.
- **`RAFIK_DEMO_SPEED doit être l'un de (1, 2, 5)`** : corrigez `backend/.env` (valeurs permises : 1, 2 ou 5).
- **L'installation des dépendances échoue** : vérifiez la connexion internet, puis relancez le script.

---

## 8. Pour les développeurs

Tests du backend (533 tests) :

```bash
cd backend
.venv/Scripts/python -m pytest        # macOS/Linux : .venv/bin/python
```

Lancer à la main, avec rechargement automatique (développement, **pas pour la démo**) :

```bash
cd backend
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
