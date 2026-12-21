import { useEffect, useMemo, useRef, useState } from 'react'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Card from '@mui/material/Card'
import CardContent from '@mui/material/CardContent'
import Paper from '@mui/material/Paper'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import BoltIcon from '@mui/icons-material/BoltOutlined'
import { postJson } from '../api'
import { useAppData } from '../AppData'
import JobPanel, { useJob, type StatSpec } from '../components/JobPanel'
import { ModelPicker, SourcePicker } from '../components/Pickers'
import { formatDate, formatNumber, store, stored } from '../format'

const STATS: StatSpec[] = [
  { key: 'threadsDone', label: 'Conversations indexed', total: 'threadsPending' },
  { key: 'threadsTotal', label: 'Conversations in source' },
  { key: 'chunksEmbedded', label: 'Chunks embedded' },
  { key: 'errors', label: 'Errors' },
]

function Figure({ label, value }: { label: string; value: string }) {
  return (
    <Paper variant="outlined" sx={{ p: 1.5 }}>
      <Typography variant="caption" color="text.secondary">{label}</Typography>
      <Typography variant="h6" sx={{ wordBreak: 'break-word' }}>{value}</Typography>
    </Paper>
  )
}

export default function IndexPage() {
  const { sources, models, refreshSources, session } = useAppData()
  const { job, log } = useJob()
  const embedModels = useMemo(() => models?.models.filter(m => m.kind === 'embedding') ?? [], [models])
  const [source, setSource] = useState(() => stored('indexSource') ?? '')
  const [model, setModel] = useState('')
  const [error, setError] = useState<string | null>(null)
  const lastStatus = useRef<string | undefined>(undefined)
  const current = sources.find(s => s.slug === source)
  const running = job?.status === 'running'

  useEffect(() => {
    if (sources.length && !sources.some(s => s.slug === source)) setSource(sources[0].slug)
  }, [sources, source])
  useEffect(() => { if (source) store('indexSource', source) }, [source])
  // Prefer the model the index was built with, then the configured default.
  useEffect(() => {
    if (!embedModels.length) return
    const preferred = [current?.embeddingModel, session?.defaultEmbeddingModel]
    setModel(preferred.find(id => id && embedModels.some(m => m.id === id)) ?? embedModels[0].id)
  }, [embedModels, current?.embeddingModel, session?.defaultEmbeddingModel])

  useEffect(() => {
    if (lastStatus.current === 'running' && job?.status !== 'running') void refreshSources()
    lastStatus.current = job?.status
  }, [job?.status, refreshSources])

  // Keep the counts fresh while indexing runs.
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => void refreshSources(), 5000)
    return () => window.clearInterval(timer)
  }, [running, refreshSources])

  const start = async () => {
    setError(null)
    try {
      await postJson('/api/index', { source, embeddingModel: model })
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const rebuild = !!current?.embeddingModel && current.embeddingModel !== model
  return (
    <Stack spacing={3}>
      <Card>
        <CardContent>
          <Typography variant="h6" sx={{ mb: 1 }}>Vector index</Typography>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            The index lets the language model find relevant emails. It stores embeddings of each message's cleaned text,
            sender, recipients, date and attachment names. Attachment contents are not indexed. Updating only processes
            conversations that changed since the last run.
          </Typography>
          <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} sx={{ mb: 2 }}>
            <Box sx={{ flex: 1 }}><SourcePicker sources={sources} value={source} onChange={setSource} /></Box>
            <Box sx={{ flex: 1 }}><ModelPicker models={embedModels} value={model} onChange={setModel} label="Embedding model" /></Box>
          </Stack>
          {models && embedModels.length === 0 && (
            <Alert severity="info" sx={{ mb: 2 }}>
              No embedding models found. With Ollama, run <code>ollama pull qwen3-embedding:0.6b</code> and refresh this page.
            </Alert>
          )}
          {current && (
            <Box sx={{ display: 'grid', gap: 1.5, mb: 2, gridTemplateColumns: 'repeat(auto-fill, minmax(170px, 1fr))' }}>
              <Figure label="Conversations" value={formatNumber(current.threads)} />
              <Figure label="Indexed" value={formatNumber(current.indexedThreads)} />
              <Figure label="Waiting to be indexed" value={formatNumber(current.pendingThreads)} />
              <Figure label="Chunks" value={formatNumber(current.chunks)} />
              <Figure label="Built with" value={current.embeddingModel?.split('::')[1] ?? 'Not built yet'} />
              <Figure label="Last extraction" value={formatDate(current.lastExtraction) || '-'} />
            </Box>
          )}
          {rebuild && (
            <Alert severity="warning" sx={{ mb: 2 }}>
              This index was built with {current?.embeddingModel}. Using a different model rebuilds the whole index.
            </Alert>
          )}
          {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
          <Button variant="contained" startIcon={<BoltIcon />} disabled={running || !source || !model || !current?.threads}
                  onClick={() => void start()}>
            {rebuild ? 'Rebuild index' : current?.chunks ? 'Update index' : 'Build index'}
          </Button>
        </CardContent>
      </Card>
      <JobPanel job={job} log={log} kind="index" title="Indexing progress" stats={STATS} />
    </Stack>
  )
}
