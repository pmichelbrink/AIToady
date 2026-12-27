import { useEffect, useRef, useState, type ReactNode } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Checkbox from '@mui/material/Checkbox'
import FormControlLabel from '@mui/material/FormControlLabel'
import IconButton from '@mui/material/IconButton'
import LinearProgress from '@mui/material/LinearProgress'
import Link from '@mui/material/Link'
import Stack from '@mui/material/Stack'
import Table from '@mui/material/Table'
import TableBody from '@mui/material/TableBody'
import TableCell from '@mui/material/TableCell'
import TableHead from '@mui/material/TableHead'
import TableRow from '@mui/material/TableRow'
import TableSortLabel from '@mui/material/TableSortLabel'
import TextField from '@mui/material/TextField'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import AutoAwesomeIcon from '@mui/icons-material/AutoAwesomeOutlined'
import ClearIcon from '@mui/icons-material/ClearAll'
import ContentCopyIcon from '@mui/icons-material/ContentCopy'
import DownloadIcon from '@mui/icons-material/DownloadOutlined'
import { getJson } from '../api'
import { useAppData } from '../AppData'
import { SourcePicker } from '../components/Pickers'
import { AttachmentThumbnail, isBodyPart } from '../components/AttachmentPreview'
import DateField from '../components/DateField'
import ResultsQuestion from '../components/ResultsQuestion'
import { SummaryDialog } from '../components/Summary'
import ThreadDialog from '../components/ThreadDialog'
import { dayToDate, parseLooseDate } from '../dates'
import { formatBytes, formatDate, formatNumber, store, stored } from '../format'
import type { DetailsSearchResult, FoundAttachment, FoundMessage } from '../types'

const DEBOUNCE_MS = 350
const PAGE_SIZE = 100

interface Filters {
  sender: string
  recipients: string
  subject: string
  body: string
  attachment: string
  fromDate: string   // free text, read with parseLooseDate
  toDate: string     // free text, inclusive; empty means "the From date only"
  hasAttachments: boolean
}

const EMPTY: Filters = {
  sender: '', recipients: '', subject: '', body: '', attachment: '',
  fromDate: '', toDate: '', hasAttachments: false,
}

type SortKey = 'date' | 'from' | 'to' | 'subject' | 'attachments'
interface Sort {
  key: SortKey
  order: 'asc' | 'desc'
}

const DEFAULT_SORT: Sort = { key: 'date', order: 'desc' }
// The first click on a column sorts newest / most first for these, A to Z for the text columns.
const FIRST_ORDER: Record<SortKey, 'asc' | 'desc'> = { date: 'desc', attachments: 'desc', from: 'asc', to: 'asc', subject: 'asc' }

/**
 * The date range as local-midnight instants. With only a From date, the range is that one day.
 * Returns null if either field has text that cannot be read as a date.
 */
function dateRange(f: Filters): { after?: string; before?: string } | null {
  const fromText = f.fromDate.trim()
  const toText = f.toDate.trim()
  let from = fromText ? parseLooseDate(fromText) : null
  let to = toText ? parseLooseDate(toText) : null
  if ((fromText && !from) || (toText && !to)) return null
  if (from && !to) to = from
  if (from && to && dayToDate(to) < dayToDate(from)) [from, to] = [to, from]
  return {
    after: from ? dayToDate(from).toISOString() : undefined,
    before: to ? dayToDate(to, 1).toISOString() : undefined,
  }
}

function queryString(f: Filters, sort: Sort, offset: number): string {
  const p = new URLSearchParams()
  for (const key of ['sender', 'recipients', 'subject', 'body', 'attachment'] as const) {
    if (f[key].trim()) p.set(key, f[key].trim())
  }
  const range = dateRange(f)
  if (range?.after) p.set('after', range.after)
  if (range?.before) p.set('before', range.before)
  if (f.hasAttachments) p.set('hasAttachments', 'true')
  p.set('sort', sort.key)
  p.set('order', sort.order)
  p.set('offset', String(offset))
  p.set('limit', String(PAGE_SIZE))
  return p.toString()
}

