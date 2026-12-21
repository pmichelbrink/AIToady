import { useState } from 'react'
import Box from '@mui/material/Box'
import Card from '@mui/material/Card'
import CardActionArea from '@mui/material/CardActionArea'
import IconButton from '@mui/material/IconButton'
import Stack from '@mui/material/Stack'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import ArchiveIcon from '@mui/icons-material/FolderZipOutlined'
import AudioIcon from '@mui/icons-material/AudioFileOutlined'
import DescriptionIcon from '@mui/icons-material/DescriptionOutlined'
import DownloadIcon from '@mui/icons-material/DownloadOutlined'
import FileIcon from '@mui/icons-material/InsertDriveFileOutlined'
import ImageIcon from '@mui/icons-material/ImageOutlined'
import MailIcon from '@mui/icons-material/MailOutline'
import PdfIcon from '@mui/icons-material/PictureAsPdfOutlined'
import SlideshowIcon from '@mui/icons-material/SlideshowOutlined'
import TableIcon from '@mui/icons-material/TableChartOutlined'
import VideoIcon from '@mui/icons-material/VideoFileOutlined'
import { formatBytes } from '../format'

const PREVIEW_EXT = /\.(jpe?g|png|gif|webp|bmp|tiff?|ico|pdf)$/i
const INLINE_EXT = /\.(jpe?g|png|gif|webp|bmp|pdf)$/i
// Types the server lets open in a browser tab (mail programs also send "image/jpg" and "image/pjpeg").
const INLINE_TYPE = /^(image\/(jpe?g|pjpeg|png|gif|webp|bmp)|application\/pdf)$/

/** Alternative renderings of the email body (AMP), not real attachments. */
export function isBodyPart(contentType: string | null): boolean {
  return ['text/x-amp-html', 'text/watch-html'].includes((contentType ?? '').toLowerCase())
}

/**
 * Worth asking the server for a thumbnail? The server decides from the file's contents, so any
 * declared image type (except SVG) or PDF qualifies, as does an image or PDF file name.
 */
export function canPreview(contentType: string | null, filename: string): boolean {
  const type = (contentType ?? '').toLowerCase()
  if (type === 'image/svg+xml') return false
  return type.startsWith('image/') || type === 'application/pdf' || PREVIEW_EXT.test(filename)
}

function iconFor(contentType: string | null, filename: string, size: 'small' | 'large') {
  const type = (contentType ?? '').toLowerCase()
  const name = filename.toLowerCase()
  const props = { fontSize: size, color: 'action' } as const
  if (type === 'application/pdf' || name.endsWith('.pdf')) return <PdfIcon {...props} />
  if (type.startsWith('image/')) return <ImageIcon {...props} />
  if (type.startsWith('video/')) return <VideoIcon {...props} />
  if (type.startsWith('audio/')) return <AudioIcon {...props} />
  if (type === 'message/rfc822' || name.endsWith('.eml')) return <MailIcon {...props} />
  if (/\.(xlsx?|csv|ods)$/.test(name) || type.includes('spreadsheet')) return <TableIcon {...props} />
  if (/\.(pptx?|odp|key)$/.test(name) || type.includes('presentation')) return <SlideshowIcon {...props} />
  if (/\.(docx?|odt|rtf|txt|pages)$/.test(name) || type.includes('word') || type.startsWith('text/')) {
    return <DescriptionIcon {...props} />
  }
  if (/\.(zip|7z|rar|gz|tar)$/.test(name) || type.includes('zip') || type.includes('compressed')) return <ArchiveIcon {...props} />
  return <FileIcon {...props} />
}

export interface PreviewAttachment {
  sha256: string
  filename: string
  contentType: string | null
  size: number | null
  url: string          // download URL from the server (".../attachments/<sha>?name=...")
}

function urls(source: string, a: PreviewAttachment) {
  const type = (a.contentType ?? '').toLowerCase()
  const inline = INLINE_EXT.test(a.filename) || INLINE_TYPE.test(type)
  return {
    thumbnail: `/api/sources/${source}/attachments/${a.sha256}/thumbnail`,
    // Images and PDFs open in a new tab; others download.
    open: inline ? `${a.url}&inline=1&type=${encodeURIComponent(type)}` : a.url,
    inline,
  }
}

function Thumb({ source, a, iconSize }: { source: string; a: PreviewAttachment; iconSize: 'small' | 'large' }) {
  const [failed, setFailed] = useState(false)
  if (failed || !canPreview(a.contentType, a.filename)) return iconFor(a.contentType, a.filename, iconSize)
  return (
    <Box component="img" src={urls(source, a).thumbnail} alt="" loading="lazy" onError={() => setFailed(true)}
         sx={{ width: '100%', height: '100%', objectFit: 'contain', display: 'block' }} />
  )
}

/** A preview tile for the conversation viewer: thumbnail (or file-type icon), name, size, download. */
export function AttachmentTile({ source, a, title }: { source: string; a: PreviewAttachment; title?: string }) {
  const { open, inline } = urls(source, a)
  return (
    <Card sx={{ width: 160, display: 'flex', flexDirection: 'column' }}>
      <Tooltip title={title ?? (inline ? 'Open' : 'Download')}>
        <CardActionArea component="a" href={open} target={inline ? '_blank' : undefined} rel="noreferrer">
          <Box sx={{ height: 120, display: 'grid', placeItems: 'center', bgcolor: 'action.hover', p: 0.5 }}>
            <Thumb source={source} a={a} iconSize="large" />
          </Box>
        </CardActionArea>
      </Tooltip>
      <Stack direction="row" sx={{ alignItems: 'flex-start', p: 1, gap: 0.5 }}>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography variant="body2" title={a.filename}
                      sx={{ overflowWrap: 'anywhere', display: '-webkit-box', WebkitLineClamp: 2,
                            WebkitBoxOrient: 'vertical', overflow: 'hidden', lineHeight: 1.3 }}>
            {a.filename}
          </Typography>
          <Typography variant="caption" color="text.secondary">{formatBytes(a.size)}</Typography>
        </Box>
        <Tooltip title="Download">
          <IconButton size="small" component="a" href={a.url} sx={{ mt: -0.5, mr: -0.5 }}>
            <DownloadIcon fontSize="inherit" />
          </IconButton>
        </Tooltip>
      </Stack>
    </Card>
  )
}

/** A small square preview for table rows. */
export function AttachmentThumbnail({ source, a, size = 36 }: { source: string; a: PreviewAttachment; size?: number }) {
  const { open, inline } = urls(source, a)
  return (
    <Tooltip title={inline ? 'Open' : 'Download'}>
      <Box component="a" href={open} target={inline ? '_blank' : undefined} rel="noreferrer"
           sx={{ width: size, height: size, flexShrink: 0, display: 'grid', placeItems: 'center', overflow: 'hidden',
                 borderRadius: 1, border: 1, borderColor: 'divider', bgcolor: 'action.hover' }}>
        <Thumb source={source} a={a} iconSize="small" />
      </Box>
    </Tooltip>
  )
}
