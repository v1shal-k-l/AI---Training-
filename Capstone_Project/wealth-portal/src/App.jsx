import { useState, useEffect, useCallback } from 'react'
import { BrowserRouter, Routes, Route, NavLink, Navigate } from 'react-router-dom'
import PortfolioOverview from './pages/PortfolioOverview'
import HoldingsPage from './pages/HoldingsPage'
import InsightsPage from './pages/InsightsPage'
import DashboardPage from './pages/DashboardPage'
import TraceExplorer from './pages/TraceExplorer'
import FeedbackPage from './pages/FeedbackPage'
import LoginPage from './pages/LoginPage'
import AssignmentsPage from './pages/AssignmentsPage'
import CopilotPanel from './components/CopilotPanel'
import { getMe, getToken, logout, setUnauthorizedHandler } from './api/api'


// Starting theme: the user's last choice, otherwise their OS setting
function initialTheme() {
  try {
    const saved = localStorage.getItem('theme')
    if (saved === 'light' || saved === 'dark') return saved
  } catch {
    // storage blocked (private window etc.) — fall through
  }
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

const initials = name => name.split(/\s+/).map(w => w[0]).join('').slice(0, 2).toUpperCase()

function App() {
  const [theme, setTheme] = useState(initialTheme)

  // 🔐 Signed-in user: undefined = still checking the saved token, null = signed out
  const [user, setUser] = useState(getToken() ? undefined : null)
  const [notice, setNotice] = useState(null)   // message on the login page ("session expired")

  // Put the theme on <html data-theme="..."> so App.css can switch colors
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try {
      localStorage.setItem('theme', theme)
    } catch {
      // not saved — the toggle still works for this visit
    }
  }, [theme])

  // A token saved from an earlier visit: ask the backend who it belongs to
  useEffect(() => {
    if (user !== undefined) return
    getMe()
      .then(setUser)
      .catch(() => { logout(); setUser(null) })
  }, [user])

  // Any 401 from the backend (expired token, account disabled) → back to the login page
  useEffect(() => {
    setUnauthorizedHandler(() => {
      setNotice('Your session has ended — please sign in again.')
      setUser(null)
    })
  }, [])

  const handleLogin = useCallback(async () => {
    setNotice(null)
    setUser(await getMe())          // includes portfolio_ids
  }, [])

  const handleLogout = () => {
    logout()
    setNotice('You have been signed out.')
    setUser(null)
  }

  const toggleTheme = () => setTheme(theme === 'dark' ? 'light' : 'dark')

  if (user === undefined) {
    return <div className="login-screen"><p className="empty-hint">Checking your session…</p></div>
  }

  if (user === null) {
    return <LoginPage onLogin={handleLogin} theme={theme} onToggleTheme={toggleTheme} notice={notice} />
  }

  const isAdmin = user.role === 'ADMIN'

  return (
    // key: a different user gets a fresh app (no chat or page state left from the last one)
    <BrowserRouter key={user.user_id}>
      <nav style={{ display: 'flex', gap: '16px', padding: '16px',
                     borderBottom: '1px solid #e2e8f0' }}>
        <NavLink to="/">Portfolio</NavLink>
        <NavLink to="/holdings">Holdings</NavLink>
        <NavLink to="/insights">AI Committee</NavLink>
        <NavLink to="/dashboard">Observability</NavLink>
        <NavLink to="/trace">Trace Explorer</NavLink>
        <NavLink to="/feedback">Feedback</NavLink>
        {isAdmin && <NavLink to="/assignments">Assignments</NavLink>}
        <button
          className="theme-toggle"
          onClick={toggleTheme}
          aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
          title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        >
          {theme === 'dark' ? '☀️' : '🌙'}
        </button>
        <div className="nav-user" title={`Signed in as ${user.username}`}>
          <span className="nav-avatar" aria-hidden="true">{initials(user.full_name)}</span>
          <span className="nav-user-text">
            <span className="nav-user-name">{user.full_name}</span>
            <span className={`nav-role ${isAdmin ? 'admin' : ''}`}>
              {isAdmin ? 'Admin' : `Analyst · ${user.portfolio_ids.length} portfolio${user.portfolio_ids.length === 1 ? '' : 's'}`}
            </span>
          </span>
          <button className="nav-logout" onClick={handleLogout}>Sign out</button>
        </div>
      </nav>

      <main style={{ padding: '24px' }}>
        <Routes>
          <Route path="/" element={<PortfolioOverview user={user} />} />
          <Route path="/feedback/:runId?" element={<FeedbackPage />} />
          <Route path="/holdings/:portfolioId?" element={<HoldingsPage />} />
          <Route path="/insights/:portfolioId?" element={<InsightsPage />} />
          <Route path="/dashboard" element={<DashboardPage />} />
          <Route path="/trace/:runId?" element={<TraceExplorer />} />
          <Route path="/assignments" element={isAdmin ? <AssignmentsPage /> : <Navigate to="/" replace />} />
          <Route path="/login" element={<Navigate to="/" replace />} />
        </Routes>
      </main>

      {/* ✨ Ask AI — on every page; inside the router so it can read the URL and link to traces */}
      <CopilotPanel />
    </BrowserRouter>
  )
}

export default App
