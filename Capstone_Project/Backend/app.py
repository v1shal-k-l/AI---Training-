import os
import time
import uuid
import psycopg2

from datetime import datetime
from typing import Literal

from dotenv import load_dotenv
from psycopg2.extras import RealDictCursor

from fastapi import FastAPI, HTTPException, BackgroundTasks, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from psycopg2.extras import Json
from pydantic import BaseModel, Field

from ai import config as ai_config
from ai.agent import (
    InsightAgentError, mlflow_steps, mlflow_trace_url, run_copilot, run_insight_agent, tag_trace,
)
from ai.prompts import PROMPT_VERSION as INSIGHT_PROMPT_VERSION
from ai.live_eval import run_live_eval
from ai.committee import run_committee
from ai.statements import (
    EXTRACTION_PROMPT_VERSION, StatementError, extract_pdf_text, reconcile, run_statement_extraction,
)
from ai.tools import portfolio_scope
from auth import (
    AdminUser, CurrentUser, check_portfolio_access, create_token, is_admin, scope,
)


load_dotenv()

# =====================================================
# APP
# =====================================================

app = FastAPI(
    title="AI-Powered Wealth & Asset Management",
    description="WAM Observability Dashboard",
    version="1.0.0"
)

# =====================================================
# CORS
# =====================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# =====================================================
# DATABASE
# =====================================================

def get_db_connection():
    return psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        database=os.getenv("DB_NAME", "wealth_observability_db"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", "postgres"),
        cursor_factory=RealDictCursor
    )

# =====================================================
# MODELS
# =====================================================

class FeedbackRequest(BaseModel):
    helpful: bool
    reviewer_comment: str | None = None


class TransactionRequest(BaseModel):
    asset_id: int
    txn_type: Literal["BUY", "SELL"]      # anything else → 422
    units: float = Field(gt=0)            # must be more than 0
    # No price here on purpose: the backend uses the asset's reference price,
    # so a client can't record a trade at a made-up price.


class CreatePortfolioRequest(BaseModel):
    portfolio_name: str = Field(min_length=1, max_length=100)
    owner_code: str = Field(default="USR001", min_length=1, max_length=50)
    investment_style: str | None = Field(default=None, max_length=50)
    base_currency: str = Field(default="USD", min_length=1, max_length=10)


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    # 12,000 chars: room for a whole AI Committee report ("💬 Ask about this report")
    content: str = Field(min_length=1, max_length=12000)


class CopilotRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    portfolio_id: int | None = None   # the portfolio the user is looking at, if any
    # Recent chat, oldest first, so follow-ups ("compare those two") make sense.
    # Sent by the browser; the agent stays read-only and still takes every number from tools.
    history: list[ChatTurn] = Field(default_factory=list, max_length=12)


class ApplyReconciliationRequest(BaseModel):
    document_id: int
    # Only the symbols the advisor ticked. New units are NOT sent by the browser:
    # the backend re-reads them from the saved extraction, so nobody can post made-up numbers.
    symbols: list[str] = Field(min_length=1, max_length=200)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=1, max_length=200)


class AssignPortfolioRequest(BaseModel):
    user_id: int

# =====================================================
# HEALTH CHECK
# =====================================================

@app.get("/")
def home():
    return {
        "message": "WAM Observability API Running"
    }

# =====================================================
# LOGIN  (🔐 entry page)
# =====================================================

@app.post("/auth/login")
def login(payload: LoginRequest):
    """Checks the password (bcrypt, inside Postgres) and returns a signed token + the user."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT user_id, username, full_name, role
            FROM app_users
            WHERE username = %s AND is_active
              AND password_hash = crypt(%s, password_hash);
        """, (payload.username.strip().lower(), payload.password))
        user = cur.fetchone()
        if not user:
            # Same message for unknown user and wrong password - doesn't reveal which usernames exist
            raise HTTPException(status_code=401, detail="Wrong username or password")

        cur.execute("UPDATE app_users SET last_login_at = CURRENT_TIMESTAMP WHERE user_id = %s;",
                    (user["user_id"],))
        cur.execute("""
            INSERT INTO audit_events (actor_code, entity_type, entity_id, action)
            VALUES (%s, 'USER', %s, 'LOGIN');
        """, (user["username"], user["user_id"]))
        conn.commit()
    finally:
        cur.close()
        conn.close()

    return {"access_token": create_token(user), "token_type": "bearer", "user": user}


@app.get("/auth/me")
def who_am_i(user: CurrentUser):
    """The signed-in user and the portfolios they may see (portfolio_ids is null for admin = all)."""
    return user

# =====================================================
# ADMIN: ANALYSTS & PORTFOLIO ASSIGNMENTS
# =====================================================

def pick_random_analyst(cur):
    """A random active analyst among those with the FEWEST portfolios (keeps the split even).
    Returns a user_id, or None when there are no analysts."""
    cur.execute("""
        SELECT u.user_id
        FROM app_users u
        LEFT JOIN portfolio_assignments pa ON pa.user_id = u.user_id
        WHERE u.role = 'ANALYST' AND u.is_active
        GROUP BY u.user_id
        ORDER BY COUNT(pa.portfolio_id), random()
        LIMIT 1;
    """)
    row = cur.fetchone()
    return row["user_id"] if row else None


def list_assignments(cur):
    cur.execute("""
        SELECT p.portfolio_id, p.portfolio_name, p.investment_style, p.owner_code,
               u.user_id, u.username, u.full_name, pa.assigned_at, pa.assigned_by
        FROM portfolios p
        LEFT JOIN portfolio_assignments pa ON pa.portfolio_id = p.portfolio_id
        LEFT JOIN app_users u              ON u.user_id = pa.user_id
        ORDER BY p.portfolio_id;
    """)
    return cur.fetchall()


@app.get("/admin/analysts")
def get_analysts(admin: AdminUser):
    """All analysts with how many portfolios each one covers."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT u.user_id, u.username, u.full_name, u.is_active, u.last_login_at,
                   COUNT(pa.portfolio_id) AS portfolio_count
            FROM app_users u
            LEFT JOIN portfolio_assignments pa ON pa.user_id = u.user_id
            WHERE u.role = 'ANALYST'
            GROUP BY u.user_id
            ORDER BY u.user_id;
        """)
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


