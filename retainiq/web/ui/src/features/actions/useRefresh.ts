import { useApp } from '../../app/AppContext'
import type { Origin } from './types'

/** After a change: the dashboard is stale either way; the open profile reloads (from a profile) or the dashboard refetches now (from the dashboard). */
export function useAfterChange() {
  const { invalidateDash, reloadProfile, refreshDash } = useApp()
  return (from: Origin) => { invalidateDash(); if (from === 'profile') reloadProfile(); else refreshDash() }
}
