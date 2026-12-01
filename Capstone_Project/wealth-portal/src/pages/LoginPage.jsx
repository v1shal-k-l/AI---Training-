import { useState } from 'react'
import { login } from '../api/api'

// Demo accounts created by migrations/004_auth_and_assignments.sql — click one to fill the form
const DEMO_ACCOUNTS = [
  { username: 'admin', password: 'admin123', label: 'Admin', note: 'All portfolios · assignments' },
  { username: 'analyst1', password: 'analyst123', label: 'Analyst 1', note: 'Assigned portfolios only' },
  { username: 'analyst2', password: 'analyst123', label: 'Analyst 2', note: 'Assigned portfolios only' },
  { username: 'analyst3', password: 'analyst123', label: 'Analyst 3', note: 'Assigned portfolios only' },
]

function LoginPage({ onLogin, theme, onToggleTheme, notice }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  const handleSubmit = async (e) => {
    e.preventDefault()
    if (!username.trim() || !password) {
      setError('Enter your username and password')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const user = await login(username.trim(), password)
      onLogin(user)
    } catch (err) {
      setError(err.message === 'Failed to fetch'
        ? 'Cannot reach the backend — is it running on http://localhost:8000?'
        : err.message)
      setBusy(false)
    }
  }

  const fillDemo = (account) => {
    setUsername(account.username)
    setPassword(account.password)
    setError(null)
  }

  return (
    <div className="login-screen">
      <button
        className="theme-toggle login-theme-toggle"
        onClick={onToggleTheme}
        aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
      >
        {theme === 'dark' ? '☀️' : '🌙'}
      </button>

      <div className="login-card">
        {/* --- Left: what this portal is --- */}
        <section className="login-brand">
          <div className="login-logo">💼 Wealth Portal</div>
          <h2 className="login-tagline">AI-powered wealth &amp; asset management</h2>
          <ul className="login-features">
            <li><span>📊</span> Portfolio holdings, allocation and trades</li>
            <li><span>✨</span> AI Committee reviews and Ask AI copilot</li>
            <li><span>🔍</span> Every AI run traced and observable</li>
            <li><span>🔐</span> Each analyst sees only their assigned portfolios</li>
          </ul>
          <p className="login-disclaimer">Educational project · synthetic data · not investment advice</p>
        </section>

        {/* --- Right: sign-in form --- */}
        <section className="login-form-side">
          <h1 className="login-title">Sign in</h1>
          <p className="login-subtitle">Use your analyst or admin account to continue.</p>

          {notice && !error && <div className="login-notice" role="status">{notice}</div>}

          <form onSubmit={handleSubmit} className="login-form" noValidate>
            <label className="field-label" htmlFor="login-username">Username</label>
            <input
              id="login-username"
              className="login-input"
              autoComplete="username"
              autoFocus
              value={username}
              onChange={e => setUsername(e.target.value)}
              placeholder="e.g. analyst1"
            />

            <label className="field-label" htmlFor="login-password">Password</label>
            <div className="login-password-row">
              <input
                id="login-password"
                className="login-input"
                type={showPassword ? 'text' : 'password'}
                autoComplete="current-password"
                value={password}
                onChange={e => setPassword(e.target.value)}
                placeholder="••••••••"
              />
              <button
                type="button"
                className="login-show-btn"
                onClick={() => setShowPassword(s => !s)}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
              >
                {showPassword ? 'Hide' : 'Show'}
              </button>
            </div>

            {error && <div className="login-error" role="alert">{error}</div>}

            <button type="submit" className="btn-primary login-submit" disabled={busy}>
              {busy ? 'Signing in…' : 'Sign in →'}
            </button>
          </form>

          <div className="login-demo">
            <div className="login-demo-title">Demo accounts</div>
            <div className="login-demo-grid">
              {DEMO_ACCOUNTS.map(a => (
                <button
                  key={a.username}
                  type="button"
                  className={`login-demo-btn ${username === a.username ? 'selected' : ''}`}
                  onClick={() => fillDemo(a)}
                >
                  <strong>{a.label}</strong>
                  <span>{a.note}</span>
                </button>
              ))}
            </div>
          </div>
        </section>
      </div>
    </div>
  )
}

export default LoginPage