@app.get("/admin/assignments")
def get_assignments(admin: AdminUser):
    """Every portfolio with the analyst it is assigned to (user_id null = unassigned)."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        return list_assignments(cur)
    finally:
        cur.close()
        conn.close()


@app.post("/admin/assignments/redistribute")
def redistribute_assignments(admin: AdminUser):
    """Shuffle ALL portfolios and deal them out to the active analysts round-robin:
    random, but every analyst gets the same number (± 1)."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT user_id FROM app_users WHERE role = 'ANALYST' AND is_active ORDER BY random();")
        analysts = [r["user_id"] for r in cur.fetchall()]
        if not analysts:
            raise HTTPException(status_code=400, detail="There are no active analysts to assign to")

        cur.execute("SELECT portfolio_id FROM portfolios ORDER BY random();")
        portfolios = [r["portfolio_id"] for r in cur.fetchall()]

        cur.execute("DELETE FROM portfolio_assignments;")
        for i, portfolio_id in enumerate(portfolios):
            cur.execute("""
                INSERT INTO portfolio_assignments (portfolio_id, user_id, assigned_by)
                VALUES (%s, %s, %s);
            """, (portfolio_id, analysts[i % len(analysts)], admin["username"]))

        cur.execute("""
            INSERT INTO audit_events (actor_code, entity_type, entity_id, action)
            VALUES (%s, 'ASSIGNMENT', 0, %s);
        """, (admin["username"], f"REDISTRIBUTE {len(portfolios)} portfolios / {len(analysts)} analysts"))

        rows = list_assignments(cur)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    return {"message": f"{len(portfolios)} portfolios shuffled across {len(analysts)} analysts",
            "assignments": rows}


@app.put("/admin/assignments/{portfolio_id}")
def assign_portfolio(portfolio_id: int, payload: AssignPortfolioRequest, admin: AdminUser):
    """Give one portfolio to a specific analyst."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT 1 FROM portfolios WHERE portfolio_id = %s;", (portfolio_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Portfolio not found")
        cur.execute("""
            SELECT username FROM app_users
            WHERE user_id = %s AND role = 'ANALYST' AND is_active;
        """, (payload.user_id,))
        analyst = cur.fetchone()
        if not analyst:
            raise HTTPException(status_code=400, detail="That user is not an active analyst")

        cur.execute("""
            INSERT INTO portfolio_assignments (portfolio_id, user_id, assigned_by)
            VALUES (%s, %s, %s)
            ON CONFLICT (portfolio_id) DO UPDATE
                SET user_id = EXCLUDED.user_id, assigned_by = EXCLUDED.assigned_by,
                    assigned_at = CURRENT_TIMESTAMP;
        """, (portfolio_id, payload.user_id, admin["username"]))
        cur.execute("""
            INSERT INTO audit_events (actor_code, entity_type, entity_id, action)
            VALUES (%s, 'PORTFOLIO', %s, %s);
        """, (admin["username"], portfolio_id, f"ASSIGN TO {analyst['username']}"))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    return {"portfolio_id": portfolio_id, "user_id": payload.user_id, "username": analyst["username"]}

# =====================================================
# PORTFOLIOS
# =====================================================

@app.get("/portfolios")
def get_portfolios(user: CurrentUser):
    """Admin: every portfolio. Analyst: only the portfolios assigned to them."""

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT
            p.portfolio_id,
            p.portfolio_name,
            p.investment_style,
            p.owner_code,
            p.base_currency,
            p.created_at,
            u.user_id   AS analyst_id,
            u.full_name AS analyst_name
        FROM portfolios p
        LEFT JOIN portfolio_assignments pa ON pa.portfolio_id = p.portfolio_id
        LEFT JOIN app_users u              ON u.user_id = pa.user_id
        WHERE (%(ids)s::int[] IS NULL OR p.portfolio_id = ANY(%(ids)s::int[]))
        ORDER BY p.portfolio_id;
    """, {"ids": scope(user)})

    data = cur.fetchall()

    cur.close()
    conn.close()

    return data


@app.post("/portfolios", status_code=201)
def create_portfolio(payload: CreatePortfolioRequest, user: CurrentUser):
    """An analyst's new portfolio is assigned to them; an admin's goes to a random analyst."""
    portfolio_name = payload.portfolio_name.strip()
    if not portfolio_name:
        raise HTTPException(status_code=422, detail="Portfolio name cannot be blank")

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO portfolios (owner_code, portfolio_name, investment_style, base_currency)
            VALUES (%s, %s, %s, %s)
            RETURNING portfolio_id, portfolio_name, investment_style, owner_code, base_currency, created_at;
        """, (payload.owner_code, portfolio_name, payload.investment_style, payload.base_currency))
        portfolio = cur.fetchone()

        analyst_id = pick_random_analyst(cur) if is_admin(user) else user["user_id"]
        if analyst_id is not None:
            cur.execute("""
                INSERT INTO portfolio_assignments (portfolio_id, user_id, assigned_by)
                VALUES (%s, %s, %s);
            """, (portfolio["portfolio_id"], analyst_id, user["username"]))

        cur.execute("""
            INSERT INTO audit_events (actor_code, entity_type, entity_id, action)
            VALUES (%s, 'PORTFOLIO', %s, 'CREATE');
        """, (user["username"], portfolio["portfolio_id"]))
        conn.commit()
        return {**portfolio, "analyst_id": analyst_id}
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

# =====================================================
# HOLDINGS
# =====================================================

@app.get("/portfolios/{portfolio_id}/holdings")
def get_holdings(portfolio_id: int, user: CurrentUser):
    check_portfolio_access(user, portfolio_id)

    conn = get_db_connection()
    cur = conn.cursor()

    query = """
    SELECT
        a.symbol,
        a.asset_name,
        h.holding_id,
        a.sector,
        a.symbol,
        a.asset_id,
        a.asset_class,
        h.units,
        a.synthetic_reference_price,

        ROUND(
            (h.units * a.synthetic_reference_price)::numeric,
            2
        ) AS market_value

    FROM holdings h

    JOIN assets a
        ON h.asset_id = a.asset_id

    WHERE h.portfolio_id = %s

    ORDER BY market_value DESC;
    """

    cur.execute(query, (portfolio_id,))

    data = cur.fetchall()

    cur.close()
    conn.close()

    return data

# =====================================================
# ASSETS
# =====================================================

@app.get("/assets")
def get_assets(user: CurrentUser):
    """All assets — Holdings page dropdown and auto-filled price."""

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT
            asset_id,
            symbol,
            asset_name,
            asset_class,
            sector,
            synthetic_reference_price
        FROM assets
        ORDER BY asset_id;
    """)

    data = cur.fetchall()

    cur.close()
    conn.close()

    return data

# =====================================================
# TRANSACTIONS
# =====================================================

@app.get("/portfolios/{portfolio_id}/transactions")
def get_transactions(portfolio_id: int, user: CurrentUser):
    """One portfolio's buys and sells, newest first."""
    check_portfolio_access(user, portfolio_id)

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT 1 FROM portfolios WHERE portfolio_id = %s;", (portfolio_id,))
    if not cur.fetchone():
        cur.close()
        conn.close()
        raise HTTPException(status_code=404, detail="Portfolio not found")

    cur.execute("""
        SELECT
            t.txn_id,
            t.portfolio_id,
            t.asset_id,
            a.symbol,
            t.txn_type,
            t.units,
            t.unit_price,
            t.transaction_value,
            t.occurred_at
        FROM transactions t
        JOIN assets a ON t.asset_id = a.asset_id
        WHERE t.portfolio_id = %s
        ORDER BY t.occurred_at DESC, t.txn_id DESC;
    """, (portfolio_id,))

    data = cur.fetchall()

    cur.close()
    conn.close()

    return data


