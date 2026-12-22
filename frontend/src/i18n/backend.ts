// Text the backend writes and the UI shows as it is: alert titles and
// messages, labels and descriptions of the settings (the config schema), the
// reasons of the plan, self-test results.  It is not in the frontend's
// catalogue; everything of it passes through backendText(), the one place
// where it can be translated once the backend's texts have ids of their own.
// The pseudo-language leaves it alone, so on a pseudo page it stays plain.

/** Text written by the backend, as the UI shows it. */
export function backendText(text: string | null | undefined): string {
  return text ?? ''
}
