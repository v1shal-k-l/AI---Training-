import { useState, useEffect, useRef } from 'react'
import { useParams, useNavigate, Link } from 'react-router-dom'
import ReactMarkdown from 'react-markdown'
import { getPortfolios, runCommittee } from '../api/api'
import { openCopilotWithReport } from '../components/copilotEvents'

// The committee members, in the order they work
const ROLES = [
  { key: 'analyst', icon: '📊', name: 'Analyst', job: 'Investigates what the portfolio holds' },
  { key: 'risk', icon: '⚠️', name: 'Risk Officer', job: 'Challenges it: what could go wrong?' },
  { key: 'chair', icon: '🧑‍⚖️', name: 'Chair', job: 'Writes the memo with recommendations' },
  { key: 'compliance', icon: '🛡️', name: 'Compliance', job: 'Checks every number before it reaches you' },
]

// Backend step names → labels for the timeline
const STEP_LABELS = {
  FACT_SHEET: '📋 Fact sheet',
  ANALYST: '📊 Analyst',
  RISK_OFFICER: '⚠️ Risk Officer',
  CHAIR_DRAFT: '🧑‍⚖️ Chair draft',
  COMPLIANCE_REVIEW: '🛡️ Compliance',
  CHAIR_REVISION: '✏️ Chair revision',
  COMPLIANCE_REVIEW_2: '🛡️ Compliance (2nd)',
}

// ---------- Keep results when you leave the page ----------
// Last result per portfolio, saved in this browser tab (survives page changes and refresh,
// cleared when the tab closes). Storage can be blocked (private mode) - then we just skip it.
function loadSaved(portfolioId) {
  try {
    return JSON.parse(sessionStorage.getItem(`committee:${portfolioId}`)) ?? null
  } catch {
    return null
  }
}
function saveResult(portfolioId, result) {
  try {
    sessionStorage.setItem(`committee:${portfolioId}`, JSON.stringify(result))
  } catch {
    // not saved - the result still shows until you leave the page
  }
}

// The portfolio you looked at last, so the navbar link (plain /insights) reopens it
function loadLastPortfolio() {
  try {
    return sessionStorage.getItem('committee:last')
  } catch {
    return null
  }
}
function saveLastPortfolio(portfolioId) {
  try {
    sessionStorage.setItem('committee:last', portfolioId)
  } catch {
    // not saved - you just pick the portfolio again
  }
}

// Committees still running, by portfolio id. Lives outside the page,
// so a run keeps going (and is picked up again) if you open another page meanwhile.
const running = {}   // portfolioId -> { promise, startedAt }


