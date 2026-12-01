import { useState, useEffect } from 'react'
import { getAnalysts, getAssignments, redistributeAssignments, assignPortfolio } from '../api/api'

// Admin only: which analyst covers which portfolio.
//   - "Redistribute randomly" shuffles every portfolio and deals them out evenly
//   - each row's dropdown moves one portfolio to another analyst
function AssignmentsPage() {
  const [analysts, setAnalysts] = useState([])
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [savingId, setSavingId] = useState(null)
  const [message, setMessage] = useState(null)
  const [error, setError] = useState(null)
  const [changed, setChanged] = useState(new Set())   // rows that moved in the last shuffle

  const reload = async () => {
    const [a, r] = await Promise.all([getAnalysts(), getAssignments()])
    setAnalysts(a)
    setRows(r)
  }

  useEffect(() => {
    reload()
      .catch(err => setError(err.message))
      .finally(() => setLoading(false))
  }, [])

  const handleRedistribute = async () => {
    if (!window.confirm('Shuffle ALL portfolios across the analysts? Current assignments will be replaced.')) return
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const before = Object.fromEntries(rows.map(r => [r.portfolio_id, r.user_id]))
      const res = await redistributeAssignments()
      setChanged(new Set(res.assignments.filter(r => before[r.portfolio_id] !== r.user_id).map(r => r.portfolio_id)))
      setRows(res.assignments)
      setAnalysts(await getAnalysts())
      setMessage(`🎲 ${res.message}`)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const handleAssign = async (portfolioId, userId) => {
    setSavingId(portfolioId)
    setError(null)
    setMessage(null)
    try {
      const res = await assignPortfolio(portfolioId, userId)
      await reload()
      setChanged(new Set([portfolioId]))
      const name = analysts.find(a => a.user_id === res.user_id)?.full_name ?? res.username
      setMessage(`Portfolio ${portfolioId} is now assigned to ${name}`)
    } catch (err) {
      setError(err.message)
    } finally {
      setSavingId(null)
    }
  }

  if (loading) return <p>Loading assignments...</p>

  const unassigned = rows.filter(r => !r.user_id).length
  const maxCount = Math.max(1, ...analysts.map(a => a.portfolio_count))

  return (
    <div>
      <h1>Portfolio Assignments</h1>

      <div className="assign-toolbar">
        <p className="empty-hint" style={{ margin: 0 }}>
          Each portfolio is covered by one analyst. Analysts only see — and can only trade, analyse
          or ask the AI about — the portfolios assigned to them.
        </p>
        <button className="btn-primary" onClick={handleRedistribute} disabled={busy || analysts.length === 0}>
          {busy ? 'Shuffling…' : '🎲 Redistribute randomly'}
        </button>
      </div>

      {message && <div className="assign-message" role="status">{message}</div>}
      {error && <div className="login-error" role="alert">{error}</div>}

      {/* --- One card per analyst --- */}
      <div className="stat-row">
        {analysts.map(a => (
          <div className="stat-card" key={a.user_id}>
            <div className="stat-label">{a.full_name}</div>
            <div className="stat-value">{a.portfolio_count}</div>
            <div className="stat-sub">
              portfolio{a.portfolio_count === 1 ? '' : 's'} · @{a.username}
              {!a.is_active && ' · inactive'}
            </div>
            <div className="assign-bar" aria-hidden="true">
              <div style={{ width: `${(a.portfolio_count / maxCount) * 100}%` }} />
            </div>
          </div>
        ))}
        <div className="stat-card">
          <div className="stat-label">Unassigned</div>
          <div className="stat-value">{unassigned}</div>
          <div className="stat-sub">of {rows.length} portfolios</div>
        </div>
      </div>

      {/* --- Portfolio → analyst table --- */}
      <div className="chart-panel">
        <h3 className="chart-title">Who covers which portfolio</h3>
        <p className="chart-caption">Change an analyst in the dropdown — it is saved straight away.</p>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr style={{ borderBottom: '2px solid #e2e8f0', textAlign: 'left' }}>
              <th style={{ padding: '8px' }}>ID</th>
              <th>Portfolio</th>
              <th>Style</th>
              <th>Analyst</th>
              <th>Assigned</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(r => (
              <tr key={r.portfolio_id}
                  className={changed.has(r.portfolio_id) ? 'assign-row-changed' : ''}
                  style={{ borderBottom: '1px solid #f0f0f0' }}>
                <td style={{ padding: '8px' }}>{r.portfolio_id}</td>
                <td>{r.portfolio_name}</td>
                <td>{r.investment_style && <span className="chip">{r.investment_style}</span>}</td>
                <td>
                  <select
                    className="assign-select"
                    value={r.user_id ?? ''}
                    disabled={savingId === r.portfolio_id || busy}
                    onChange={e => handleAssign(r.portfolio_id, e.target.value)}
                    aria-label={`Analyst for ${r.portfolio_name}`}
                  >
                    {!r.user_id && <option value="">— Unassigned —</option>}
                    {analysts.filter(a => a.is_active || a.user_id === r.user_id).map(a => (
                      <option key={a.user_id} value={a.user_id}>{a.full_name}</option>
                    ))}
                  </select>
                </td>
                <td style={{ color: '#718096', fontSize: '13px' }}>
                  {r.assigned_at
                    ? `${new Date(r.assigned_at).toLocaleString()} · by ${r.assigned_by}`
                    : '—'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export default AssignmentsPage
