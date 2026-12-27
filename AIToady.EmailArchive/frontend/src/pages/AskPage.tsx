import { useEffect, useMemo, useRef, useState } from 'react'
import Alert from '@mui/material/Alert'
import Avatar from '@mui/material/Avatar'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Chip from '@mui/material/Chip'
import Divider from '@mui/material/Divider'
import IconButton from '@mui/material/IconButton'
import LinearProgress from '@mui/material/LinearProgress'
import List from '@mui/material/List'
import ListItemButton from '@mui/material/ListItemButton'
import Paper from '@mui/material/Paper'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import AddCommentIcon from '@mui/icons-material/AddCommentOutlined'
import AttachFileIcon from '@mui/icons-material/AttachFile'
import FilterAltIcon from '@mui/icons-material/FilterAltOutlined'
import RefreshIcon from '@mui/icons-material/Refresh'
import SendIcon from '@mui/icons-material/Send'
import StopIcon from '@mui/icons-material/Stop'
import { streamQuery } from '../api'
import { useAppData } from '../AppData'
import AnswerMarkdown from '../components/AnswerMarkdown'
import { ModelPicker, SourcePicker } from '../components/Pickers'
import ThreadDialog from '../components/ThreadDialog'
import { formatBytes, formatDate, formatNumber, store, stored } from '../format'
import type { SourceRef } from '../types'

interface Turn {
  id: number
  source: string
  question: string
  answer: string
  sources: SourceRef[]
  status: 'searching' | 'thinking' | 'answering' | 'done' | 'error' | 'stopped'
  error?: string
  filter?: { description: string; total: number | null; dropped: string | null }
  progress?: { message: string; step: number; steps: number }
  notice?: string
}

const SHOWN_SOURCES = 12

/** Which exact filter the server applied, so the user can see what the count covers. */
function FilterNote({ filter }: { filter: NonNullable<Turn['filter']> }) {
  const applied = filter.description && filter.total != null
  return (
    <Stack direction="row" spacing={1} sx={{ mb: 1.5, alignItems: 'center', flexWrap: 'wrap', rowGap: 0.5 }}>
      <FilterAltIcon fontSize="small" color="action" />
      {applied && (
        <Typography variant="caption" color="text.secondary">
          {formatNumber(filter.total!)} email{filter.total === 1 ? '' : 's'} {filter.description} (exact count)
        </Typography>
      )}
      {filter.dropped && (
        <Typography variant="caption" color="text.secondary">
          No emails {filter.dropped}, so {applied ? 'that part was ignored' : 'all emails were searched'}.
        </Typography>
      )}
    </Stack>
  )
}

const EXAMPLES = [
  'When did we last talk about the contract renewal?',
  'Summarize what was decided about the budget.',
  'Which emails have invoices attached?',
]

function SourceList({ sources, onOpen }: { sources: SourceRef[]; onOpen: (s: SourceRef) => void }) {
  const [all, setAll] = useState(false)
  if (!sources.length) return null
  const shown = all ? sources : sources.slice(0, SHOWN_SOURCES)
  return (
    <Box sx={{ mt: 2 }}>
      <Typography variant="caption" color="text.secondary">
        Sources{sources.length > SHOWN_SOURCES ? ` (${formatNumber(sources.length)} emails read)` : ''}
      </Typography>
      <List dense disablePadding>
        {shown.map(s => (
          <ListItemButton key={s.n} onClick={() => onOpen(s)} sx={{ borderRadius: 2, alignItems: 'flex-start', gap: 1.5 }}>
            <Avatar sx={{ width: 26, height: 26, fontSize: 13, bgcolor: 'primary.main', mt: 0.25 }}>{s.n}</Avatar>
            <Box sx={{ minWidth: 0, flexGrow: 1 }}>
              <Typography variant="body2" sx={{ fontWeight: 600 }} noWrap>{s.subject}</Typography>
              <Typography variant="caption" color="text.secondary">
                {s.from}{s.date ? ` · ${formatDate(s.date)}` : ''}
              </Typography>
              {s.attachments.length > 0 && (
                <Stack direction="row" spacing={0.5} sx={{ mt: 0.5, flexWrap: 'wrap', rowGap: 0.5 }}>
                  {s.attachments.map(a => (
                    <Chip key={a.url} size="small" variant="outlined" icon={<AttachFileIcon />} component="a" clickable
                          href={a.url} onClick={e => e.stopPropagation()}
                          label={`${a.filename} (${formatBytes(a.size)})`} />
                  ))}
                </Stack>
              )}
            </Box>
          </ListItemButton>
        ))}
      </List>
      {sources.length > SHOWN_SOURCES && (
        <Button size="small" onClick={() => setAll(!all)}>
          {all ? 'Show fewer' : `Show all ${formatNumber(sources.length)}`}
        </Button>
      )}
    </Box>
  )
}