function InsightsPage() {
  const { portfolioId } = useParams()           // /insights/4 → "4"
  const navigate = useNavigate()

  const [portfolios, setPortfolios] = useState([])
  const [selectedId, setSelectedId] = useState(portfolioId ?? '')
  const [result, setResult] = useState(() => (portfolioId ? loadSaved(portfolioId) : null))
  const [loading, setLoading] = useState(false)
  const [startedAt, setStartedAt] = useState(null)   // when the running committee started
  const [seconds, setSeconds] = useState(0)
  const [error, setError] = useState(null)

  const shownId = useRef(selectedId)   // the portfolio on screen right now

  // Wait for a committee run and show its result - only if that portfolio is still on screen
  const follow = async (id) => {
    const run = running[id]
    setLoading(true)
    setStartedAt(run.startedAt)
    setError(null)
    try {
      const data = await run.promise
      if (shownId.current === id) setResult(data)
    } catch (err) {
      if (shownId.current === id) {
        setError(err.message || 'The committee could not finish. Check that the backend is running and try again.')
      }
    } finally {
      if (shownId.current === id) setLoading(false)
    }
  }

  useEffect(() => {
    // Opened from the navbar (/insights, no id)? Go back to the portfolio you looked at last.
    const last = loadLastPortfolio()
    if (!portfolioId && last) {
      navigate(`/insights/${last}`, { replace: true })   // this effect runs again with the id
      return
    }

    getPortfolios().then(data => {
      setPortfolios(data)
      // 🔐 Only portfolios assigned to you are in the list (the backend would answer 403)
      if (portfolioId && !data.some(p => p.portfolio_id === Number(portfolioId))) {
        setSelectedId('')
        shownId.current = ''
        setResult(null)
        setError(`Portfolio ${portfolioId} is not assigned to you.`)
        return
      }
      if (portfolioId) {
        saveLastPortfolio(portfolioId)
        setSelectedId(portfolioId)
        shownId.current = portfolioId
        setResult(loadSaved(portfolioId))
        if (running[portfolioId]) follow(portfolioId)   // came back while it was still running
      }
    })
  }, [portfolioId])   // eslint-disable-line react-hooks/exhaustive-deps

  // Show the seconds since the committee started (it takes ~20 s)
  useEffect(() => {
    if (!loading || !startedAt) return
    const tick = () => setSeconds(Math.round((Date.now() - startedAt) / 1000))
    const timer = setInterval(tick, 1000)
    return () => clearInterval(timer)
  }, [loading, startedAt])

  const handleSelect = (id) => {
    if (id) saveLastPortfolio(id)
    setSelectedId(id)
    shownId.current = id
    setResult(id ? loadSaved(id) : null)   // show this portfolio's last result, if any
    setError(null)
    setLoading(false)   // a run of the previous portfolio keeps going in the background
    // Put it in the URL, so "Back" from Trace Explorer returns to this portfolio.
    // The URL change re-runs the effect above, which picks up a run still going for this one.
    navigate(id ? `/insights/${id}` : '/insights', { replace: true })
  }

  const handleRun = () => {
    const id = selectedId
    if (!id || running[id]) return
    setResult(null)
    setSeconds(0)
    running[id] = {
      startedAt: Date.now(),
      promise: runCommittee(id)
        .then(data => { saveResult(id, data); return data })   // saved even if you left the page
        .finally(() => { delete running[id] }),
    }
    follow(id)
  }

  return (
    <div>
      <h1>AI Committee</h1>
      <p className="committee-intro">
        Four AI roles review a portfolio the way an investment committee does — and every
        number is checked against the database before the memo reaches you.
      </p>

      {/* Disclaimer banner — required by the rubric */}
      <div style={{
        padding: '12px 16px',
        backgroundColor: '#fffbeb',
        border: '1px solid #f6e05e',
        borderRadius: '8px',
        marginBottom: '24px',
        fontSize: '14px',
        color: '#741f10'
      }}>
        ⚠️ Educational draft based on synthetic data — not investment advice.
      </div>

      {/* Portfolio picker + run button */}
      <div style={{ display: 'flex', gap: '12px', marginBottom: '24px', flexWrap: 'wrap' }}>
        <select
          value={selectedId}
          onChange={(e) => handleSelect(e.target.value)}
          style={{
            padding: '8px 12px',
            borderRadius: '6px',
            border: '1px solid #cbd5e0',
            fontSize: '14px',
            minWidth: '250px'
          }}
        >
          <option value="">-- Select a portfolio --</option>
          {portfolios.map(p => (
            <option key={p.portfolio_id} value={p.portfolio_id}>
              {p.portfolio_name} ({p.investment_style})
            </option>
          ))}
        </select>
        <button className="btn-primary" onClick={handleRun} disabled={!selectedId || loading}>
          {loading ? `Committee in session… ${seconds}s` : '🏛️ Convene AI Committee'}
        </button>
      </div>

      {error && <div className="committee-error">{error}</div>}

      {/* While the committee works: the four members, waiting */}
      {loading && (
        <div className="committee-grid">
          {ROLES.map(role => (
            <div key={role.key} className="committee-card is-working">
              <div className="committee-role">{role.icon} {role.name}</div>
              <div className="committee-job">{role.job}</div>
              <div className="committee-skeleton"><i /><i /><i /></div>
            </div>
          ))}
        </div>
      )}

      {result && !loading && (
        <p className="committee-saved">
          🕒 Result from {new Date(result.created_at).toLocaleString()} — kept while this tab is open.
          Convene the committee again for a fresh review.
        </p>
      )}

      {result && !loading && <CommitteeResult result={result} />}
    </div>
  )
}


