import { useEffect, useMemo, useRef, useState } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Dialog from '@mui/material/Dialog'
import DialogActions from '@mui/material/DialogActions'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import IconButton from '@mui/material/IconButton'
import LinearProgress from '@mui/material/LinearProgress'
import Paper from '@mui/material/Paper'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import AutoAwesomeIcon from '@mui/icons-material/AutoAwesomeOutlined'
import CloseIcon from '@mui/icons-material/Close'
import RefreshIcon from '@mui/icons-material/Refresh'
import SendIcon from '@mui/icons-material/Send'
import StopIcon from '@mui/icons-material/Stop'
import { streamNdjson } from '../api'
import { useAppData } from '../AppData'
import { formatDate, stored } from '../format'
import type { ResultsEvent } from '../types'
import AnswerMarkdown from './AnswerMarkdown'

const MAX_EMAILS = 500

const FORWARDS = ' Include what any forwarded or quoted messages say, and who sent them.'
const EMAIL_PROMPT = 'Summarize this email in two to four short bullet points: what it is about, any decisions, ' +
  'dates or amounts, and anything the reader is asked to do.' + FORWARDS + ' Do not cite email numbers.'
const conversationPrompt = (n: number) =>
  `Summarize this conversation of ${n} emails in a few short bullet points: what it is about, how it developed, ` +
  'what was decided or agreed, any dates or amounts, and anything still open or waiting for a reply.' + FORWARDS +
  ' Cite the emails by number.'

export interface MessageRef {
  threadId: string
  messageKey: string
}

/** The language model chosen on the Ask tab or results question, else the host's default. */
function useChatModel(): string | null {
  const { models, session } = useAppData()
  return useMemo(() => {
    const chat = models?.models.filter(m => m.kind === 'chat') ?? []
    const preferred = [stored('chatModel'), session?.defaultChatModel]
    return preferred.find(id => id && chat.some(m => m.id === id)) ?? chat[0]?.id ?? null
  }, [models, session])
}

interface Turn {
  question: string   // the summary request for the first turn, then the user's follow-ups
  answer: string
  status: 'reading' | 'thinking' | 'answering' | 'done' | 'error' | 'stopped'
  progress?: { message: string; step: number; steps: number }
  error?: string
}

const isBusy = (t: Turn | undefined) => !!t && ['reading', 'thinking', 'answering'].includes(t.status)

function TurnView({ turn, cite, citeTitle }: {
  turn: Turn
  cite: (n: number) => void
  citeTitle: (n: number) => string | undefined
}) {
  return (
    <>
      {(turn.status === 'reading' || turn.status === 'thinking') && (
        <Box sx={{ mb: 1 }}>
          <Typography variant="body2" color="text.secondary">
            {turn.status === 'thinking' ? 'Thinking…' : turn.progress?.message ?? 'Reading…'}
          </Typography>
          <LinearProgress sx={{ mt: 1, borderRadius: 2 }} />
        </Box>
      )}
      {turn.answer && <AnswerMarkdown text={turn.answer} onCite={cite} citeTitle={citeTitle} />}
      {turn.status === 'stopped' && <Typography variant="caption" color="text.secondary">Stopped.</Typography>}
      {turn.error && <Alert severity="error" sx={{ mt: 1 }}>{turn.error}</Alert>}
    </>
  )
}

/** Streams a summary of one email or a whole conversation, then answers follow-up questions about
 *  the same emails. Citations [n] refer to refs[n - 1]. */
