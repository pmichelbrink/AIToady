import { useCallback, useEffect, useRef, useState } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Chip from '@mui/material/Chip'
import Dialog from '@mui/material/Dialog'
import DialogActions from '@mui/material/DialogActions'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import IconButton from '@mui/material/IconButton'
import LinearProgress from '@mui/material/LinearProgress'
import List from '@mui/material/List'
import ListItemButton from '@mui/material/ListItemButton'
import ListItemIcon from '@mui/material/ListItemIcon'
import ListItemText from '@mui/material/ListItemText'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import ArrowUpwardIcon from '@mui/icons-material/ArrowUpward'
import FolderIcon from '@mui/icons-material/Folder'
import InsertDriveFileIcon from '@mui/icons-material/InsertDriveFileOutlined'
import MailIcon from '@mui/icons-material/MailOutline'
import { formatBytes, store, stored } from '../format'

interface Entry {
  name: string
  path: string
  kind: 'folder' | 'mbox' | 'eml' | 'file'
  size: number | null
}

interface Listing {
  path: string
  parent: string | null
  entries: Entry[]
  places: { name: string; path: string }[]
  truncated: boolean
  missing: string | null   // the requested path did not exist; this is its nearest existing parent
}

const TIMEOUT_MS = 20000

/** Pick an archive file or a folder on the host machine. */
export default function BrowseDialog({ open, initialPath, onClose, onSelect }: {
  open: boolean
  initialPath: string
  onClose: () => void
  onSelect: (path: string) => void
}) {
  const [listing, setListing] = useState<Listing | null>(null)
  const [typed, setTyped] = useState('')
  const [selected, setSelected] = useState<Entry | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const pending = useRef<AbortController | null>(null)

  const load = useCallback(async (path: string) => {
    // Only the latest request counts, and none may spin forever if the server stops answering.
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    const timer = window.setTimeout(() => controller.abort('timeout'), TIMEOUT_MS)
    setLoading(true)
    setError(null)
    try {
      const response = await fetch(`/api/browse?path=${encodeURIComponent(path)}`, { signal: controller.signal })
      const body = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `${response.status} ${response.statusText}`)
      if (pending.current !== controller) return
      const data = body as Listing
      setListing(data)
      setTyped(data.path)
      setSelected(null)
      store('browsePath', data.path)
    } catch (e) {
      if (pending.current !== controller) return
      setError(controller.signal.reason === 'timeout'
        ? `The server did not answer within ${TIMEOUT_MS / 1000} seconds. Check that it is still running, then try again.`
        : controller.signal.aborted ? null : (e as Error).message === 'Failed to fetch'
          ? 'Cannot reach the server. Check that it is still running.' : (e as Error).message)
    } finally {
      window.clearTimeout(timer)
      if (pending.current === controller) setLoading(false)
    }
  }, [])

  // Start from the path in the text box each time the dialog opens, never from the last listing.
  useEffect(() => {
    if (!open) {
      pending.current?.abort()
      return
    }
    const start = initialPath.trim() || stored('browsePath') || ''
    setListing(null)
    setSelected(null)
    setTyped(start)
    void load(start)
  }, [open, initialPath, load])

  const archives = listing?.entries.filter(e => e.kind === 'mbox' || e.kind === 'eml').length ?? 0
  const choose = (path: string) => {
    onSelect(path)
    onClose()
  }

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="md">
      <DialogTitle>Choose an archive file or folder</DialogTitle>
      <DialogContent dividers sx={{ display: 'flex', flexDirection: 'column', gap: 1.5, minHeight: 480 }}>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
          <Tooltip title="Up one folder">
            <span>
              <IconButton disabled={!listing?.parent || loading} onClick={() => listing?.parent && void load(listing.parent)}>
                <ArrowUpwardIcon />
              </IconButton>
            </span>
          </Tooltip>
          <TextField fullWidth size="small" value={typed} onChange={e => setTyped(e.target.value)}
                     onKeyDown={e => { if (e.key === 'Enter') void load(typed) }} />
        </Stack>
        {listing && (
          <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
            {listing.places.map(p => (
              <Chip key={p.path} size="small" label={p.name} variant="outlined" clickable onClick={() => void load(p.path)} />
            ))}
          </Stack>
        )}
        {loading && <LinearProgress />}
        {error && (
          <Alert severity="error" action={<Button color="inherit" size="small" onClick={() => void load(typed)}>Retry</Button>}>
            {error}
          </Alert>
        )}
        {listing?.missing && !error && (
          <Alert severity="info">"{listing.missing}" was not found, so its nearest existing folder is shown.</Alert>
        )}
        <Box sx={{ flexGrow: 1, overflow: 'auto', border: 1, borderColor: 'divider', borderRadius: 2, minHeight: 300, maxHeight: '50vh' }}>
          <List dense disablePadding>
            {listing?.entries.length === 0 && (
              <Typography variant="body2" color="text.secondary" sx={{ p: 2 }}>This folder is empty.</Typography>
            )}
            {listing?.entries.map(e => {
              const isArchive = e.kind === 'mbox' || e.kind === 'eml'
              return (
                <ListItemButton key={e.path} selected={selected?.path === e.path} disabled={e.kind === 'file'}
                                onClick={() => (e.kind === 'folder' ? void load(e.path) : setSelected(e))}
                                onDoubleClick={() => isArchive && choose(e.path)}>
                  <ListItemIcon sx={{ minWidth: 36 }}>
                    {e.kind === 'folder' ? <FolderIcon color="primary" /> : isArchive ? <MailIcon color="secondary" /> : <InsertDriveFileIcon />}
                  </ListItemIcon>
                  <ListItemText primary={e.name} secondary={isArchive ? `${e.kind} · ${formatBytes(e.size)}` : undefined} />
                </ListItemButton>
              )
            })}
          </List>
        </Box>
        <Typography variant="caption" color="text.secondary">
          {archives > 0 ? `${archives} archive${archives === 1 ? '' : 's'} in this folder. ` : ''}
          Select a .mbox or .eml file, or choose this folder to extract every archive inside it, including subfolders.
          {listing?.truncated ? ' Only the first 3000 entries are shown.' : ''}
        </Typography>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="outlined" disabled={!listing} onClick={() => listing && choose(listing.path)}>Use this folder</Button>
        <Button variant="contained" disabled={!selected} onClick={() => selected && choose(selected.path)}>Use selected file</Button>
      </DialogActions>
    </Dialog>
  )
}
