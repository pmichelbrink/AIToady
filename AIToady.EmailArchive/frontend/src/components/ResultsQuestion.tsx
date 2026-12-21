import { useEffect, useMemo, useRef, useState } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Chip from '@mui/material/Chip'
import LinearProgress from '@mui/material/LinearProgress'
import Paper from '@mui/material/Paper'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import AutoAwesomeIcon from '@mui/icons-material/AutoAwesomeOutlined'
import StopIcon from '@mui/icons-material/Stop'
import { streamNdjson } from '../api'
import { useAppData } from '../AppData'
import { formatDate, formatNumber, store, stored } from '../format'
import type { FoundMessage, ResultsEvent } from '../types'
import AnswerMarkdown from './AnswerMarkdown'
import { ModelPicker } from './Pickers'

const MAX_EMAILS = 500
const EXAMPLES = [
  'Find all of the unique order totals in these emails and give me the sum.',
  'Summarize these emails in a few bullet points.',
  'Which of these emails need a reply from me?',
]

interface Run {
  question: string
  emails: FoundMessage[]   // the list as it was when asked; citations [n] refer to emails[n - 1]
  answer: string
  status: 'reading' | 'thinking' | 'answering' | 'done' | 'error' | 'stopped'
  progress?: { message: string; step: number; steps: number }
  passes?: number
  error?: string
  started: number
  seconds?: number
}

