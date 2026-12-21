import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Checkbox from '@mui/material/Checkbox'
import Chip from '@mui/material/Chip'
import IconButton from '@mui/material/IconButton'
import InputAdornment from '@mui/material/InputAdornment'
import LinearProgress from '@mui/material/LinearProgress'
import Stack from '@mui/material/Stack'
import Table from '@mui/material/Table'
import TableBody from '@mui/material/TableBody'
import TableCell from '@mui/material/TableCell'
import TableHead from '@mui/material/TableHead'
import TableRow from '@mui/material/TableRow'
import TextField from '@mui/material/TextField'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import AddIcon from '@mui/icons-material/Add'
import BlockIcon from '@mui/icons-material/BlockOutlined'
import DeleteIcon from '@mui/icons-material/DeleteOutline'
import SearchIcon from '@mui/icons-material/Search'
import Dialog from '@mui/material/Dialog'
import DialogActions from '@mui/material/DialogActions'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import DeleteSweepIcon from '@mui/icons-material/DeleteSweepOutlined'
import { getJson, postJson } from '../api'
import { formatDate, formatNumber } from '../format'
import type { JobSnapshot, LogEntry } from '../types'

export interface SkipSenderItem {
  pattern: string
  kind: 'address' | 'domain'
  messages: number
  lastDate: string | null
  reasons: string[]
  name: string
  addresses: string[]
  subjects: string[]
  enabled: boolean
  manual: boolean
  suggested: boolean
}

const ADDRESS = /^[^@\s]+@[^@\s]+\.[^@\s]+$/
const DOMAIN = /^([a-z0-9-]+\.)+[a-z]{2,}$/i

async function save(source: string, items: SkipSenderItem[]): Promise<void> {
  const response = await fetch(`/api/sources/${source}/skip-senders`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rules: items.map(i => ({ pattern: i.pattern, enabled: i.enabled, manual: i.manual })) }),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail ?? `${response.status} ${response.statusText}`)
  }
}

interface RemovePreview {
  messages: number
  threads: number
  threadsDeleted: number
}

