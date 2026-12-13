/**
 * LE haut-parleur de l'application : toute parole passe par ici (phrases du serveur, phrases locales).
 *
 * - `say(phraseId, variables)` : joue les morceaux darija enregistrés (assets/audio/, src/voice/phrases.ts) et dit
 *   les parties variables (lieu, prix, minutes) par la synthèse vocale : en arabe si la valeur est écrite en lettres
 *   arabes ET que le téléphone a une voix arabe, sinon en français.
 *   Un seul morceau manque → toute la phrase est dite en français (jamais une moitié darija, une moitié français).
 * - Phrase sans enregistrement : son audio darija est demandé au serveur (src/voice/darijaAudio.ts, GET /speech)
 *   dès son entrée dans la file ; sans réponse à temps, la phrase est dite en français (jamais de silence).
 * - `sayText(texte)` : découpe le texte en phrases du catalogue (une ou plusieurs à la suite) et dit chacune en
 *   darija ; un morceau hors catalogue est dit en français.
 * - File d'attente : deux messages ne se chevauchent jamais.
 *     urgent → coupe le message en cours et passe devant (questions de sûreté, sonnerie) ;
 *     normal → attend son tour ;
 *     info   → jeté s'il a attendu plus de INFO_MAX_AGE_MS (« 20 mètres » déjà dépassés).
 *   `flush` : la nouvelle phrase remplace tout ce qui n'est pas urgent (réponse immédiate à un geste).
 * - Vitesse : réglage gardé (src/voice/settings.ts), appliqué à la synthèse et aux enregistrements.
 * - Mode discret : un message `sensitive` n'est pas dit à voix haute ; une vibration dit qu'il attend, et
 *   `playHeld()` le joue quand la passagère le demande.
 * - Lecteur d'écran actif : la synthèse passe par lui (une seule voix), les enregistrements sont joués.
 */

import { type AudioPlayer, createAudioPlayer } from 'expo-audio';
import * as Speech from 'expo-speech';
import { AccessibilityInfo, Platform } from 'react-native';

import * as haptics from '@/a11y/haptics';
import { prepareDarija } from '@/voice/darijaAudio';
import { isFullyRecorded, matchPhrase, partsOf, renderText } from '@/voice/phrases';
import { setRafikSpeaking } from '@/voice/level';
import { getVoiceSettings, SPEED_RATE } from '@/voice/settings';

export type Priority = 'urgent' | 'normal' | 'info';

export interface SayOptions {
  priority?: Priority;
  /** Code sonore, question de sûreté, alerte : retenu en mode discret. */
  sensitive?: boolean;
  /** Vide la file (sauf l'urgent) et coupe le message en cours s'il n'est pas urgent. */
  flush?: boolean;
  /** À voix basse : au trajet, le chauffeur est assis à côté. */
  quiet?: boolean;
  /** Appelé quand le message est fini, coupé ou abandonné (jamais deux fois). */
  onDone?: () => void;
}

type Segment =
  | { kind: 'audio'; source: number; text: string }
  | { kind: 'remote'; url: Promise<string | null>; text: string }
  | { kind: 'tts'; text: string; arabic: boolean };

interface Item {
  segments: Segment[];
  text: string;
  priority: Priority;
  sensitive: boolean;
  quiet: boolean;
  at: number;
  onDone?: () => void;
}

const FRENCH = 'fr-FR';
const INFO_MAX_AGE_MS = 5000;
/** Garde-fou : un enregistrement qui ne signale jamais sa fin ne bloque pas la file. */
const AUDIO_MAX_MS = 15_000;
/** Lecteur d'écran : il ne dit pas quand il a fini ; durée estimée (≈ 14 caractères par seconde à vitesse 1). */
const SR_CHARS_PER_S = 14;
/** Volume « à voix basse » (0 à 1). Valeur choisie par nous, à régler à l'oreille sur téléphone. */
const QUIET_VOLUME = 0.4;

const ARABIC_SCRIPT = /[؀-ۿ]/;

let queue: Item[] = [];
let current: Item | null = null;
/** Change à chaque coupure : une suite de lecture d'un message coupé s'arrête d'elle-même. */
let generation = 0;
let paused = false;
let held: Item[] = [];
let screenReaderOn = false;
let arabicVoice: string | null = null;
let player: AudioPlayer | null = null;
/** Termine l'enregistrement en cours quand le message est coupé (sinon la lecture attendrait le garde-fou). */
let cancelAudio: (() => void) | null = null;

