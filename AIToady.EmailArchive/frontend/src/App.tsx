import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import AppBar from '@mui/material/AppBar'
import Box from '@mui/material/Box'
import Chip from '@mui/material/Chip'
import CircularProgress from '@mui/material/CircularProgress'
import IconButton from '@mui/material/IconButton'
import Tab from '@mui/material/Tab'
import Tabs from '@mui/material/Tabs'
import Toolbar from '@mui/material/Toolbar'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import { useColorScheme } from '@mui/material/styles'
import DarkModeIcon from '@mui/icons-material/DarkModeOutlined'
import LightModeIcon from '@mui/icons-material/LightModeOutlined'
import ComputerIcon from '@mui/icons-material/ComputerOutlined'
import LanIcon from '@mui/icons-material/LanOutlined'
import { AppDataProvider, useAppData } from './AppData'
import AccessGate from './components/AccessGate'
import HostAccess from './components/HostAccess'
import AskPage from './pages/AskPage'
import DetailsSearchPage from './pages/DetailsSearchPage'
import ExtractPage from './pages/ExtractPage'
import IndexPage from './pages/IndexPage'

function ThemeToggle() {
  const { mode, systemMode, setMode } = useColorScheme()
  const effective = mode === 'system' ? systemMode : mode
  return (
    <Tooltip title={effective === 'dark' ? 'Light theme' : 'Dark theme'}>
      <IconButton color="inherit" onClick={() => setMode(effective === 'dark' ? 'light' : 'dark')}>
        {effective === 'dark' ? <LightModeIcon /> : <DarkModeIcon />}
      </IconButton>
    </Tooltip>
  )
}

function Shell() {
  const { session, error } = useAppData()
  const location = useLocation()
  const navigate = useNavigate()
  const isHost = session?.isHost ?? false
  const authorized = session?.authorized ?? false
  const tabs = authorized ? [{ path: '/', label: 'Ask' }, { path: '/search', label: 'Email Details Search' }] : []
  if (isHost) tabs.push({ path: '/extract', label: 'Extract' }, { path: '/index', label: 'Vector Index' })
  const current = tabs.some(t => t.path === location.pathname) ? location.pathname : '/'

  return (
    <Box sx={{ minHeight: '100vh', display: 'flex', flexDirection: 'column', bgcolor: 'background.default' }}>
      <AppBar position="sticky" color="inherit" sx={{ borderBottom: 1, borderColor: 'divider' }}>
        <Toolbar sx={{ gap: 2 }}>
          <Box component="img" src="/toady.png" alt="" sx={{ width: 36, height: 36, borderRadius: '50%' }} />
          <Typography variant="h6" sx={{ mr: 2, whiteSpace: 'nowrap' }}>AIToady Mail</Typography>
          {tabs.length > 0 ? (
            <Tabs value={current} onChange={(_, path: string) => navigate(path)} sx={{ flexGrow: 1 }}>
              {tabs.map(t => <Tab key={t.path} value={t.path} label={t.label} />)}
            </Tabs>
          ) : <Box sx={{ flexGrow: 1 }} />}
          {isHost && session?.accessCodeRequired && <HostAccess />}
          {session && (
            <Tooltip title={isHost ? 'Extraction and indexing are available on this machine'
                                   : `Connected to ${session.hostName}. Extraction and indexing are only available on the host.`}>
              <Chip size="small" variant="outlined" icon={isHost ? <ComputerIcon /> : <LanIcon />}
                    label={isHost ? 'Host' : session.hostName} />
            </Tooltip>
          )}
          <ThemeToggle />
        </Toolbar>
      </AppBar>
      <Box component="main" sx={{ flexGrow: 1, p: { xs: 1.5, md: 3 }, width: '100%', maxWidth: 1600, mx: 'auto' }}>
        {error && !session ? (
          <Typography color="error">Cannot reach the server: {error}</Typography>
        ) : !session ? (
          <Box sx={{ display: 'grid', placeItems: 'center', height: '50vh' }}><CircularProgress /></Box>
        ) : !authorized ? (
          <AccessGate />
        ) : (
          <Routes>
            <Route path="/" element={<AskPage />} />
            <Route path="/search" element={<DetailsSearchPage />} />
            <Route path="/attachments" element={<Navigate to="/search" replace />} />
            <Route path="/extract" element={isHost ? <ExtractPage /> : <Navigate to="/" replace />} />
            <Route path="/index" element={isHost ? <IndexPage /> : <Navigate to="/" replace />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        )}
      </Box>
    </Box>
  )
}

export default function App() {
  return (
    <AppDataProvider>
      <Shell />
    </AppDataProvider>
  )
}
