import { useState } from 'react'
import { Link } from 'react-router-dom'
import { applyReconciliation } from '../api/api'
import { notifyHoldingsChanged } from './copilotEvents'

// 📎 A statement the AI has read, shown as a chat message in the Ask AI panel.
// Statement units vs database units, one row per symbol. The advisor ticks rows and
// presses Apply — that is the ONLY step that changes holdings (the AI never does).

const STATUS = {
  CHANGED:          { label: 'Changed',          cls: 'recon-changed' },
  NEW:              { label: 'New',              cls: 'recon-new' },
  NOT_IN_STATEMENT: { label: 'Missing',          cls: 'recon-missing' },   // held, but not in the statement
  UNKNOWN_ASSET:    { label: 'Unknown',          cls: 'recon-unknown' },   // symbol not in the assets table
  MATCH:            { label: 'Match',            cls: 'recon-match' },
}

// Rows that can be applied. NOT_IN_STATEMENT removes the holding, so it is never pre-ticked.
const APPLICABLE = ['CHANGED', 'NEW', 'NOT_IN_STATEMENT']
const PRESELECTED = ['CHANGED', 'NEW']

const fmt = (n) => (n === null || n === undefined ? '—' : Number(n).toLocaleString(undefined, { maximumFractionDigits: 4 }))
const signed = (n) => (n === null || n === undefined ? '—' : `${n > 0 ? '+' : ''}${fmt(n)}`)

function ReconciliationCard({ statement, onApplied }) {
  const [recon, setRecon] = useState(statement.reconciliation)
  const [selected, setSelected] = useState(
    () => new Set(statement.reconciliation.rows.filter(r => PRESELECTED.includes(r.status)).map(r => r.symbol))
  )
  const [applying, setApplying] = useState(false)
  const [result, setResult] = useState(null)   // { message, applied, skipped }
  const [error, setError] = useState(null)

  const applicable = recon.rows.filter(r => APPLICABLE.includes(r.status))
  const removing = applicable.filter(r => r.status === 'NOT_IN_STATEMENT' && selected.has(r.symbol))

  const toggle = (symbol) => {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(symbol)) next.delete(symbol)
      else next.add(symbol)
      return next
    })
  }

  const apply = async () => {
    const symbols = applicable.filter(r => selected.has(r.symbol)).map(r => r.symbol)
    if (!symbols.length || applying) return
    if (removing.length && !window.confirm(
      `This will REMOVE ${removing.map(r => r.symbol).join(', ')} from portfolio ${statement.portfolio_id}. Continue?`
    )) return

    setApplying(true)
    setError(null)
    try {
      const res = await applyReconciliation(statement.portfolio_id, statement.document_id, symbols)
      setResult(res)
      setRecon(res.reconciliation)
      setSelected(new Set())
      onApplied?.(res)
      if (res.applied.length) notifyHoldingsChanged(statement.portfolio_id)
    } catch (err) {
      setError(err.message)
    } finally {
      setApplying(false)
    }
  }

  const c = recon.counts

  return (
    <div className="copilot-msg copilot-msg-ai recon-card">
      <div className="recon-title">
        📄 <strong>{statement.file_name}</strong>
        <span className="recon-doc">D-{statement.document_id} · portfolio {statement.portfolio_id}</span>
      </div>

      <div className="recon-summary">
        {recon.in_sync
          ? '✅ The statement matches the database.'
          : `${c.CHANGED} changed · ${c.NEW} new · ${c.NOT_IN_STATEMENT} not in statement · ${c.MATCH} matching`}
        {c.UNKNOWN_ASSET > 0 && ` · ${c.UNKNOWN_ASSET} unknown`}
      </div>

      <div className="recon-table-wrap">
        <table className="recon-table">
          <thead>
            <tr>
              <th aria-label="Apply" />
              <th>Symbol</th>
              <th className="num">Database</th>
              <th className="num">Statement</th>
              <th className="num">Diff</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {recon.rows.map(r => {
              const canApply = APPLICABLE.includes(r.status)
              return (
                <tr key={r.symbol} className={STATUS[r.status].cls}>
                  <td>
                    {canApply && (
                      <input
                        type="checkbox"
                        checked={selected.has(r.symbol)}
                        onChange={() => toggle(r.symbol)}
                        disabled={applying}
                        aria-label={`Apply ${r.symbol}`}
                      />
                    )}
                  </td>
                  <td className="recon-symbol">{r.symbol}</td>
                  <td className="num">{fmt(r.db_units)}</td>
                  <td className="num">{fmt(r.statement_units)}</td>
                  <td className="num">{signed(r.difference)}</td>
                  <td><span className="recon-badge">{STATUS[r.status].label}</span></td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      {applicable.length > 0 && (
        <div className="recon-actions">
          <button
            className="btn-primary"
            onClick={apply}
            disabled={applying || !applicable.some(r => selected.has(r.symbol))}
          >
            {applying ? 'Applying…' : `Apply ${applicable.filter(r => selected.has(r.symbol)).length} selected`}
          </button>
          <span className="recon-hint">Sets holdings to the statement units. Logged in audit_events.</span>
        </div>
      )}

      {result && (
        <div className="recon-result">
          ✅ {result.message}
          {result.skipped.length > 0 && ` (skipped: ${result.skipped.map(s => s.symbol).join(', ')})`}
          {' · '}<Link to={`/holdings/${statement.portfolio_id}`}>View holdings</Link>
        </div>
      )}
      {error && <div className="recon-error">⚠️ {error}</div>}

      <div className="copilot-meta">
        <span>
          {(statement.latency_ms / 1000).toFixed(1)}s · {(statement.token_usage ?? 0).toLocaleString()} tokens · {statement.model_id}
        </span>
        <span className="copilot-links">
          <Link to={`/trace/${statement.run_id}`}>🔍 Trace R-{statement.run_id}</Link>
          <Link to={`/feedback/${statement.run_id}`}>💬 Rate</Link>
        </span>
      </div>
    </div>
  )
}

export default ReconciliationCard
