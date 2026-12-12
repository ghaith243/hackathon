#!/usr/bin/env node
/**
 * Faux concierge pour tester l'écran passager SANS le backend (D-03).
 * Il parle le contrat (shared/protocol.md), réduit à ce dont la commande vocale a besoin :
 *   join → joined ; user_request → ride_proposal (après 1,5 s) ; ride_confirm oui → ride_state driver_assigned.
 * Cas de test :
 *   - texte contenant « silence » : pas de réponse (teste le délai max côté mobile) ;
 *   - texte contenant « erreur » : renvoie un error invalid_message ;
 *   - voix : toujours une proposition vers « Gare de Tunis » (la vraie transcription est chez C).
 * Après le « oui » : approche simulée du chauffeur (D-04) — driver_en_route, une vehicle_position par seconde
 * depuis ~115 m jusqu'au point de prise en charge, des `last_meter` (contrat EN ATTENTE, src/pending-contract.ts)
 * sous 50 m, puis driver_arrived et, 15 s plus tard, picked_up.
 *
 * Lancer :  node scripts/fake-concierge.mjs [port] [--sans-last-meter]   (port 8001 par défaut)
 *           --sans-last-meter : n'envoie pas `last_meter` (teste le calcul de distance côté mobile).
 * Puis démarrer Expo avec EXPO_PUBLIC_BACKEND_URL=ws://<IP du PC>:8001/ws
 * Dépend du paquet `ws`, présent dans node_modules via les outils d'Expo (outil de dev seulement).
 */

import ws from 'ws'; // ws 7 (CommonJS) : le serveur est ws.Server

const WebSocketServer = ws.Server;

const args = process.argv.slice(2);
const port = Number(args.find((a) => /^\d+$/.test(a)) ?? 8001);
const withLastMeter = !args.includes('--sans-last-meter');
const PICKUP = { lat: 36.8065, lon: 10.1815 }; // = DEMO_PICKUP du mobile = départ de la démo de A
const APPROACH_START = { lat: PICKUP.lat + 0.0008, lon: PICKUP.lon - 0.0008 }; // ~115 m au nord-ouest
const STEP_M = 8; // ~29 km/h, une position par seconde

function distanceM(a, b) {
  const r = (d) => (d * Math.PI) / 180;
  const h = Math.sin(r(b.lat - a.lat) / 2) ** 2 + Math.cos(r(a.lat)) * Math.cos(r(b.lat)) * Math.sin(r(b.lon - a.lon) / 2) ** 2;
  return 2 * 6_371_000 * Math.asin(Math.sqrt(h));
}
const wss = new WebSocketServer({ port, path: '/ws', maxPayload: 2_500_000 });
const PLACES = {
  gare: { lat: 36.7956, lon: 10.1805, label: 'Gare de Tunis, place Barcelone' },
  lac: { lat: 36.8466, lon: 10.2717, label: 'Lac 2' },
  menzah: { lat: 36.8402, lon: 10.1771, label: 'El Menzah' },
};

const send = (socket, msg) => {
  socket.send(JSON.stringify(msg));
  if (msg.type === 'vehicle_position') return; // une par seconde : trop bavard pour le journal
  console.log('→', msg.type, msg.type === 'ride_proposal' ? msg.dropoff.label : (msg.state ?? msg.distance_m ?? ''));
};

wss.on('connection', (socket) => {
  let state = 'requested';
  socket.on('message', (raw) => {
    let m;
    try {
      m = JSON.parse(raw.toString());
    } catch {
      return send(socket, { type: 'error', code: 'invalid_json', message: 'JSON invalide' });
    }
    const extra = m.type === 'user_request' ? `${m.modality} ${m.text ?? `${m.audio_b64?.length ?? 0} car. ${m.audio_format}`}` : '';
    console.log('←', m.type, extra);

    if (m.type === 'join') return send(socket, { type: 'joined', course_id: m.course_id, role: m.role, state });
    if (m.type === 'user_request') {
      const text = (m.text ?? '').toLowerCase();
      if (text.includes('silence')) return;
      if (text.includes('erreur')) return send(socket, { type: 'error', code: 'invalid_message', message: 'demande refusée (test)' });
      const dest = text.includes('lac') || text.includes('travail') ? PLACES.lac : text.includes('maison') ? PLACES.menzah : PLACES.gare;
      setTimeout(() => {
        send(socket, {
          type: 'ride_proposal',
          proposal_id: `prop-${Math.random().toString(36).slice(2, 10)}`,
          pickup: { lat: 36.8065, lon: 10.1815, label: 'Votre position' },
          dropoff: dest,
          price_millimes: 14500,
          eta_min: 4,
          expires_at: new Date(Date.now() + 60_000).toISOString(),
          spoken_text: `Course vers ${dest.label}, 14 dinars 500. Un chauffeur arrive dans 4 minutes. Confirmez-vous ?`,
        });
      }, 1500);
      return;
    }
    if (m.type === 'ride_confirm' && m.accepted) {
      setState('driver_assigned', 'confirmé (faux concierge)');
      setTimeout(approach, 2000);
    }
  });

  const timers = [];
  socket.on('close', () => timers.forEach(clearInterval));

  function setState(next, reason) {
    const previous = state;
    state = next;
    send(socket, { type: 'ride_state', state, previous_state: previous, reason, ts: new Date().toISOString() });
  }

  function approach() {
    setState('driver_en_route', 'approche simulée');
    const total = distanceM(APPROACH_START, PICKUP);
    let travelled = 0;
    const timer = setInterval(() => {
      travelled = Math.min(total, travelled + STEP_M);
      const f = travelled / total;
      const pos = {
        lat: APPROACH_START.lat + (PICKUP.lat - APPROACH_START.lat) * f,
        lon: APPROACH_START.lon + (PICKUP.lon - APPROACH_START.lon) * f,
      };
      send(socket, { type: 'vehicle_position', ...pos, speed_mps: STEP_M, heading_deg: 135, ts: new Date().toISOString() });
      const remaining = Math.max(0, total - travelled);
      if (withLastMeter && remaining <= 50) {
        send(socket, {
          type: 'last_meter',
          distance_m: Math.round(remaining),
          driver: { name: 'Salma', car: 'Peugeot 208 blanche', plate: '100 TUN 0002' },
          sound_code: 'Jasmin',
          landmark: 'devant la pharmacie, à votre droite',
        });
      }
      if (remaining <= 2) {
        clearInterval(timer);
        setState('driver_arrived', 'chauffeur au point de prise en charge');
        timers.push(setTimeout(() => setState('picked_up', 'passagère à bord'), 15_000));
      }
    }, 1000);
    timers.push(timer);
  }
});

console.log(`Faux concierge sur ws://0.0.0.0:${port}/ws (last_meter : ${withLastMeter ? 'oui' : 'non'})`);
