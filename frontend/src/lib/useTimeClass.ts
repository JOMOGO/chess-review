import { useEffect, useState } from 'react'
import { TIME_CLASSES, type TimeClassFilter } from '../api/client'

// The tempo filter holds for the whole app and survives restarts, exactly
// like the time range (see useTimeRange.ts).
const TIME_CLASS_KEY = 'chess_review_time_class'
const TIME_CLASS_EVENT = 'chess-review-time-class-changed'
const VALID: TimeClassFilter[] = ['all', ...TIME_CLASSES]

function read(): TimeClassFilter {
  try {
    const raw = localStorage.getItem(TIME_CLASS_KEY)
    if (raw && (VALID as string[]).includes(raw)) return raw as TimeClassFilter
  } catch {
    // ignore
  }
  return 'all'
}

export function useTimeClass(): [TimeClassFilter, (v: TimeClassFilter) => void] {
  const [timeClass, setTimeClassState] = useState<TimeClassFilter>(read)

  useEffect(() => {
    const sync = () => setTimeClassState(read())
    window.addEventListener(TIME_CLASS_EVENT, sync)
    window.addEventListener('storage', sync)
    return () => {
      window.removeEventListener(TIME_CLASS_EVENT, sync)
      window.removeEventListener('storage', sync)
    }
  }, [])

  const setTimeClass = (v: TimeClassFilter) => {
    try {
      localStorage.setItem(TIME_CLASS_KEY, v)
    } catch {
      // ignore: the choice then only lasts for this page view
    }
    setTimeClassState(v)
    window.dispatchEvent(new Event(TIME_CLASS_EVENT))
  }

  return [timeClass, setTimeClass]
}
