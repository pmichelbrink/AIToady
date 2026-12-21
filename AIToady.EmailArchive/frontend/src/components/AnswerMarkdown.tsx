import { useMemo, type ReactNode } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import Box from '@mui/material/Box'
import Chip from '@mui/material/Chip'
import Tooltip from '@mui/material/Tooltip'

/** Turn "[2]" citations into links the markdown renderer shows as chips. */
function linkCitations(text: string): string {
  return text.replace(/\[(\d{1,3})\](?!\()/g, '[$1](#cite-$1)')
}

/** An LLM answer as markdown, with [n] citations shown as clickable chips. */
export default function AnswerMarkdown({ text, onCite, citeTitle }: {
  text: string
  onCite: (n: number) => void
  citeTitle: (n: number) => string | undefined
}) {
  const components = useMemo(() => ({
    a: ({ href, children }: { href?: string; children?: ReactNode }) => {
      const match = href?.match(/^#cite-(\d+)$/)
      if (match) {
        const n = Number(match[1])
        const title = citeTitle(n)
        return (
          <Tooltip title={title ?? ''}>
            <Chip size="small" label={match[1]} color="primary" variant="outlined" clickable={!!title}
                  onClick={() => title && onCite(n)} sx={{ height: 20, mx: 0.25, fontSize: 12 }} />
          </Tooltip>
        )
      }
      return <a href={href} target="_blank" rel="noreferrer">{children}</a>
    },
  }), [onCite, citeTitle])

  return (
    <Box sx={{ '& p': { my: 1 }, '& p:first-of-type': { mt: 0 }, '& pre': { overflow: 'auto' },
               '& table': { borderCollapse: 'collapse' }, '& td, & th': { border: 1, borderColor: 'divider', px: 1 } }}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>{linkCitations(text)}</ReactMarkdown>
    </Box>
  )
}