/** Render the server's highlight markers as <mark>. */
function Snippet({ text, markers }: { text: string; markers: [string, string] }) {
  const [start, end] = markers
  const parts: ReactNode[] = []
  let rest = text
  let i = 0
  while (rest) {
    const s = rest.indexOf(start)
    if (s < 0) {
      parts.push(rest)
      break
    }
    const e = rest.indexOf(end, s + 1)
    if (e < 0) {
      parts.push(rest.replaceAll(start, ''))
      break
    }
    parts.push(rest.slice(0, s), <mark key={i++}>{rest.slice(s + 1, e)}</mark>)
    rest = rest.slice(e + 1)
  }
  return <>{parts}</>
}

function AttachmentLine({ source, a, isHost, highlight }: {
  source: string
  a: FoundAttachment
  isHost: boolean
  highlight: boolean
}) {
  const [copied, setCopied] = useState(false)
  const copyText = isHost ? a.diskPath : a.diskName
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(copyText)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      /* clipboard unavailable (e.g. plain HTTP on a remote machine) */
    }
  }
  // One compact line: preview, name and size (one line, full name on hover), copy stored name, download.
  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75, px: 0.5, py: 0.25, borderRadius: 1,
               bgcolor: highlight ? 'action.selected' : undefined }}>
      <AttachmentThumbnail source={source} a={a} size={32} />
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <Typography variant="body2" noWrap title={a.filename} sx={{ lineHeight: 1.25 }}>{a.filename}</Typography>
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', lineHeight: 1.2 }}>
          {formatBytes(a.size)}{a.disposition === 'inline' ? ' · inline' : ''}
        </Typography>
      </Box>
      <Tooltip title={copied ? 'Copied' : `Stored as ${isHost ? a.diskPath : a.diskName}. Click to copy.`}>
        <IconButton size="small" onClick={() => void copy()} sx={{ flexShrink: 0 }}>
          <ContentCopyIcon sx={{ fontSize: 14 }} />
        </IconButton>
      </Tooltip>
      <Tooltip title="Download">
        <IconButton size="small" component="a" href={a.url} sx={{ flexShrink: 0 }}>
          <DownloadIcon fontSize="inherit" />
        </IconButton>
      </Tooltip>
    </Box>
  )
}

const SHOWN_ATTACHMENTS = 3

/**
 * An email's attachments for a results row. Real attachments come first (matches first when
 * filtering by attachment); inline images such as logos and tracking pixels, and anything past
 * the first three, stay behind a "more" button so rows stay short.
 */
function AttachmentList({ source, attachments, isHost, filtering }: {
  source: string
  attachments: FoundAttachment[]
  isHost: boolean
  filtering: boolean
}) {
  const [expanded, setExpanded] = useState(false)
  const files = attachments.filter(a => !isBodyPart(a.contentType))
  const ordered = [...files].sort((x, y) =>
    Number(filtering && y.matched) - Number(filtering && x.matched) ||
    Number(x.disposition === 'inline') - Number(y.disposition === 'inline'))
  const primary = ordered.filter(a => a.disposition !== 'inline' || (filtering && a.matched))
  const shown = expanded ? ordered : primary.slice(0, SHOWN_ATTACHMENTS)
  const hidden = ordered.length - shown.length
  const inlineHidden = expanded ? 0 : ordered.length - primary.length
  return (
    <Stack spacing={0.25}>
      {shown.map(a => (
        <AttachmentLine key={a.sha256 + a.filename} source={source} a={a} isHost={isHost} highlight={filtering && a.matched} />
      ))}
      {(hidden > 0 || expanded) && (
        <Link component="button" variant="caption" onClick={() => setExpanded(v => !v)} sx={{ alignSelf: 'flex-start', ml: 0.5 }}>
          {expanded ? 'Show fewer'
            : hidden === inlineHidden ? `${hidden} inline image${hidden === 1 ? '' : 's'}`
              : `+${hidden} more${inlineHidden ? ` (${inlineHidden} inline)` : ''}`}
        </Link>
      )}
    </Stack>
  )
}