/** Ask the LLM a question about exactly the emails currently listed in the search results. */
export default function ResultsQuestion({ source, emails, total, onOpen }: {
  source: string
  emails: FoundMessage[]
  total: number
  onOpen: (m: FoundMessage) => void
}) {
  const { models, session } = useAppData()
  const chatModels = useMemo(() => models?.models.filter(m => m.kind === 'chat') ?? [], [models])
  const [model, setModel] = useState(() => stored('chatModel') ?? '')
  const [question, setQuestion] = useState('')
  const [run, setRun] = useState<Run | null>(null)
  const abort = useRef<AbortController | null>(null)
  const busy = run ? ['reading', 'thinking', 'answering'].includes(run.status) : false

  useEffect(() => {
    if (chatModels.length && !chatModels.some(m => m.id === model)) {
      setModel(chatModels.find(m => m.id === session?.defaultChatModel)?.id ?? chatModels[0].id)
    }
  }, [chatModels, model, session])
  useEffect(() => { if (model) store('chatModel', model) }, [model])
  useEffect(() => () => abort.current?.abort(), [])

  const ask = async () => {
    const q = question.trim()
    if (!q || busy || !model || emails.length === 0) return
    const list = emails.slice(0, MAX_EMAILS)
    const controller = new AbortController()
    abort.current = controller
    const update = (change: Partial<Run> | ((r: Run) => Partial<Run>)) =>
      setRun(r => (r ? { ...r, ...(typeof change === 'function' ? change(r) : change) } : r))
    setRun({ question: q, emails: list, answer: '', status: 'reading', started: Date.now() })
    try {
      await streamNdjson<ResultsEvent>(`/api/sources/${source}/ask-results`, {
        model, question: q, messages: list.map(m => ({ threadId: m.threadId, messageKey: m.messageKey })),
      }, event => {
        if (event.type === 'progress') update({ progress: event, status: 'reading' })
        else if (event.type === 'thinking') update(r => (r.answer ? {} : { status: 'thinking' }))
        else if (event.type === 'token') update(r => ({ answer: r.answer + event.text, status: 'answering' }))
        else if (event.type === 'done') update(r => ({ status: 'done', passes: event.passes, seconds: (Date.now() - r.started) / 1000 }))
        else if (event.type === 'error') update({ status: 'error', error: event.message })
      }, controller.signal)
      update(r => (r.status === 'answering' ? { status: 'done' } : {}))
    } catch (e) {
      if (controller.signal.aborted) update({ status: 'stopped' })
      else update({ status: 'error', error: (e as Error).message })
    }
  }

  const listed = Math.min(emails.length, MAX_EMAILS)
  const find = (n: number) => run?.emails[n - 1]

  return (
    <Card>
      <CardContent>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1 }}>
          <AutoAwesomeIcon color="primary" />
          <Typography variant="h6">Ask about these results</Typography>
        </Stack>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          The language model reads the {formatNumber(listed)} email{listed === 1 ? '' : 's'} listed below
          {total > listed ? ` (of ${formatNumber(total)} matches; use Load more to include more, up to ${MAX_EMAILS})` : ''},
          numbered as in the # column. Large sets are read in several passes, which takes longer.
        </Typography>
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} sx={{ alignItems: { md: 'flex-start' } }}>
          <Box sx={{ width: { md: 300 }, flexShrink: 0 }}>
            <ModelPicker models={chatModels} value={model} onChange={setModel} label="Language model" />
          </Box>
          <TextField fullWidth multiline minRows={1} maxRows={6} size="small" value={question}
                     placeholder="e.g. Find all of the unique order totals in these emails and give me the sum."
                     onChange={e => setQuestion(e.target.value)}
                     onKeyDown={e => {
                       if (e.key === 'Enter' && !e.shiftKey) {
                         e.preventDefault()
                         void ask()
                       }
                     }} />
          {busy ? (
            <Button color="error" variant="outlined" startIcon={<StopIcon />} onClick={() => abort.current?.abort()}
                    sx={{ flexShrink: 0 }}>Stop</Button>
          ) : (
            <Button variant="contained" disabled={!question.trim() || !model || listed === 0} onClick={() => void ask()}
                    sx={{ flexShrink: 0 }}>Ask</Button>
          )}
        </Stack>
        {!run && (
          <Stack direction="row" spacing={1} sx={{ mt: 1.5, flexWrap: 'wrap', rowGap: 1 }}>
            {EXAMPLES.map(e => <Chip key={e} size="small" variant="outlined" label={e} clickable onClick={() => setQuestion(e)} />)}
          </Stack>
        )}
        {models && chatModels.length === 0 && (
          <Alert severity="info" sx={{ mt: 2 }}>No local language models found on {session?.hostName ?? 'the host'}.</Alert>
        )}

        {run && (
          <Paper variant="outlined" sx={{ p: 2, mt: 2, borderRadius: 3 }}>
            <Typography variant="subtitle2" sx={{ mb: 1 }}>{run.question}</Typography>
            {(run.status === 'reading' || run.status === 'thinking') && (
              <Box sx={{ mb: 1 }}>
                <Typography variant="body2" color="text.secondary">
                  {run.status === 'thinking' ? 'Thinking…' : run.progress?.message ?? 'Starting…'}
                  {run.progress && run.progress.steps > 1 ? ` (step ${run.progress.step} of ${run.progress.steps})` : ''}
                </Typography>
                <LinearProgress sx={{ mt: 1, borderRadius: 2 }}
                                variant={run.progress && run.progress.steps > 1 ? 'determinate' : 'indeterminate'}
                                value={run.progress ? ((run.progress.step - 1) / run.progress.steps) * 100 : 0} />
              </Box>
            )}
            {run.answer && (
              <AnswerMarkdown text={run.answer}
                              onCite={n => { const m = find(n); if (m) onOpen(m) }}
                              citeTitle={n => {
                                const m = find(n)
                                return m ? `#${n}: ${m.subject || '(no subject)'} · ${m.from} · ${formatDate(m.date)}` : undefined
                              }} />
            )}
            {run.status === 'stopped' && <Typography variant="caption" color="text.secondary">Stopped.</Typography>}
            {run.error && <Alert severity="error" sx={{ mt: 1 }}>{run.error}</Alert>}
            {run.status === 'done' && (
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
                Read {formatNumber(run.emails.length)} email{run.emails.length === 1 ? '' : 's'}
                {run.passes && run.passes > 1 ? ` in ${run.passes} batches` : ''}
                {run.seconds ? ` in ${Math.round(run.seconds)} s` : ''}. Language models can make mistakes, especially with
                arithmetic: check the cited emails for anything important.
              </Typography>
            )}
          </Paper>
        )}
      </CardContent>
    </Card>
  )
}
