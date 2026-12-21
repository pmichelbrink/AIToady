import { describe, expect, it } from 'vitest'
import { formatDay, parseLooseDate } from './dates'

const today = new Date(2026, 11, 20)  // Dec 20, 2026
const us = (text: string) => parseLooseDate(text, { today, dayFirst: false })
const eu = (text: string) => parseLooseDate(text, { today, dayFirst: true })
const day = (year: number, month: number, d: number) => ({ year, month, day: d })

describe('parseLooseDate', () => {
  it('reads ISO dates and timestamps', () => {
    expect(us('2024-01-03')).toEqual(day(2024, 1, 3))
    expect(us('2024-1-3')).toEqual(day(2024, 1, 3))
    expect(us('2009-06-26T05:53:45+00:00')).toEqual(day(2009, 6, 26))
    expect(us('2024/01/03')).toEqual(day(2024, 1, 3))
    expect(us('20240103')).toEqual(day(2024, 1, 3))
  })

  it('reads email Date headers and Outlook-style dates', () => {
    expect(us('Fri, 26 Jun 2009 05:53:45 +0000')).toEqual(day(2009, 6, 26))
    expect(us('Fri, 26 Jun 2009 05:53:45 -0700 (PDT)')).toEqual(day(2009, 6, 26))
    expect(us('Tuesday, January 2, 2024 at 10:00 AM')).toEqual(day(2024, 1, 2))
    expect(us('Monday, January 1, 2024 9:00 AM')).toEqual(day(2024, 1, 1))
    expect(us('1/3/2024 4:15 PM')).toEqual(day(2024, 1, 3))
  })

  it('reads month names in any order', () => {
    expect(us('Jan 3, 2024')).toEqual(day(2024, 1, 3))
    expect(us('3 January 2024')).toEqual(day(2024, 1, 3))
    expect(us('January 3rd, 2024')).toEqual(day(2024, 1, 3))
    expect(us('the 3rd of Jan 2024')).toEqual(day(2024, 1, 3))
    expect(us('Sept 9 24')).toEqual(day(2024, 9, 9))
    expect(us('3-Jan-24')).toEqual(day(2024, 1, 3))
    expect(us('2024 Jan 3')).toEqual(day(2024, 1, 3))
    expect(us('January 2024')).toEqual(day(2024, 1, 1))
  })

  it('resolves numeric day/month order', () => {
    expect(us('1/3/2024')).toEqual(day(2024, 1, 3))
    expect(eu('1/3/2024')).toEqual(day(2024, 3, 1))
    expect(us('25/12/2023')).toEqual(day(2023, 12, 25))  // 25 can only be the day
    expect(eu('12/25/2023')).toEqual(day(2023, 12, 25))
    expect(eu('03.01.24')).toEqual(day(2024, 1, 3))
    expect(us('6/26/09')).toEqual(day(2009, 6, 26))
    expect(us('1/3/85')).toEqual(day(1985, 1, 3))
  })

  it('infers a missing year as the latest past date', () => {
    expect(us('Jan 3')).toEqual(day(2026, 1, 3))
    expect(us('Dec 25')).toEqual(day(2025, 12, 25))  // Dec 25, 2026 is still in the future
    expect(us('12/20')).toEqual(day(2026, 12, 20))
  })

  it('understands today and yesterday', () => {
    expect(us('today')).toEqual(day(2026, 12, 20))
    expect(us('Yesterday')).toEqual(day(2026, 12, 19))
  })

  it('formats dates so they read back the same way', () => {
    for (const d of [day(2024, 1, 3), day(2009, 6, 26), day(1999, 12, 31)]) {
      expect(us(formatDay(d, false))).toEqual(d)
      expect(eu(formatDay(d, true))).toEqual(d)
    }
    expect(formatDay(day(2009, 6, 26), false)).toBe('Jun 26, 2009')
    expect(formatDay(day(2009, 6, 26), true)).toBe('26 Jun 2009')
  })

  it('rejects impossible or unreadable dates', () => {
    expect(us('')).toBeNull()
    expect(us('2023-02-30')).toBeNull()
    expect(us('13/13/2024')).toBeNull()
    expect(us('next week sometime')).toBeNull()
  })
})