/** Host-only: choose senders whose emails are left out when extracting into a source. */
export default function SkipSendersCard({ source, job, log, onRemoved }: {
  source: string
  job: JobSnapshot | null
  log: LogEntry[]
  onRemoved: () => void
}) {
  const [items, setItems] = useState<SkipSenderItem[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [status, setStatus] = useState<string | null>(null)
  const [filter, setFilter] = useState('')
  const [adding, setAdding] = useState('')
  const [preview, setPreview] = useState<RemovePreview | null>(null)
  const [checking, setChecking] = useState(false)
  const timer = useRef<number | undefined>(undefined)
  const removeJob = job?.kind === 'remove' && job.source === source ? job : null
  const lastRemoveStatus = useRef<string | undefined>(undefined)

  const load = useCallback(async () => {
    setItems(null)
    setError(null)
    try {
      setItems((await getJson<{ items: SkipSenderItem[] }>(`/api/sources/${source}/skip-senders`)).items)
    } catch (e) {
      setError((e as Error).message)
    }
  }, [source])
  useEffect(() => { if (source) void load() }, [source, load])

  // Save shortly after each change.
  const update = (next: SkipSenderItem[]) => {
    setItems(next)
    setStatus('Saving…')
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(async () => {
      try {
        await save(source, next)
        setStatus('Saved')
        setError(null)
      } catch (e) {
        setStatus(null)
        setError((e as Error).message)
      }
    }, 400)
  }
  useEffect(() => () => window.clearTimeout(timer.current), [])

  // Reload counts once a removal finishes.
  useEffect(() => {
    if (lastRemoveStatus.current === 'running' && removeJob && removeJob.status !== 'running') {
      void load()
      onRemoved()
    }
    lastRemoveStatus.current = removeJob?.status
  }, [removeJob, load, onRemoved])

  // Save any pending change first so the server counts exactly what is checked.
  const askRemove = async () => {
    if (!items) return
    setChecking(true)
    setError(null)
    try {
      window.clearTimeout(timer.current)
      await save(source, items)
      setStatus('Saved')
      setPreview(await getJson<RemovePreview>(`/api/sources/${source}/skip-senders/remove`))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setChecking(false)
    }
  }

  const remove = async () => {
    setPreview(null)
    try {
      await postJson(`/api/sources/${source}/skip-senders/remove`, {})
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const visible = useMemo(() => {
    const f = filter.trim().toLowerCase()
    if (!items) return []
    return f ? items.filter(i => [i.pattern, i.name, ...i.addresses, ...i.subjects].some(t => t.toLowerCase().includes(f))) : items
  }, [items, filter])

  const setEnabled = (patterns: Set<string>, enabled: boolean) =>
    items && update(items.map(i => (patterns.has(i.pattern) ? { ...i, enabled } : i)))

  const addRule = () => {
    const value = adding.trim().toLowerCase().replace(/^@/, '')
    if (!items || !value) return
    if (!ADDRESS.test(value) && !DOMAIN.test(value)) {
      setError(`"${adding}" is not an email address or domain.`)
      return
    }
    if (items.some(i => i.pattern === value)) {
      update(items.map(i => (i.pattern === value ? { ...i, enabled: true } : i)))
    } else {
      update([{ pattern: value, kind: ADDRESS.test(value) ? 'address' : 'domain', messages: 0, lastDate: null, reasons: [],
                name: '', addresses: [], subjects: [], enabled: true, manual: true, suggested: false }, ...items])
    }
    setAdding('')
    setError(null)
  }

  const checked = items?.filter(i => i.enabled) ?? []
  const checkedEmails = checked.reduce((n, i) => n + i.messages, 0)
  const allVisibleChecked = visible.length > 0 && visible.every(i => i.enabled)

  return (
    <Card>
      <CardContent>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1 }}>
          <BlockIcon color="primary" />
          <Typography variant="h6" sx={{ flexGrow: 1 }}>Senders to skip</Typography>
          {status && <Typography variant="caption" color="text.secondary">{status}</Typography>}
        </Stack>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          Emails from checked senders are left out when extracting into this source. The list suggests senders found in the
          emails already extracted: ones you never wrote to that send bulk mail, use automated addresses (noreply,
          notification…), or are social networks. Nothing is skipped until you check it. Emails already extracted stay
          unless you remove them with the button below. If you uncheck a sender later, extracting the same archive again
          picks up its emails.
        </Typography>

        <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} sx={{ mb: 1.5 }}>
          <TextField size="small" placeholder="Filter the list" value={filter} onChange={e => setFilter(e.target.value)}
                     sx={{ flex: 1 }}
                     slotProps={{ input: { startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment> } }} />
          <Stack direction="row" spacing={1} sx={{ flex: 1 }}>
            <TextField size="small" fullWidth placeholder="Add an address or domain, e.g. facebookmail.com" value={adding}
                       onChange={e => setAdding(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') addRule() }} />
            <Button variant="outlined" startIcon={<AddIcon />} disabled={!adding.trim() || !items} onClick={addRule}
                    sx={{ flexShrink: 0 }}>Skip</Button>
          </Stack>
        </Stack>

        {error && <Alert severity="error" sx={{ mb: 1.5 }}>{error}</Alert>}
        {!items && !error && (
          <Box sx={{ py: 2 }}>
            <Typography variant="body2" color="text.secondary">Looking for notification and newsletter senders…</Typography>
            <LinearProgress sx={{ mt: 1 }} />
          </Box>
        )}

        {items && (
          <>
            <Stack direction="row" spacing={2} sx={{ mb: 1, alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
              <Typography variant="body2" sx={{ flexGrow: 1 }}>
                {items.length === 0 ? 'No suggestions: extract some email first, or add senders by hand.'
                  : `${formatNumber(checked.length)} of ${formatNumber(items.length)} checked` +
                    (checked.length ? ` · ${formatNumber(checkedEmails)} emails from them are already in this source` : '')}
              </Typography>
              <Button variant="outlined" color="error" size="small" startIcon={<DeleteSweepIcon />}
                      disabled={checkedEmails === 0 || checking || job?.status === 'running'}
                      onClick={() => void askRemove()}>
                Remove {formatNumber(checkedEmails)} extracted emails
              </Button>
            </Stack>
            {removeJob?.status === 'running' && (
              <Box sx={{ mb: 1.5 }}>
                <LinearProgress variant="determinate" value={removeJob.progress * 100} />
                <Typography variant="caption" color="text.secondary">
                  Removing… {formatNumber(removeJob.stats.messagesRemoved ?? 0)} emails removed so far
                </Typography>
              </Box>
            )}
            {removeJob && removeJob.status !== 'running' && (
              <Alert severity={removeJob.status === 'completed' ? 'success' : 'warning'} sx={{ mb: 1.5 }}>
                {removeJob.status === 'completed'
                  ? (log.filter(e => e.message.startsWith('Removed') || e.message.startsWith('No senders') ||
                                     e.message.startsWith('Updated conversations')).map(e => e.message).join(' ') ||
                     'Removal finished.')
                  : `Removal ${removeJob.status}${removeJob.error ? `: ${removeJob.error}` : ''}. ` +
                    `${formatNumber(removeJob.stats.messagesRemoved ?? 0)} emails were removed before it stopped.`}
              </Alert>
            )}
            {items.length > 0 && (
              <Box sx={{ maxHeight: 460, overflow: 'auto', border: 1, borderColor: 'divider', borderRadius: 2 }}>
                <Table size="small" stickyHeader>
                  <TableHead>
                    <TableRow>
                      <TableCell padding="checkbox">
                        <Tooltip title={allVisibleChecked ? 'Uncheck all shown' : 'Check all shown'}>
                          <Checkbox checked={allVisibleChecked}
                                    indeterminate={!allVisibleChecked && visible.some(i => i.enabled)}
                                    onChange={e => setEnabled(new Set(visible.map(i => i.pattern)), e.target.checked)} />
                        </Tooltip>
                      </TableCell>
                      <TableCell>Sender</TableCell>
                      <TableCell align="right">Emails</TableCell>
                      <TableCell>Last</TableCell>
                      <TableCell>Why</TableCell>
                      <TableCell>Examples</TableCell>
                      <TableCell padding="checkbox" />
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {visible.map(i => (
                      <TableRow key={i.pattern} hover sx={{ verticalAlign: 'top' }}>
                        <TableCell padding="checkbox">
                          <Checkbox checked={i.enabled} onChange={e => setEnabled(new Set([i.pattern]), e.target.checked)} />
                        </TableCell>
                        <TableCell sx={{ minWidth: 220, overflowWrap: 'anywhere' }}>
                          <Typography variant="body2" sx={{ fontWeight: 600 }}>
                            {i.kind === 'domain' ? `Anyone @ ${i.pattern}` : i.pattern}
                          </Typography>
                          {(i.name || i.addresses.length > 1) && (
                            <Tooltip title={i.addresses.length > 1 ? i.addresses.join(', ') : ''}>
                              <Typography variant="caption" color="text.secondary">
                                {[i.name, i.addresses.length > 1 ? `${i.addresses.length} addresses` : ''].filter(Boolean).join(' · ')}
                              </Typography>
                            </Tooltip>
                          )}
                        </TableCell>
                        <TableCell align="right">{formatNumber(i.messages)}</TableCell>
                        <TableCell sx={{ whiteSpace: 'nowrap' }}>{formatDate(i.lastDate, false)}</TableCell>
                        <TableCell sx={{ minWidth: 150 }}>
                          <Stack direction="row" sx={{ flexWrap: 'wrap', gap: 0.5 }}>
                            {i.manual && <Chip size="small" label="added by you" color="primary" variant="outlined" />}
                            {i.reasons.map(r => <Chip key={r} size="small" label={r} variant="outlined" />)}
                          </Stack>
                        </TableCell>
                        <TableCell sx={{ minWidth: 220, maxWidth: 360 }}>
                          {i.subjects.slice(0, 2).map(s => (
                            <Typography key={s} variant="caption" color="text.secondary" noWrap title={s} sx={{ display: 'block' }}>
                              {s}
                            </Typography>
                          ))}
                        </TableCell>
                        <TableCell padding="checkbox">
                          {i.manual && (
                            <Tooltip title="Remove">
                              <IconButton size="small" onClick={() => update(items.filter(x => x.pattern !== i.pattern))}>
                                <DeleteIcon fontSize="small" />
                              </IconButton>
                            </Tooltip>
                          )}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </Box>
            )}
          </>
        )}
      </CardContent>

      <Dialog open={preview != null} onClose={() => setPreview(null)} maxWidth="xs" fullWidth>
        <DialogTitle>Remove extracted emails?</DialogTitle>
        <DialogContent>
          {preview && (preview.messages === 0 ? (
            <Typography>No extracted emails are from the checked senders.</Typography>
          ) : (
            <>
              <Typography sx={{ mb: 1.5 }}>
                {formatNumber(preview.messages)} emails from the checked senders will be removed from this source.
                {preview.threadsDeleted > 0 && ` ${formatNumber(preview.threadsDeleted)} conversations that only contain those emails will be deleted.`}
                {preview.threads > preview.threadsDeleted &&
                  ` ${formatNumber(preview.threads - preview.threadsDeleted)} other conversations keep their remaining emails.`}
              </Typography>
              <Typography variant="body2" color="text.secondary">
                Attachments no other email uses are deleted too. Your archive files are not touched, so unchecking a sender
                and extracting again brings its emails back. Changed conversations need indexing again.
              </Typography>
            </>
          ))}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setPreview(null)}>Cancel</Button>
          {preview && preview.messages > 0 && (
            <Button color="error" variant="contained" onClick={() => void remove()}>
              Remove {formatNumber(preview.messages)} emails
            </Button>
          )}
        </DialogActions>
      </Dialog>
    </Card>
  )
}
