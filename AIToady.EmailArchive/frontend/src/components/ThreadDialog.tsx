import { useEffect, useRef, useState } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Chip from '@mui/material/Chip'
import CircularProgress from '@mui/material/CircularProgress'
import Collapse from '@mui/material/Collapse'
import Dialog from '@mui/material/Dialog'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import FormControlLabel from '@mui/material/FormControlLabel'
import IconButton from '@mui/material/IconButton'
import Link from '@mui/material/Link'
import Stack from '@mui/material/Stack'
import Switch from '@mui/material/Switch'
import Typography from '@mui/material/Typography'
import Button from '@mui/material/Button'
import AutoAwesomeIcon from '@mui/icons-material/AutoAwesomeOutlined'
import CloseIcon from '@mui/icons-material/Close'
import { getJson } from '../api'
import { SummaryPanel } from './Summary'
import { formatDate, personLabel } from '../format'
import type { ThreadDoc, ThreadMessage } from '../types'
import { AttachmentTile, isBodyPart } from './AttachmentPreview'

function MessageCard({ source, message, highlight, original }: {
  source: string
  message: ThreadMessage
  highlight: boolean
  original: boolean
}) {
  const [showSignature, setShowSignature] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (highlight) ref.current?.scrollIntoView({ block: 'start', behavior: 'smooth' })
  }, [highlight])
  const recipients = [...message.to, ...message.cc].map(personLabel).join(', ')
  const body = original ? (message.bodyText ?? message.cleanText) : message.cleanText
  const files = message.attachments.filter(a => !isBodyPart(a.contentType) && (a.disposition !== 'inline' || original))

  return (
    <Card ref={ref} sx={{ borderColor: highlight ? 'primary.main' : 'divider', borderWidth: highlight ? 2 : 1 }}>
      <CardContent>
        <Stack direction="row" sx={{ justifyContent: 'space-between', gap: 2, flexWrap: 'wrap' }}>
          <Typography variant="subtitle1">{personLabel(message.from)}</Typography>
          <Typography variant="body2" color="text.secondary">{formatDate(message.date)}</Typography>
        </Stack>
        {recipients && <Typography variant="body2" color="text.secondary">To: {recipients}</Typography>}
        {message.labels.length > 0 && (
          <Stack direction="row" spacing={0.5} sx={{ mt: 0.5, flexWrap: 'wrap' }}>
            {message.labels.map(l => <Chip key={l} size="small" label={l} />)}
          </Stack>
        )}
        <Typography component="div" variant="body2"
                    sx={{ mt: 1.5, whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontFamily: original ? 'monospace' : undefined }}>
          {body || <em>(no text)</em>}
        </Typography>
        {!original && message.signature && (
          <Box sx={{ mt: 1 }}>
            <Link component="button" variant="caption" onClick={() => setShowSignature(v => !v)}>
              {showSignature ? 'Hide signature' : 'Show removed signature'}
            </Link>
            <Collapse in={showSignature}>
              <Typography variant="caption" component="pre" color="text.secondary" sx={{ whiteSpace: 'pre-wrap', m: 0 }}>
                {message.signature}
              </Typography>
            </Collapse>
          </Box>
        )}
        {files.length > 0 && (
          <Box sx={{ mt: 1.5, display: 'flex', flexWrap: 'wrap', gap: 1.5 }}>
            {files.map(a => (
              <AttachmentTile key={a.sha256 + a.filename} source={source}
                              title={`Stored as ${a.path.split('/').pop()}`}
                              a={{ ...a, url: `/api/sources/${source}/attachments/${a.sha256}?name=${encodeURIComponent(a.filename)}` }} />
            ))}
          </Box>
        )}
      </CardContent>
    </Card>
  )
}

export default function ThreadDialog({ source, threadId, messageKey, onClose }: {
  source: string
  threadId: string | null
  messageKey?: string
  onClose: () => void
}) {
  const [doc, setDoc] = useState<ThreadDoc | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [original, setOriginal] = useState(false)
  const [summarizing, setSummarizing] = useState(false)
  const [focus, setFocus] = useState<string | undefined>(messageKey)

  useEffect(() => { setFocus(messageKey) }, [messageKey, threadId])
  useEffect(() => {
    if (!threadId) return
    setDoc(null)
    setError(null)
    setSummarizing(false)
    getJson<ThreadDoc>(`/api/sources/${source}/threads/${threadId}`).then(setDoc).catch((e: Error) => setError(e.message))
  }, [source, threadId])

  return (
    <Dialog open={!!threadId} onClose={onClose} fullWidth maxWidth="md" scroll="paper">
      <DialogTitle sx={{ pr: 7 }}>
        {doc?.subject || 'Conversation'}
        {doc && (
          <Typography variant="body2" color="text.secondary">
            {doc.messageCount} message{doc.messageCount === 1 ? '' : 's'} · {formatDate(doc.firstDate, false)}
            {doc.lastDate && doc.lastDate !== doc.firstDate ? ` – ${formatDate(doc.lastDate, false)}` : ''}
          </Typography>
        )}
        <IconButton onClick={onClose} sx={{ position: 'absolute', right: 12, top: 12 }}><CloseIcon /></IconButton>
      </DialogTitle>
      <DialogContent dividers>
        <Stack direction="row" sx={{ alignItems: 'center', mb: 1, gap: 1, flexWrap: 'wrap' }}>
          <FormControlLabel control={<Switch checked={original} onChange={e => setOriginal(e.target.checked)} />}
                            label="Show original text (with quotes and signatures)" sx={{ flexGrow: 1 }} />
          <Button variant={summarizing ? 'contained' : 'outlined'} startIcon={<AutoAwesomeIcon />} disabled={!doc}
                  onClick={() => setSummarizing(true)}>Summarize</Button>
        </Stack>
        {doc && summarizing && (
          <Box sx={{ mb: 2 }}>
            <SummaryPanel source={source} onClose={() => setSummarizing(false)}
                          refs={doc.messages.map(m => ({ threadId: doc.threadId, messageKey: m.key }))}
                          onCite={n => setFocus(doc.messages[n - 1]?.key)} />
          </Box>
        )}
        {error && <Alert severity="error">{error}</Alert>}
        {!doc && !error && <Box sx={{ display: 'grid', placeItems: 'center', py: 6 }}><CircularProgress /></Box>}
        <Stack spacing={2}>
          {doc?.messages.map(m => (
            <MessageCard key={m.key} source={source} message={m} highlight={m.key === focus} original={original} />
          ))}
        </Stack>
      </DialogContent>
    </Dialog>
  )
}
