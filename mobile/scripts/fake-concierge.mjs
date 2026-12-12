#!/usr/bin/env node
/**
 * Faux concierge pour tester l'écran passager SANS le backend (D-03).
 * Il parle le contrat (shared/protocol.md), réduit à ce dont la commande vocale a besoin :
 *   join → joined ; user_request → ride_proposal (après 1,5 s) ; ride_confirm oui → ride_state driver_assigned.
 * Cas de test :
 *   - texte contenant « silence » : pas de réponse (teste le délai max côté mobile) ;
 *   - texte contenant « erreur » : renvoie un error invalid_message ;
 *   - voix : toujours une proposition vers « Gare de Tunis » (la vraie transcription est chez C).
 *
 * Lancer :  node scripts/fake-concierge.mjs [port]      (port 8001 par défaut)
 * Puis démarrer Expo avec EXPO_PUBLIC_BACKEND_URL=ws://<IP du PC>:8001/ws
 * Dépend du paquet `ws`, présent dans node_modules via les outils d'Expo (outil de dev seulement).
 */

import ws from 'ws'; // ws 7 (CommonJS) : le serveur est ws.Server

const WebSocketServer = ws.Server;

const port = Number(process.argv[2] ?? 8001);
const wss = new WebSocketServer({ port, path: '/ws', maxPayload: 2_500_000 });
const PLACES = {
  gare: { lat: 36.7956, lon: 10.1805, label: 'Gare de Tunis, place Barcelone' },
  lac: { lat: 36.8466, lon: 10.2717, label: 'Lac 2' },
  menzah: { lat: 36.8402, lon: 10.1771, label: 'El Menzah' },
};

const send = (socket, msg) => {
  socket.send(JSON.stringify(msg));
  console.log('→', msg.type, msg.type === 'ride_proposal' ? msg.dropoff.label : (msg.state ?? ''));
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
      const previous = state;
      state = 'driver_assigned';
      return send(socket, { type: 'ride_state', state, previous_state: previous, reason: 'confirmé (faux concierge)', ts: new Date().toISOString() });
    }
  });
});

console.log(`Faux concierge sur ws://0.0.0.0:${port}/ws`);