// --- Environnement (une fois) ---
if (Platform.OS !== 'web') {
  AccessibilityInfo.isScreenReaderEnabled()
    .then((on) => {
      screenReaderOn = on;
    })
    .catch(() => {});
  AccessibilityInfo.addEventListener('screenReaderChanged', (on: boolean) => {
    screenReaderOn = on;
  });
}
Speech.getAvailableVoicesAsync()
  .then((voices) => {
    arabicVoice = voices.find((v) => v.language?.toLowerCase().startsWith('ar'))?.identifier ?? null;
  })
  .catch(() => {
    arabicVoice = null; // inconnu : les valeurs en arabe seront dites par la voix française
  });

// --- Construction d'un message ---

function segmentsFor(phraseId: string, slots: Readonly<Record<string, string>>): Segment[] | null {
  const parts = partsOf(phraseId);
  if (!parts) return null;
  if (!isFullyRecorded(parts)) {
    const text = renderText(phraseId, slots);
    // Demandé tout de suite : le serveur prépare l'audio pendant que la phrase précédente est dite.
    return text ? [{ kind: 'remote', url: prepareDarija(phraseId, slots), text }] : null;
  }
  const segments: Segment[] = [];
  for (const p of parts) {
    if (p.kind === 'fixed') {
      if (p.audio !== null) segments.push({ kind: 'audio', source: p.audio, text: p.text });
      // ponctuation seule : rien à jouer
    } else {
      const value = slots[p.name]?.trim();
      if (value) segments.push({ kind: 'tts', text: value, arabic: ARABIC_SCRIPT.test(value) });
    }
  }
  return segments;
}

function enqueue(segments: Segment[], text: string, options: SayOptions): void {
  const item: Item = {
    segments,
    text,
    priority: options.priority ?? 'normal',
    sensitive: options.sensitive ?? false,
    quiet: options.quiet ?? false,
    at: Date.now(),
    onDone: once(options.onDone),
  };
  if (item.sensitive && getVoiceSettings().discreet) {
    held.push(item);
    haptics.attention(); // « un message vous attend », sans un mot à voix haute
    return;
  }
  if (item.priority === 'urgent') {
    queue = [item, ...keepUrgent(queue)];
    interruptCurrent();
  } else {
    if (options.flush) {
      queue = keepUrgent(queue);
      if (current && current.priority !== 'urgent') interruptCurrent();
    }
    queue.push(item);
  }
  if (!current) void next();
}

/** Dit une phrase du catalogue. Phrase inconnue : rien (l'appelant a toujours un texte de repli, voir sayText). */
export function say(phraseId: string, slots: Readonly<Record<string, string>> = {}, options: SayOptions = {}): boolean {
  const segments = segmentsFor(phraseId, slots);
  if (!segments) return false;
  enqueue(segments, renderText(phraseId, slots) ?? '', options);
  return true;
}

/** Dit un texte : chaque phrase du catalogue en darija, le reste (hors catalogue) en français. */
export function sayText(text: string, options: SayOptions = {}): void {
  if (!text.trim()) return;
  enqueue(textSegments(text), text, options);
}

/** Fin de phrase dans une valeur : la valeur déborde sur la phrase suivante, la correspondance est fausse. */
const SENTENCE_BREAK = /[.?!…]\s/;

/**
 * Découpe en phrases, puis couvre de gauche à droite par le plus long groupe de phrases qui correspond à un
 * modèle (une phrase du serveur peut en contenir plusieurs). Un morceau sans modèle est dit en français.
 */
function textSegments(text: string): Segment[] {
  const pieces = (text.match(/[^.?!…]+(?:[.?!…]+»?|$)/g) ?? [text]).map((p) => p.trim()).filter(Boolean);
  const segments: Segment[] = [];
  let i = 0;
  while (i < pieces.length) {
    let taken = 0;
    for (let j = pieces.length; j > i && taken === 0; j -= 1) {
      const match = matchPhrase(pieces.slice(i, j).join(' '));
      if (!match || Object.values(match.slots).some((v) => SENTENCE_BREAK.test(v))) continue;
      const found = segmentsFor(match.phraseId, match.slots);
      if (found) {
        segments.push(...found);
        taken = j - i;
      }
    }
    if (taken === 0) {
      segments.push({ kind: 'tts', text: pieces[i], arabic: false });
      taken = 1;
    }
    i += taken;
  }
  return segments;
}

// --- Contrôle ---

/** Tout se tait, la file est vidée (sauf l'urgent, gardé pour après). */
export function silence(): void {
  queue = keepUrgent(queue);
  interruptCurrent();
}

/** La passagère parle : silence, et rien ne démarre tant qu'elle n'a pas fini (le micro n'enregistre pas Rafik). */
export function pauseSpeaking(): void {
  silence();
  paused = true;
}