// ---------- The committee's result ----------
function CommitteeResult({ result }) {
  const blocked = !result.approved
  const firstReview = result.compliance[0]

  return (
    <div>
      {/* Run details */}
      <div className="committee-badges">
        <span style={badgeBlue}>Run: R-{result.run_id}</span>
        <span style={blocked ? badgeRed : badgeYellow}>{result.review_status}</span>
        <span style={badgeGray}>{(result.latency_ms / 1000).toFixed(1)}s</span>
        <span style={badgeGray}>{result.token_usage.toLocaleString()} tokens</span>
        <span style={badgeGray}>{result.model_id}</span>
        <span style={badgeGray}>{result.prompt_version}</span>
      </div>

      {/* How the committee worked: each step and its time */}
      <div className="committee-steps">
        {result.stages.map((s, i) => (
          <span key={i} className="committee-step-wrap">
            {i > 0 && <span className="committee-arrow">→</span>}
            <span className={`committee-step ${s.status === 'SUCCESS' ? '' : 'is-failed'}`}>
              {STEP_LABELS[s.name] ?? s.name} <small>{(s.ms / 1000).toFixed(1)}s</small>
            </span>
          </span>
        ))}
      </div>

      {/* Analyst + Risk Officer side by side */}
      <div className="committee-grid">
        <div className="committee-card">
          <div className="committee-role">📊 Analyst</div>
          <div className="committee-job">What the portfolio holds</div>
          <div className="committee-text"><ReactMarkdown>{result.analyst}</ReactMarkdown></div>
        </div>
        <div className="committee-card is-risk">
          <div className="committee-role">⚠️ Risk Officer</div>
          <div className="committee-job">What could go wrong</div>
          <div className="committee-text"><ReactMarkdown>{result.risk}</ReactMarkdown></div>
        </div>
      </div>

      {/* Compliance verdict */}
      <div className={`committee-card committee-compliance ${blocked ? 'is-blocked' : 'is-approved'}`}>
        <div className="committee-role">
          🛡️ Compliance — {blocked ? '❌ Blocked' : result.revised ? '✅ Approved after one revision' : '✅ Approved'}
        </div>

        {result.compliance.map((r, i) => (
          <div key={i} className="compliance-round">
            <strong>Review {i + 1}:</strong> {r.approved ? 'approved' : 'sent back to the Chair'}
            {r.issues.length > 0 && (
              <ul>{r.issues.map((issue, j) => <li key={j}>{issue}</li>)}</ul>
            )}
            {r.note && <div className="compliance-note">“{r.note}”</div>}
          </div>
        ))}
        {!firstReview.approved && !blocked && (
          <div className="compliance-note">
            The Chair fixed these problems and Compliance approved the new version.
          </div>
        )}
      </div>

      {/* The memo */}
      <div className="committee-card committee-memo">
        <div className="committee-role">🧑‍⚖️ Committee Memo {blocked && <span style={badgeRed}>BLOCKED</span>}</div>
        <div className="committee-job">Draft for the advisor — {result.portfolio_name} ({result.investment_style})</div>
        <div className="insight-markdown">
          <ReactMarkdown>{result.memo}</ReactMarkdown>
        </div>

        {result.revised && (
          <details className="committee-draft">
            <summary>See the first draft (before Compliance sent it back)</summary>
            <div className="insight-markdown"><ReactMarkdown>{result.draft_memo}</ReactMarkdown></div>
          </details>
        )}

        {/* Footer: next steps for this run */}
        <div className="insight-footer">
          <span>Check how the committee worked, or rate the memo.</span>
          <div className="footer-actions">
            {/* Opens ✨ Ask AI with this report already in its memory */}
            <button className="btn-secondary" onClick={() => openCopilotWithReport(result)}>
              💬 Ask about this report
            </button>
            <Link to={`/feedback/${result.run_id}`} className="btn-secondary">
              👍 Give Feedback
            </Link>
            <Link to={`/trace/${result.run_id}`} className="btn-primary">
              🔍 View Trace for R-{result.run_id} →
            </Link>
          </div>
        </div>
      </div>
    </div>
  )
}


// Badge styles — small colored labels
const badge = { padding: '4px 10px', borderRadius: '4px', fontSize: '12px' }
const badgeBlue = { ...badge, backgroundColor: '#ebf8ff', color: '#2b6cb0' }
const badgeYellow = { ...badge, backgroundColor: '#fefcbf', color: '#744210', fontWeight: 'bold' }
const badgeRed = { ...badge, backgroundColor: '#fed7d7', color: '#9b2c2c', fontWeight: 'bold' }
const badgeGray = { ...badge, backgroundColor: '#edf2f7', color: '#4a5568' }

export default InsightsPage
