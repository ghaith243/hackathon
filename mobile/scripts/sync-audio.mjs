#!/usr/bin/env node
/**
 * Régénère src/voice/catalog.generated.ts : le catalogue de phrases de B et la liste des enregistrements darija.
 *
 *   cd mobile && node scripts/sync-audio.mjs
 *
 * 1. Catalogue : lu dans backend/app/agents/phrases.py (PHRASES et CHOICE_LABELS), par Python, sans lancer le
 *    serveur (le fichier n'importe que la bibliothèque standard). Le mobile et le serveur ont ainsi EXACTEMENT les
 *    mêmes identifiants et les mêmes textes. Python absent : le catalogue déjà généré est gardé.
 * 2. Audio : chaque fichier de assets/audio/ (m4a, mp3, wav) est listé avec un `require` fixe, car Metro n'accepte
 *    pas de chemin calculé, et un `require` vers un fichier absent casserait l'application.
 *
 * Noms des fichiers (à donner à F) :
 *   - phrase sans partie variable : <id>.m4a                       (ex. ride_declined.m4a)
 *   - phrase avec parties variables : un fichier par morceau fixe, numéroté dans l'ordre à partir de 1 :
 *       « Course vers {lieu}, {prix}. Un chauffeur arrive dans {minutes}. Confirmez-vous ? »
 *        ride_proposal_1 = « Course vers »   (« , » seul n'a pas de fichier : morceau 2 = ponctuation)
 *        ride_proposal_3 = « . Un chauffeur arrive dans »   ride_proposal_4 = « . Confirmez-vous ? »
 *   - libellés des choix : choice_<id>.m4a                          (ex. choice_lost.m4a)
 * Le script affiche les fichiers attendus qui manquent, et les fichiers en trop (nom inconnu).
 */

import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const mobile = join(dirname(fileURLToPath(import.meta.url)), '..');
const phrasesPy = join(mobile, '..', 'backend', 'app', 'agents', 'phrases.py');
const audioDir = join(mobile, 'assets', 'audio');
const out = join(mobile, 'src', 'voice', 'catalog.generated.ts');

const PY = `
import importlib, json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(sys.argv[1]).parents[2]))  # backend/ : phrases.py importe phrases_app_data.py
m = importlib.import_module("app.agents.phrases")
cat = {k: p.fr for k, p in m.PHRASES.items()}
cat.update({"choice_" + k: v for k, v in m.CHOICE_LABELS.items()})
print(json.dumps(cat, ensure_ascii=False))
`;

function readCatalog() {
  for (const python of ['python', 'python3', 'py']) {
    try {
      const json = execFileSync(python, ['-c', PY, phrasesPy], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' } });
      return JSON.parse(json);
    } catch {
      // essayer l'interpréteur suivant
    }
  }
  return null;
}

/** Morceaux fixes d'un modèle, dans l'ordre (le même découpage que src/voice/phrases.ts). */
function fixedParts(template) {
  return template.split(/\{[a-z_0-9]+\}/);
}
const needsFile = (part) => /[\p{L}\p{N}]/u.test(part);

function expectedFiles(catalog) {
  const names = [];
  for (const [id, template] of Object.entries(catalog)) {
    const parts = fixedParts(template);
    if (parts.length === 1) names.push(id);
    else parts.forEach((p, i) => needsFile(p) && names.push(`${id}_${i + 1}`));
  }
  return names;
}

let catalog = existsSync(phrasesPy) ? readCatalog() : null;
if (!catalog) {
  const previous = existsSync(out) ? readFileSync(out, 'utf8').match(/CATALOG[^=]*= (\{[\s\S]*?\n\});/) : null;
  if (!previous) {
    console.error('Catalogue introuvable (Python ou backend/app/agents/phrases.py manquant) et aucun catalogue généré.');
    process.exit(1);
  }
  catalog = JSON.parse(previous[1]);
  console.warn('Python indisponible : catalogue déjà généré conservé.');
}

const files = existsSync(audioDir) ? readdirSync(audioDir).filter((f) => /\.(m4a|mp3|wav)$/i.test(f)).sort() : [];
const expected = new Set(expectedFiles(catalog));
const audio = {};
const unknown = [];
for (const f of files) {
  const key = f.replace(/\.(m4a|mp3|wav)$/i, '');
  if (expected.has(key)) audio[key] = f;
  else unknown.push(f);
}

const lines = [
  '// FICHIER GÉNÉRÉ par scripts/sync-audio.mjs : ne pas modifier à la main.',
  '// Source du texte : backend/app/agents/phrases.py (B). Enregistrements : assets/audio/ (F).',
  '',
  '/** Identifiant de phrase → modèle français, avec ses emplacements {lieu}, {prix}… */',
  `export const CATALOG: Readonly<Record<string, string>> = ${JSON.stringify(catalog, null, 2)};`,
  '',
  '/** Morceau enregistré (« ride_proposal_1 », « ride_declined ») → fichier audio. */',
  'export const AUDIO: Readonly<Record<string, number>> = {',
  ...Object.entries(audio).map(([k, f]) => `  ${JSON.stringify(k)}: require('../../assets/audio/${f}'),`),
  '};',
  '',
];
writeFileSync(out, lines.join('\n'), 'utf8');

const missing = [...expected].filter((k) => !(k in audio));
console.log(`${Object.keys(catalog).length} phrases, ${Object.keys(audio).length}/${expected.size} morceaux enregistrés.`);
if (unknown.length) console.warn(`Fichiers au nom inconnu (ignorés) : ${unknown.join(', ')}`);
if (missing.length && process.argv.includes('--manquants')) console.log(`À enregistrer :\n  ${missing.join('\n  ')}`);
