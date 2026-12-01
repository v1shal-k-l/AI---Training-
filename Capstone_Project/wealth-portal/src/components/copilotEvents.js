// A tiny "open the Copilot" signal any page can send.
// The ✨ Ask AI panel (components/CopilotPanel.jsx) listens for it.
//
//   openCopilotWithReport({ run_id, portfolio_id, portfolio_name, memo, analyst, risk })
//
// The panel opens a new chat that already knows this Committee report.

export const OPEN_COPILOT_EVENT = 'copilot:open-report'

export function openCopilotWithReport(report) {
  window.dispatchEvent(new CustomEvent(OPEN_COPILOT_EVENT, { detail: report }))
}

// Sent after the 📎 statement reconciliation updates holdings, so an open
// Holdings page can reload:  detail = { portfolioId }
export const HOLDINGS_CHANGED_EVENT = 'wam:holdings-changed'

export function notifyHoldingsChanged(portfolioId) {
  window.dispatchEvent(new CustomEvent(HOLDINGS_CHANGED_EVENT, { detail: { portfolioId: String(portfolioId) } }))
}
