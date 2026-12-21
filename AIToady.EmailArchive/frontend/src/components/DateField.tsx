import { useRef } from 'react'
import IconButton from '@mui/material/IconButton'
import InputAdornment from '@mui/material/InputAdornment'
import TextField from '@mui/material/TextField'
import Tooltip from '@mui/material/Tooltip'
import CalendarIcon from '@mui/icons-material/CalendarMonthOutlined'
import { describeDay, formatDay, isoDay, parseLooseDate } from '../dates'

/**
 * A date box that accepts typed or pasted dates in almost any format. Pasted text is converted
 * immediately; typed text is converted when the field loses focus. The helper line shows how
 * the text was read. The calendar button opens the browser's date picker.
 */
export default function DateField({ label, value, onChange, emptyHelper }: {
  label: string
  value: string
  onChange: (value: string) => void
  emptyHelper?: string
}) {
  const picker = useRef<HTMLInputElement>(null)
  const parsed = parseLooseDate(value)
  const invalid = !!value.trim() && !parsed

  const normalize = (text: string) => {
    const day = parseLooseDate(text)
    onChange(day ? formatDay(day) : text)
  }

  const openPicker = () => {
    const input = picker.current
    if (!input) return
    input.value = parsed ? isoDay(parsed) : ''
    try {
      input.showPicker()
    } catch {
      input.click()
    }
  }

  return (
    <TextField size="small" fullWidth label={label} value={value} error={invalid}
               placeholder="e.g. 6/26/2009 or Jun 26 2009"
               helperText={invalid ? 'Could not read this date' : parsed ? describeDay(parsed) : emptyHelper}
               onChange={e => onChange(e.target.value)}
               onBlur={() => normalize(value)}
               onKeyDown={e => { if (e.key === 'Enter') normalize(value) }}
               onPaste={e => {
                 const text = e.clipboardData.getData('text')
                 if (parseLooseDate(text)) {
                   e.preventDefault()
                   normalize(text)
                 }
               }}
               slotProps={{
                 inputLabel: { shrink: true },
                 input: {
                   endAdornment: (
                     <InputAdornment position="end">
                       <Tooltip title="Pick a date">
                         <IconButton size="small" edge="end" onClick={openPicker}><CalendarIcon fontSize="small" /></IconButton>
                       </Tooltip>
                       <input ref={picker} type="date" tabIndex={-1} aria-hidden
                              style={{ position: 'absolute', opacity: 0, width: 0, height: 0, pointerEvents: 'none', right: 0, bottom: 0 }}
                              onChange={e => {
                                const day = parseLooseDate(e.target.value)
                                if (day) onChange(formatDay(day))
                              }} />
                     </InputAdornment>
                   ),
                 },
               }} />
  )
}
