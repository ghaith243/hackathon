/**
 * « Oui » ou « non » à une proposition, lu dans la transcription de la voix : RÈGLE, sans IA.
 *
 * Pourquoi sur le téléphone et pas au concierge : chez B, toute nouvelle phrase envoyée au concierge EFFACE la
 * proposition en attente. Un « oui » parlé envoyé tel quel annulerait donc la course au lieu de la commander.
 * Le téléphone transcrit (route HTTP de C), lit le texte avec cette règle, puis envoie `ride_confirm`, le seul
 * message qui commande (contrat inchangé).
 *
 * Prudence : la phrase entière doit être faite de mots de « oui » (ou de « non ») et de mots de politesse.
 * « Oui mais pas à la gare », « non oui », un lieu, une hésitation → `unclear` : on repose la question.
 * Dans le doute, rien n'est commandé.
 */

export type YesNo = 'yes' | 'no' | 'unclear';

/** Français, darija en arabizi et en lettres arabes, anglais courant. Comparés après normalisation. */
const YES = new Set([
  'oui', 'ouais', 'ouai', 'wi', 'ok', 'okay', 'okey', 'yes', 'daccord', 'dacc', 'confirme', 'confirmer',
  'commande', 'valide', 'vasy', 'yalla', 'ey', 'eyh', 'eyy', 'eih', 'iyeh', 'iyyeh', 'ih', 'ihh', 'aywa',
  'naam', 'na3am', 'n3am', 'behi', 'bahi', 'beehi', 'mrigel', 'mriguel', 'mrigl', 'cbon', 'cestbon',
  'نعم', 'ايه', 'ايوه', 'اي', 'باهي', 'مريقل', 'مريڨل', 'واخا',
]);

const NO = new Set([
  'non', 'nan', 'no', 'nope', 'la', 'le', 'lé', 'laa', 'lala', 'manich', 'mech', 'mich', 'annule', 'annuler',
  'bla', 'pas', 'jamais', 'لا', 'لالا', 'مانيش', 'موش',
]);

/** Mots qui n'enlèvent rien au sens (« oui merci », « ey rafik », « oui je confirme »). */
const FILLER = new Set([
  'je', 'j', 'merci', 'rafik', 'svp', 'stp', 'sil', 'te', 'vous', 'plait', 'plaît', 'oui', 'cest', 'c', 'est',
  'bon', 'bien', 'sur', 'sûr', 'ya', 'khouya', 'okhti', 'aychek', 'yaychek', 'شكرا', 'يعيشك', 'عيشك',
]);

/** Minuscules, sans accents latins, sans ponctuation ; « d'accord » → « daccord », « c'est bon » → « cest bon ». */
function tokens(text: string): string[] {
  return text
    .toLowerCase()
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '') // accents latins (les voyelles arabes courtes ne sont pas concernées)
    .replace(/[ً-ْ]/g, '') // voyelles courtes arabes (tashkil)
    .replace(/['’`-]/g, '')
    .split(/[^\p{L}\p{N}]+/u)
    .filter(Boolean);
}

export function classifyYesNo(text: string): YesNo {
  const words = tokens(text);
  if (words.length === 0 || words.length > 8) return 'unclear';
  // « cest bon » et « vas y » s'écrivent en deux mots : on les regarde aussi collés.
  const joined = words.join('');
  if (YES.has(joined)) return 'yes';
  if (NO.has(joined)) return 'no';
  const hasNo = words.some((w) => NO.has(w));
  const hasYes = words.some((w) => YES.has(w));
  if (hasNo && hasYes) return 'unclear';
  // « le » et « la » seuls disent « non » en darija, mais en français ce sont des articles : seuls, ou rien.
  if (hasNo) return words.every((w) => NO.has(w) || FILLER.has(w)) && !words.includes('oui') ? 'no' : 'unclear';
  if (hasYes) return words.every((w) => YES.has(w) || FILLER.has(w)) ? 'yes' : 'unclear';
  return 'unclear';
}
