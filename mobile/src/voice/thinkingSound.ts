/**
 * Petit son d'attente joué en boucle pendant que le concierge réfléchit (D-03).
 * Son généré par l'équipe (deux notes douces, aucun droit d'auteur) : assets/sounds/thinking.wav.
 *
 * Un seul lecteur pour toute l'app, créé à la première utilisation, hors de React : il n'a pas d'état
 * d'écran, et on évite ainsi de modifier un objet renvoyé par un hook (interdit par le React Compiler).
 */

import { type AudioPlayer, createAudioPlayer } from 'expo-audio';

const THINKING_SOUND = require('../../assets/sounds/thinking.wav');

let player: AudioPlayer | null = null;

export function startThinkingSound(): void {
  try {
    player ??= createAudioPlayer(THINKING_SOUND);
    player.loop = true;
    player.play();
  } catch (e) {
    console.warn('[son] lecture impossible', e); // l'annonce « Je réfléchis » reste : jamais de silence total
  }
}

export function stopThinkingSound(): void {
  if (!player) return;
  try {
    player.pause();
    void player.seekTo(0);
  } catch {
    // lecteur indisponible : rien à arrêter
  }
}
