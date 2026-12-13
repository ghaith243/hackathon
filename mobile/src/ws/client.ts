/**
 * Client WebSocket unique de l'application (un téléphone = un rôle = une course = une connexion).
 *
 * - Envoie `join` dès l'ouverture, et à chaque reconnexion.
 * - Se reconnecte seul avec un délai croissant (0,5 s, 1 s, 2 s, 4 s, 8 s, puis 10 s max), avec un peu d'aléa
 *   pour que trois téléphones ne reviennent pas tous à la même milliseconde après une coupure du serveur.
 * - Se reconnecte tout de suite quand l'app revient au premier plan.
 * - `send()` refuse (retourne false) quand on n'est pas dans la course : pas de file d'attente, car une position
 *   ou une réponse renvoyée en retard serait fausse. L'appelant décide quoi annoncer.
 * - Abonnements typés par type de message : `on('ride_state', msg => …)` reçoit un `RideStateChanged`.
 *
 * Ce module ne connaît ni React ni le store : il est branché au store dans ws/sync.ts.
 */

import { AppState, type AppStateStatus, type NativeEventSubscription } from 'react-native';

import {
  PROTOCOL_VERSION,
  parseIncomingMessage,
  serializeClientMessage,
  type ClientMessage,
  type IncomingMessage,
  type Join,
} from '@/protocol';
import {
  parsePendingMessage,
  type PendingClientMessage,
  type PendingServerMessage,
} from '@/pending-contract';

/** Taille maximale d'un message, fixée par le contrat (shared/protocol.md). */
const MAX_MESSAGE_BYTES = 2_500_000;
const BACKOFF_START_MS = 500;
const BACKOFF_MAX_MS = 10_000;

/**
 * - idle : pas de course en cours (aucun rôle choisi).
 * - connecting : première tentative.
 * - connected : `joined` reçu, on est dans la course.
 * - reconnecting : la connexion a été perdue ; reste dans cet état pendant toutes les tentatives
 *   (une seule annonce au lecteur d'écran, pas une par tentative).
 * - failed : erreur définitive (version du contrat refusée) ; pas de nouvelle tentative.
 */
export type ConnectionStatus = 'idle' | 'connecting' | 'connected' | 'reconnecting' | 'failed';

export type JoinParams = Omit<Join, 'type' | 'protocol_version' | 'sender_role'>;

type MessageOfType<T extends IncomingMessage['type']> = Extract<IncomingMessage, { type: T }>;
type Handler<T extends IncomingMessage['type']> = (message: MessageOfType<T>) => void;
type AnyHandler = (message: IncomingMessage) => void;
type StatusHandler = (status: ConnectionStatus) => void;
type PendingHandler = (message: PendingServerMessage) => void;

class RideSocket {
  private ws: WebSocket | null = null;
  private url: string | null = null;
  private joinParams: JoinParams | null = null;
  private joined = false;
  private attempt = 0;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private appStateSub: NativeEventSubscription | null = null;
  private _status: ConnectionStatus = 'idle';

  private readonly handlers = new Map<IncomingMessage['type'], Set<AnyHandler>>();
  private readonly statusHandlers = new Set<StatusHandler>();
  /** Messages pas encore dans le contrat (src/pending-contract.ts) : canal séparé, protocol.ts intact. */
  private readonly pendingHandlers = new Set<PendingHandler>();

  get status(): ConnectionStatus {
    return this._status;
  }

  /** Rejoint une course. Si une course était déjà ouverte (autre rôle), elle est quittée d'abord. */
  start(url: string, joinParams: JoinParams): void {
    this.stop();
    this.url = url;
    this.joinParams = joinParams;
    this.appStateSub = AppState.addEventListener('change', this.onAppStateChange);
    this.setStatus('connecting');
    this.connect();
  }

  /** Quitte la course et arrête toute reconnexion. */
  stop(): void {
    this.clearRetry();
    this.appStateSub?.remove();
    this.appStateSub = null;
    this.url = null;
    this.joinParams = null;
    this.attempt = 0;
    this.dropSocket();
    this.setStatus('idle');
  }