@app.post("/portfolios/{portfolio_id}/transactions", status_code=201)
def create_transaction(portfolio_id: int, payload: TransactionRequest, user: CurrentUser):
    """
    Records a BUY or SELL and updates the holding, all in one database transaction:
      - inserts a row in transactions (price = the asset's reference price)
      - BUY  → adds units to the holding (creates it if new)
      - SELL → removes units (deletes the holding when it reaches 0)
      - logs an audit_events row (actor = the signed-in user)
    """
    check_portfolio_access(user, portfolio_id)

    conn = get_db_connection()
    cur = conn.cursor()

    try:
        # Portfolio must exist (owner_code is used for the audit log)
        cur.execute(
            "SELECT owner_code FROM portfolios WHERE portfolio_id = %s;",
            (portfolio_id,)
        )
        portfolio = cur.fetchone()
        if not portfolio:
            raise HTTPException(status_code=404, detail="Portfolio not found")

        # Asset must exist — its reference price is the trade price
        cur.execute(
            "SELECT symbol, synthetic_reference_price FROM assets WHERE asset_id = %s;",
            (payload.asset_id,)
        )
        asset = cur.fetchone()
        if not asset:
            raise HTTPException(status_code=404, detail="Asset not found")

        # Current holding, locked so two sells at once can't both pass the check
        cur.execute("""
            SELECT units::float AS units
            FROM holdings
            WHERE portfolio_id = %s AND asset_id = %s
            FOR UPDATE;
        """, (portfolio_id, payload.asset_id))
        holding = cur.fetchone()
        owned = holding["units"] if holding else 0

        if payload.txn_type == "SELL":
            if owned == 0:
                raise HTTPException(
                    status_code=400,
                    detail=f"This portfolio doesn't own any {asset['symbol']}"
                )
            if payload.units > owned:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot sell {payload.units:g} units of {asset['symbol']} — only {owned:g} owned"
                )

        # 1. The transaction itself (transaction_value is calculated by the database)
        cur.execute("""
            INSERT INTO transactions (portfolio_id, asset_id, txn_type, units, unit_price)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING txn_id, portfolio_id, asset_id, txn_type, units, unit_price,
                      transaction_value, occurred_at;
        """, (
            portfolio_id, payload.asset_id, payload.txn_type,
            payload.units, asset["synthetic_reference_price"]
        ))
        txn = cur.fetchone()

        # 2. Update the holding
        if payload.txn_type == "BUY":
            cur.execute("""
                INSERT INTO holdings (portfolio_id, asset_id, units)
                VALUES (%s, %s, %s)
                ON CONFLICT (portfolio_id, asset_id) DO UPDATE
                    SET units = holdings.units + EXCLUDED.units,
                        updated_at = CURRENT_TIMESTAMP;
            """, (portfolio_id, payload.asset_id, payload.units))
            units_after = owned + payload.units
        else:
            units_after = owned - payload.units
            if units_after <= 0:
                cur.execute("""
                    DELETE FROM holdings
                    WHERE portfolio_id = %s AND asset_id = %s;
                """, (portfolio_id, payload.asset_id))
                units_after = 0
            else:
                cur.execute("""
                    UPDATE holdings
                    SET units = units - %s, updated_at = CURRENT_TIMESTAMP
                    WHERE portfolio_id = %s AND asset_id = %s;
                """, (payload.units, portfolio_id, payload.asset_id))

        # 3. Audit log (same format as the sample data in db.sql) - who actually placed the trade
        cur.execute("""
            INSERT INTO audit_events (actor_code, entity_type, entity_id, action)
            VALUES (%s, 'TRANSACTION', %s, %s);
        """, (user["username"], txn["txn_id"], payload.txn_type))

        conn.commit()   # all three changes are saved together, or none

    except Exception:
        conn.rollback()
        raise

    finally:
        cur.close()
        conn.close()

    return {
        **txn,
        "symbol": asset["symbol"],
        "units_owned_after": units_after,
    }

# =====================================================
# GENERATE INSIGHT
# =====================================================

# Step 3 (AI_INFERENCE) calls the LangChain agent in ai/agent.py: an LLM on the Goedel API
# that reads the numbers through tools. Each call is also traced in MLflow, and its
# mlflow_trace_id is saved in ai_runs so a run can be opened in the MLflow UI.
# Model id and prompt version come from the agent (ai/config.py, ai/prompts.py).

DATA_LIMITATIONS = (
    "Educational draft based on synthetic data and reference prices only "
    "— not investment advice."
)


def elapsed_ms(start):
    """Milliseconds since a time.perf_counter() start point."""
    return int(round((time.perf_counter() - start) * 1000))


def save_trace_events(cur, run_id, stages):
    """stages: (span_name, started_at, duration_ms[, status]) - status defaults to SUCCESS."""
    for span_name, step_started_at, duration_ms, *rest in stages:
        cur.execute("""
            INSERT INTO trace_events (run_id, span_name, started_at, duration_ms, status)
            VALUES (%s, %s, %s, %s, %s);
        """, (run_id, span_name, step_started_at, duration_ms, rest[0] if rest else "SUCCESS"))


def save_failed_run(cur, portfolio_id, error_type, latency_ms, mlflow_trace_id, stages, requested_by=None):
    """Record a failed AI call as a FAILED run with its steps; returns the new run_id."""
    cur.execute("""
        INSERT INTO ai_runs (
            portfolio_id, trace_id, model_id, prompt_version,
            status, latency_ms, token_usage, error_type, generated_summary, mlflow_trace_id,
            requested_by
        )
        VALUES (%s, %s, %s, %s, 'FAILED', %s, NULL, %s, NULL, %s, %s)
        RETURNING run_id;
    """, (
        portfolio_id, str(uuid.uuid4()), ai_config.MODEL_ID, INSIGHT_PROMPT_VERSION,
        latency_ms, error_type, mlflow_trace_id, requested_by
    ))
    run_id = cur.fetchone()["run_id"]
    save_trace_events(cur, run_id, stages)
    return run_id


