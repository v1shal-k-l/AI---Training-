import { useState, useEffect, useRef } from 'react'
import { Link, useLocation } from 'react-router-dom'
import ReactMarkdown from 'react-markdown'
import { askCopilot, createPortfolio, getPortfolios, uploadStatement } from '../api/api'
import { OPEN_COPILOT_EVENT } from './copilotEvents'
import ReconciliationCard from './ReconciliationCard'

// Starter questions shown in an empty chat. The last one shows the agent refusing advice.
const SUGGESTIONS = [
  'Is my portfolio too concentrated?',
  'Which portfolio has the most technology exposure?',
  'What were the last 3 trades in portfolio 1?',
  'Should I buy more NVDA?',
]

// Starter questions when the chat is about a Committee report
const REPORT_SUGGESTIONS = [
  'Summarise this report in 3 simple sentences.',
  'Why did the Risk Officer flag these positions?',
  'Explain the recommendations in simple words.',
  'Are the numbers in this report still current?',
]

// How many earlier messages are sent as memory (the backend also caps it at 6)
const MEMORY_MESSAGES = 6

// Starter questions after a 📎 statement has been read
const STATEMENT_SUGGESTIONS = [
  'Explain the differences in this statement.',
  'What would the portfolio value change by if I apply these?',
]

// A read statement as text, so the agent can answer follow-ups ("why is AAPL different?")
function statementMemory(m) {
  const rows = m.reconciliation.rows
    .map(r => `| ${r.symbol} | ${r.db_units ?? '—'} | ${r.statement_units} | ${r.difference ?? '—'} | ${r.status} |`)
    .join('\n')
  const applied = m.appliedSymbols?.length ? `\nThe advisor APPLIED these rows to the database: ${m.appliedSymbols.join(', ')}.` : ''
  return (
    `I read statement "${m.file_name}" (document D-${m.document_id}) for portfolio_id ${m.portfolio_id} ` +
    `and compared it with the holdings table:\n\n| Symbol | Database units | Statement units | Difference | Status |\n` +
    `|---|---|---|---|---|\n${rows}${applied}`
  )
}

// Chat on screen → the agent's memory: [{ role: 'user' | 'assistant', content }], oldest first.
// Error bubbles are left out — they never reached the agent.
function toHistory(messages, limit) {
  return messages
    .filter(m => ['user', 'ai', 'upload', 'statement'].includes(m.role))
    .map(m => {
      if (m.role === 'ai') return { role: 'assistant', content: m.answer }
      if (m.role === 'statement') return { role: 'assistant', content: statementMemory(m) }
      if (m.role === 'upload') return { role: 'user', content: `I uploaded the portfolio statement "${m.text}".` }
      return { role: 'user', content: m.text }
    })
    .slice(-limit)
}

// A Committee report as the first two messages of the agent's memory
function reportMemory(report) {
  return [
    {
      role: 'user',
      content:
        `Here is AI Committee report R-${report.run_id} for portfolio_id ${report.portfolio_id} ` +
        `(${report.portfolio_name}). My next questions are about it. You may explain what the report ` +
        `says, including its recommendations, but do not add new recommendations of your own.\n\n` +
        `COMMITTEE MEMO:\n${report.memo}\n\nANALYST NOTES:\n${report.analyst}\n\nRISK OFFICER NOTES:\n${report.risk}`,
    },
    { role: 'assistant', content: `Understood. I have report R-${report.run_id}. Ask me anything about it.` },
  ]
}

// Portfolio on screen, from URLs like /holdings/4 or /insights/4 (null elsewhere)
function portfolioFromPath(pathname) {
  const match = pathname.match(/^\/(holdings|insights)\/(\d+)/)
  return match ? match[2] : null
}

