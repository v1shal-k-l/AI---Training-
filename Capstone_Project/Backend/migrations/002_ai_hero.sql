-- =====================================================
-- 002_ai_hero.sql
-- Run once on an EXISTING database (safe to re-run; nothing is deleted).
--
--   psql -U postgres -d wealth_observability_db -f migrations/002_ai_hero.sql
--
-- 1. Columns to save what the AI run was (run type, question); detailed steps stay in MLflow
-- 2. Four stocks from new sectors
-- 3. Demo portfolio: labelled "Conservative" but ~60% tech, NVDA above the 20% limit
-- 4. Spread the 25 seeded transactions over May-Sept 2026
-- =====================================================


-- ---------- 1. Where the AI's work is saved ----------
ALTER TABLE ai_runs      ADD COLUMN IF NOT EXISTS run_type VARCHAR(20) NOT NULL DEFAULT 'INSIGHT';
                         -- INSIGHT / COPILOT / COMMITTEE / WHATIF
ALTER TABLE ai_runs      ADD COLUMN IF NOT EXISTS user_question TEXT;      -- what was asked (Copilot)
ALTER TABLE ai_runs      ALTER COLUMN portfolio_id DROP NOT NULL;          -- Copilot questions may cover all portfolios
-- Agent steps (model + tool calls) are NOT copied here: MLflow already records them,
-- and the backend reads them from MLflow (ai/agent.py: mlflow_steps).

-- ---------- 2. More sectors ----------
INSERT INTO assets (symbol, asset_name, asset_class, sector, synthetic_reference_price) VALUES
('JPM', 'JPMorgan Chase',     'Equity', 'Financials',       240),
('JNJ', 'Johnson & Johnson',  'Equity', 'Healthcare',       160),
('XOM', 'Exxon Mobil',        'Equity', 'Energy',           115),
('PG',  'Procter & Gamble',   'Equity', 'Consumer Staples', 170)
ON CONFLICT (symbol) DO NOTHING;


-- ---------- 3. Demo trap: "Conservative" but ~60% tech ----------
--   Tech:  NVDA 22,500 + AAPL 17,600 + MSFT 13,500 + GOOGL 9,500 = 63,100  (59.5%)
--   Other: BND 25,500 + SHV 11,000 + JNJ 6,400                    = 42,900
--   Total 106,000 - NVDA alone is 21.2% (above the 20% concentration limit)
INSERT INTO portfolios (owner_code, portfolio_name, investment_style, base_currency)
SELECT 'USR004', 'Retirement Income Portfolio', 'Conservative', 'USD'
WHERE NOT EXISTS (SELECT 1 FROM portfolios WHERE portfolio_name = 'Retirement Income Portfolio');

INSERT INTO holdings (portfolio_id, asset_id, units)
SELECT p.portfolio_id, a.asset_id, v.units
FROM (VALUES ('NVDA', 30), ('AAPL', 80), ('MSFT', 30), ('GOOGL', 50),
             ('BND', 300), ('SHV', 100), ('JNJ', 40)) AS v(symbol, units)
JOIN assets a     ON a.symbol = v.symbol
JOIN portfolios p ON p.portfolio_name = 'Retirement Income Portfolio'
ON CONFLICT (portfolio_id, asset_id) DO NOTHING;

-- Its purchase history (same units, at the reference prices, spread over 2026).
-- Skipped if this portfolio already has transactions, so a re-run adds nothing.
INSERT INTO transactions (portfolio_id, asset_id, txn_type, units, unit_price, occurred_at)
SELECT p.portfolio_id, a.asset_id, 'BUY', v.units, a.synthetic_reference_price, v.at
FROM (VALUES ('BND',  300, TIMESTAMP '2026-03-02'),
             ('SHV',  100, TIMESTAMP '2026-03-02'),
             ('JNJ',   40, TIMESTAMP '2026-04-15'),
             ('AAPL',  80, TIMESTAMP '2026-06-10'),
             ('MSFT',  30, TIMESTAMP '2026-07-08'),
             ('GOOGL', 50, TIMESTAMP '2026-08-19'),
             ('NVDA',  30, TIMESTAMP '2026-09-23')) AS v(symbol, units, at)
JOIN assets a     ON a.symbol = v.symbol
JOIN portfolios p ON p.portfolio_name = 'Retirement Income Portfolio'
WHERE NOT EXISTS (SELECT 1 FROM transactions t WHERE t.portfolio_id = p.portfolio_id);


-- ---------- 4. Spread the 25 seeded trades over May-Sept 2026 ----------
-- (They all had the same timestamp, so "what did I trade this month?" had no answer.)
UPDATE transactions
SET occurred_at = TIMESTAMP '2026-05-01' + txn_id * INTERVAL '6 days'
WHERE txn_id <= 25;


-- ---------- Check ----------
SELECT p.portfolio_id, p.portfolio_name, p.investment_style,
       COUNT(h.holding_id)                                        AS holdings,
       ROUND(SUM(h.units * a.synthetic_reference_price)::numeric, 2) AS total_value
FROM portfolios p
LEFT JOIN holdings h ON h.portfolio_id = p.portfolio_id
LEFT JOIN assets a   ON a.asset_id = h.asset_id
GROUP BY p.portfolio_id, p.portfolio_name, p.investment_style
ORDER BY p.portfolio_id;
