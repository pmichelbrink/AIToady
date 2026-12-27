export interface Session {
  isHost: boolean
  authorized: boolean
  accessCodeRequired: boolean
  hostName: string
  defaultChatModel: string
  defaultEmbeddingModel: string
}

export interface SourceSummary {
  slug: string
  name: string
  created: string
  path: string
  threads: number
  messages: number
  indexedThreads: number
  pendingThreads: number
  chunks: number
  embeddingModel: string | null
  lastExtraction: string | null
}

export interface ModelInfo {
  id: string
  provider: string
  name: string
  kind: 'chat' | 'embedding'
  size: number | null
  details: string
}

export interface ProviderStatus {
  name: string
  type: string
  url: string
  available: boolean
  error: string | null
  models: number
}

export interface ModelList {
  models: ModelInfo[]
  providers: ProviderStatus[]
}

export interface SourceAttachment {
  filename: string
  size: number
  contentType: string
  url: string
}

export interface SourceRef {
  n: number
  threadId: string
  messageKey: string
  subject: string
  from: string
  fromAddress: string
  date: string | null
  snippet: string
  attachments: SourceAttachment[]
}

export interface LogEntry {
  seq: number
  time: string
  level: 'info' | 'warning' | 'error'
  message: string
}

export interface JobSnapshot {
  id: string
  kind: 'extract' | 'index' | 'remove' | 'clean'
  source: string
  status: 'running' | 'completed' | 'failed' | 'cancelled'
  started: string
  finished: string | null
  error: string | null
  elapsedSeconds: number
  etaSeconds: number | null
  progress: number
  rate: number | null
  rateUnit: string | null
  current: string
  stats: Record<string, number>
  log: LogEntry[]
  lastSeq: number
}

export interface Person {
  name: string
  address: string
}

export interface Attachment {
  filename: string
  contentType: string
  size: number
  sha256: string
  path: string
  contentId: string | null
  disposition: string
}

export interface ThreadMessage {
  key: string
  messageId: string | null
  date: string | null
  from: Person | null
  to: Person[]
  cc: Person[]
  subject: string
  labels: string[]
  bodyText: string | null
  cleanText: string
  signature: string
  quotedTextRemoved: boolean
  attachments: Attachment[]
}

export interface ThreadDoc {
  threadId: string
  subject: string
  participants: Person[]
  firstDate: string | null
  lastDate: string | null
  messageCount: number
  messages: ThreadMessage[]
}

export interface ArchiveRun {
  id: number
  path: string
  size: number
  started: string
  finished: string | null
  status: string
  messages: number
  new_messages: number
  duplicates: number
  errors: number
  skipped: number | null
}

export interface PendingAccess {
  id: string
  code: string
  name: string
  ip: string
  userAgent: string
  expiresInSeconds: number
}

export interface AccessOutcome {
  seq: number
  requestId: string
  name: string
  ip: string
  result: 'approved' | 'denied' | 'expired'
  at: string
}

export interface AccessRequests {
  pending: PendingAccess[]
  outcomes: AccessOutcome[]
  lastSeq: number
}

export interface Device {
  id: number
  name: string
  ip: string | null
  userAgent: string | null
  created: string
  lastSeen: string | null
}

export interface FoundAttachment {
  filename: string
  diskName: string
  diskPath: string
  sha256: string
  contentType: string | null
  size: number | null
  disposition: string | null
  matched: boolean
  url: string
}

export interface FoundMessage {
  threadId: string
  messageKey: string
  date: string | null
  from: string
  fromAddress: string
  to: string
  subject: string
  snippet: string
  attachments: FoundAttachment[]
}

export interface DetailsSearchResult {
  total: number
  offset: number
  snippetMarkers: [string, string]
  results: FoundMessage[]
}

export type ResultsEvent =
  | { type: 'progress'; message: string; step: number; steps: number }
  | { type: 'token'; text: string }
  | { type: 'thinking' }
  | { type: 'done'; emails: number; passes: number }
  | { type: 'error'; message: string }

export type QueryEvent =
  | { type: 'filter'; description: string; total: number | null; dropped: string | null }
  | { type: 'progress'; message: string; step: number; steps: number }
  | { type: 'notice'; message: string }
  | { type: 'sources'; sources: SourceRef[] }
  | { type: 'token'; text: string }
  | { type: 'thinking' }
  | { type: 'done' }
  | { type: 'error'; message: string }
