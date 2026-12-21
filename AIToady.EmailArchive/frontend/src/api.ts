import type { QueryEvent } from './types'

/** Fired when the server says this browser needs an access code (e.g. the host revoked it). */
export const AUTH_REQUIRED_EVENT = 'aitoady-mail:auth-required'

async function check(response: Response): Promise<Response> {
  if (response.ok) return response
  if (response.status === 401) window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT))
  let message = `${response.status} ${response.statusText}`
  try {
    const body = await response.json()
    message = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
  } catch {
    /* not JSON */
  }
  throw new Error(message)
}

export async function getJson<T>(url: string): Promise<T> {
  return (await check(await fetch(url))).json() as Promise<T>
}

export async function postJson<T>(url: string, body: unknown): Promise<T> {
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return (await check(response)).json() as Promise<T>
}

export async function deleteJson<T>(url: string): Promise<T> {
  return (await check(await fetch(url, { method: 'DELETE' }))).json() as Promise<T>
}

export interface QueryBody {
  source: string
  model: string
  question: string
  history: { role: 'user' | 'assistant'; content: string }[]
}

/** POST a question and call onEvent for each NDJSON event as it streams in. */
export function streamQuery(body: QueryBody, onEvent: (event: QueryEvent) => void, signal: AbortSignal): Promise<void> {
  return streamNdjson('/api/query', body, onEvent, signal)
}

export async function streamNdjson<E>(url: string, body: unknown, onEvent: (event: E) => void,
                                      signal: AbortSignal): Promise<void> {
  const response = await check(await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  }))
  if (!response.body) throw new Error('The server sent no response.')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let newline: number
    while ((newline = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, newline).trim()
      buffer = buffer.slice(newline + 1)
      if (line) onEvent(JSON.parse(line) as E)
    }
  }
  if (buffer.trim()) onEvent(JSON.parse(buffer) as E)
}