  /** Envoie un message du contrat. Retourne false s'il n'a pas pu partir (hors course, trop gros…). */
  send(message: ClientMessage | PendingClientMessage): boolean {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN || !this.joined) return false;
    // Un message du contrat absent de protocol.ts (pending-contract.ts) est sérialisé de la même façon.
    const text = message.type === 'distress' ? JSON.stringify(message) : serializeClientMessage(message);
    // On compte des caractères, pas des octets : le JSON est ASCII (base64) sauf les textes libres, courts.
    if (text.length > MAX_MESSAGE_BYTES) {
      console.warn(`[ws] message ${message.type} trop volumineux, non envoyé`);
      return false;
    }
    this.ws.send(text);
    return true;
  }

  /** S'abonne à un type de message. Retourne la fonction de désabonnement. */
  on<T extends IncomingMessage['type']>(type: T, handler: Handler<T>): () => void {
    let set = this.handlers.get(type);
    if (!set) {
      set = new Set();
      this.handlers.set(type, set);
    }
    const anyHandler = handler as AnyHandler;
    set.add(anyHandler);
    return () => set.delete(anyHandler);
  }

  /** S'abonne aux changements d'état de la connexion. */
  onPending(handler: PendingHandler): () => void {
    this.pendingHandlers.add(handler);
    return () => this.pendingHandlers.delete(handler);
  }

  onStatus(handler: StatusHandler): () => void {
    this.statusHandlers.add(handler);
    return () => this.statusHandlers.delete(handler);
  }

  // -------------------------------------------------------------------------

  private connect(): void {
    if (!this.url || !this.joinParams) return;
    const ws = new WebSocket(this.url);
    this.ws = ws;
    this.joined = false;

    // Chaque gestionnaire vérifie `this.ws === ws` : les événements d'une ancienne socket sont ignorés.
    ws.onopen = () => {
      if (this.ws !== ws || !this.joinParams) return;
      const join: Join = { type: 'join', protocol_version: PROTOCOL_VERSION, ...this.joinParams };
      ws.send(serializeClientMessage(join)); // le serveur ferme la connexion sans `join` rapide
    };

    ws.onmessage = (event: WebSocketMessageEvent) => {
      if (this.ws !== ws || typeof event.data !== 'string') return;
      const message = parseIncomingMessage(event.data);
      if (!message) {
        const pending = parsePendingMessage(event.data);
        if (pending) {
          this.pendingHandlers.forEach((handler) => {
            try {
              handler(pending);
            } catch (error) {
              console.error(`[ws] abonné à ${pending.type} en échec`, error);
            }
          });
          return;
        }
        console.warn('[ws] message illisible ignoré');
        return;
      }
      if (message.type === 'joined') {
        this.joined = true;
        this.attempt = 0;
        this.setStatus('connected');
      } else if (message.type === 'error' && message.code === 'unsupported_version') {
        // Erreur définitive : réessayer ne servirait à rien.
        this.dispatch(message);
        this.clearRetry();
        this.url = null;
        this.dropSocket();
        this.setStatus('failed');
        return;
      }
      this.dispatch(message);
    };

    ws.onerror = () => {
      // Toujours suivi de onclose, qui gère la reconnexion. Pas de détail utile sous React Native.
    };

    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.joined = false;
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect(): void {
    if (!this.url) return; // stop() ou erreur définitive
    // Tant qu'on n'a jamais été connecté, on reste « connecting » ; après une perte, « reconnecting ».
    if (this._status === 'connected') this.setStatus('reconnecting');
    this.clearRetry();
    const base = Math.min(BACKOFF_START_MS * 2 ** this.attempt, BACKOFF_MAX_MS);
    const delay = base * (0.8 + Math.random() * 0.4); // ±20 %
    this.attempt += 1;
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      this.connect();
    }, delay);
  }

  private onAppStateChange = (state: AppStateStatus): void => {
    // Au retour au premier plan, on n'attend pas la fin du délai : l'utilisateur est là maintenant.
    if (state === 'active' && this.url && !this.joined) {
      this.clearRetry();
      this.attempt = 0;
      this.dropSocket();
      this.connect();
    }
  };

  private dispatch(message: IncomingMessage): void {
    this.handlers.get(message.type)?.forEach((handler) => {
      try {
        handler(message);
      } catch (error) {
        // Un abonné en panne ne doit pas empêcher les autres de recevoir (ex. une alerte).
        console.error(`[ws] abonné à ${message.type} en échec`, error);
      }
    });
  }

  private dropSocket(): void {
    const ws = this.ws;
    this.ws = null;
    this.joined = false;
    if (ws) {
      ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null;
      ws.close();
    }
  }

  private clearRetry(): void {
    if (this.retryTimer) clearTimeout(this.retryTimer);
    this.retryTimer = null;
  }

  private setStatus(status: ConnectionStatus): void {
    if (status === this._status) return;
    this._status = status;
    this.statusHandlers.forEach((handler) => handler(status));
  }
}

/** L'unique client de l'application. */
export const rideSocket = new RideSocket();
