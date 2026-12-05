import { createContext, useContext } from 'react'

export type Theme = 'dark' | 'light'

// Lives apart from ThemeProvider (theme.tsx) so that file only exports a
// component and React Fast Refresh keeps working.
export const ThemeContext = createContext<{
  theme: Theme
  toggle: () => void
}>({ theme: 'dark', toggle: () => {} })

export function useTheme() {
  return useContext(ThemeContext)
}
