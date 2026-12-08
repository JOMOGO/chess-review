import type { Provider, ReanalysisMode } from '../api/client'
import { playerProviders, toProvider } from './provider'

const PLAYER_KEY = 'chess_review_player'
const IMPORT_KEY = 'chess_review_import'
const IMPORT_EVENT = 'chess-review-import-changed'
const TOAST_VISIBLE_KEY = 'chess_review_toast_visible'
const PLAYER_EVENT = 'chess-review-player-changed'
const PLAYER_REMOVED_EVENT = 'chess-review-player-removed'

export interface StoredPlayer {
  id: string
  username: string
  // 'chesscom' or 'lichess'. Players stored before Lichess import existed
  // have none: treat a missing provider as chess.com (lib/provider.ts::toProvider).
  provider?: Provider
  // The sources of all its accounts (oldest first). Missing on a player stored
  // before accounts existed: then `provider` is its one source
  // (lib/provider.ts::playerProviders).
  providers?: Provider[]
}

export interface StoredImport {
  playerId: string
  jobId: string
  // Started as a full import (Force import); a retry repeats that.
  full?: boolean
  // Started as a re-analysis (Settings page); a retry repeats that.
  reanalysis?: ReanalysisMode
  // Started by the check for new games when the app opens. Such a job that
  // found nothing to do ends without a result card (see ImportToast).
  auto?: boolean
}

export function getStoredPlayer(): StoredPlayer | null {
  try {
    const raw = localStorage.getItem(PLAYER_KEY)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

/** The StoredPlayer of a player record (`Player` or a `PlayerSummary`). */
export function storedPlayerOf(player: {
  id: string
  username: string
  provider: string
  accounts?: readonly { provider: string }[]
}): StoredPlayer {
  return {
    id: player.id,
    username: player.username,
    provider: toProvider(player.provider),
    providers: playerProviders(player),
  }
}

export function setStoredPlayer(player: StoredPlayer): void {
  const current = getStoredPlayer()
  if (
    current?.id === player.id
    && current.username === player.username
    && current.provider === player.provider
    && (current.providers ?? []).join() === (player.providers ?? []).join()
  ) return
  localStorage.setItem(PLAYER_KEY, JSON.stringify(player))
  window.dispatchEvent(new Event(PLAYER_EVENT))
}

// The stored player no longer exists in the database (404): forget it and
// any import that was being followed for it, so the app stops sending the
// user to a dead dashboard.
export function clearStoredPlayer(): void {
  const current = getStoredPlayer()
  localStorage.removeItem(PLAYER_KEY)
  if (current && getStoredImport()?.playerId === current.id) setStoredImport(null)
  window.dispatchEvent(new Event(PLAYER_EVENT))
}

// The player was removed (Settings → Remove player): forget it as the stored
// player and any import followed for it, and tell the components that hold
// something of it outside storage (the progress card's finished job) to drop
// it. The other preferences in storage are not per player.
export function forgetPlayer(playerId: string): void {
  // The player first: clearing the import fires an event on which the
  // automatic import may start one for the stored player.
  if (getStoredPlayer()?.id === playerId) clearStoredPlayer()
  if (getStoredImport()?.playerId === playerId) setStoredImport(null)
  window.dispatchEvent(new CustomEvent<string>(PLAYER_REMOVED_EVENT, { detail: playerId }))
}

export function onPlayerRemoved(callback: (playerId: string) => void): () => void {
  const listener = (e: Event) => callback((e as CustomEvent<string>).detail)
  window.addEventListener(PLAYER_REMOVED_EVENT, listener)
  return () => window.removeEventListener(PLAYER_REMOVED_EVENT, listener)
}

export function onPlayerChanged(callback: () => void): () => void {
  window.addEventListener(PLAYER_EVENT, callback)
  return () => window.removeEventListener(PLAYER_EVENT, callback)
}

export function getStoredImport(): StoredImport | null {
  try {
    const raw = localStorage.getItem(IMPORT_KEY)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

export function setStoredImport(imp: StoredImport | null): void {
  if (imp) {
    localStorage.setItem(IMPORT_KEY, JSON.stringify(imp))
    // Auto-show toast when new import starts
    setToastVisible(true)
  } else {
    localStorage.removeItem(IMPORT_KEY)
  }
  window.dispatchEvent(new Event(IMPORT_EVENT))
}

export function isToastVisible(): boolean {
  return localStorage.getItem(TOAST_VISIBLE_KEY) !== 'false'
}

export function setToastVisible(v: boolean): void {
  localStorage.setItem(TOAST_VISIBLE_KEY, v ? 'true' : 'false')
  window.dispatchEvent(new Event(IMPORT_EVENT))
}

export function onImportChanged(callback: () => void): () => void {
  window.addEventListener(IMPORT_EVENT, callback)
  return () => window.removeEventListener(IMPORT_EVENT, callback)
}

// Set once the on-open import has run for this window (or must not run).
// sessionStorage, not localStorage: it resets every time the pywebview
// window reopens, so the auto-import runs once per app launch.
const AUTO_IMPORT_FLAG = 'chess_review_auto_import_done'

export function isAutoImportDone(): boolean {
  return !!sessionStorage.getItem(AUTO_IMPORT_FLAG)
}

/** No automatic import for the rest of this session (it ran, or the user
 * cancelled a job and nothing should start again by itself). */
export function suppressAutoImport(): void {
  sessionStorage.setItem(AUTO_IMPORT_FLAG, '1')
}
