-- =====================================================
-- 004_auth_and_assignments.sql
-- Run once after 003_document_reconciliation.sql (safe to re-run; nothing is deleted).
--
--   psql -U postgres -d wealth_observability_db -f migrations/004_auth_and_assignments.sql
--
-- 🔐 Login + who may see which portfolio:
--   app_users              ADMIN (sees everything, manages assignments) / ANALYST (sees own portfolios)
--   portfolio_assignments  one analyst per portfolio, dealt out RANDOMLY but evenly
--   ai_runs.requested_by   who asked for each AI run (so analysts see their own Copilot runs)
--
-- Passwords are bcrypt hashes made by pgcrypto's crypt() - never stored in plain text.
-- Demo logins (change them for anything real):
--   admin    / admin123
--   analyst1 / analyst123    analyst2 / analyst123    analyst3 / analyst123
-- =====================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------- 1. Users ----------
CREATE TABLE IF NOT EXISTS app_users (
    user_id       SERIAL PRIMARY KEY,
    username      VARCHAR(50)  UNIQUE NOT NULL,
    full_name     VARCHAR(100) NOT NULL,
    password_hash TEXT         NOT NULL,
    role          VARCHAR(20)  NOT NULL CHECK (role IN ('ADMIN', 'ANALYST')),
    is_active     BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    last_login_at TIMESTAMP
);

INSERT INTO app_users (username, full_name, password_hash, role) VALUES
('admin',    'Portfolio Admin', crypt('admin123',   gen_salt('bf')), 'ADMIN'),
('analyst1', 'Asha Verma',      crypt('analyst123', gen_salt('bf')), 'ANALYST'),
('analyst2', 'Rahul Mehta',     crypt('analyst123', gen_salt('bf')), 'ANALYST'),
('analyst3', 'Neha Iyer',       crypt('analyst123', gen_salt('bf')), 'ANALYST')
ON CONFLICT (username) DO NOTHING;

-- ---------- 2. Which analyst covers which portfolio ----------
-- portfolio_id is the primary key: exactly one analyst per portfolio.
CREATE TABLE IF NOT EXISTS portfolio_assignments (
    portfolio_id INTEGER PRIMARY KEY REFERENCES portfolios(portfolio_id) ON DELETE CASCADE,
    user_id      INTEGER NOT NULL    REFERENCES app_users(user_id),
    assigned_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    assigned_by  VARCHAR(50) NOT NULL DEFAULT 'SYSTEM'
);
CREATE INDEX IF NOT EXISTS idx_portfolio_assignments_user ON portfolio_assignments (user_id);

-- Random, even distribution of every portfolio that has no analyst yet:
-- shuffle the portfolios, then deal them out round-robin like cards.
-- (The admin can reshuffle later: Assignments page -> "Redistribute randomly".)
WITH analysts AS (
    SELECT user_id,
           ROW_NUMBER() OVER (ORDER BY user_id) - 1 AS slot,
           COUNT(*)     OVER ()                     AS n
    FROM app_users
    WHERE role = 'ANALYST' AND is_active
),
unassigned AS (
    SELECT p.portfolio_id,
           ROW_NUMBER() OVER (ORDER BY random()) - 1 AS pos
    FROM portfolios p
    WHERE NOT EXISTS (SELECT 1 FROM portfolio_assignments pa WHERE pa.portfolio_id = p.portfolio_id)
)
INSERT INTO portfolio_assignments (portfolio_id, user_id, assigned_by)
SELECT u.portfolio_id, a.user_id, 'SYSTEM'
FROM unassigned u
JOIN analysts a ON a.slot = u.pos % a.n;

-- ---------- 3. Who asked for each AI run ----------
ALTER TABLE ai_runs ADD COLUMN IF NOT EXISTS requested_by INTEGER REFERENCES app_users(user_id);

-- ---------- Check ----------
SELECT p.portfolio_id, p.portfolio_name, u.username AS analyst, u.full_name
FROM portfolios p
LEFT JOIN portfolio_assignments pa ON pa.portfolio_id = p.portfolio_id
LEFT JOIN app_users u              ON u.user_id = pa.user_id
ORDER BY p.portfolio_id;
