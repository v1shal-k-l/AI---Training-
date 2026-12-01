const BASE_URL = 'http://localhost:8000'

// Mock or real API — switched ONE ENDPOINT AT A TIME while we connect the backend.
//   true  = read the JSON file in /mock
//   false = call the FastAPI backend at BASE_URL
const MOCK = {
  portfolios: false,   // ✅ step 1 — GET /portfolios
  holdings: false,     // ✅ step 2 — GET /portfolios/{id}/holdings
  insight: false,      // ✅ step 6 — POST /portfolios/{id}/insights
  metrics: false,      // ✅ step 4 — GET /observability/metrics
  runs: false,         // ✅ step 3 — GET /observability/runs
  traceEvents: false,  // ✅ step 5 — GET /observability/runs/{id}
  submitFeedback: false, // ✅ step 7 — POST /insights/{id}/feedback
  assets: false,       // ✅ step 9 — GET /assets (new endpoint)
  transactions: false, // ✅ step 10 — GET /portfolios/{id}/transactions (new endpoint)
  feedback: false,     // ✅ step 8 — GET /feedback (new endpoint)
  createTransaction: false, // ✅ step 11 — POST /portfolios/{id}/transactions (new endpoint)
}

// ---------- 🔐 Login token ----------
// Saved in localStorage so a page refresh keeps you signed in. Every request sends it as
// "Authorization: Bearer <token>"; the backend decides which portfolios you may see.
const TOKEN_KEY = 'wam_token'

export function getToken() {
  try { return localStorage.getItem(TOKEN_KEY) } catch { return null }
}

function saveToken(token) {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token)
    else localStorage.removeItem(TOKEN_KEY)
  } catch {
    // storage blocked — you stay signed in until the tab is closed
  }
}

// Called when the backend answers 401 (token expired / account disabled) — App.jsx shows the login page
let onUnauthorized = () => {}
export function setUnauthorizedHandler(fn) { onUnauthorized = fn }

// GET/POST to the backend; throws a readable error instead of failing silently.
// If the backend explains the problem (FastAPI's "detail", e.g.
// "Cannot sell 999 units of NVDA — only 50 owned"), that becomes the error message.
async function apiFetch(path, options = {}) {
  const token = getToken()
  const headers = { ...(options.headers ?? {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) }
  const res = await fetch(`${BASE_URL}${path}`, { ...options, headers })
  if (res.status === 401 && path !== '/auth/login') {
    saveToken(null)
    onUnauthorized()
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null)
    const detail = typeof body?.detail === 'string' ? body.detail : null
    throw new Error(detail ?? `API ${options?.method ?? 'GET'} ${path} failed: ${res.status} ${res.statusText}`)
  }
  return res.json()
}

// ---------- Auth ----------

// Returns the user { user_id, username, full_name, role } and saves the token
export async function login(username, password) {
  const data = await apiFetch('/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password })
  })
  saveToken(data.access_token)
  return data.user
}

export function logout() {
  saveToken(null)
  try { sessionStorage.clear() } catch { /* nothing cached */ }   // cached committee reports
}

// The signed-in user + portfolio_ids (null for admin = all). Throws if the token is no longer valid.
export async function getMe() {
  return apiFetch('/auth/me')
}

// ---------- Admin: who covers which portfolio ----------

export async function getAnalysts() {
  return apiFetch('/admin/analysts')
}

export async function getAssignments() {
  return apiFetch('/admin/assignments')
}

// Shuffle every portfolio across the analysts (random, but even). Returns { message, assignments }
export async function redistributeAssignments() {
  return apiFetch('/admin/assignments/redistribute', { method: 'POST' })
}