@app.post("/portfolios/{portfolio_id}/insights")
def generate_insight(portfolio_id: int, background_tasks: BackgroundTasks, user: CurrentUser):
    """
    Generates an insight AND records it:
      - one row in ai_runs   (the run itself → real run_id and trace_id)
      - one row per step in trace_events (so Trace Explorer can show it)
    """
    check_portfolio_access(user, portfolio_id)

    run_start = time.perf_counter()
    stages = []   # (span_name, started_at, duration_ms) for each step

    conn = get_db_connection()
    cur = conn.cursor()

    try:
        # ---------- Step 1: DATABASE_READ ----------
        step_start, started_at = time.perf_counter(), datetime.now()

        cur.execute("""
            SELECT portfolio_id, portfolio_name, investment_style
            FROM portfolios
            WHERE portfolio_id = %s;
        """, (portfolio_id,))
        portfolio = cur.fetchone()

        if not portfolio:
            raise HTTPException(status_code=404, detail="Portfolio not found")

        cur.execute("""
            SELECT
                a.symbol,
                a.asset_class,
                (h.units * a.synthetic_reference_price)::float AS value
            FROM holdings h
            JOIN assets a ON h.asset_id = a.asset_id
            WHERE h.portfolio_id = %s
            ORDER BY value DESC;
        """, (portfolio_id,))
        holdings = cur.fetchall()

        stages.append(("DATABASE_READ", started_at, elapsed_ms(step_start)))

        if not holdings:
            raise HTTPException(
                status_code=400,
                detail="Portfolio has no holdings to analyse"
            )

        # ---------- Step 2: ALLOCATION_CALCULATION ----------
        step_start, started_at = time.perf_counter(), datetime.now()

        total_value = sum(h["value"] for h in holdings)

        by_class = {}
        for h in holdings:
            by_class[h["asset_class"]] = by_class.get(h["asset_class"], 0) + h["value"]

        allocation = sorted(
            (
                {"asset_class": cls, "weight_pct": round(value / total_value * 100, 1)}
                for cls, value in by_class.items()
            ),
            key=lambda a: a["weight_pct"],
            reverse=True,
        )

        top3 = [
            {"symbol": h["symbol"], "weight_pct": round(h["value"] / total_value * 100, 1)}
            for h in holdings[:3]
        ]
        top3_share = round(sum(h["value"] for h in holdings[:3]) / total_value * 100, 1)

        stages.append(("ALLOCATION_CALCULATION", started_at, elapsed_ms(step_start)))

        # ---------- Step 3: AI_INFERENCE (LangChain agent + tools, traced in MLflow) ----------
        step_start, started_at = time.perf_counter(), datetime.now()

        try:
            with portfolio_scope(scope(user)):
                ai = run_insight_agent(portfolio_id)
        except InsightAgentError as e:
            # Save the FAILED run (and its trace link) so error rate and Trace Explorer stay real.
            stages.append(("AI_INFERENCE", started_at, elapsed_ms(step_start), "FAILED"))
            failed_run_id = save_failed_run(
                cur, portfolio_id, e.error_type, elapsed_ms(run_start), e.mlflow_trace_id, stages,
                user["user_id"],
            )
            conn.commit()
            tag_trace(e.mlflow_trace_id, run_id=failed_run_id)
            raise HTTPException(
                status_code=502,
                detail=f"AI insight failed ({e.error_type}). Run {failed_run_id} was saved as FAILED.",
            )

        summary = ai["summary"]

        stages.append(("AI_INFERENCE", started_at, elapsed_ms(step_start)))

        # ---------- Step 4: OUTPUT_VALIDATION ----------
        step_start, started_at = time.perf_counter(), datetime.now()

        if not summary.strip() or len(summary) > 2000:
            raise HTTPException(status_code=500, detail="Generated summary failed validation")

        stages.append(("OUTPUT_VALIDATION", started_at, elapsed_ms(step_start)))

        # ---------- Save the run and its trace ----------
        latency_ms = elapsed_ms(run_start)
        trace_id = str(uuid.uuid4())

        cur.execute("""
            INSERT INTO ai_runs (
                portfolio_id, trace_id, model_id, prompt_version,
                status, latency_ms, token_usage, error_type, generated_summary, mlflow_trace_id,
                requested_by
            )
            VALUES (%s, %s, %s, %s, 'SUCCESS', %s, %s, NULL, %s, %s, %s)
            RETURNING run_id, created_at;
        """, (
            portfolio_id, trace_id, ai["model_id"], ai["prompt_version"],
            latency_ms, ai["token_usage"], summary, ai["mlflow_trace_id"], user["user_id"]
        ))
        run = cur.fetchone()

        save_trace_events(cur, run["run_id"], stages)

        conn.commit()   # run + all its steps are saved together, or not at all

    except Exception:
        conn.rollback()
        raise

    finally:
        cur.close()
        conn.close()

    # Lets you search the MLflow UI by our run id (tags.run_id = '42').
    tag_trace(ai["mlflow_trace_id"], run_id=run["run_id"])
    background_tasks.add_task(
        run_live_eval, ai["mlflow_trace_id"], portfolio_id, summary, latency_ms, ai["token_usage"]
    )
    return {
        "run_id": run["run_id"],
        "trace_id": trace_id,
        "mlflow_trace_id": ai["mlflow_trace_id"],
        "mlflow_url": mlflow_trace_url(ai["mlflow_trace_id"]),
        "portfolio_id": portfolio_id,
        "status": "SUCCESS",
        "review_status": "DRAFT",
        "model_id": ai["model_id"],
        "prompt_version": ai["prompt_version"],
        "latency_ms": latency_ms,
        "token_usage": ai["token_usage"],
        "tools_called": ai["tools_called"],
        "generated_summary": summary,
        "largest_exposures": top3,
        "asset_allocation": allocation,
        "data_limitations": DATA_LIMITATIONS,
        "created_at": run["created_at"],
    }

# =====================================================
# AI COMMITTEE  (AI Insights page)
# Analyst + Risk Officer (with tools) -> Chair writes the memo -> Compliance checks it.
# The roles themselves live in ai/committee.py.
# =====================================================

def save_committee_run(portfolio_id, status, error_type, memo, latency_ms, token_usage,
                       mlflow_trace_id, prompt_version, stages, requested_by=None):
    """One committee = one ai_runs row (run_type COMMITTEE) + one trace_events row per step.
    Returns {run_id, trace_id, created_at}."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO ai_runs (
                portfolio_id, trace_id, model_id, prompt_version, status, latency_ms,
                token_usage, error_type, generated_summary, mlflow_trace_id, run_type, requested_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'COMMITTEE', %s)
            RETURNING run_id, trace_id, created_at;
        """, (portfolio_id, str(uuid.uuid4()), ai_config.MODEL_ID, prompt_version, status,
              latency_ms, token_usage, error_type, memo, mlflow_trace_id, requested_by))
        run = cur.fetchone()
        save_trace_events(cur, run["run_id"], stages)
        conn.commit()
        return run
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


