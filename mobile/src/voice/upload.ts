/**
 * Envoi de la voix à la route de transcription de C : `POST /rides/{course}/voice` (multipart).
 *
 * Champs (backend/app/nlu/routes.py) : `audio` (fichier), `langue` (ar-TN par défaut), `reply_to` (facultatif).
 * Le serveur transcrit, fait passer le texte par la garde d'urgence puis par l'orchestrateur de B, et renvoie
 * `{ text, confidence }`. La RÉPONSE de Rafik arrive ensuite sur la WebSocket (`ride_proposal`, `spoken`…).
 *
 * Pourquoi pas la WebSocket (`user_request` avec `audio_b64`) : le concierge de B ne transcrit pas l'audio reçu
 * ainsi (il répond « reformulez ») ; seule cette route passe par la transcription de C.
 */

import { Platform } from 'react-native';

import { DEMO_COURSE_ID, httpBaseFromWs, resolveBackendUrl } from '@/config';
import type { AudioFormat } from '@/protocol';

const UPLOAD_TIMEOUT_MS = 25_000;
const LANGUE = 'ar-TN';

const MIME: Record<AudioFormat, string> = {
  m4a: 'audio/m4a',
  wav: 'audio/wav',
  mp3: 'audio/mpeg',
  webm: 'audio/webm',
};

export type UploadResult =
  | { ok: true; text: string; confidence: number | null }
  /** status 0 : réseau ; 503 : transcription désactivée (repli prévu par C) ; 4xx : audio refusé. */
  | { ok: false; status: number; detail: string };

export async function uploadVoice(params: {
  uri: string;
  format: AudioFormat;
  replyTo?: string | null;
  courseId?: string | null;
}): Promise<UploadResult> {
  const backend = resolveBackendUrl();
  if (!backend.ok) return { ok: false, status: 0, detail: backend.problem };
  const url = `${httpBaseFromWs(backend.url)}/rides/${encodeURIComponent(params.courseId || DEMO_COURSE_ID)}/voice`;

  const form = new FormData();
  const name = `voix.${params.format}`;
  if (Platform.OS === 'web') {
    const blob = await (await fetch(params.uri)).blob();
    form.append('audio', blob, name);
  } else {
    // React Native lit le fichier local lui-même à partir de { uri, name, type }.
    form.append('audio', { uri: params.uri, name, type: MIME[params.format] } as unknown as Blob);
  }
  form.append('langue', LANGUE);
  if (params.replyTo) form.append('reply_to', params.replyTo);

  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), UPLOAD_TIMEOUT_MS);
  try {
    const response = await fetch(url, { method: 'POST', body: form, signal: abort.signal });
    const body = (await response.json().catch(() => null)) as
      | { text?: string; confidence?: number | null; detail?: string }
      | null;
    if (!response.ok) return { ok: false, status: response.status, detail: String(body?.detail ?? '') };
    return { ok: true, text: (body?.text ?? '').trim(), confidence: body?.confidence ?? null };
  } catch (e) {
    return { ok: false, status: 0, detail: String(e) };
  } finally {
    clearTimeout(timer);
  }
}
