const INTERVALS = [900, 3600, 6 * 3600, 12 * 3600, 24 * 3600] as const

/** Keep the current value available when editing an entry made under a different floor. */
export function intervalChoices(floor: number, current: readonly number[]): number[] {
  const allowed = INTERVALS.filter(seconds => seconds >= floor)
  return [...new Set([...allowed, ...current])].sort((a, b) => a - b)
}