function Answer({ turn, onOpen }: { turn: Turn; onOpen: (s: SourceRef) => void }) {
  const find = (n: number) => turn.sources.find(s => s.n === n)
  const waiting = turn.status === 'searching' || turn.status === 'thinking'
  return (
    <Paper variant="outlined" sx={{ p: 2, borderRadius: 3, maxWidth: '100%' }}>
      {turn.filter && <FilterNote filter={turn.filter} />}
      {waiting && (
        <Box sx={{ mb: 1 }}>
          <Typography variant="body2" color="text.secondary">
            {turn.progress ? `${turn.progress.message}${turn.progress.steps > 1 ? ` (step ${turn.progress.step} of ${turn.progress.steps})` : ''}…`
              : turn.status === 'searching' ? 'Searching your emails…' : `Thinking about ${turn.sources.length} emails…`}
          </Typography>
          <LinearProgress sx={{ mt: 1, borderRadius: 2 }}
                          variant={turn.progress && turn.progress.steps > 1 ? 'determinate' : 'indeterminate'}
                          value={turn.progress ? ((turn.progress.step - 1) / turn.progress.steps) * 100 : 0} />
        </Box>
      )}
      {turn.notice && <Alert severity="warning" sx={{ mb: 1.5 }}>{turn.notice}</Alert>}
      {turn.answer && (
        <AnswerMarkdown text={turn.answer}
                        onCite={n => { const s = find(n); if (s) onOpen(s) }}
                        citeTitle={n => { const s = find(n); return s ? `${s.subject} · ${s.from}` : undefined }} />
      )}
      {turn.status === 'stopped' && <Typography variant="caption" color="text.secondary">Stopped.</Typography>}
      {turn.error && <Alert severity="error" sx={{ mt: 1 }}>{turn.error}</Alert>}
      <SourceList sources={turn.sources} onOpen={onOpen} />
    </Paper>
  )
}