export async function assignPortfolio(portfolioId, userId) {
  return apiFetch(`/admin/assignments/${portfolioId}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id: Number(userId) })
  })
}

// ---------- Portfolios ----------

export async function getPortfolios() {
  if (MOCK.portfolios) {
    const res = await fetch('/mock/portfolios.json')
    return res.json()
  }
  // Backend returns exactly the fields the pages use — no conversion needed
  return apiFetch('/portfolios')
}

export async function createPortfolio(portfolioName) {
  return apiFetch('/portfolios', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ portfolio_name: portfolioName })
  })
}

export async function getHoldings(portfolioId) {
  if (MOCK.holdings) {
    const res = await fetch('/mock/holdings.json')
    const all = await res.json()
    // Pick the holdings for the clicked portfolio (the real API filters by id)
    return all.find(p => p.portfolio_id === Number(portfolioId))
      ?? { portfolio_id: portfolioId, total_value: 0, holdings: [] }
  }
  const rows = await apiFetch(`/portfolios/${portfolioId}/holdings`)


  const total = rows.reduce((sum, h) => sum + h.market_value, 0)

  return {
    portfolio_id: Number(portfolioId),
    total_value: Math.round(total * 100) / 100,
    holdings: rows.map(h => ({
      ...h,                       // keep all backend fields
      value: h.market_value,      // pages read "value"
      weight_pct: total ? Math.round((h.market_value / total) * 1000) / 10 : 0
      //  ↑ share of the total, 1 decimal — e.g. 21.6
    }))
  }
}

export async function generateInsight(portfolioId) {
  if (MOCK.insight) {
    const res = await fetch('/mock/insight.json')
    return res.json()
  }
  // Backend creates a real run (saved in ai_runs + trace_events) and returns it
  // with the field names the page uses — no conversion needed
  return apiFetch(`/portfolios/${portfolioId}/insights`, { method: 'POST' })
}

export async function getMetrics() {
  if (MOCK.metrics) {
    const res = await fetch('/mock/metrics.json')
    return res.json()
  }
    // Rename backend fields to the names the dashboard uses
  const m = await apiFetch('/observability/metrics')
  return {
    total_runs: m.total_runs,
    successes: m.successful_runs,
    failures: m.failed_runs,
    error_rate: m.error_rate,
    p95_latency_ms: m.p95_latency,
    average_latency_ms: m.average_latency    // extra — available if we want a card for it
  }
}

export async function getRuns() {
  if (MOCK.runs) {
    const res = await fetch('/mock/runs.json')
    return res.json()
  }
  // const res = await fetch(`${BASE_URL}/observability/runs`)
  return apiFetch('/observability/runs')

}

export async function getTraceEvents(runId) {
  if (MOCK.traceEvents) {
    const res = await fetch('/mock/trace_events.json')
    return res.json()
  }
  // Backend returns { run_id, trace_id, model_id, status, latency_ms, stages }
  return apiFetch(`/observability/runs/${runId}`)
}

export async function submitFeedback(runId, feedback) {
  if (MOCK.submitFeedback) {
    // Pretend-save: return a row shaped like the backend's
    return {
      feedback_id: Date.now(),
      run_id: Number(runId),
      ...feedback,
      reviewed_at: new Date().toISOString()
    }
  }
  // Backend returns the saved row: { feedback_id, run_id, helpful, reviewer_comment, reviewed_at }
  return apiFetch(`/insights/${runId}/feedback`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(feedback)
  })
}

export async function getAssets() {
  if (MOCK.assets) {
    const res = await fetch('/mock/assets.json')
    return res.json()
  }
  // Backend returns exactly the fields the pages use — no conversion needed
  return apiFetch('/assets')
}

export async function getTransactions(portfolioId) {
  if (MOCK.transactions) {
    const res = await fetch('/mock/transactions.json')
    const all = await res.json()
    // Only this portfolio's transactions (the real API filters by id)
    return all.filter(t => t.portfolio_id === Number(portfolioId))
  }
  // Backend filters by portfolio and returns the fields the page uses
  return apiFetch(`/portfolios/${portfolioId}/transactions`)
}

// Save a BUY or SELL. txn = { asset_id, txn_type: 'BUY' | 'SELL', units }
// The backend sets the price, updates the holding, and returns the saved transaction.
export async function createTransaction(portfolioId, txn) {
  if (MOCK.createTransaction) {
    // Pretend-save (nothing changes on refresh)
    return { txn_id: Date.now(), portfolio_id: Number(portfolioId), ...txn }
  }
  return apiFetch(`/portfolios/${portfolioId}/transactions`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(txn)
  })
}

export async function getFeedback() {
  if (MOCK.feedback) {
    const res = await fetch('/mock/feedback.json')
    return res.json()
  }
  // Backend returns exactly the fields the pages use — no conversion needed
  return apiFetch('/feedback')
}

// Run the AI Committee on one portfolio (AI Insights page). Takes ~20 seconds.
// Returns { run_id, analyst, risk, memo, draft_memo, revised, approved, compliance,
//           stages, review_status, latency_ms, token_usage, model_id, ... }
export async function runCommittee(portfolioId) {
  return apiFetch(`/portfolios/${portfolioId}/committee`, { method: 'POST' })
}

// 📎 Upload a portfolio statement PDF (Ask AI panel). The AI reads the holdings and the
// backend compares them with the database — nothing is changed yet.
// Returns { document_id, file_name, extracted_holdings, reconciliation: { rows, counts, in_sync },
//           run_id, latency_ms, token_usage, model_id, mlflow_url, ... }
export async function uploadStatement(portfolioId, file) {
  const form = new FormData()
  form.append('file', file)
  // No Content-Type header: the browser sets multipart/form-data with the boundary
  return apiFetch(`/portfolios/${portfolioId}/document-upload`, { method: 'POST', body: form })
}

// Compare a saved statement with the holdings as they are now
export async function getReconciliation(portfolioId, documentId) {
  return apiFetch(`/portfolios/${portfolioId}/reconciliation/${documentId}`)
}

// Apply the ticked rows. Only symbols are sent — the backend takes the units from the saved
// extraction. Returns { applied, skipped, message, reconciliation }
export async function applyReconciliation(portfolioId, documentId, symbols) {
  return apiFetch(`/portfolios/${portfolioId}/apply-reconciliation`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ document_id: documentId, symbols })
  })
}

// Ask the read-only AI agent a question (✨ Ask AI panel).
// portfolioId = the portfolio on screen, if any, so "my portfolio" means that one.
// history = earlier chat [{ role: 'user' | 'assistant', content }], oldest first — the agent's memory.
// Returns { run_id, answer, tools_called, latency_ms, token_usage, model_id, mlflow_url, ... }
export async function askCopilot(question, portfolioId = null, history = []) {
  return apiFetch('/copilot/ask', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      question,
      portfolio_id: portfolioId ? Number(portfolioId) : null,
      history
    })
  })
}