export function SummaryPanel({ source, refs, onCite, onClose }: {
  source: string
  refs: MessageRef[]
  onCite?: (n: number) => void
  onClose?: () => void
}) {
  const model = useChatModel()
  const { models } = useAppData()
  const [turns, setTurns] = useState<Turn[]>([])
  const [question, setQuestion] = useState('')
  const [attempt, setAttempt] = useState(0)
  const abort = useRef<AbortController | null>(null)
  const list = refs.slice(0, MAX_EMAILS)
  const key = list.map(r => `${r.threadId}/${r.messageKey}`).join('|')
  const listRef = useRef(list)
  listRef.current = list
  const busy = isBusy(turns[turns.length - 1])

  /** Ask one question about the emails. Earlier finished turns go along so follow-ups have context. */
  const ask = (text: string, earlier: Turn[]) => {
    if (!model) return
    abort.current?.abort()
    const controller = new AbortController()
    abort.current = controller
    const index = earlier.length
    const update = (change: Partial<Turn> | ((t: Turn) => Partial<Turn>)) =>
      setTurns(ts => ts.map((t, i) => (i === index ? { ...t, ...(typeof change === 'function' ? change(t) : change) } : t)))
    setTurns([...earlier, { question: text, answer: '', status: 'reading' }])
    const history = earlier.filter(t => t.status === 'done' && t.answer).flatMap(t => [
      { role: 'user', content: t.question }, { role: 'assistant', content: t.answer },
    ])
    // The original text, quotes included, so a reply is read with what it replies to.
    streamNdjson<ResultsEvent>(`/api/sources/${source}/ask-results`,
      { model, question: text, messages: listRef.current, original: true, history }, event => {
        if (event.type === 'progress') update({ progress: event, status: 'reading' })
        else if (event.type === 'thinking') update(t => (t.answer ? {} : { status: 'thinking' }))
        else if (event.type === 'token') update(t => ({ answer: t.answer + event.text, status: 'answering' }))
        else if (event.type === 'done') update({ status: 'done' })
        else if (event.type === 'error') update({ status: 'error', error: event.message })
      }, controller.signal)
      .then(() => update(t => (t.status === 'answering' ? { status: 'done' } : {})))
      .catch((e: Error) => update(controller.signal.aborted ? { status: 'stopped' } : { status: 'error', error: e.message }))
  }

  // Summarize when the emails, model or retry count change (not on every render).
  useEffect(() => {
    if (!model || listRef.current.length === 0) return
    ask(listRef.current.length === 1 ? EMAIL_PROMPT : conversationPrompt(listRef.current.length), [])
    return () => abort.current?.abort()
  }, [source, key, model, attempt])

  const followUp = () => {
    const q = question.trim()
    if (!q || busy) return
    setQuestion('')
    ask(q, turns)
  }

  if (models && !model) {
    return <Alert severity="info">No local language models are available to write a summary.</Alert>
  }
  const cite = (n: number) => onCite?.(n)
  const citeTitle = (n: number) => (n >= 1 && n <= list.length ? `Email ${n}` : undefined)
  const [summary, ...followUps] = turns
  return (
    <Paper variant="outlined" sx={{ p: 2, borderRadius: 3, bgcolor: 'action.hover' }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1 }}>
        <AutoAwesomeIcon color="primary" fontSize="small" />
        <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
          Summary{list.length > 1 ? ` of ${list.length} emails` : ''}
        </Typography>
        {busy ? (
          <Tooltip title="Stop"><IconButton size="small" onClick={() => abort.current?.abort()}><StopIcon fontSize="small" /></IconButton></Tooltip>
        ) : (
          <Tooltip title="Summarize again (clears the follow-up questions)">
            <IconButton size="small" onClick={() => setAttempt(a => a + 1)}><RefreshIcon fontSize="small" /></IconButton>
          </Tooltip>
        )}
        {onClose && <Tooltip title="Hide summary"><IconButton size="small" onClick={onClose}><CloseIcon fontSize="small" /></IconButton></Tooltip>}
      </Stack>
      {summary ? <TurnView turn={summary} cite={cite} citeTitle={citeTitle} /> : <LinearProgress sx={{ borderRadius: 2 }} />}

      {followUps.map((t, i) => (
        <Box key={i} sx={{ mt: 2 }}>
          <Paper sx={{ px: 1.5, py: 1, mb: 1, ml: 'auto', width: 'fit-content', maxWidth: '85%', borderRadius: 2,
                       bgcolor: 'primary.main', color: 'primary.contrastText' }}>
            <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>{t.question}</Typography>
          </Paper>
          <TurnView turn={t} cite={cite} citeTitle={citeTitle} />
        </Box>
      ))}

      {summary && summary.status !== 'reading' && (
        <Stack direction="row" spacing={1} sx={{ mt: 2, alignItems: 'flex-end' }}>
          <TextField fullWidth multiline maxRows={4} size="small" value={question}
                     placeholder={`Ask a follow-up about ${list.length === 1 ? 'this email' : 'these emails'}…`}
                     sx={{ bgcolor: 'background.paper', borderRadius: 1 }}
                     onChange={e => setQuestion(e.target.value)}
                     onKeyDown={e => {
                       if (e.key === 'Enter' && !e.shiftKey) {
                         e.preventDefault()
                         followUp()
                       }
                     }} />
          <Tooltip title="Ask (Enter)">
            <span>
              <IconButton color="primary" disabled={busy || !question.trim()} onClick={followUp}><SendIcon /></IconButton>
            </span>
          </Tooltip>
        </Stack>
      )}
    </Paper>
  )
}

/** A summary of one email from a list of results, with a way to open the email itself. */
export function SummaryDialog({ source, email, onOpen, onClose }: {
  source: string
  email: (MessageRef & { subject: string; from: string; date: string | null }) | null
  onOpen: () => void
  onClose: () => void
}) {
  return (
    <Dialog open={!!email} onClose={onClose} fullWidth maxWidth="sm">
      <DialogTitle sx={{ pr: 7 }}>
        {email?.subject || '(no subject)'}
        {email && (
          <Typography variant="body2" color="text.secondary">
            {email.from}{email.date ? ` · ${formatDate(email.date)}` : ''}
          </Typography>
        )}
        <IconButton onClick={onClose} sx={{ position: 'absolute', right: 12, top: 12 }}><CloseIcon /></IconButton>
      </DialogTitle>
      <DialogContent dividers>
        {email && <SummaryPanel source={source} refs={[{ threadId: email.threadId, messageKey: email.messageKey }]} />}
      </DialogContent>
      <DialogActions>
        <Button onClick={onOpen}>Open email</Button>
        <Button onClick={onClose}>Close</Button>
      </DialogActions>
    </Dialog>
  )
}
