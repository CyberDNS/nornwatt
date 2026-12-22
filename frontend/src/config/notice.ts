// The line that confirms a save on a settings page.  It reads one way once
// the change runs ("Tariffs saved and applied.") and another while the
// configuration still waits for problems to be fixed ("Tariffs saved.").
export interface Notice {
  /** Saved and running. */
  applied: string
  /** Saved, not running yet. */
  saved: string
}

/** A notice; *saved* defaults to *applied* (nothing about applying in it). */
export function notice(applied: string, saved: string = applied): Notice {
  return { applied, saved }
}
