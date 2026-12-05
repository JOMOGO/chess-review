import type { Provider } from '../api/client'

/** The sources a player can be imported from, in the order the app shows them. */
export const PROVIDERS: Provider[] = ['chesscom', 'lichess']

const PROVIDER_NAMES: Record<Provider, string> = {
  chesscom: 'chess.com',
  lichess: 'Lichess',
}

export function isProvider(value: unknown): value is Provider {
  return typeof value === 'string' && (PROVIDERS as string[]).includes(value)
}

/**
 * A provider id as stored or sent by the backend, as a Provider. Missing or
 * unknown means chess.com: players stored before Lichess import existed have
 * no provider and are all chess.com players.
 */
export function toProvider(value: string | null | undefined): Provider {
  return isProvider(value) ? value : 'chesscom'
}

/** How the source is written in the interface: "chess.com" or "Lichess". */
export function providerName(provider: string | null | undefined): string {
  return PROVIDER_NAMES[toProvider(provider)]
}

/** Label of the external link to a game's page at its source. */
export function openOnLabel(provider: string | null | undefined): string {
  return `Open on ${providerName(provider)}`
}
