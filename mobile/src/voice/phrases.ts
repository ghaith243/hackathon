/**
 * Catalogue de phrases : le pont entre le texte du serveur et les enregistrements darija de l'équipe.
 *
 * Le catalogue (identifiants et modèles français) est COPIÉ de backend/app/agents/phrases.py de B par
 * scripts/sync-audio.mjs : mêmes identifiants, mêmes textes. Les enregistrements sont dans assets/audio/.
 *
 * Une phrase est découpée en morceaux : fixe, variable, fixe, variable…
 *   « Course vers {lieu}, {prix}. Un chauffeur arrive dans {minutes}. Confirmez-vous ? »
 *   → fixe 1 « Course vers », variable lieu, fixe 2 « , », variable prix, fixe 3 « . Un chauffeur… », …
 * Chaque morceau fixe a son fichier (`ride_proposal_1`…), sauf la ponctuation seule.
 *
 * Certains messages n'ont que le texte (proposition, phrases du concierge en `agent_trace`) : `matchPhrase`
 * retrouve alors le modèle et les valeurs en comparant le texte aux modèles. Le contrat n'a pas à changer.
 */

import { AUDIO, CATALOG } from '@/voice/catalog.generated';

export type Part =
  | { kind: 'fixed'; text: string; audioKey: string | null; audio: number | null }
  | { kind: 'slot'; name: string };

const SLOT = /\{([a-z_0-9]+)\}/g;
const hasWords = (s: string) => /[\p{L}\p{N}]/u.test(s);

/** Morceaux d'un modèle, dans l'ordre (même découpage et même numérotation que scripts/sync-audio.mjs). */
export function partsOf(phraseId: string): Part[] | null {
  const template = CATALOG[phraseId];
  if (template === undefined) return null;
  const fixed = template.split(/\{[a-z_0-9]+\}/);
  const slots = [...template.matchAll(SLOT)].map((m) => m[1]);
  const parts: Part[] = [];
  fixed.forEach((text, i) => {
    if (text) {
      const audioKey = !hasWords(text) ? null : fixed.length === 1 ? phraseId : `${phraseId}_${i + 1}`;
      parts.push({ kind: 'fixed', text, audioKey, audio: audioKey ? (AUDIO[audioKey] ?? null) : null });
    }
    if (i < slots.length) parts.push({ kind: 'slot', name: slots[i] });
  });
  return parts;
}

/** Tous les morceaux fixes ont-ils leur enregistrement ? Sinon, la phrase est lue entière en français. */
export function isFullyRecorded(parts: Part[]): boolean {
  return parts.every((p) => p.kind === 'slot' || p.audioKey === null || p.audio !== null);
}

/** Texte français complet (repli et sous-titres). */
export function renderText(phraseId: string, slots: Readonly<Record<string, string>>): string | null {
  const template = CATALOG[phraseId];
  if (template === undefined) return null;
  return template.replace(SLOT, (_m, name: string) => slots[name] ?? '');
}

const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** Un modèle compilé une fois : expression régulière et poids (longueur du texte fixe, pour départager). */
const MATCHERS = Object.entries(CATALOG).map(([id, template]) => {
  const names = [...template.matchAll(SLOT)].map((m) => m[1]);
  const fixed = template.split(/\{[a-z_0-9]+\}/);
  const source = fixed.map(escape).join('(.+?)');
  return { id, names, regex: new RegExp(`^\\s*${source}\\s*$`, 's'), weight: fixed.join('').length };
});

/**
 * Retrouve le modèle d'un texte reçu. Plusieurs modèles peuvent correspondre (« Course vers X, Y » et
 * « Course vers X, environ Y, tarif indicatif ») : on garde celui qui a le plus de texte fixe, le plus précis.
 */
export function matchPhrase(raw: string): { phraseId: string; slots: Record<string, string> } | null {
  // L'appli écrit l'apostrophe typographique (’), le catalogue du serveur l'apostrophe droite (').
  const text = raw.replace(/[’‘]/g, "'").replace(/\s+/g, ' ');
  let best: { phraseId: string; slots: Record<string, string>; weight: number } | null = null;
  for (const m of MATCHERS) {
    const found = m.regex.exec(text);
    if (!found || (best && best.weight >= m.weight)) continue;
    const slots: Record<string, string> = {};
    m.names.forEach((name, i) => {
      slots[name] = found[i + 1].trim();
    });
    best = { phraseId: m.id, slots, weight: m.weight };
  }
  return best && { phraseId: best.phraseId, slots: best.slots };
}
