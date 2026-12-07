import {
  ArrowLeft, BookOpen, Clock, Crown, Dumbbell, Flag, Hourglass, List, Settings, Sparkles, Target,
  Trophy, User, Users, Zap, type LucideIcon,
} from 'lucide-react'

/**
 * The icon of each place in the app (lucide-react), one per destination, so
 * a link to the same page shows the same icon wherever it is: the dashboard's
 * cards, the navigation bar and its menu. An icon sits beside its text label,
 * `aria-hidden`, in the text's own colour (frontend/CLAUDE.md, "Look and
 * accessibility").
 */
export const PLACE_ICON = {
  /** The player's dashboard (the player's name in the navigation bar). */
  dashboard: User,
  /** The import page, with the players in this app ("Switch player"). */
  players: Users,
  settings: Settings,
  recommendations: Sparkles,
  practice: Dumbbell,
  games: List,
  accuracy: Target,
  openings: BookOpen,
  phases: Hourglass,
  time: Clock,
  ratings: Trophy,
  tactics: Zap,
  endgames: Crown,
  endings: Flag,
} as const satisfies Record<string, LucideIcon>

/** A link back to where the user came from ("Dashboard", "Back"). */
export const BackIcon = ArrowLeft
