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

/**
 * The sources of a player's games, from its accounts (oldest first, at most
 * one per source). A record without accounts (stored before accounts existed)
 * has its one source in `provider`.
 */
export function playerProviders(player: {
  provider?: string | null
  accounts?: readonly { provider: string }[]
}): Provider[] {
  const fromAccounts = (player.accounts ?? []).map((a) => toProvider(a.provider))
  const unique = fromAccounts.filter((p, i) => fromAccounts.indexOf(p) === i)
  return unique.length ? unique : [toProvider(player.provider)]
}

/**
 * The sources as they are named in a sentence: "chess.com" for a player with
 * one account (the wording of a one-source player stays as it is), "chess.com
 * and Lichess" for a player with both.
 */
export function providersName(providers: readonly string[]): string {
  return providers.map(providerName).join(' and ')
}

/** The source a player with an account at `provider` can link next. */
export function otherProvider(provider: Provider): Provider {
  return provider === 'chesscom' ? 'lichess' : 'chesscom'
}

/** Label of the external link to a game's page at its source. */
export function openOnLabel(provider: string | null | undefined): string {
  return `Open on ${providerName(provider)}`
}
