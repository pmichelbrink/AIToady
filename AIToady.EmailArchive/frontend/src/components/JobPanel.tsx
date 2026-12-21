import { useEffect, useRef, useState } from 'react'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Chip from '@mui/material/Chip'
import LinearProgress from '@mui/material/LinearProgress'
import Paper from '@mui/material/Paper'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import StopIcon from '@mui/icons-material/StopCircleOutlined'
import { getJson, postJson } from '../api'
import { formatBytes, formatDuration, formatNumber } from '../format'
import type { JobSnapshot, LogEntry } from '../types'

const POLL_MS = 1000
const MAX_LOG = 2000

/** Poll the host's current job. Returns the latest snapshot plus the accumulated log. */
export function useJob(): { job: JobSnapshot | null; log: LogEntry[] } {
  const [job, setJob] = useState<JobSnapshot | null>(null)
  const [log, setLog] = useState<LogEntry[]>([])
  const state = useRef({ id: '', seq: 0 })

  useEffect(() => {
    let stopped = false
    let timer: number | undefined
    const poll = async () => {
      try {
        const snap = await getJson<JobSnapshot | null>(`/api/jobs/current?since=${state.current.seq}`)
        if (stopped) return
        if (snap) {
          if (snap.id !== state.current.id) {
            state.current = { id: snap.id, seq: 0 }
            setLog(snap.log)
          } else if (snap.log.length) {
            setLog(prev => [...prev, ...snap.log].slice(-MAX_LOG))
          }
          state.current.seq = snap.lastSeq
        }
        setJob(snap)
      } catch {
        /* keep polling; the server may be restarting */
      }
      if (!stopped) timer = window.setTimeout(poll, POLL_MS)
    }
    void poll()
    return () => {
      stopped = true
      window.clearTimeout(timer)
    }
  }, [])

  return { job, log }
}

export interface StatSpec {
  key: string
  label: string
  format?: 'bytes' | 'number'
  total?: string
}

const STATUS_COLOR = { running: 'info', completed: 'success', failed: 'error', cancelled: 'warning' } as const

function StatTile({ spec, stats }: { spec: StatSpec; stats: Record<string, number> }) {
  const fmt = spec.format === 'bytes' ? formatBytes : formatNumber
  const value = stats[spec.key]
  const total = spec.total ? stats[spec.total] : undefined
  return (
    <Paper variant="outlined" sx={{ p: 1.5 }}>
      <Typography variant="caption" color="text.secondary">{spec.label}</Typography>
      <Typography variant="h6" sx={{ lineHeight: 1.3 }}>
        {fmt(value ?? 0)}
        {total != null && <Typography component="span" variant="body2" color="text.secondary"> / {fmt(total)}</Typography>}
      </Typography>
    </Paper>
  )
}

function LogView({ log }: { log: LogEntry[] }) {
  const ref = useRef<HTMLDivElement>(null)
  const pinned = useRef(true)
  useEffect(() => {
    const el = ref.current
    if (el && pinned.current) el.scrollTop = el.scrollHeight
  }, [log])
  return (
    <Paper variant="outlined" ref={ref}
           onScroll={e => {
             const el = e.currentTarget
             pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40
           }}
           sx={{ height: 280, overflow: 'auto', p: 1.5, fontFamily: 'Consolas, "Cascadia Mono", monospace', fontSize: 12.5,
                 bgcolor: 'action.hover' }}>
      {log.length === 0 && <Typography variant="body2" color="text.secondary">No log entries yet.</Typography>}
      {log.map(e => (
        <Box key={e.seq} sx={{ color: e.level === 'error' ? 'error.main' : e.level === 'warning' ? 'warning.main' : 'text.primary',
                               whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          <Box component="span" sx={{ color: 'text.secondary' }}>{new Date(e.time).toLocaleTimeString()} </Box>
          {e.message}
        </Box>
      ))}
    </Paper>
  )
}

export default function JobPanel({ job, log, kind, title, stats }: {
  job: JobSnapshot | null
  log: LogEntry[]
  kind: 'extract' | 'index'
  title: string
  stats: StatSpec[]
}) {
  const mine = job?.kind === kind ? job : null
  const running = mine?.status === 'running'
  const rateLabel = mine?.rateUnit === 'messagesRead' ? 'messages/s' : 'chunks/s'

  return (
    <Card>
      <CardContent>
        <Stack direction="row" sx={{ alignItems: 'center', gap: 1.5, mb: 2, flexWrap: 'wrap' }}>
          <Typography variant="h6">{title}</Typography>
          {mine && <Chip size="small" color={STATUS_COLOR[mine.status]} label={mine.status} />}
          {job && !mine && job.status === 'running' && (
            <Chip size="small" color="info" variant="outlined" label={`${job.kind} job running`} />
          )}
          <Box sx={{ flexGrow: 1 }} />
          {running && (
            <Button color="error" variant="outlined" startIcon={<StopIcon />}
                    onClick={() => void postJson('/api/jobs/cancel', {})}>Cancel</Button>
          )}
        </Stack>

        {mine ? (
          <>
            <LinearProgress variant="determinate" value={mine.progress * 100} sx={{ height: 8, borderRadius: 4 }} />
            <Stack direction="row" sx={{ justifyContent: 'space-between', mt: 0.75, mb: 2, flexWrap: 'wrap', gap: 1 }}>
              <Typography variant="body2" color="text.secondary">
                {(mine.progress * 100).toFixed(1)}% · elapsed {formatDuration(mine.elapsedSeconds)}
                {mine.etaSeconds != null && ` · about ${formatDuration(mine.etaSeconds)} left`}
                {mine.rate != null && ` · ${mine.rate.toFixed(1)} ${rateLabel}`}
              </Typography>
              <Typography variant="body2" color="text.secondary" noWrap sx={{ maxWidth: '60%' }} title={mine.current}>
                {mine.current}
              </Typography>
            </Stack>
            {mine.error && <Typography color="error" sx={{ mb: 2 }}>{mine.error}</Typography>}
            <Box sx={{ display: 'grid', gap: 1.5, mb: 2, gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))' }}>
              {stats.map(s => <StatTile key={s.key} spec={s} stats={mine.stats} />)}
            </Box>
            <LogView log={log} />
          </>
        ) : (
          <Typography variant="body2" color="text.secondary">Nothing has run yet in this session.</Typography>
        )}
      </CardContent>
    </Card>
  )
}
