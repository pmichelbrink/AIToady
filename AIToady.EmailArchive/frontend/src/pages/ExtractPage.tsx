import { useCallback, useEffect, useRef, useState } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Checkbox from '@mui/material/Checkbox'
import Dialog from '@mui/material/Dialog'
import DialogActions from '@mui/material/DialogActions'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import Stack from '@mui/material/Stack'
import Table from '@mui/material/Table'
import TableBody from '@mui/material/TableBody'
import TableCell from '@mui/material/TableCell'
import TableHead from '@mui/material/TableHead'
import TableRow from '@mui/material/TableRow'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import IconButton from '@mui/material/IconButton'
import InputAdornment from '@mui/material/InputAdornment'
import Link from '@mui/material/Link'
import Tooltip from '@mui/material/Tooltip'
import AddIcon from '@mui/icons-material/Add'
import ContentCopyIcon from '@mui/icons-material/ContentCopy'
import FolderOpenIcon from '@mui/icons-material/FolderOpenOutlined'
import PlayArrowIcon from '@mui/icons-material/PlayArrow'
import SearchIcon from '@mui/icons-material/Search'
import { getJson, postJson } from '../api'
import { useAppData } from '../AppData'
import BrowseDialog from '../components/BrowseDialog'
import SkipSendersCard from '../components/SkipSendersCard'
import JobPanel, { useJob, type StatSpec } from '../components/JobPanel'
import { SourcePicker } from '../components/Pickers'
import { formatBytes, formatDate, formatNumber, store, stored } from '../format'
import type { ArchiveRun, SourceSummary } from '../types'

interface FoundFile {
  path: string
  size: number
  kind: string
}

const STATS: StatSpec[] = [
  { key: 'archivesDone', label: 'Archives', total: 'archivesTotal' },
  { key: 'bytesDone', label: 'Read', format: 'bytes', total: 'bytesTotal' },
  { key: 'messagesRead', label: 'Messages read' },
  { key: 'messagesNew', label: 'New messages' },
  { key: 'duplicates', label: 'Already extracted' },
  { key: 'skippedSenders', label: 'Skipped senders' },
  { key: 'threadsCreated', label: 'New conversations' },
  { key: 'threadsUpdated', label: 'Updated conversations' },
  { key: 'threadsMerged', label: 'Merged conversations' },
  { key: 'attachmentsSaved', label: 'Attachments saved' },
  { key: 'attachmentBytes', label: 'Attachment data', format: 'bytes' },
  { key: 'signaturesFound', label: 'Signatures removed' },
  { key: 'errors', label: 'Errors' },
]

/** The source's folder on the host, as a link that opens it in File Explorer. */
function FolderLink({ source }: { source: SourceSummary }) {
  const [message, setMessage] = useState<string | null>(null)
  const open = async () => {
    try {
      await postJson(`/api/sources/${source.slug}/open-folder`, {})
      setMessage(null)
    } catch (e) {
      setMessage((e as Error).message)
    }
  }
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(source.path)
      setMessage('Path copied.')
    } catch {
      setMessage('Copy failed: select the path and copy it manually.')
    }
  }
  return (
    <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
      <FolderOpenIcon fontSize="small" color="primary" />
      <Tooltip title="Open in File Explorer">
        <Link component="button" variant="body2" onClick={() => void open()} sx={{ wordBreak: 'break-all', textAlign: 'left' }}>
          {source.path}
        </Link>
      </Tooltip>
      <Tooltip title="Copy path">
        <IconButton size="small" onClick={() => void copy()}><ContentCopyIcon fontSize="inherit" /></IconButton>
      </Tooltip>
      {message && <Typography variant="caption" color="text.secondary">{message}</Typography>}
    </Stack>
  )
}

function NewSourceDialog({ open, onClose, onCreated }: {
  open: boolean
  onClose: () => void
  onCreated: (s: SourceSummary) => void
}) {
  const [name, setName] = useState('')
  const [error, setError] = useState<string | null>(null)
  const create = async () => {
    try {
      onCreated(await postJson<SourceSummary>('/api/sources', { name }))
      setName('')
      setError(null)
    } catch (e) {
      setError((e as Error).message)
    }
  }
  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="xs">
      <DialogTitle>New email source</DialogTitle>
      <DialogContent>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          A source is one collection of extracted email, for example a mailbox or a person. Each has its own vector index.
        </Typography>
        <TextField autoFocus fullWidth label="Name" value={name} onChange={e => setName(e.target.value)}
                   onKeyDown={e => { if (e.key === 'Enter' && name.trim()) void create() }} />
        {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" disabled={!name.trim()} onClick={() => void create()}>Create</Button>
      </DialogActions>
    </Dialog>
  )
}

