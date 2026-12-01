-- =====================================================
-- 003_document_reconciliation.sql
-- Run once after 002_ai_hero.sql (safe to re-run; nothing is deleted).
--
--   psql -U postgres -d wealth_observability_db -f migrations/003_document_reconciliation.sql
--
-- 📎 Statement upload in the Ask AI panel:
--   PDF -> AI extracts holdings -> compared with the holdings table -> advisor approves changes.
-- The upload is also saved as an ai_runs row (run_type 'DOCUMENT'), so it appears in
-- Runs / Trace Explorer / Feedback like every other AI call.
-- =====================================================

CREATE TABLE IF NOT EXISTS uploaded_documents (
    document_id       SERIAL PRIMARY KEY,
    portfolio_id      INTEGER NOT NULL REFERENCES portfolios(portfolio_id),
    file_name         VARCHAR(255) NOT NULL,
    upload_timestamp  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    processing_status VARCHAR(50) NOT NULL
        CHECK (processing_status IN ('PROCESSED', 'FAILED', 'APPLIED')),
    run_id            INTEGER REFERENCES ai_runs(run_id),   -- the AI run that read it
    applied_at        TIMESTAMP                              -- when the advisor applied changes
);

CREATE TABLE IF NOT EXISTS document_extractions (
    extraction_id  SERIAL PRIMARY KEY,
    document_id    INTEGER NOT NULL REFERENCES uploaded_documents(document_id),
    extracted_json JSONB NOT NULL,          -- [{"symbol": "AAPL", "units": 120}, ...]
    model_used     VARCHAR(100),
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Tables created earlier from the first draft of this feature lack these columns - add them.
ALTER TABLE uploaded_documents ADD COLUMN IF NOT EXISTS run_id INTEGER REFERENCES ai_runs(run_id);
ALTER TABLE uploaded_documents ADD COLUMN IF NOT EXISTS applied_at TIMESTAMP;

CREATE INDEX IF NOT EXISTS idx_uploaded_documents_portfolio ON uploaded_documents (portfolio_id);
CREATE INDEX IF NOT EXISTS idx_document_extractions_document ON document_extractions (document_id);
