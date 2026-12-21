// Number formatting shared by the shell and the views.
const DASH = '—'

export function fmt(v: number | null | undefined, decimals = 0): string {
  return v == null ? DASH : Number(v).toFixed(decimals)
}

/** 850 → "850 W", 2310 → "2.31 kW". */
export function fmtPower(w: number | null | undefined): string {
  if (w == null) return DASH
  const abs = Math.abs(w)
  return abs >= 1000 ? `${(w / 1000).toFixed(2)} kW` : `${Math.round(w)} W`
}

interface Drawing {
  power_w?: number | null
  is_virtual?: boolean
  forecast_power_w?: number | null
}

/** The same in words; a forecast is marked ("≈ 380 W"). */
export function fmtDevicePower(d: Drawing): string {
  return d.is_virtual && d.forecast_power_w != null ? `≈ ${fmtPower(d.forecast_power_w)}` : fmtPower(d.power_w)
}

/** A share as a percentage: 0.934 → "93.4 %". */
export function fmtPct(fraction: number | null | undefined, decimals = 1): string {
  return fraction == null ? DASH : `${(fraction * 100).toFixed(decimals)} %`
}

/** A power in kW: 4 → "4.0 kW". */
export function fmtKw(kw: number | null | undefined, decimals = 1): string {
  return kw == null ? DASH : `${Number(kw).toFixed(decimals)} kW`
}

/** An amount of energy: "0.84 kWh", "12.4 kWh", "153 kWh". */
export function fmtKwh(kwh: number | null | undefined): string {
  if (kwh == null) return DASH
  const abs = Math.abs(kwh)
  return `${kwh.toFixed(abs < 10 ? 2 : abs < 100 ? 1 : 0)} kWh`
}

/** 0.2840 €/kWh → "28.40 ct". */
export function fmtPrice(eurPerKwh: number | null | undefined): string {
  return eurPerKwh == null ? DASH : `${(Number(eurPerKwh) * 100).toFixed(2)} ct`
}

/** Seconds since an ISO timestamp as "12s ago" / "3 min ago". */
export function fmtAgo(iso: string | null | undefined, now = Date.now()): string | null {
  if (!iso) return null
  const sec = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000))
  return sec < 90 ? `${sec}s ago` : `${Math.round(sec / 60)} min ago`
}

/** *text* broken at spaces into lines of at most ~*width* characters
 *  (a longer word gets a line of its own) — for chart tooltips. */
export function wrapLines(text: string | null | undefined, width = 60): string[] {
  const lines: string[] = []
  let line = ''
  for (const word of (text ?? '').split(' ').filter(Boolean)) {
    if (line && line.length + 1 + word.length > width) {
      lines.push(line)
      line = word
    } else {
      line = line ? `${line} ${word}` : word
    }
  }
  if (line) lines.push(line)
  return lines
}

const pad = (n: number) => String(n).padStart(2, '0')

/** Clock time, always 24 h: "18:14". */
export function fmtTime(at: Date | string | number): string {
  const d = new Date(at)
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** Day and month: "28.11.". */
export function fmtDate(at: Date | string | number): string {
  const d = new Date(at)
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.`
}

/** "28.11. 18:14" — the format of the chart axes. */
export function fmtDateTime(at: Date | string | number): string {
  return `${fmtDate(at)} ${fmtTime(at)}`
}

/** "28.11.2026". */
export function fmtDateYear(at: Date | string | number): string {
  const d = new Date(at)
  return `${fmtDate(d)}${d.getFullYear()}`
}

/** A full timestamp: "28.11.2026 18:14". */
export function fmtStamp(at: Date | string | number): string {
  return `${fmtDateYear(at)} ${fmtTime(at)}`
}

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
const WEEKDAYS_LONG = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

/** The weekday: "Sat"; *long*: "Saturday". */
export function fmtWeekday(at: Date | string | number, long = false): string {
  return (long ? WEEKDAYS_LONG : WEEKDAYS)[new Date(at).getDay()]
}

/** A day: "Sat 05.12."; *long*: "Saturday 05.12.". */
export function fmtDayDate(at: Date | string | number, long = false): string {
  return `${fmtWeekday(at, long)} ${fmtDate(at)}`
}

/** A day of the month for a narrow column: "Sat 05.". */
export function fmtWeekdayDay(at: Date | string | number): string {
  return `${fmtWeekday(at)} ${pad(new Date(at).getDate())}.`
}

/** A day with its year: "Sat 05.12.2026". */
export function fmtDayDateYear(at: Date | string | number): string {
  return `${fmtWeekday(at)} ${fmtDateYear(at)}`
}

/** A time with its day when that is not today: "18:14", "tomorrow 18:14", "Mon 18:14". */
export function fmtWhen(at: Date | string | number, now: Date = new Date()): string {
  const d = new Date(at)
  const days = Math.round(
    (new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
      - new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()) / 86_400_000,
  )
  if (days === 0) return fmtTime(d)
  if (days === 1) return `tomorrow ${fmtTime(d)}`
  if (days === -1) return `yesterday ${fmtTime(d)}`
  return `${WEEKDAYS[d.getDay()]} ${fmtTime(d)}`
}

/** A day and time for dates further away: "Sat 05.12. 17:28". */
export function fmtDayTime(at: Date | string | number): string {
  const d = new Date(at)
  return `${WEEKDAYS[d.getDay()]} ${fmtDateTime(d)}`
}

/** An amount of money: "−0.54 €"; *signed* adds "+" to gains.  Less than half a cent is "0.00 €". */
export function fmtEur(v: number | null | undefined, signed = false): string {
  if (v == null) return DASH
  const s = `${Math.abs(v).toFixed(2)} €`
  if (v < -0.005) return `−${s}`
  return (signed && v > 0.005 ? '+' : '') + s
}

/** The colour class of a gain or loss: nothing when it rounds to zero. */
export function gainClass(v: number | null | undefined): string {
  if (v == null || Math.abs(v) < 0.005) return ''
  return v > 0 ? 'ok' : 'bad'
}
