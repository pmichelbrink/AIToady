import FormControl from '@mui/material/FormControl'
import InputLabel from '@mui/material/InputLabel'
import ListItemText from '@mui/material/ListItemText'
import ListSubheader from '@mui/material/ListSubheader'
import MenuItem from '@mui/material/MenuItem'
import Select from '@mui/material/Select'
import { formatBytes, formatNumber } from '../format'
import type { ModelInfo, SourceSummary } from '../types'

export function SourcePicker({ sources, value, onChange, label = 'Email source' }: {
  sources: SourceSummary[]
  value: string
  onChange: (slug: string) => void
  label?: string
}) {
  return (
    <FormControl fullWidth size="small">
      <InputLabel>{label}</InputLabel>
      <Select label={label} value={sources.some(s => s.slug === value) ? value : ''}
              onChange={e => onChange(e.target.value)}
              renderValue={slug => sources.find(s => s.slug === slug)?.name ?? ''}>
        {sources.length === 0 && <MenuItem disabled value="">No sources yet</MenuItem>}
        {sources.map(s => (
          <MenuItem key={s.slug} value={s.slug}>
            <ListItemText primary={s.name}
                          secondary={`${formatNumber(s.messages)} messages · ${formatNumber(s.threads)} conversations`} />
          </MenuItem>
        ))}
      </Select>
    </FormControl>
  )
}

export function ModelPicker({ models, value, onChange, label }: {
  models: ModelInfo[]
  value: string
  onChange: (id: string) => void
  label: string
}) {
  const providers = [...new Set(models.map(m => m.provider))]
  const items = providers.flatMap(provider => [
    <ListSubheader key={`h-${provider}`}>{provider}</ListSubheader>,
    ...models.filter(m => m.provider === provider).map(m => (
      <MenuItem key={m.id} value={m.id}>
        <ListItemText primary={m.name}
                      secondary={[m.details, m.size ? formatBytes(m.size) : ''].filter(Boolean).join(' · ') || undefined} />
      </MenuItem>
    )),
  ])
  return (
    <FormControl fullWidth size="small">
      <InputLabel>{label}</InputLabel>
      <Select label={label} value={models.some(m => m.id === value) ? value : ''}
              onChange={e => onChange(e.target.value)}
              renderValue={id => {
                const m = models.find(x => x.id === id)
                return m ? `${m.name} (${m.provider})` : ''
              }}>
        {models.length === 0 && <MenuItem disabled value="">No models found</MenuItem>}
        {items}
      </Select>
    </FormControl>
  )
}