@app.post("/portfolios/{portfolio_id}/committee")
def run_ai_committee(portfolio_id: int, background_tasks: BackgroundTasks, user: CurrentUser):
    """
    Runs the AI Committee on one portfolio and saves it as a COMMITTEE run.

    The run is SUCCESS when Compliance approves the memo. If Compliance still rejects it
    after the Chair's one revision, the run is saved as FAILED (COMPLIANCE_REJECTED) -
    the memo is still returned so the advisor can see why it was blocked.
    """
    check_portfolio_access(user, portfolio_id)
    # 1. Portfolio must exist (checked before spending any AI calls)
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM portfolios WHERE portfolio_id = %s;", (portfolio_id,))
    found = cur.fetchone()
    cur.close()
    conn.close()
    if not found:
        raise HTTPException(status_code=404, detail="Portfolio not found")

    # 2. Run the committee
    started_at, start = datetime.now(), time.perf_counter()
    try:
        with portfolio_scope(scope(user)):
            result = run_committee(portfolio_id)
    except InsightAgentError as e:
        if e.error_type == "NO_DATA":       # no holdings - nothing to review, nothing to save
            raise HTTPException(status_code=400, detail="Portfolio has no holdings to analyse")
        # Model error, timeout, ... -> save a FAILED run so error rate and Trace Explorer stay honest
        run = save_committee_run(
            portfolio_id, "FAILED", e.error_type, None, elapsed_ms(start), None,
            e.mlflow_trace_id, None, [("AI_COMMITTEE", started_at, elapsed_ms(start), "FAILED")],
            user["user_id"],
        )
        tag_trace(e.mlflow_trace_id, run_id=run["run_id"])
        raise HTTPException(
            status_code=502,
            detail=f"AI Committee failed ({e.error_type}). Run {run['run_id']} was saved as FAILED.",
        )

    # 3. Save it: SUCCESS if Compliance approved, otherwise FAILED with the reason
    approved = result["approved"]
    run = save_committee_run(
        portfolio_id,
        "SUCCESS" if approved else "FAILED",
        None if approved else "COMPLIANCE_REJECTED",
        result["memo"], result["latency_ms"], result["token_usage"],
        result["mlflow_trace_id"], result["prompt_version"], result["stages"],
        user["user_id"],
    )
    tag_trace(result["mlflow_trace_id"], run_id=run["run_id"])

    # Live evaluation in the background (same scores as the insight agent, see ai/live_eval.py) -
    # results appear in MLflow -> trace -> Assessments. The user never waits for it.
    background_tasks.add_task(
        run_live_eval, result["mlflow_trace_id"], portfolio_id, result["memo"],
        result["latency_ms"], result["token_usage"],
    )

    return {
        "run_id": run["run_id"],
        "trace_id": run["trace_id"],
        "mlflow_trace_id": result["mlflow_trace_id"],
        "mlflow_url": mlflow_trace_url(result["mlflow_trace_id"]),
        "portfolio_id": portfolio_id,
        "portfolio_name": result["portfolio_name"],
        "investment_style": result["investment_style"],
        "status": "SUCCESS" if approved else "FAILED",
        "review_status": "DRAFT" if approved else "BLOCKED",
        "model_id": result["model_id"],
        "prompt_version": result["prompt_version"],
        "latency_ms": result["latency_ms"],
        "token_usage": result["token_usage"],
        # what each committee member said
        "analyst": result["analyst"],
        "analyst_tools": result["analyst_tools"],
        "risk": result["risk"],
        "risk_tools": result["risk_tools"],
        "draft_memo": result["draft_memo"],
        "memo": result["memo"],
        "revised": result["revised"],
        "approved": approved,
        "compliance": result["compliance"],
        "fact_sheet": result["fact_sheet"],
        # the steps, for a quick timeline on the page (full detail is in Trace Explorer / MLflow)
        "stages": [{"name": s[0], "ms": s[2], "status": s[3]} for s in result["stages"]],
        "data_limitations": DATA_LIMITATIONS,
        "created_at": run["created_at"],
    }

# =====================================================
# COPILOT  (Ask AI panel)
# =====================================================

def save_copilot_run(question, portfolio_id, status, latency_ms, token_usage, error_type,
                     answer, mlflow_trace_id, model_id, prompt_version, started_at, requested_by=None):
    """One question = one ai_runs row (run_type COPILOT) + one AI_INFERENCE stage.
    The detailed steps (model + tool calls) are in MLflow - see mlflow_steps()."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO ai_runs (
                portfolio_id, trace_id, model_id, prompt_version, status, latency_ms,
                token_usage, error_type, generated_summary, mlflow_trace_id, run_type, user_question,
                requested_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'COPILOT', %s, %s)
            RETURNING run_id, trace_id, created_at;
        """, (portfolio_id, str(uuid.uuid4()), model_id, prompt_version, status, latency_ms,
              token_usage, error_type, answer, mlflow_trace_id, question, requested_by))
        run = cur.fetchone()
        save_trace_events(cur, run["run_id"], [("AI_INFERENCE", started_at, latency_ms, status)])
        conn.commit()
        return run
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


@app.post("/copilot/ask")
def copilot_ask(payload: CopilotRequest, user: CurrentUser):
    """Ask the read-only AI agent about the portfolios. Saved as a COPILOT run,
    so it shows in Runs, Trace Explorer and Feedback like any insight.
    An analyst's agent only sees that analyst's portfolios (ai/tools.py: portfolio_scope)."""
    if payload.portfolio_id is not None:
        check_portfolio_access(user, payload.portfolio_id)
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM portfolios WHERE portfolio_id = %s;", (payload.portfolio_id,))
        found = cur.fetchone()
        cur.close()
        conn.close()
        if not found:
            raise HTTPException(status_code=404, detail="Portfolio not found")

    started_at, start = datetime.now(), time.perf_counter()
    try:
        with portfolio_scope(scope(user)):
            ai = run_copilot(
                payload.question, payload.portfolio_id, [t.model_dump() for t in payload.history]
            )
    except InsightAgentError as e:
        run = save_copilot_run(payload.question, payload.portfolio_id, "FAILED", elapsed_ms(start), None,
                               e.error_type, None, e.mlflow_trace_id, ai_config.MODEL_ID, None, started_at,
                               user["user_id"])
        tag_trace(e.mlflow_trace_id, run_id=run["run_id"])
        raise HTTPException(
            status_code=502,
            detail=f"Copilot failed ({e.error_type}). Run {run['run_id']} was saved as FAILED.",
        )

    run = save_copilot_run(payload.question, payload.portfolio_id, "SUCCESS", ai["latency_ms"],
                           ai["token_usage"], None, ai["answer"], ai["mlflow_trace_id"],
                           ai["model_id"], ai["prompt_version"], started_at, user["user_id"])
    tag_trace(ai["mlflow_trace_id"], run_id=run["run_id"])

    return {
        "run_id": run["run_id"],
        "trace_id": run["trace_id"],
        "question": payload.question,
        "answer": ai["answer"],
        "tools_called": ai["tools_called"],
        "latency_ms": ai["latency_ms"],
        "token_usage": ai["token_usage"],
        "model_id": ai["model_id"],
        "mlflow_url": mlflow_trace_url(ai["mlflow_trace_id"]),
        "created_at": run["created_at"],
    }

# =====================================================
# STATEMENT UPLOAD -> HOLDINGS EXTRACTION -> RECONCILIATION  (📎 in the Ask AI panel)
#   1. POST  /portfolios/{id}/document-upload        PDF -> AI reads holdings -> compared with DB
#   2. GET   /portfolios/{id}/reconciliation/{doc}   compare again (live DB vs saved extraction)
#   3. POST  /portfolios/{id}/apply-reconciliation   advisor approves the ticked rows
# The AI never writes to holdings; only step 3 (a human click) does. See ai/statements.py.
# =====================================================