export default function AskPage() {
  const { sources, models, refreshModels, refreshSources, session } = useAppData()
  const chatModels = useMemo(() => models?.models.filter(m => m.kind === 'chat') ?? [], [models])
  const [source, setSource] = useState(() => stored('source') ?? '')
  const [model, setModel] = useState(() => stored('chatModel') ?? '')
  const [turns, setTurns] = useState<Turn[]>([])
  const [question, setQuestion] = useState('')
  const [open, setOpen] = useState<{ source: string; ref: SourceRef } | null>(null)
  const abort = useRef<AbortController | null>(null)
  const scroller = useRef<HTMLDivElement>(null)
  const busy = turns.some(t => ['searching', 'thinking', 'answering'].includes(t.status))

  // Fall back to sensible defaults once the lists arrive.
  useEffect(() => {
    if (sources.length && !sources.some(s => s.slug === source)) setSource(sources[0].slug)
  }, [sources, source])
  useEffect(() => {
    if (chatModels.length && !chatModels.some(m => m.id === model)) {
      setModel(chatModels.find(m => m.id === session?.defaultChatModel)?.id ?? chatModels[0].id)
    }
  }, [chatModels, model, session])
  useEffect(() => { if (source) store('source', source) }, [source])
  useEffect(() => { if (model) store('chatModel', model) }, [model])
  useEffect(() => { scroller.current?.scrollTo({ top: scroller.current.scrollHeight }) }, [turns])

  const current = sources.find(s => s.slug === source)
  const unavailable = models?.providers.filter(p => !p.available) ?? []

  const update = (id: number, change: Partial<Turn> | ((t: Turn) => Partial<Turn>)) =>
    setTurns(prev => prev.map(t => (t.id === id ? { ...t, ...(typeof change === 'function' ? change(t) : change) } : t)))

  const ask = async (text: string) => {
    const q = text.trim()
    if (!q || busy || !source || !model) return
    const id = Date.now()
    const history = turns.filter(t => t.status === 'done').flatMap(t => [
      { role: 'user' as const, content: t.question },
      { role: 'assistant' as const, content: t.answer },
    ])
    setTurns(prev => [...prev, { id, source, question: q, answer: '', sources: [], status: 'searching' }])
    setQuestion('')
    const controller = new AbortController()
    abort.current = controller
    try {
      await streamQuery({ source, model, question: q, history }, event => {
        if (event.type === 'filter') update(id, { filter: { description: event.description, total: event.total, dropped: event.dropped } })
        else if (event.type === 'progress') update(id, t => ({ progress: event, status: t.answer ? t.status : 'thinking' }))
        else if (event.type === 'notice') update(id, { notice: event.message })
        else if (event.type === 'sources') update(id, { sources: event.sources, status: 'thinking' })
        else if (event.type === 'thinking') update(id, t => (t.answer ? {} : { status: 'thinking' }))
        else if (event.type === 'token') update(id, t => ({ answer: t.answer + event.text, status: 'answering' }))
        else if (event.type === 'done') update(id, { status: 'done' })
        else if (event.type === 'error') update(id, { status: 'error', error: event.message })
      }, controller.signal)
      update(id, t => (t.status === 'answering' ? { status: 'done' } : {}))
    } catch (e) {
      if (controller.signal.aborted) update(id, { status: 'stopped' })
      else update(id, { status: 'error', error: (e as Error).message })
    }
  }

  return (
    <Box sx={{ display: 'grid', gap: 3, gridTemplateColumns: { xs: '1fr', md: '320px 1fr' }, alignItems: 'start' }}>
      <Card>
        <CardContent>
          <Stack spacing={2}>
            <Typography variant="subtitle1">Settings</Typography>
            <SourcePicker sources={sources} value={source} onChange={setSource} />
            {current && (
              <Typography variant="caption" color="text.secondary">
                {formatNumber(current.messages)} messages · {formatNumber(current.indexedThreads)} of {formatNumber(current.threads)} conversations indexed
              </Typography>
            )}
            {current && current.chunks === 0 && (
              <Alert severity="warning">This source has no vector index yet.{session?.isHost ? ' Build it on the Vector Index tab.' : ''}</Alert>
            )}
            <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
              <ModelPicker models={chatModels} value={model} onChange={setModel} label="Language model" />
              <Tooltip title="Refresh models and sources">
                <IconButton onClick={() => { void refreshModels(); void refreshSources() }}><RefreshIcon /></IconButton>
              </Tooltip>
            </Stack>
            {models && chatModels.length === 0 && (
              <Alert severity="info">
                No local language models found. Install Ollama or LM Studio on {session?.hostName ?? 'the host'} and download a model.
              </Alert>
            )}
            {unavailable.length > 0 && chatModels.length > 0 && (
              <Typography variant="caption" color="text.secondary">
                Not running: {unavailable.map(p => p.name).join(', ')}
              </Typography>
            )}
            <Divider />
            <Button variant="outlined" startIcon={<AddCommentIcon />} disabled={busy || turns.length === 0}
                    onClick={() => setTurns([])}>New conversation</Button>
          </Stack>
        </CardContent>
      </Card>

      <Paper variant="outlined" sx={{ display: 'flex', flexDirection: 'column', height: { xs: '75vh', md: 'calc(100vh - 140px)' }, borderRadius: 3 }}>
        <Box ref={scroller} sx={{ flexGrow: 1, overflow: 'auto', p: { xs: 2, md: 3 } }}>
          {turns.length === 0 ? (
            <Stack spacing={2} sx={{ height: '100%', alignItems: 'center', justifyContent: 'center', textAlign: 'center' }}>
              <Box component="img" src="/toady.png" alt="" sx={{ width: 96, height: 96, borderRadius: '50%', opacity: 0.9 }} />
              <Typography variant="h5">Ask about your email</Typography>
              <Typography color="text.secondary" sx={{ maxWidth: 520 }}>
                Answers come from {current ? `"${current.name}"` : 'the selected source'} and cite the emails they use.
                Click a citation to read the conversation and download its attachments.
              </Typography>
              <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', justifyContent: 'center', rowGap: 1 }}>
                {EXAMPLES.map(e => <Chip key={e} label={e} variant="outlined" clickable onClick={() => setQuestion(e)} />)}
              </Stack>
            </Stack>
          ) : (
            <Stack spacing={3}>
              {turns.map(t => (
                <Stack key={t.id} spacing={1.5}>
                  <Paper sx={{ alignSelf: 'flex-end', maxWidth: '80%', px: 2, py: 1.25, borderRadius: 3,
                               bgcolor: 'primary.main', color: 'primary.contrastText' }}>
                    <Typography sx={{ whiteSpace: 'pre-wrap' }}>{t.question}</Typography>
                  </Paper>
                  <Answer turn={t} onOpen={ref => setOpen({ source: t.source, ref })} />
                </Stack>
              ))}
            </Stack>
          )}
        </Box>
        <Divider />
        <Box component="form" onSubmit={e => { e.preventDefault(); void ask(question) }}
             sx={{ p: 2, display: 'flex', gap: 1, alignItems: 'flex-end' }}>
          <TextField fullWidth multiline maxRows={6} placeholder="Ask a question about your emails…" value={question}
                     onChange={e => setQuestion(e.target.value)}
                     onKeyDown={e => {
                       if (e.key === 'Enter' && !e.shiftKey) {
                         e.preventDefault()
                         void ask(question)
                       }
                     }} />
          {busy ? (
            <Tooltip title="Stop"><IconButton color="error" onClick={() => abort.current?.abort()}><StopIcon /></IconButton></Tooltip>
          ) : (
            <Tooltip title="Send (Enter)">
              <span>
                <IconButton type="submit" color="primary" disabled={!question.trim() || !source || !model}><SendIcon /></IconButton>
              </span>
            </Tooltip>
          )}
        </Box>
      </Paper>

      <ThreadDialog source={open?.source ?? source} threadId={open?.ref.threadId ?? null} messageKey={open?.ref.messageKey}
                    onClose={() => setOpen(null)} />
    </Box>
  )
}