export default function DetailsSearchPage() {
  const { sources, session } = useAppData()
  const [source, setSource] = useState(() => stored('detailsSource') ?? stored('source') ?? '')
  const [filters, setFilters] = useState<Filters>(EMPTY)
  const [sort, setSort] = useState<Sort>(DEFAULT_SORT)
  const [data, setData] = useState<DetailsSearchResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [open, setOpen] = useState<FoundMessage | null>(null)
  const [summary, setSummary] = useState<FoundMessage | null>(null)
  const latest = useRef(0)
  const isHost = session?.isHost ?? false

  useEffect(() => {
    if (sources.length && !sources.some(s => s.slug === source)) setSource(sources[0].slug)
  }, [sources, source])
  useEffect(() => { if (source) store('detailsSource', source) }, [source])

  const run = async (offset: number) => {
    const id = ++latest.current
    setLoading(true)
    try {
      const result = await getJson<DetailsSearchResult>(
        `/api/sources/${source}/details-search?${queryString(filters, sort, offset)}`)
      if (id !== latest.current) return
      setData(prev => (offset > 0 && prev ? { ...result, results: [...prev.results, ...result.results] } : result))
      setError(null)
    } catch (e) {
      if (id === latest.current) setError((e as Error).message)
    } finally {
      if (id === latest.current) setLoading(false)
    }
  }

  // Search as the user types (or right away after a sort click). Wait while a date field holds
  // text that is not a date yet.
  const datesReadable = dateRange(filters) !== null
  const sortChanged = useRef(false)
  useEffect(() => {
    if (!source || !datesReadable) return
    const delay = sortChanged.current ? 0 : DEBOUNCE_MS
    sortChanged.current = false
    const timer = window.setTimeout(() => void run(0), delay)
    return () => window.clearTimeout(timer)
  }, [filters, sort, source]) // eslint-disable-line react-hooks/exhaustive-deps -- run() reads the latest state

  const sortBy = (key: SortKey) => {
    sortChanged.current = true
    setSort(s => (s.key === key ? { key, order: s.order === 'asc' ? 'desc' : 'asc' } : { key, order: FIRST_ORDER[key] }))
  }
  const header = (key: SortKey, label: string, title: string, sx?: object) => (
    <TableCell sx={sx} sortDirection={sort.key === key ? sort.order : false}>
      <Tooltip title={title} placement="top-start">
        <TableSortLabel active={sort.key === key} direction={sort.key === key ? sort.order : FIRST_ORDER[key]}
                        onClick={() => sortBy(key)}>
          {label}
        </TableSortLabel>
      </Tooltip>
    </TableCell>
  )

  const set = <K extends keyof Filters>(key: K, value: Filters[K]) => setFilters(f => ({ ...f, [key]: value }))
  const text = (key: 'sender' | 'recipients' | 'subject' | 'body' | 'attachment', label: string, placeholder: string,
                helper?: string) => (
    <TextField size="small" fullWidth label={label} placeholder={placeholder} value={filters[key]}
               helperText={helper} onChange={e => set(key, e.target.value)} />
  )
  const filtered = JSON.stringify(filters) !== JSON.stringify(EMPTY)

  return (
    <Stack spacing={3}>
      <Card>
        <CardContent>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ mb: 2, alignItems: { sm: 'center' } }}>
            <Typography variant="h6" sx={{ flexGrow: 1 }}>Email details search</Typography>
            <Box sx={{ width: { sm: 320 } }}><SourcePicker sources={sources} value={source} onChange={setSource} /></Box>
          </Stack>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            Fill in any fields; every field you fill in must match. Text fields match any part of the value, ignoring case.
            Body search finds whole words (including other endings, so "invoice" finds "invoices") and "quoted phrases",
            in the email's own text without quoted replies or signatures.
          </Typography>
          <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', md: '1fr 1fr', lg: '1fr 1fr 1fr' } }}>
            {text('sender', 'From', 'name or address')}
            {text('recipients', 'To / Cc', 'name or address')}
            {text('subject', 'Subject', 'any part of the subject')}
            {text('body', 'Body', 'words or "a phrase"')}
            {text('attachment', 'Attachment', 'invoice.pdf  or  07c170a35f…jpg',
                  'Original file name, or the stored file name, path or hash')}
            <Stack direction="row" spacing={2} sx={{ alignItems: 'flex-start' }}>
              <DateField label="From date" value={filters.fromDate} onChange={v => set('fromDate', v)}
                         emptyHelper="Paste or type a date" />
              <DateField label="To date" value={filters.toDate} onChange={v => set('toDate', v)}
                         emptyHelper={filters.fromDate.trim() ? 'Empty: just the From date' : 'Optional'} />
            </Stack>
          </Box>
          <Stack direction="row" spacing={2} sx={{ mt: 2, alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
            <FormControlLabel label="Only emails with attachments"
                              control={<Checkbox checked={filters.hasAttachments} onChange={e => set('hasAttachments', e.target.checked)} />} />
            <Button startIcon={<ClearIcon />} disabled={!filtered} onClick={() => setFilters(EMPTY)}>Clear</Button>
          </Stack>
          {loading && <LinearProgress sx={{ mt: 2 }} />}
          {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}
        </CardContent>
      </Card>

      {data && data.results.length > 0 && (
        <ResultsQuestion source={source} emails={data.results} total={data.total} onOpen={setOpen} />
      )}

      {data && (
        <Card>
          <CardContent>
            <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
              {data.total === 0 ? 'No emails match.'
                : `${formatNumber(data.total)} email${data.total === 1 ? '' : 's'}${filtered ? ' match' : ''}` +
                  (data.total > data.results.length ? `, showing ${formatNumber(data.results.length)}.` : '.')}
            </Typography>
            {data.results.length > 0 && (
              <Box sx={{ overflow: 'auto' }}>
                <Table size="small" sx={{ minWidth: 1100 }}>
                  <TableHead>
                    <TableRow>
                      <TableCell padding="checkbox" />
                      <TableCell align="right" sx={{ width: 48 }}>#</TableCell>
                      {header('date', 'Date', 'Sort by date')}
                      {header('from', 'From', 'Sort by sender')}
                      {header('to', 'To', 'Sort by recipients')}
                      {header('subject', 'Subject', 'Sort by subject')}
                      {header('attachments', 'Attachments', 'Sort by number of attachments', { width: 300 })}
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {data.results.map((m, i) => (
                      <TableRow key={`${m.threadId}|${m.messageKey}`} hover sx={{ verticalAlign: 'top' }}>
                        <TableCell padding="checkbox">
                          <Tooltip title="Summarize this email">
                            <IconButton size="small" color="primary" onClick={() => setSummary(m)}>
                              <AutoAwesomeIcon fontSize="small" />
                            </IconButton>
                          </Tooltip>
                        </TableCell>
                        <TableCell align="right" sx={{ color: 'text.secondary' }}>{i + 1}</TableCell>
                        <TableCell sx={{ whiteSpace: 'nowrap' }}>{formatDate(m.date)}</TableCell>
                        <TableCell sx={{ overflowWrap: 'anywhere', minWidth: 150, maxWidth: 240 }}>{m.from}</TableCell>
                        <TableCell sx={{ overflowWrap: 'anywhere', minWidth: 150, maxWidth: 240 }}>
                          <Typography variant="body2" sx={{ display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical',
                                                            overflow: 'hidden' }} title={m.to}>{m.to}</Typography>
                        </TableCell>
                        <TableCell sx={{ minWidth: 240 }}>
                          <Link component="button" variant="body2" onClick={() => setOpen(m)} sx={{ textAlign: 'left', fontWeight: 600 }}>
                            {m.subject || '(no subject)'}
                          </Link>
                          {m.snippet && (
                            <Typography variant="body2" color="text.secondary" sx={{ mt: 0.25, '& mark': { px: 0.25, borderRadius: 0.5 } }}>
                              <Snippet text={m.snippet} markers={data.snippetMarkers} />
                            </Typography>
                          )}
                        </TableCell>
                        <TableCell sx={{ width: 300, minWidth: 260 }}>
                          <AttachmentList source={source} attachments={m.attachments} isHost={isHost}
                                          filtering={!!filters.attachment.trim()} />
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </Box>
            )}
            {data.results.length < data.total && (
              <Box sx={{ textAlign: 'center', mt: 2 }}>
                <Button variant="outlined" disabled={loading} onClick={() => void run(data.results.length)}>Load more</Button>
              </Box>
            )}
          </CardContent>
        </Card>
      )}

      <ThreadDialog source={source} threadId={open?.threadId ?? null} messageKey={open?.messageKey} onClose={() => setOpen(null)} />
      <SummaryDialog source={source} email={summary} onClose={() => setSummary(null)}
                     onOpen={() => { setOpen(summary); setSummary(null) }} />
    </Stack>
  )
}
