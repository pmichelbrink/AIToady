import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { AUTH_REQUIRED_EVENT, getJson } from './api'
import type { ModelList, Session, SourceSummary } from './types'

interface AppDataValue {
  session: Session | null
  sources: SourceSummary[]
  models: ModelList | null
  error: string | null
  refreshSession: () => Promise<void>
  refreshSources: () => Promise<void>
  refreshModels: () => Promise<void>
}

const AppDataContext = createContext<AppDataValue | null>(null)

export function AppDataProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(null)
  const [sources, setSources] = useState<SourceSummary[]>([])
  const [models, setModels] = useState<ModelList | null>(null)
  const [error, setError] = useState<string | null>(null)

  const refreshSession = useCallback(async () => {
    try {
      setSession(await getJson<Session>('/api/session'))
      setError(null)
    } catch (e) {
      setError((e as Error).message)
    }
  }, [])

  const refreshSources = useCallback(async () => {
    try {
      setSources(await getJson<SourceSummary[]>('/api/sources'))
    } catch (e) {
      setError((e as Error).message)
    }
  }, [])

  const refreshModels = useCallback(async () => {
    try {
      setModels(await getJson<ModelList>('/api/models'))
    } catch (e) {
      setError((e as Error).message)
    }
  }, [])

  useEffect(() => {
    void refreshSession()
    const onAuthRequired = () => void refreshSession()
    window.addEventListener(AUTH_REQUIRED_EVENT, onAuthRequired)
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, onAuthRequired)
  }, [refreshSession])

  // Data endpoints need authorization, so load them only once the session allows it.
  const authorized = session?.authorized ?? false
  useEffect(() => {
    if (!authorized) return
    void refreshSources()
    void refreshModels()
  }, [authorized, refreshSources, refreshModels])

  return (
    <AppDataContext.Provider value={{ session, sources, models, error, refreshSession, refreshSources, refreshModels }}>
      {children}
    </AppDataContext.Provider>
  )
}

export function useAppData(): AppDataValue {
  const value = useContext(AppDataContext)
  if (!value) throw new Error('useAppData must be used inside AppDataProvider')
  return value
}
