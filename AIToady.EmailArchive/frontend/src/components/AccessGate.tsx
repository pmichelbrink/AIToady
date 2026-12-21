import { useEffect, useState } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Link from '@mui/material/Link'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import LockIcon from '@mui/icons-material/LockOutlined'
import { postJson } from '../api'
import { useAppData } from '../AppData'
import { describeAgent, formatDuration } from '../format'

const PENDING_KEY = 'aitoady-mail:access-request'

interface Pending {
  requestId: string
  expiresAt: number
}

function loadPending(): Pending | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(PENDING_KEY) ?? 'null') as Pending | null
    return value && value.expiresAt > Date.now() ? value : null
  } catch {
    return null
  }
}

/** Shown to remote browsers that have not entered an access code yet. */
export default function AccessGate() {
  const { session, refreshSession } = useAppData()
  const [name, setName] = useState(() => describeAgent(navigator.userAgent))
  const [pending, setPending] = useState<Pending | null>(loadPending)
  const [code, setCode] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [now, setNow] = useState(Date.now())

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [])

  const savePending = (value: Pending | null) => {
    setPending(value)
    if (value) sessionStorage.setItem(PENDING_KEY, JSON.stringify(value))
    else sessionStorage.removeItem(PENDING_KEY)
  }

  const request = async () => {
    setBusy(true)
    setError(null)
    try {
      const result = await postJson<{ requestId: string; expiresInSeconds: number }>('/api/access/request', { deviceName: name })
      savePending({ requestId: result.requestId, expiresAt: Date.now() + result.expiresInSeconds * 1000 })
      setCode('')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const verify = async () => {
    if (!pending) return
    setBusy(true)
    setError(null)
    try {
      await postJson('/api/access/verify', { requestId: pending.requestId, code })
      savePending(null)
      await refreshSession()
    } catch (e) {
      const message = (e as Error).message
      setError(message)
      if (/expired|denied|new code/i.test(message)) savePending(null)
    } finally {
      setBusy(false)
    }
  }

  const secondsLeft = pending ? Math.max(0, Math.round((pending.expiresAt - now) / 1000)) : 0
  const host = session?.hostName ?? 'the host'

  return (
    <Box sx={{ display: 'grid', placeItems: 'center', minHeight: '70vh' }}>
      <Card sx={{ width: '100%', maxWidth: 440 }}>
        <CardContent sx={{ p: 4 }}>
          <Stack spacing={2.5} sx={{ alignItems: 'stretch' }}>
            <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center' }}>
              <LockIcon color="primary" />
              <Typography variant="h6">Access code required</Typography>
            </Stack>
            {!pending || secondsLeft === 0 ? (
              <>
                <Typography color="text.secondary">
                  This email archive runs on {host}. Request a code, and it will appear on that machine's screen.
                  This browser remembers the code, so you only do this once.
                </Typography>
                <TextField label="Name for this device" value={name} onChange={e => setName(e.target.value)}
                           helperText={`Shown on ${host} with the code`} slotProps={{ htmlInput: { maxLength: 80 } }} />
                <Button variant="contained" size="large" disabled={busy} onClick={() => void request()}>
                  {pending && secondsLeft === 0 ? 'Code expired: request a new one' : 'Request access code'}
                </Button>
              </>
            ) : (
              <>
                <Typography color="text.secondary">
                  Ask the person at <strong>{host}</strong> for the 6-digit code shown on their screen.
                </Typography>
                <TextField autoFocus label="Access code" value={code}
                           onChange={e => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                           onKeyDown={e => { if (e.key === 'Enter' && code.length === 6) void verify() }}
                           slotProps={{ htmlInput: { inputMode: 'numeric', autoComplete: 'one-time-code',
                                                     style: { fontSize: 28, letterSpacing: 12, textAlign: 'center' } } }} />
                <Button variant="contained" size="large" disabled={busy || code.length !== 6} onClick={() => void verify()}>
                  Continue
                </Button>
                <Typography variant="body2" color="text.secondary">
                  The code expires in {formatDuration(secondsLeft)}.{' '}
                  <Link component="button" variant="body2" onClick={() => void request()}>Request a new code</Link>
                </Typography>
              </>
            )}
            {error && <Alert severity="error">{error}</Alert>}
          </Stack>
        </CardContent>
      </Card>
    </Box>
  )
}
