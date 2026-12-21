/**
 * Read a date typed or pasted in almost any format and return the most likely calendar day.
 *
 * Handles ISO dates and timestamps, email Date headers, numeric dates (1/3/2024, 03.01.24, 20240103),
 * month names in either order (Jan 3 2024, 3rd of January, January 2024), weekday names, times
 * and time zones (ignored), and "today" / "yesterday". Numeric dates where both the first two
 * numbers could be the month use the browser locale's order (month first for en-US). A missing
 * year means the most recent such day that is not in the future.
 */

export interface Day {
  year: number
  month: number  // 1-12
  day: number
}

const MONTHS = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september',
                'october', 'november', 'december']
const WEEKDAYS = /\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tues?|wed|thu(rs?)?|fri|sat|sun)\b\.?/g
const ZONES = /\b(gmt|utc|ut|z|est|edt|cst|cdt|mst|mdt|pst|pdt|akst|akdt|hst|bst|cet|cest|eet|eest|ist|jst|aest|aedt)\b/g

function monthFromWord(word: string): number | null {
  if (word.length < 3) return null
  const w = word.replace(/\.$/, '')
  const index = MONTHS.findIndex(m => m.startsWith(w) || (w === 'sept' && m === 'september'))
  return index >= 0 ? index + 1 : null
}

/** True if the locale writes numeric dates day-first (e.g. en-GB, de, fr). */
export function isDayFirst(locale?: string): boolean {
  const parts = new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'numeric', year: 'numeric' })
    .formatToParts(new Date(2000, 10, 22))
  const order = parts.filter(p => p.type === 'day' || p.type === 'month').map(p => p.type)
  return order[0] === 'day'
}

function fullYear(y: number, today: Date): number {
  if (y >= 100) return y
  const candidate = 2000 + y
  return candidate > today.getFullYear() + 1 ? 1900 + y : candidate
}

function daysInMonth(year: number, month: number): number {
  return new Date(year, month, 0).getDate()
}

function valid(d: Day): Day | null {
  if (d.year < 1900 || d.year > 2200 || d.month < 1 || d.month > 12) return null
  if (d.day < 1 || d.day > daysInMonth(d.year, d.month)) return null
  return d
}

/** With no year given, pick the latest such day that is not after today. */
function withInferredYear(month: number, day: number, today: Date): Day | null {
  const year = today.getFullYear()
  const candidate = valid({ year, month, day }) ?? valid({ year: year - 1, month, day })
  if (!candidate) return null
  const date = new Date(candidate.year, candidate.month - 1, candidate.day)
  return date > today ? valid({ year: candidate.year - 1, month, day }) : candidate
}

function numericOrder(a: number, b: number, dayFirst: boolean): [number, number] {
  if (a > 12 && b <= 12) return [b, a]   // [month, day]
  if (b > 12 && a <= 12) return [a, b]
  return dayFirst ? [b, a] : [a, b]
}

export function parseLooseDate(text: string, options: { dayFirst?: boolean; today?: Date } = {}): Day | null {
  const today = options.today ?? new Date()
  const dayFirst = options.dayFirst ?? isDayFirst()
  let s = text.trim().toLowerCase()
  if (!s) return null

  if (s === 'today' || s === 'yesterday') {
    const d = new Date(today.getFullYear(), today.getMonth(), today.getDate() - (s === 'yesterday' ? 1 : 0))
    return { year: d.getFullYear(), month: d.getMonth() + 1, day: d.getDate() }
  }

  s = s.replace(/^(\d{4}-\d{1,2}-\d{1,2})t.*$/, '$1')                 // ISO timestamp: keep the date
    .replace(/\(.*?\)/g, ' ')                                          // "(PST)"
    .replace(/\b\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?\s*(a\.?m\.?|p\.?m\.?)?/g, ' ')   // times
    .replace(/(^|\s)[+-]\d{2}:?\d{2}\b/g, ' ')                          // "+0000", "-07:00"
    .replace(ZONES, ' ')
    .replace(WEEKDAYS, ' ')
    .replace(/\b(at|on|the|of)\b/g, ' ')
    .replace(/(\d+)(st|nd|rd|th)\b/g, '$1')
    .replace(/,/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()

  let m: RegExpMatchArray | null
  if ((m = s.match(/^(\d{4})[-/. ](\d{1,2})[-/. ](\d{1,2})$/))) {
    return valid({ year: +m[1], month: +m[2], day: +m[3] })
  }
  if ((m = s.match(/^(\d{4})(\d{2})(\d{2})$/))) {
    return valid({ year: +m[1], month: +m[2], day: +m[3] })
  }
  if ((m = s.match(/^(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{2}|\d{4})$/))) {
    const [month, day] = numericOrder(+m[1], +m[2], dayFirst)
    return valid({ year: fullYear(+m[3], today), month, day })
  }
  if ((m = s.match(/^(\d{1,2})[-/.](\d{1,2})$/))) {
    const [month, day] = numericOrder(+m[1], +m[2], dayFirst)
    return withInferredYear(month, day, today)
  }

  // Month written as a word, in any position: "jan 3 2024", "3 january 24", "2024 jan 3", "january 2024".
  const tokens = s.split(/[\s\-/.]+/).filter(Boolean)
  const monthIndex = tokens.findIndex(t => monthFromWord(t) !== null)
  if (monthIndex >= 0) {
    const month = monthFromWord(tokens[monthIndex])!
    const numbers = tokens.filter((t, i) => i !== monthIndex && /^\d+$/.test(t))
    if (numbers.length === 0) return null
    if (numbers.length === 1) {
      const n = +numbers[0]
      if (numbers[0].length === 4 || n > 31) return valid({ year: fullYear(n, today), month, day: 1 })
      return withInferredYear(month, n, today)
    }
    const fourDigit = numbers.findIndex(t => t.length === 4)
    if (fourDigit >= 0) {
      const day = numbers.find((_, i) => i !== fourDigit)!
      return valid({ year: +numbers[fourDigit], month, day: +day })
    }
    return valid({ year: fullYear(+numbers[1], today), month, day: +numbers[0] })
  }
  // No fallback to Date.parse: browsers accept strings like "foo 1" and return surprising dates.
  return null
}

export function dayToDate(d: Day, addDays = 0): Date {
  return new Date(d.year, d.month - 1, d.day + addDays)
}

/**
 * "Jan 3, 2024", or "3 Jan 2024" for day-first locales. English month abbreviations, so
 * parseLooseDate always reads it back the same way.
 */
export function formatDay(d: Day, dayFirst = isDayFirst()): string {
  const month = MONTHS[d.month - 1].slice(0, 3)
  const name = month[0].toUpperCase() + month.slice(1)
  return dayFirst ? `${d.day} ${name} ${d.year}` : `${name} ${d.day}, ${d.year}`
}

/** "Wed, Jan 3, 2024" for showing how a date was understood. */
export function describeDay(d: Day): string {
  return dayToDate(d).toLocaleDateString(undefined, { weekday: 'short', year: 'numeric', month: 'short', day: 'numeric' })
}

/** yyyy-mm-dd for <input type="date">. */
export function isoDay(d: Day): string {
  return `${d.year}-${String(d.month).padStart(2, '0')}-${String(d.day).padStart(2, '0')}`
}