export default function ExtractPage() {
  const { sources, refreshSources } = useAppData()
  const { job, log } = useJob()
  const [source, setSource] = useState(() => stored('extractSource') ?? '')
  const [path, setPath] = useState(() => stored('archivePath') ?? '')
  const [files, setFiles] = useState<FoundFile[] | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [browsing, setBrowsing] = useState(false)
  const [history, setHistory] = useState<ArchiveRun[]>([])
  const lastStatus = useRef<string | undefined>(undefined)
  const running = job?.status === 'running'

  useEffect(() => {
    if (sources.length && !sources.some(s => s.slug === source)) setSource(sources[0].slug)
  }, [sources, source])
  useEffect(() => { if (source) store('extractSource', source) }, [source])

  const loadHistory = useCallback(async () => {
    if (!source) return
    try {
      setHistory(await getJson<ArchiveRun[]>(`/api/sources/${source}/archives`))
    } catch {
      setHistory([])
    }
  }, [source])
  useEffect(() => { void loadHistory() }, [loadHistory])

  // Refresh counts and history whenever an extraction finishes.
  useEffect(() => {
    if (job?.kind === 'extract' && lastStatus.current === 'running' && job.status !== 'running') {
      void refreshSources()
      void loadHistory()
    }
    lastStatus.current = job?.status
  }, [job?.status, job?.kind, refreshSources, loadHistory])

  const scan = async (target: string = path) => {
    setError(null)
    try {
      const result = await postJson<{ files: FoundFile[] }>('/api/scan', { path: target })
      setFiles(result.files)
      setSelected(new Set(result.files.map(f => f.path)))
      store('archivePath', target)
      if (!result.files.length) setError('No .mbox or .eml files found there.')
    } catch (e) {
      setFiles(null)
      setError((e as Error).message)
    }
  }

  const start = async () => {
    setError(null)
    try {
      await postJson('/api/extract', { source, paths: [...selected] })
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const toggle = (p: string) => setSelected(prev => {
    const next = new Set(prev)
    if (next.has(p)) next.delete(p)
    else next.add(p)
    return next
  })
  const selectedBytes = files?.filter(f => selected.has(f.path)).reduce((n, f) => n + f.size, 0) ?? 0
  const current = sources.find(s => s.slug === source)

  return (
    <Stack spacing={3}>
      <Card>
        <CardContent>
          <Typography variant="h6" sx={{ mb: 2 }}>Extract archives</Typography>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} sx={{ mb: 2 }}>
            <Box sx={{ flexGrow: 1, maxWidth: { sm: 420 } }}>
              <SourcePicker sources={sources} value={source} onChange={setSource} label="Extract into" />
            </Box>
            <Button startIcon={<AddIcon />} onClick={() => setCreating(true)}>New source</Button>
          </Stack>
          {current && (
            <Box sx={{ mb: 2 }}>
              <Typography variant="body2" color="text.secondary">
                {formatNumber(current.messages)} messages in {formatNumber(current.threads)} conversations.
                Messages that were already extracted are skipped; new replies are added to their existing conversation.
              </Typography>
              <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mt: 0.5 }}>
                <Typography variant="body2" color="text.secondary">Extracted to:</Typography>
                <FolderLink source={current} />
              </Stack>
            </Box>
          )}
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
            <TextField fullWidth size="small" label="Archive file or folder on this machine"
                       placeholder="C:\Users\me\Downloads\Takeout\Mail" value={path}
                       onChange={e => setPath(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') void scan() }}
                       slotProps={{ input: { endAdornment: (
                         <InputAdornment position="end">
                           <Button size="small" onClick={() => setBrowsing(true)}>Browse</Button>
                         </InputAdornment>
                       ) } }} />
            <Button variant="outlined" startIcon={<SearchIcon />} disabled={!path.trim()} onClick={() => void scan()}
                    sx={{ whiteSpace: 'nowrap', flexShrink: 0 }}>Find archives</Button>
          </Stack>
          {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}
          {files && files.length > 0 && (
            <>
              <Box sx={{ maxHeight: 280, overflow: 'auto', mt: 2, border: 1, borderColor: 'divider', borderRadius: 2 }}>
                <Table size="small" stickyHeader>
                  <TableHead>
                    <TableRow>
                      <TableCell padding="checkbox">
                        <Checkbox checked={selected.size === files.length} indeterminate={selected.size > 0 && selected.size < files.length}
                                  onChange={e => setSelected(e.target.checked ? new Set(files.map(f => f.path)) : new Set())} />
                      </TableCell>
                      <TableCell>File</TableCell>
                      <TableCell>Type</TableCell>
                      <TableCell align="right">Size</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {files.map(f => (
                      <TableRow key={f.path} hover onClick={() => toggle(f.path)} sx={{ cursor: 'pointer' }}>
                        <TableCell padding="checkbox"><Checkbox checked={selected.has(f.path)} /></TableCell>
                        <TableCell sx={{ wordBreak: 'break-all' }}>{f.path}</TableCell>
                        <TableCell>{f.kind}</TableCell>
                        <TableCell align="right">{formatBytes(f.size)}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </Box>
              <Stack direction="row" spacing={2} sx={{ mt: 2, alignItems: 'center' }}>
                <Button variant="contained" startIcon={<PlayArrowIcon />} disabled={running || !source || selected.size === 0}
                        onClick={() => void start()}>
                  Extract {selected.size} file{selected.size === 1 ? '' : 's'} ({formatBytes(selectedBytes)})
                </Button>
                {running && <Typography variant="body2" color="text.secondary">Wait for the current job to finish.</Typography>}
              </Stack>
            </>
          )}
        </CardContent>
      </Card>

      {job?.kind === 'extract' && job.status === 'completed' && (() => {
        const target = sources.find(s => s.slug === job.source)
        return target && (
          <Alert severity="success">
            Extraction into "{target.name}" finished. The conversation files and attachments are in:
            <Box sx={{ mt: 0.5 }}><FolderLink source={target} /></Box>
          </Alert>
        )
      })()}

      <JobPanel job={job} log={log} kind="extract" title="Extraction progress" stats={STATS} />

      {source && <SkipSendersCard source={source} job={job} log={log} onRemoved={() => { void refreshSources() }} />}

      {history.length > 0 && (
        <Card>
          <CardContent>
            <Typography variant="h6" sx={{ mb: 1 }}>Extraction history</Typography>
            <Box sx={{ overflow: 'auto' }}>
              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell>Archive</TableCell>
                    <TableCell>Finished</TableCell>
                    <TableCell>Status</TableCell>
                    <TableCell align="right">Messages</TableCell>
                    <TableCell align="right">New</TableCell>
                    <TableCell align="right">Duplicates</TableCell>
                    <TableCell align="right">Skipped</TableCell>
                    <TableCell align="right">Errors</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {history.map(h => (
                    <TableRow key={h.id}>
                      <TableCell sx={{ wordBreak: 'break-all' }}>{h.path}</TableCell>
                      <TableCell>{formatDate(h.finished)}</TableCell>
                      <TableCell>{h.status}</TableCell>
                      <TableCell align="right">{formatNumber(h.messages)}</TableCell>
                      <TableCell align="right">{formatNumber(h.new_messages)}</TableCell>
                      <TableCell align="right">{formatNumber(h.duplicates)}</TableCell>
                      <TableCell align="right">{formatNumber(h.skipped ?? 0)}</TableCell>
                      <TableCell align="right">{formatNumber(h.errors)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Box>
          </CardContent>
        </Card>
      )}

      <BrowseDialog open={browsing} initialPath={path} onClose={() => setBrowsing(false)}
                    onSelect={p => { setPath(p); void scan(p) }} />

      <NewSourceDialog open={creating} onClose={() => setCreating(false)}
                       onCreated={s => { setCreating(false); setSource(s.slug); void refreshSources() }} />
    </Stack>
  )
}