def describe_reconciliation(file_name, recon):
    """One line for ai_runs.generated_summary (shown in Runs / Trace Explorer)."""
    c = recon["counts"]
    if recon["in_sync"]:
        return f"Statement {file_name}: {c['MATCH']} holdings, all match the database."
    return (f"Statement {file_name}: {c['CHANGED']} changed, {c['NEW']} new, "
            f"{c['NOT_IN_STATEMENT']} missing from statement, {c['UNKNOWN_ASSET']} unknown, "
            f"{c['MATCH']} matching.")


def get_document(cur, portfolio_id, document_id):
    """The document row + its latest extraction; 404 if it isn't this portfolio's."""
    cur.execute("""
        SELECT d.document_id, d.portfolio_id, d.file_name, d.processing_status,
               d.upload_timestamp, d.run_id, d.applied_at, e.extracted_json, e.model_used
        FROM uploaded_documents d
        LEFT JOIN LATERAL (
            SELECT extracted_json, model_used FROM document_extractions
            WHERE document_id = d.document_id
            ORDER BY extraction_id DESC LIMIT 1
        ) e ON TRUE
        WHERE d.document_id = %s AND d.portfolio_id = %s;
    """, (document_id, portfolio_id))
    doc = cur.fetchone()
    if not doc:
        raise HTTPException(status_code=404, detail=f"Document {document_id} not found for this portfolio")
    return doc


@app.post("/portfolios/{portfolio_id}/document-upload")
def upload_document(portfolio_id: int, user: CurrentUser, file: UploadFile = File(...)):
    """
    Reads a portfolio statement PDF with the AI and compares it with the holdings table.
    Saves: uploaded_documents + document_extractions + one ai_runs row (run_type DOCUMENT)
    with its steps in trace_events. Holdings are NOT changed here.
    """
    check_portfolio_access(user, portfolio_id)
    file_name = (file.filename or "statement.pdf")[:255]

    # Portfolio must exist (checked before spending any AI calls)
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM portfolios WHERE portfolio_id = %s;", (portfolio_id,))
    found = cur.fetchone()
    cur.close()
    conn.close()
    if not found:
        raise HTTPException(status_code=404, detail="Portfolio not found")

    run_start = time.perf_counter()
    stages = []

    # ---------- Step 1: PDF_TEXT_EXTRACTION (no AI) ----------
    step_start, started_at = time.perf_counter(), datetime.now()
    try:
        document_text = extract_pdf_text(file.file.read())
    except StatementError as e:
        raise HTTPException(status_code=400, detail=str(e))
    stages.append(("PDF_TEXT_EXTRACTION", started_at, elapsed_ms(step_start)))

    # ---------- Step 2: AI_INFERENCE (LLM reads the holdings, traced in MLflow) ----------
    step_start, started_at = time.perf_counter(), datetime.now()
    try:
        with portfolio_scope(scope(user)):
            ai = run_statement_extraction(document_text, portfolio_id, file_name)
    except InsightAgentError as e:
        stages.append(("AI_INFERENCE", started_at, elapsed_ms(step_start), "FAILED"))
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            run_id = save_failed_run(cur, portfolio_id, e.error_type, elapsed_ms(run_start),
                                     e.mlflow_trace_id, stages, user["user_id"])
            cur.execute("""
                UPDATE ai_runs SET run_type = 'DOCUMENT', user_question = %s, prompt_version = %s
                WHERE run_id = %s;
            """, (f"📎 {file_name}", EXTRACTION_PROMPT_VERSION, run_id))
            cur.execute("""
                INSERT INTO uploaded_documents (portfolio_id, file_name, processing_status, run_id)
                VALUES (%s, %s, 'FAILED', %s);
            """, (portfolio_id, file_name, run_id))
            conn.commit()
        finally:
            cur.close()
            conn.close()
        tag_trace(e.mlflow_trace_id, run_id=run_id)
        raise HTTPException(
            status_code=502,
            detail=f"Could not read the statement ({e.error_type}). Run {run_id} was saved as FAILED.",
        )
    stages.append(("AI_INFERENCE", started_at, elapsed_ms(step_start)))

    if not ai["holdings"]:
        raise HTTPException(status_code=422, detail="The AI found no holdings in this statement")

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        # ---------- Step 3: RECONCILIATION (statement vs database, no AI) ----------
        step_start, started_at = time.perf_counter(), datetime.now()
        recon = reconcile(cur, portfolio_id, ai["holdings"])
        stages.append(("RECONCILIATION", started_at, elapsed_ms(step_start)))

        # ---------- Save the run, the document and the extraction together ----------
        latency_ms = elapsed_ms(run_start)
        cur.execute("""
            INSERT INTO ai_runs (
                portfolio_id, trace_id, model_id, prompt_version, status, latency_ms,
                token_usage, error_type, generated_summary, mlflow_trace_id, run_type, user_question,
                requested_by
            )
            VALUES (%s, %s, %s, %s, 'SUCCESS', %s, %s, NULL, %s, %s, 'DOCUMENT', %s, %s)
            RETURNING run_id, trace_id, created_at;
        """, (portfolio_id, str(uuid.uuid4()), ai["model_id"], ai["prompt_version"], latency_ms,
              ai["token_usage"], describe_reconciliation(file_name, recon), ai["mlflow_trace_id"],
              f"📎 {file_name}", user["user_id"]))
        run = cur.fetchone()
        save_trace_events(cur, run["run_id"], stages)

        cur.execute("""
            INSERT INTO uploaded_documents (portfolio_id, file_name, processing_status, run_id)
            VALUES (%s, %s, 'PROCESSED', %s)
            RETURNING document_id, upload_timestamp;
        """, (portfolio_id, file_name, run["run_id"]))
        doc = cur.fetchone()

        cur.execute("""
            INSERT INTO document_extractions (document_id, extracted_json, model_used)
            VALUES (%s, %s, %s);
        """, (doc["document_id"], Json(ai["holdings"]), ai["model_id"]))

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    tag_trace(ai["mlflow_trace_id"], run_id=run["run_id"], document_id=doc["document_id"])

    return {
        "document_id": doc["document_id"],
        "portfolio_id": portfolio_id,
        "file_name": file_name,
        "processing_status": "PROCESSED",
        "extracted_holdings": ai["holdings"],
        "reconciliation": recon,
        "run_id": run["run_id"],
        "trace_id": run["trace_id"],
        "model_id": ai["model_id"],
        "latency_ms": latency_ms,
        "token_usage": ai["token_usage"],
        "mlflow_url": mlflow_trace_url(ai["mlflow_trace_id"]),
        "created_at": run["created_at"],
    }


