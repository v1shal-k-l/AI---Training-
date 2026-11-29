import { useState, useEffect, useRef } from 'react'
import { Link, useLocation } from 'react-router-dom'
import ReactMarkdown from 'react-markdown'
import { askCopilot } from '../api/api'
import { OPEN_COPILOT_EVENT } from './copilotEvents'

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

// Chat on screen → the agent's memory: [{ role: 'user' | 'assistant', content }], oldest first.
// Error bubbles are left out — they never reached the agent.
function toHistory(messages, limit) {
  return messages
    .filter(m => m.role === 'user' || m.role === 'ai')
    .map(m => ({ role: m.role === 'ai' ? 'assistant' : 'user', content: m.role === 'ai' ? m.answer : m.text }))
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
  const [report, setReport] = useState(null)   // Committee report this chat is about (or null)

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

  const handleKeyDown = (e) => {
    // Enter sends, Shift+Enter makes a new line
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      ask(input)
    }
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
                  onClick={() => { setMessages([]); setReport(null) }}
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
                Agent is choosing tools and reading the data…
              </div>
            )}
          </div>

          {/* Input */}
          <div className="copilot-input">
            <textarea
              ref={inputRef}
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder="Ask about holdings, risk, transactions…"
              maxLength={1000}
            />
            <button
              className="btn-primary"
              onClick={() => ask(input)}
              disabled={!input.trim() || thinking}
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
