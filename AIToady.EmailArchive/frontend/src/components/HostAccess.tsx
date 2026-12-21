import { useCallback, useEffect, useRef, useState } from 'react'
import Alert from '@mui/material/Alert'
import Badge from '@mui/material/Badge'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Dialog from '@mui/material/Dialog'
import DialogActions from '@mui/material/DialogActions'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import IconButton from '@mui/material/IconButton'
import List from '@mui/material/List'
import ListItem from '@mui/material/ListItem'
import ListItemText from '@mui/material/ListItemText'
import Paper from '@mui/material/Paper'
import Snackbar from '@mui/material/Snackbar'
import Stack from '@mui/material/Stack'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import DevicesIcon from '@mui/icons-material/DevicesOutlined'
import { deleteJson, getJson, postJson } from '../api'
import { describeAgent, formatDate, formatDuration } from '../format'
import type { AccessOutcome, AccessRequests, Device, PendingAccess } from '../types'

const POLL_MS = 2000

function CodeCard({ request, onDeny }: { request: PendingAccess; onDeny: () => void }) {
  return (
    <Paper variant="outlined" sx={{ p: 2.5, textAlign: 'center' }}>
      <Typography variant="subtitle1">{request.name}</Typography>
      <Typography variant="body2" color="text.secondary">
        {request.ip} · {describeAgent(request.userAgent)}
      </Typography>
      <Typography sx={{ fontSize: 44, fontWeight: 700, letterSpacing: 10, fontFamily: 'Consolas, monospace', my: 1.5 }}>
        {request.code}
      </Typography>
      <Stack direction="row" sx={{ justifyContent: 'space-between', alignItems: 'center' }}>
        <Typography variant="caption" color="text.secondary">Expires in {formatDuration(request.expiresInSeconds)}</Typography>
        <Button color="error" size="small" onClick={onDeny}>Deny</Button>
      </Stack>
    </Paper>
  )
}

/** Host-only: pops up access codes for remote browsers and lists authorized devices. */
export default function HostAccess() {
  const [requests, setRequests] = useState<AccessRequests | null>(null)
  const [hidden, setHidden] = useState<Set<string>>(new Set())
  const [manageOpen, setManageOpen] = useState(false)
  const [devices, setDevices] = useState<Device[]>([])
  const [toast, setToast] = useState<AccessOutcome | null>(null)
  const [error, setError] = useState<string | null>(null)
  const seenSeq = useRef<number | null>(null)

  const loadDevices = useCallback(async () => {
    try {
      setDevices(await getJson<Device[]>('/api/access/devices'))
    } catch (e) {
      setError((e as Error).message)
    }
  }, [])

  useEffect(() => {
    let stopped = false
    let timer: number | undefined
    const poll = async () => {
      try {
        const data = await getJson<AccessRequests>('/api/access/requests')
        if (stopped) return
        // Only announce outcomes that happen while this page is open.
        if (seenSeq.current !== null) {
          const fresh = data.outcomes.filter(o => o.seq > seenSeq.current! && o.result !== 'expired')
          if (fresh.length) {
            setToast(fresh[fresh.length - 1])
            if (fresh.some(o => o.result === 'approved')) void loadDevices()
          }
        }
        seenSeq.current = data.lastSeq
        setRequests(data)
      } catch {
        /* server restarting; keep polling */
      }
      if (!stopped) timer = window.setTimeout(poll, POLL_MS)
    }
    void poll()
    return () => {
      stopped = true
      window.clearTimeout(timer)
    }
  }, [loadDevices])

  useEffect(() => { if (manageOpen) void loadDevices() }, [manageOpen, loadDevices])

  const deny = async (id: string) => {
    await postJson(`/api/access/requests/${id}/deny`, {})
    setRequests(r => (r ? { ...r, pending: r.pending.filter(p => p.id !== id) } : r))
  }

  const revoke = async (device: Device) => {
    if (!window.confirm(`Revoke access for "${device.name}"? It will need a new code.`)) return
    try {
      await deleteJson(`/api/access/devices/${device.id}`)
      await loadDevices()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const pending = requests?.pending ?? []
  const popup = pending.filter(p => !hidden.has(p.id))

  return (
    <>
      <Tooltip title="Remote devices and access codes">
        <IconButton color="inherit" onClick={() => setManageOpen(true)}>
          <Badge color="error" badgeContent={pending.length}><DevicesIcon /></Badge>
        </IconButton>
      </Tooltip>

      <Dialog open={popup.length > 0 && !manageOpen} maxWidth="xs" fullWidth>
        <DialogTitle>Access request</DialogTitle>
        <DialogContent>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            Give this code to the person on that device. Their browser will remember it.
          </Typography>
          <Stack spacing={2}>
            {popup.map(p => <CodeCard key={p.id} request={p} onDeny={() => void deny(p.id)} />)}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setHidden(new Set([...hidden, ...popup.map(p => p.id)]))}>Hide</Button>
        </DialogActions>
      </Dialog>

      <Dialog open={manageOpen} onClose={() => setManageOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Remote devices</DialogTitle>
        <DialogContent dividers>
          {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
          {pending.length > 0 && (
            <Box sx={{ mb: 3 }}>
              <Typography variant="subtitle2" sx={{ mb: 1 }}>Waiting for a code</Typography>
              <Stack spacing={2}>
                {pending.map(p => <CodeCard key={p.id} request={p} onDeny={() => void deny(p.id)} />)}
              </Stack>
            </Box>
          )}
          <Typography variant="subtitle2">Devices with access</Typography>
          {devices.length === 0 ? (
            <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
              No remote devices yet. Open this app from another machine to request a code.
            </Typography>
          ) : (
            <List dense>
              {devices.map(d => (
                <ListItem key={d.id} divider
                          secondaryAction={<Button color="error" size="small" onClick={() => void revoke(d)}>Revoke</Button>}>
                  <ListItemText primary={d.name}
                                secondary={`${d.ip ?? ''} · ${describeAgent(d.userAgent ?? '')} · added ${formatDate(d.created, false)}` +
                                           (d.lastSeen ? ` · last used ${formatDate(d.lastSeen)}` : '')} />
                </ListItem>
              ))}
            </List>
          )}
        </DialogContent>
        <DialogActions><Button onClick={() => setManageOpen(false)}>Close</Button></DialogActions>
      </Dialog>

      <Snackbar open={!!toast} autoHideDuration={6000} onClose={() => setToast(null)}
                anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}>
        <Alert severity={toast?.result === 'approved' ? 'success' : 'warning'} onClose={() => setToast(null)} variant="filled">
          {toast?.result === 'approved' ? `${toast.name} now has access.` : `Access request from ${toast?.name} was denied.`}
        </Alert>
      </Snackbar>
    </>
  )
}