@app.get("/portfolios/{portfolio_id}/reconciliation/{document_id}")
def get_reconciliation(portfolio_id: int, document_id: int, user: CurrentUser):
    """Compare a saved extraction with the holdings table AS IT IS NOW."""
    check_portfolio_access(user, portfolio_id)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        doc = get_document(cur, portfolio_id, document_id)
        if doc["extracted_json"] is None:
            raise HTTPException(status_code=409, detail="This document has no extraction (processing failed)")
        recon = reconcile(cur, portfolio_id, doc["extracted_json"])
    finally:
        cur.close()
        conn.close()

    return {
        "document_id": document_id,
        "portfolio_id": portfolio_id,
        "file_name": doc["file_name"],
        "processing_status": doc["processing_status"],
        "applied_at": doc["applied_at"],
        "extracted_holdings": doc["extracted_json"],
        "reconciliation": recon,
    }


@app.post("/portfolios/{portfolio_id}/apply-reconciliation")
def apply_reconciliation(portfolio_id: int, payload: ApplyReconciliationRequest, user: CurrentUser):
    """
    Sets the ticked holdings to the statement's units, in one database transaction:
      - CHANGED / NEW      -> holding set to the statement units (created if new)
      - NOT_IN_STATEMENT   -> holding removed
      - MATCH / UNKNOWN    -> skipped
    Every change is written to audit_events; the document is marked APPLIED.
    """
    check_portfolio_access(user, portfolio_id)
    selected = {s.strip().upper() for s in payload.symbols}

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT owner_code FROM portfolios WHERE portfolio_id = %s;", (portfolio_id,))
        portfolio = cur.fetchone()
        if not portfolio:
            raise HTTPException(status_code=404, detail="Portfolio not found")

        doc = get_document(cur, portfolio_id, payload.document_id)
        if doc["extracted_json"] is None:
            raise HTTPException(status_code=409, detail="This document has no extraction (processing failed)")

        # Lock this portfolio's holdings so a trade can't change them mid-reconciliation
        cur.execute("SELECT 1 FROM holdings WHERE portfolio_id = %s FOR UPDATE;", (portfolio_id,))
        recon = reconcile(cur, portfolio_id, doc["extracted_json"])

        applied, skipped = [], []
        for row in recon["rows"]:
            if row["symbol"] not in selected:
                continue
            if row["status"] in ("MATCH", "UNKNOWN_ASSET"):
                skipped.append({"symbol": row["symbol"], "reason": row["status"]})
                continue

            new_units = row["statement_units"]
            if new_units <= 0:
                cur.execute("DELETE FROM holdings WHERE portfolio_id = %s AND asset_id = %s;",
                            (portfolio_id, row["asset_id"]))
            else:
                cur.execute("""
                    INSERT INTO holdings (portfolio_id, asset_id, units)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (portfolio_id, asset_id) DO UPDATE
                        SET units = EXCLUDED.units, updated_at = CURRENT_TIMESTAMP;
                """, (portfolio_id, row["asset_id"], new_units))

            cur.execute("""
                INSERT INTO audit_events (actor_code, entity_type, entity_id, action)
                VALUES (%s, 'DOCUMENT', %s, %s);
            """, (user["username"], payload.document_id,
                  f"RECONCILE {row['symbol']} {row['db_units']:g} -> {new_units:g}"[:100]))
            applied.append({k: row[k] for k in ("symbol", "db_units", "statement_units", "difference", "status")})

        unmatched = selected - {r["symbol"] for r in recon["rows"]}
        skipped += [{"symbol": s, "reason": "NOT_IN_DOCUMENT"} for s in sorted(unmatched)]

        if applied:
            cur.execute("""
                UPDATE uploaded_documents
                SET processing_status = 'APPLIED', applied_at = CURRENT_TIMESTAMP
                WHERE document_id = %s;
            """, (payload.document_id,))

        after = reconcile(cur, portfolio_id, doc["extracted_json"])
        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        cur.close()
        conn.close()

    return {
        "document_id": payload.document_id,
        "portfolio_id": portfolio_id,
        "applied": applied,
        "skipped": skipped,
        "message": f"{len(applied)} holding(s) updated from the statement" if applied else "Nothing to update",
        "reconciliation": after,     # fresh comparison, so the chat card can redraw
    }

# =====================================================
# OBSERVABILITY METRICS
# =====================================================

# Which ai_runs a user may see: admin = all; analyst = runs on their portfolios + runs they asked for.
# Use with run_scope(user) as the query parameters.
def run_scope_sql(alias=""):
    """WHERE condition on ai_runs (alias = the table's alias in the query, if any)."""
    t = f"{alias}." if alias else ""
    return f"""(%(ids)s::int[] IS NULL
                OR {t}portfolio_id = ANY(%(ids)s::int[])
                OR {t}requested_by = %(uid)s)"""


RUN_SCOPE_SQL = run_scope_sql()


def portfolio_scope_sql(alias=""):
    """WHERE condition on any table with a portfolio_id column (admin: no filter)."""
    t = f"{alias}." if alias else ""
    return f"(%(ids)s::int[] IS NULL OR {t}portfolio_id = ANY(%(ids)s::int[]))"


PORTFOLIO_SCOPE_SQL = portfolio_scope_sql()


def run_scope(user):
    return {"ids": scope(user), "uid": user["user_id"]}


def check_run_access(cur, user, run_id):
    """404 if the run doesn't exist, 403 if it belongs to another analyst's portfolio."""
    cur.execute(f"SELECT {RUN_SCOPE_SQL} AS allowed FROM ai_runs WHERE run_id = %(run_id)s;",
                {**run_scope(user), "run_id": run_id})
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    if not row["allowed"]:
        raise HTTPException(status_code=403, detail="This run belongs to a portfolio that is not assigned to you")


@app.get("/observability/metrics")
def get_metrics(user: CurrentUser):

    conn = get_db_connection()
    cur = conn.cursor()

    query = """
    SELECT

        COUNT(*) total_runs,

        SUM(
            CASE
                WHEN status='SUCCESS'
                THEN 1
                ELSE 0
            END
        ) successful_runs,

        SUM(
            CASE
                WHEN status='FAILED'
                THEN 1
                ELSE 0
            END
        ) failed_runs,

        ROUND(
            AVG(latency_ms),
            2
        ) average_latency,

        ROUND(
            (
                SUM(
                    CASE
                        WHEN status='FAILED'
                        THEN 1
                        ELSE 0
                    END
                ) * 100.0
            ) / NULLIF(COUNT(*), 0),
            2
        ) error_rate,

        ROUND(
            PERCENTILE_CONT(0.95)
            WITHIN GROUP (
                ORDER BY latency_ms
            )::numeric,
            2
        ) AS p95_latency

    FROM ai_runs
    WHERE """ + RUN_SCOPE_SQL + ";"

    cur.execute(query, run_scope(user))

    metrics = cur.fetchone()

    cur.close()
    conn.close()

    return metrics