/** Fin de la prise de parole : la file reprend. */
export function resumeSpeaking(): void {
  paused = false;
  if (!current) void next();
}

/** Messages retenus par le mode discret. */
export function heldCount(): number {
  return held.length;
}

/** Joue les messages retenus, à la demande de la passagère. */
export function playHeld(): boolean {
  if (held.length === 0) return false;
  const items = held;
  held = [];
  queue.push(...items.map((i) => ({ ...i, sensitive: false, at: Date.now() })));
  if (!current) void next();
  return true;
}

function once(fn?: () => void): (() => void) | undefined {
  if (!fn) return undefined;
  let called = false;
  return () => {
    if (called) return;
    called = true;
    fn();
  };
}

/** Ne garde que l'urgent ; les autres messages sont abandonnés (et le signalent). */
function keepUrgent(items: Item[]): Item[] {
  for (const i of items) if (i.priority !== 'urgent') i.onDone?.();
  return items.filter((i) => i.priority === 'urgent');
}

function interruptCurrent(): void {
  generation += 1;
  current?.onDone?.();
  current = null;
  setRafikSpeaking(false); // la suite de la file, s'il y en a une, le remet à vrai
  cancelAudio?.();
  Speech.stop().catch(() => {});
  try {
    player?.pause();
  } catch {
    // lecteur indisponible
  }
}

// --- Lecture ---

async function next(): Promise<void> {
  if (current || paused) return;
  let item = queue.shift();
  while (item && item.priority === 'info' && Date.now() - item.at > INFO_MAX_AGE_MS) {
    item.onDone?.();
    item = queue.shift();
  }
  if (!item) {
    setRafikSpeaking(false);
    return;
  }
  current = item;
  setRafikSpeaking(true);
  const mine = generation;
  for (const segment of item.segments) {
    if (mine !== generation) return; // coupé : la suite appartient à un autre message
    await play(segment, item.quiet);
  }
  if (mine !== generation) return;
  item.onDone?.();
  current = null;
  void next();
}

async function play(segment: Segment, quiet: boolean): Promise<void> {
  const rate = SPEED_RATE[getVoiceSettings().speed];
  const volume = quiet ? QUIET_VOLUME : 1;
  if (segment.kind === 'audio') return playAudio(segment.source, segment.text, rate, volume);
  if (segment.kind === 'tts') return speak(segment.text, segment.arabic, rate, volume);
  const mine = generation;
  const url = await segment.url;
  if (mine !== generation) return; // coupé pendant l'attente du serveur
  if (url) return playAudio({ uri: url }, segment.text, rate, volume);
  return speak(segment.text, false, rate, volume); // pas d'audio darija à temps : en français, jamais de silence
}

function speak(text: string, arabic: boolean, rate: number, volume = 1): Promise<void> {
  if (screenReaderOn) {
    AccessibilityInfo.announceForAccessibility(text);
    const ms = (text.length / SR_CHARS_PER_S / rate) * 1000 + 300;
    return new Promise((resolve) => setTimeout(resolve, ms));
  }
  return new Promise((resolve) => {
    const done = () => resolve();
    Speech.speak(text, {
      language: arabic && arabicVoice ? 'ar' : FRENCH,
      voice: arabic && arabicVoice ? arabicVoice : undefined,
      rate,
      volume,
      onDone: done,
      onStopped: done,
      onError: done,
    });
  });
}

function playAudio(source: number | { uri: string }, text: string, rate: number, volume: number): Promise<void> {
  return new Promise((resolve) => {
    let finished = false;
    const finish = (fallback: boolean) => {
      if (finished) return;
      finished = true;
      cancelAudio = null;
      sub?.remove();
      clearTimeout(guard);
      // Enregistrement illisible : on dit le même morceau en français, jamais de silence.
      if (fallback) void speak(text, false, rate, volume).then(resolve);
      else resolve();
    };
    let sub: { remove: () => void } | null = null;
    const guard = setTimeout(() => finish(false), AUDIO_MAX_MS);
    cancelAudio = () => finish(false);
    try {
      player ??= createAudioPlayer(null);
      player.replace(source);
      player.setPlaybackRate(rate, 'high'); // correction de hauteur : plus vite, pas plus aigu
      player.volume = volume;
      sub = player.addListener('playbackStatusUpdate', (status) => {
        if (status.didJustFinish) finish(false);
      });
      player.play();
    } catch (e) {
      console.warn('[voix] enregistrement illisible', e);
      finish(true);
    }
  });
}