// Floating "✨ Ask AI" button + chat panel, available on every page.
// Each question is a real AI run: saved in ai_runs, traced in MLflow, open in Trace Explorer.
function CopilotPanel() {
  const [open, setOpen] = useState(false)
  const [messages, setMessages] = useState([])
  //  ↑ { role: 'user', text } or { role: 'ai', ...backend response } or { role: 'error', text }
  const [input, setInput] = useState('')
  const [thinking, setThinking] = useState(false)
  const [thinkingText, setThinkingText] = useState('')
  const [report, setReport] = useState(null)   // Committee report this chat is about (or null)
  const fileRef = useRef(null)
  // 📎 picked on a page without a portfolio: the file waits here while the chat asks which portfolio
  const [pendingFile, setPendingFile] = useState(null)
  const [portfolioList, setPortfolioList] = useState([])
  const [pendingUploadChoice, setPendingUploadChoice] = useState(null)
  const [newPortfolioName, setNewPortfolioName] = useState('')
  const [creatingPortfolio, setCreatingPortfolio] = useState(false)

  const { pathname } = useLocation()
  // About a report? Then "my portfolio" is the report's portfolio, whatever page you're on
  const portfolioId = report ? String(report.portfolio_id) : portfolioFromPath(pathname)

  // "💬 Ask about this report" on the Committee page → a new chat that knows the report
  useEffect(() => {
    const onOpen = (e) => {
      setReport(e.detail)
      setMessages([])
      setInput('')
      setOpen(true)
    }
    window.addEventListener(OPEN_COPILOT_EVENT, onOpen)
    return () => window.removeEventListener(OPEN_COPILOT_EVENT, onOpen)
  }, [])

  const listRef = useRef(null)
  const inputRef = useRef(null)

  // Keep the newest message in view
  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight, behavior: 'smooth' })
  }, [messages, thinking])

  // Focus the box when the panel opens; Esc closes it
  useEffect(() => {
    if (!open) return
    inputRef.current?.focus()
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  const ask = async (question) => {
    const q = question.trim()
    if (!q || thinking) return
    // The chat BEFORE this question. With a report, it always goes first (2 messages),
    // then the latest 4 chat messages - 6 in total, the backend's limit.
    const history = report
      ? [...reportMemory(report), ...toHistory(messages, MEMORY_MESSAGES - 2)]
      : toHistory(messages, MEMORY_MESSAGES)
    setMessages(prev => [...prev, { role: 'user', text: q }])
    setInput('')
    setThinkingText('Agent is choosing tools and reading the data…')
    setThinking(true)
    try {
      const res = await askCopilot(q, portfolioId, history)
      setMessages(prev => [...prev, { role: 'ai', ...res }])
    } catch (err) {
      setMessages(prev => [...prev, { role: 'error', text: err.message }])
    } finally {
      setThinking(false)
    }
  }

  // 📎 Statement PDF → choose a destination first, then extract holdings and reconcile.
  const upload = async (file, targetId) => {
    if (!file || thinking) return
    if (!targetId) {
      await askUploadDestination(file)
      return
    }
    setPendingFile(null)
    setPendingUploadChoice(null)
    setMessages(prev => [...prev, { role: 'upload', text: `${file.name} → portfolio ${targetId}` }])
    setThinkingText('Reading the statement and comparing it with the database…')
    setThinking(true)
    try {
      const res = await uploadStatement(targetId, file)
      // Guard: a response without the comparison (e.g. another server on port 8000)
      // must show an error, not crash the whole page.
      if (!Array.isArray(res?.reconciliation?.rows)) {
        throw new Error('The server did not return a reconciliation. Is the capstone backend running on port 8000?')
      }
      setMessages(prev => [...prev, { role: 'statement', ...res }])
    } catch (err) {
      setMessages(prev => [...prev, { role: 'error', text: err.message }])
    } finally {
      setThinking(false)
    }
  }

  // Ask whether this document belongs in a new or existing portfolio before uploading it.
  const askUploadDestination = async (file) => {
    if (!file || thinking) return
    try {
      const list = await getPortfolios()
      setPortfolioList(list)
      setPendingFile(file)
      setPendingUploadChoice(null)
      setNewPortfolioName('')
      setMessages(prev => [...prev,
        { role: 'upload', text: `Selected statement: ${file.name}` },
        { role: 'choose-upload-destination', fileName: file.name },
      ])
    } catch (err) {
      setMessages(prev => [...prev, { role: 'error', text: `Could not load portfolios: ${err.message}` }])
    }
  }

  const chooseUploadDestination = (choice, fileName) => {
    if (!pendingFile || thinking || creatingPortfolio) return
    setPendingUploadChoice(choice)
    if (choice === 'existing') {
      setMessages(prev => [...prev, { role: 'pick-portfolio', fileName }])
    } else {
      setMessages(prev => [...prev, { role: 'create-portfolio', fileName }])
    }
  }

  // Typed reply while a statement is waiting: "4", "portfolio 4", "P-4" or part of a name
  const matchPortfolio = (text) => {
    const t = text.trim().toLowerCase()
    const num = t.match(/\d+/)?.[0]
    if (num) return portfolioList.find(p => String(p.portfolio_id) === num)
    const byName = portfolioList.filter(p => p.portfolio_name.toLowerCase().includes(t))
    return byName.length === 1 ? byName[0] : null
  }

  const choosePortfolio = (p) => {
    if (!pendingFile || thinking) return
    setMessages(prev => [...prev, { role: 'user', text: `Portfolio ${p.portfolio_id} — ${p.portfolio_name}` }])
    upload(pendingFile, String(p.portfolio_id))
  }

  const createPortfolioAndUpload = async () => {
    const name = newPortfolioName.trim()
    if (!pendingFile || !name || thinking || creatingPortfolio) return

    setCreatingPortfolio(true)
    try {
      const portfolio = await createPortfolio(name)
      setPortfolioList(prev => [...prev, portfolio])
      setMessages(prev => [...prev, {
        role: 'user',
        text: `Created portfolio ${portfolio.portfolio_id} — ${portfolio.portfolio_name}`,
      }])
      setNewPortfolioName('')
      upload(pendingFile, String(portfolio.portfolio_id))
    } catch (err) {
      setMessages(prev => [...prev, { role: 'error', text: `Could not create portfolio: ${err.message}` }])
    } finally {
      setCreatingPortfolio(false)
    }
  }

  // Remember what was applied, so follow-up questions know the database changed
  const markApplied = (documentId, res) => {
    setMessages(prev => prev.map(m =>
      m.role === 'statement' && m.document_id === documentId
        ? { ...m, reconciliation: res.reconciliation,
            appliedSymbols: [...(m.appliedSymbols ?? []), ...res.applied.map(a => a.symbol)] }
        : m
    ))
  }

  const lastIsStatement = messages.at(-1)?.role === 'statement'

  const handleKeyDown = (e) => {
    // Enter sends, Shift+Enter makes a new line
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      send()
    }
  }

  // Send button / Enter: answers the portfolio question if a statement is waiting, else asks the AI
  const send = () => {
    if (pendingFile && pendingUploadChoice !== 'existing') return
    if (pendingFile && input.trim()) {
      const p = matchPortfolio(input)
      if (p) {
        setInput('')
        choosePortfolio(p)
      } else {
        setMessages(prev => [...prev,
          { role: 'user', text: input.trim() },
          { role: 'error', text: 'I could not match that to a portfolio — pick one of the buttons above or type its id.' },
        ])
        setInput('')
      }
      return
    }
    ask(input)
  }

  return (
    <>
      {!open && (
        <button className="copilot-fab" onClick={() => setOpen(true)} aria-label="Ask AI">
          ✨ Ask AI
        </button>
      )}

      {open && (
        <aside className="copilot-panel" aria-label="Portfolio Copilot">

          {/* Header */}
          <div className="copilot-header">
            <div>
              <div className="copilot-title">✨ Portfolio Copilot</div>
              <div className="copilot-subtitle">
                Reads live portfolio data · explains, never advises
              </div>
            </div>
            <div className="copilot-header-actions">
              {(messages.length > 0 || report) && (
                <button
                  className="copilot-new"
                  onClick={() => {
                    setMessages([])
                    setReport(null)
                    setPendingFile(null)
                    setPendingUploadChoice(null)
                    setNewPortfolioName('')
                  }}
                  disabled={thinking}
                  title="Clear the chat — the AI forgets this conversation (and the report)"
                >
                  New chat
                </button>
              )}
              <button className="copilot-close" onClick={() => setOpen(false)} aria-label="Close">
                ✕
              </button>
            </div>
          </div>

          {report ? (
            <div className="copilot-context">
              📎 Asking about <strong>Committee report R-{report.run_id}</strong> ({report.portfolio_name})
            </div>
          ) : portfolioId && (
            <div className="copilot-context">
              📌 Asking about <strong>portfolio {portfolioId}</strong> (from this page)
            </div>
          )}

          {/* Messages */}
          <div className="copilot-messages" ref={listRef}>
            {messages.length === 0 && (
              <div className="copilot-empty">
                <p>
                  {report
                    ? 'I have read this Committee report. Ask me to explain any part of it — I can also check the live numbers with my tools.'
                    : 'Ask anything about the portfolios. The agent picks the right tools, reads the database, and shows every step it took.'}
                </p>
                {!report && (
                  <p className="copilot-upload-hint">
                    📎 Or upload a portfolio statement PDF — I'll read the holdings and compare them with the database.
                  </p>
                )}
                <div className="copilot-suggestions">
                  {(report ? REPORT_SUGGESTIONS : SUGGESTIONS).map(s => (
                    <button key={s} onClick={() => ask(s)}>{s}</button>
                  ))}
                </div>
              </div>
            )}

            {messages.map((m, i) => {
              if (m.role === 'user') {
                return <div key={i} className="copilot-msg copilot-msg-user">{m.text}</div>
              }
              if (m.role === 'upload') {
                return <div key={i} className="copilot-msg copilot-msg-user">📎 {m.text}</div>
              }
              if (m.role === 'pick-portfolio') {
                const waiting = pendingFile?.name === m.fileName && pendingUploadChoice === 'existing' && !thinking
                return (
                  <div key={i} className="copilot-msg copilot-msg-ai">
                    <div className="copilot-answer">
                      <p>Choose an existing portfolio for <strong>{m.fileName}</strong>.</p>
                    </div>
                    <div className="copilot-portfolio-pick">
                      {portfolioList.length ? portfolioList.map(p => (
                        <button
                          key={p.portfolio_id}
                          onClick={() => choosePortfolio(p)}
                          disabled={!waiting || thinking}
                        >
                          <strong>{p.portfolio_id}</strong> · {p.portfolio_name}
                          <span>{p.investment_style}</span>
                        </button>
                      )) : <p className="copilot-upload-empty">No existing portfolios. Choose “New portfolio” above.</p>}
                    </div>
                  </div>
                )
              }
              if (m.role === 'choose-upload-destination') {
                const waiting = pendingFile?.name === m.fileName && pendingUploadChoice === null && !thinking
                return (
                  <div key={i} className="copilot-msg copilot-msg-ai">
                    <div className="copilot-answer">
                      <p>For <strong>{m.fileName}</strong>, would you like to create a new portfolio or use an existing one?</p>
                    </div>
                    <div className="copilot-portfolio-pick">
                      <button onClick={() => chooseUploadDestination('new', m.fileName)} disabled={!waiting}>
                        Create a new portfolio
                      </button>
                      <button onClick={() => chooseUploadDestination('existing', m.fileName)} disabled={!waiting}>
                        Use an existing portfolio
                      </button>
                    </div>
                  </div>
                )
              }
              if (m.role === 'create-portfolio') {
                const waiting = pendingFile?.name === m.fileName && pendingUploadChoice === 'new' && !thinking
                return (
                  <div key={i} className="copilot-msg copilot-msg-ai">
                    <div className="copilot-answer">
                      <p>Name the new portfolio for <strong>{m.fileName}</strong>.</p>
                    </div>
                    <form
                      className="copilot-portfolio-create"
                      onSubmit={(e) => { e.preventDefault(); createPortfolioAndUpload() }}
                    >
                      <input
                        aria-label="New portfolio name"
                        value={newPortfolioName}
                        onChange={(e) => setNewPortfolioName(e.target.value)}
                        maxLength={100}
                        placeholder="Portfolio name"
                        disabled={!waiting || creatingPortfolio}
                      />
                      <button
                        type="submit"
                        disabled={!waiting || creatingPortfolio || !newPortfolioName.trim()}
                      >
                        {creatingPortfolio ? 'Creating…' : 'Create and upload'}
                      </button>
                    </form>
                  </div>
                )
              }
              if (m.role === 'statement') {
                return (
                  <ReconciliationCard
                    key={`stmt-${m.document_id}`}
                    statement={m}
                    onApplied={(res) => markApplied(m.document_id, res)}
                  />
                )
              }
              if (m.role === 'error') {
                return <div key={i} className="copilot-msg copilot-msg-error">⚠️ {m.text}</div>
              }
              return (
                <div key={i} className="copilot-msg copilot-msg-ai">
                  <div className="copilot-answer">
                    <ReactMarkdown>{m.answer}</ReactMarkdown>
                  </div>

                  {/* Which tools the agent decided to call */}
                  <div className="copilot-tools">
                    {m.tools_called.length === 0
                      ? <span className="copilot-tool copilot-tool-none">no tools needed</span>
                      : m.tools_called.map((t, j) => (
                          <span key={j} className="copilot-tool">🔧 {t}</span>
                        ))}
                  </div>

                  <div className="copilot-meta">
                    <span>{(m.latency_ms / 1000).toFixed(1)}s · {m.token_usage.toLocaleString()} tokens · {m.model_id}</span>
                    <span className="copilot-links">
                      <Link to={`/trace/${m.run_id}`}>🔍 Trace R-{m.run_id}</Link>
                      <Link to={`/feedback/${m.run_id}`}>💬 Rate</Link>
                    </span>
                  </div>
                </div>
              )
            })}

            {thinking && (
              <div className="copilot-msg copilot-msg-ai copilot-thinking">
                <span className="copilot-dots"><i /><i /><i /></span>
                {thinkingText}
              </div>
            )}

            {lastIsStatement && !thinking && (
              <div className="copilot-suggestions">
                {STATEMENT_SUGGESTIONS.map(s => (
                  <button key={s} onClick={() => ask(s)}>{s}</button>
                ))}
              </div>
            )}
          </div>

          {/* Input */}
          <div className="copilot-input">
            <input
              ref={fileRef}
              type="file"
              accept="application/pdf,.pdf"
              hidden
              onChange={(e) => { askUploadDestination(e.target.files?.[0]); e.target.value = '' }}
            />
            <button
              className="copilot-attach"
              onClick={() => fileRef.current?.click()}
              disabled={thinking}
              title="Upload a statement PDF — choose a new or existing portfolio"
              aria-label="Upload statement PDF"
            >
              📎
            </button>
            <textarea
              ref={inputRef}
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder={pendingFile && pendingUploadChoice === 'existing'
                ? 'Type the portfolio id (e.g. 4) or choose one above…'
                : 'Ask about holdings, risk, transactions…'}
              maxLength={1000}
            />
            <button
              className="btn-primary"
              onClick={send}
              disabled={!input.trim() || thinking || (pendingFile && pendingUploadChoice !== 'existing')}
            >
              Send
            </button>
          </div>
        </aside>
      )}
    </>
  )
}

export default CopilotPanel