# =====================================================
# OBSERVABILITY RUNS
# =====================================================

@app.get("/observability/runs")
def get_runs(user: CurrentUser):

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute(f"""
        SELECT
            run_id,
            portfolio_id,
            trace_id,
            model_id,
            status,
            latency_ms,
            error_type,
            mlflow_trace_id,
            run_type,
            user_question,
            created_at

        FROM ai_runs

        WHERE {RUN_SCOPE_SQL}

        ORDER BY created_at DESC,run_id DESC;
    """, run_scope(user))

    data = cur.fetchall()

    cur.close()
    conn.close()

    return [{**r, "mlflow_url": mlflow_trace_url(r["mlflow_trace_id"])} for r in data]

# =====================================================
# TRACE EXPLORER
# =====================================================

@app.get("/observability/runs/{run_id}")
def get_trace_events(run_id: int, user: CurrentUser):

    conn = get_db_connection()
    cur = conn.cursor()

    try:
        check_run_access(cur, user, run_id)
    except HTTPException:
        cur.close()
        conn.close()
        raise

    # 1. Run details for the header
    cur.execute("""
        SELECT
            run_id,
            portfolio_id,
            trace_id,
            model_id,
            status,
            latency_ms,
            error_type,
            mlflow_trace_id,
            run_type,
            user_question,
            created_at
        FROM ai_runs
        WHERE run_id = %s;
    """, (run_id,))

    run = cur.fetchone()

    if not run:
        cur.close()
        conn.close()
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

    # 2. The steps of that run, in order
    cur.execute("""
        SELECT
            event_id,
            span_name,
            duration_ms,
            status,
            started_at
        FROM trace_events
        WHERE run_id = %s
        ORDER BY started_at, event_id;
    """, (run_id,))

    stages = cur.fetchall()

    cur.close()
    conn.close()

    # Run details + its steps in one object (+ link to the same run in the MLflow UI)
    return {
        **run,
        "mlflow_url": mlflow_trace_url(run["mlflow_trace_id"]),
        "stages": stages,                                     # coarse steps (Postgres)
        "agent_steps": mlflow_steps(run["mlflow_trace_id"]),  # every model + tool call (MLflow)
    }
# =====================================================
# FEEDBACK
# =====================================================

@app.post("/insights/{run_id}/feedback")
def submit_feedback(
    run_id: int,
    payload: FeedbackRequest,
    user: CurrentUser,
):

    conn = get_db_connection()
    cur = conn.cursor()

    try:
        # The run must exist (otherwise 404 instead of a database error) and be visible to this user
        check_run_access(cur, user, run_id)

        # One review per run: a second review of the same run UPDATES the first
        cur.execute("""
            INSERT INTO ai_feedback (run_id, helpful, reviewer_comment)
            VALUES (%s, %s, %s)
            ON CONFLICT (run_id) DO UPDATE
                SET helpful = EXCLUDED.helpful,
                    reviewer_comment = EXCLUDED.reviewer_comment,
                    reviewed_at = CURRENT_TIMESTAMP
            RETURNING feedback_id, run_id, helpful, reviewer_comment, reviewed_at;
        """, (
            run_id,
            payload.helpful,
            payload.reviewer_comment
        ))

        saved = cur.fetchone()
        cur.execute("""
            INSERT INTO audit_events (actor_code, entity_type, entity_id, action)
            VALUES (%s, 'AI_FEEDBACK', %s, 'SUBMIT');
        """, (user["username"], saved["feedback_id"]))
        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        cur.close()
        conn.close()

    # The saved row — the page shows it in the history straight away
    return saved


@app.get("/feedback")
def get_feedback(user: CurrentUser):
    """Reviewer feedback on the runs this user may see, newest first (Feedback page + dashboard donut)."""

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute(f"""
        SELECT
            f.feedback_id,
            f.run_id,
            f.helpful,
            f.reviewer_comment,
            f.reviewed_at
        FROM ai_feedback f
        JOIN ai_runs r ON r.run_id = f.run_id
        WHERE {run_scope_sql("r")}
        ORDER BY f.reviewed_at DESC, f.feedback_id DESC;
    """, run_scope(user))

    data = cur.fetchall()

    cur.close()
    conn.close()

    return data

# =====================================================
# DASHBOARD SUMMARY
# =====================================================

@app.get("/dashboard/summary")
def dashboard_summary(user: CurrentUser):
    """Totals over the portfolios this user may see (admin: all)."""

    conn = get_db_connection()
    cur = conn.cursor()

    query = f"""
    SELECT

        (SELECT COUNT(*) FROM portfolios
         WHERE {PORTFOLIO_SCOPE_SQL})
        AS total_portfolios,

        (SELECT COUNT(*) FROM assets)
        AS total_assets,

        (SELECT COUNT(*) FROM transactions
         WHERE {PORTFOLIO_SCOPE_SQL})
        AS total_transactions,

        (SELECT COUNT(*) FROM ai_runs
         WHERE {RUN_SCOPE_SQL})
        AS total_ai_runs,

        (
            SELECT ROUND(
                SUM(
                    h.units *
                    a.synthetic_reference_price
                ),
                2
            )
            FROM holdings h
            JOIN assets a
            ON h.asset_id = a.asset_id
            WHERE {portfolio_scope_sql("h")}
        ) AS total_aum;
    """

    cur.execute(query, run_scope(user))

    result = cur.fetchone()

    cur.close()
    conn.close()

    return result

# =====================================================
# PORTFOLIO VALUES
# =====================================================

@app.get("/dashboard/portfolio-values")
def portfolio_values(user: CurrentUser):

    conn = get_db_connection()
    cur = conn.cursor()

    query = f"""
    SELECT

        p.portfolio_name,

        ROUND(
            SUM(
                h.units *
                a.synthetic_reference_price
            ),
            2
        ) AS portfolio_value

    FROM portfolios p

    JOIN holdings h
    ON p.portfolio_id = h.portfolio_id

    JOIN assets a
    ON h.asset_id = a.asset_id

    WHERE {portfolio_scope_sql("p")}

    GROUP BY p.portfolio_name

    ORDER BY portfolio_value DESC;
    """

    cur.execute(query, run_scope(user))

    data = cur.fetchall()

    cur.close()
    conn.close()

    return data

# =====================================================
# ASSET ALLOCATION
# =====================================================

@app.get("/dashboard/asset-allocation")
def asset_allocation(user: CurrentUser):

    conn = get_db_connection()
    cur = conn.cursor()

    query = f"""
    SELECT

        asset_class,

        ROUND(
            SUM(
                h.units *
                a.synthetic_reference_price
            ),
            2
        ) AS value

    FROM holdings h

    JOIN assets a
    ON h.asset_id = a.asset_id

    WHERE {portfolio_scope_sql("h")}

    GROUP BY asset_class

    ORDER BY value DESC;
    """

    cur.execute(query, run_scope(user))

    data = cur.fetchall()

    cur.close()
    conn.close()

    return data
