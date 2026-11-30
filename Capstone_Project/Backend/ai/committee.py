"""
AI Committee - four AI roles review one portfolio, one after the other.

    1. Fact sheet    (Python)       the real numbers, from ai/tools.py
    2. Analyst       (AI + tools)   investigates what the portfolio holds
    3. Risk Officer  (AI + tools)   investigates what could go wrong
    4. Chair         (AI)           writes the memo, with recommendations
    5. Compliance    (code + AI)    checks the memo against the fact sheet -
                                    if it fails, the Chair fixes it once

    result = run_committee(portfolio_id)
"""

import json
import re
import time
from datetime import datetime

import mlflow
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage, SystemMessage

from ai import config
from ai.agent import InsightAgentError, _error_type, setup_mlflow
from ai.llm import get_llm
from ai.prompts import (
    ANALYST_PROMPT, CHAIR_PROMPT, COMMITTEE_PROMPT_VERSION, COMPLIANCE_PROMPT, DISCLAIMER, RISK_PROMPT,
)
from ai.tools import (
    calculate_allocation, check_concentration, check_sectors, get_portfolio_holdings,
    get_recent_transactions, compute_allocation, compute_concentration, compute_sectors,
)

# Which tools each investigating role may use
ANALYST_TOOLS = [calculate_allocation, check_sectors, get_portfolio_holdings]
RISK_TOOLS = [calculate_allocation, check_concentration, check_sectors, get_recent_transactions]


def money(value):
    return f"${value:,.0f}"            # 106000.0 -> "$106,000"


# =====================================================
# Step 1: Fact sheet - the numbers from ai/tools.py as text (no maths here)
# =====================================================

def build_fact_sheet(portfolio_id):
    """Turn the numbers from ai/tools.py into one text sheet. No maths here -
    the tools are the single source of truth (the evaluation uses them too)."""
    allocation = compute_allocation(portfolio_id)
    if "error" in allocation:
        raise InsightAgentError("NO_DATA", allocation["error"])
    concentration = compute_concentration(portfolio_id)
    sectors = compute_sectors(portfolio_id)

    lines = []
    lines.append(f"FACT SHEET - {allocation['portfolio_name']}")
    lines.append(f"Investment style: {allocation['investment_style']}")
    lines.append(f"Total value: {money(allocation['total_value'])} | Positions: {allocation['position_count']}")
    lines.append(f"Concentration limit per position: {concentration['limit_pct']}%")

    lines.append("")
    lines.append("POSITIONS (largest first):")
    for p in allocation["positions"]:
        line = f"- {p['symbol']}: {money(p['value'])} = {p['weight_pct']}%"
        if p["weight_pct"] > concentration["limit_pct"]:
            line += "  <- ABOVE LIMIT"
        lines.append(line)

    lines.append("")
    lines.append("ASSET CLASSES:")
    for a in allocation["asset_allocation"]:
        lines.append(f"- {a['asset_class']}: {a['weight_pct']}%")

    lines.append("")
    lines.append("SECTORS:")
    for s in sectors["sectors"]:
        lines.append(f"- {s['sector']}: {money(s['value'])} = {s['weight_pct']}%")

    top3_names = ", ".join(p["symbol"] for p in concentration["top3"])
    lines.append("")
    lines.append(f"TOP 3 POSITIONS: {top3_names} = {concentration['top3_share_pct']}% of total value")

    stress = sectors["stress_test"]
    lines.append("")
    lines.append("STRESS TEST (scenario, not a forecast):")
    lines.append(f"- If {stress['sector']} holdings fell {stress['drop_pct']}%: the portfolio would lose "
                 f"{money(stress['loss'])} = {stress['loss_pct']}% of total value")

    return allocation, "\n".join(lines)


# =====================================================
# Step 2: Ask one AI role
# =====================================================

llm = None


def get_model():
    global llm
    if llm is None:
        llm = get_llm()
    return llm


def to_text(content):
    """Model replies are usually a string; some models return a list of parts."""
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return (content or "").strip()


def ask_ai(role, system_prompt, user_text):
    """A role WITHOUT tools (Chair, Compliance): one AI call.
    Returns {"text", "tokens", "tools_called", "started_at", "ms"}."""
    started_at = datetime.now()
    start = time.perf_counter()

    with mlflow.start_span(name=role, span_type="AGENT") as span:   # one box per role in MLflow
        span.set_inputs({"input": user_text})
        reply = get_model().invoke([SystemMessage(system_prompt), HumanMessage(user_text)])
        text = to_text(reply.content)
        span.set_outputs({"text": text})

    if not text:
        raise InsightAgentError("EMPTY_OUTPUT", f"{role} returned an empty answer")

    usage = reply.usage_metadata or {}
    return {
        "text": text,
        "tokens": usage.get("total_tokens", 0),
        "tools_called": [],
        "started_at": started_at,
        "ms": int((time.perf_counter() - start) * 1000),
    }


def ask_agent(role, system_prompt, tools, user_text):
    """A role WITH tools (Analyst, Risk Officer): the AI decides which tools to call.
    Same pattern as the Copilot. Returns the same keys as ask_ai()."""
    started_at = datetime.now()
    start = time.perf_counter()

    with mlflow.start_span(name=role, span_type="AGENT") as span:
        span.set_inputs({"input": user_text})
        agent = create_agent(model=get_model(), tools=tools, system_prompt=system_prompt)
        state = agent.invoke({"messages": [{"role": "user", "content": user_text}]})
        messages = state["messages"]
        text = to_text(messages[-1].content)
        span.set_outputs({"text": text})

    if not text:
        raise InsightAgentError("EMPTY_OUTPUT", f"{role} returned an empty answer")

    tokens = 0
    tools_called = []
    for m in messages:
        usage = getattr(m, "usage_metadata", None) or {}
        tokens += usage.get("total_tokens", 0)
        for call in getattr(m, "tool_calls", None) or []:
            tools_called.append(call["name"])

    return {
        "text": text,
        "tokens": tokens,
        "tools_called": tools_called,
        "started_at": started_at,
        "ms": int((time.perf_counter() - start) * 1000),
    }


# =====================================================
# Step 3: Compliance check (code first, then AI)
# =====================================================

def check_with_code(memo, fact_sheet):
    """Simple exact checks. Returns a list of problems (empty = all good)."""
    issues = []

    # Every $ amount in the memo must appear in the fact sheet
    for amount in re.findall(r"\$[\d,]*\d", memo):     # "$63,100," -> "$63,100" (ends on a digit)
        if amount not in fact_sheet:
            issues.append(f"{amount} is not in the fact sheet")

    # Every % before the Recommendations must appear in the fact sheet
    # (target weights inside Recommendations are suggestions, so they are allowed)
    facts_part = memo.split("## Recommendations")[0]
    for pct in re.findall(r"[\d.]+%", facts_part):
        if pct not in fact_sheet:
            issues.append(f"{pct} is not in the fact sheet")

    # No exact trade sizes
    if re.search(r"\d+ (units|shares)", memo):
        issues.append("Gives a unit/share count - only target weights are allowed")

    # Disclaimer must be the last line
    if not memo.strip().endswith(DISCLAIMER):
        issues.append("The disclaimer is not the last line")

    return issues


def review_memo(memo, fact_sheet, name):
    """Code checks + AI compliance officer. Returns the verdict and timing."""
    code_issues = check_with_code(memo, fact_sheet)

    reply = ask_ai(name, COMPLIANCE_PROMPT, f"FACT SHEET:\n{fact_sheet}\n\nMEMO:\n{memo}")

    # The AI answers in JSON: {"approved": ..., "issues": [...], "note": "..."}
    text = reply["text"]
    try:
        verdict = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except ValueError:
        verdict = {"approved": False, "issues": ["Compliance reply could not be read"], "note": ""}

    issues = code_issues + verdict.get("issues", [])
    return {
        "approved": len(issues) == 0 and verdict.get("approved") is True,
        "issues": issues,
        "note": verdict.get("note", ""),
        "reply": reply,
    }


# =====================================================
# Step 4: The whole committee
# =====================================================

def run_committee(portfolio_id):
    setup_mlflow()
    start = time.perf_counter()
    try:
        result = committee_steps(portfolio_id)
    except InsightAgentError as e:
        e.mlflow_trace_id = mlflow.get_last_active_trace_id()
        raise
    except Exception as e:
        raise InsightAgentError(_error_type(e), str(e), mlflow.get_last_active_trace_id()) from e

    result["model_id"] = config.MODEL_ID
    result["prompt_version"] = COMMITTEE_PROMPT_VERSION
    result["latency_ms"] = int((time.perf_counter() - start) * 1000)
    result["mlflow_trace_id"] = mlflow.get_last_active_trace_id()
    return result


@mlflow.trace(name="ai_committee", span_type="AGENT")   # the whole committee = one MLflow trace
def committee_steps(portfolio_id):
    stages = []   # for Trace Explorer: (name, started_at, ms, status)

    # 1. Fact sheet (for the Chair and Compliance)
    started_at = datetime.now()
    start = time.perf_counter()
    portfolio, fact_sheet = build_fact_sheet(portfolio_id)
    stages.append(("FACT_SHEET", started_at, int((time.perf_counter() - start) * 1000), "SUCCESS"))

    # 2. Analyst investigates with its own tools
    task = f"Review portfolio_id {portfolio_id}."
    analyst = ask_agent("analyst", ANALYST_PROMPT, ANALYST_TOOLS, task)
    stages.append(("ANALYST", analyst["started_at"], analyst["ms"], "SUCCESS"))

    # 3. Risk Officer investigates with its own tools
    risk = ask_agent("risk_officer", RISK_PROMPT, RISK_TOOLS, task)
    stages.append(("RISK_OFFICER", risk["started_at"], risk["ms"], "SUCCESS"))

    # 4. Chair writes the memo from the fact sheet + both notes
    chair_input = (f"{fact_sheet}\n\n"
                   f"ANALYST NOTES:\n{analyst['text']}\n\n"
                   f"RISK OFFICER NOTES:\n{risk['text']}")
    draft = ask_ai("chair_draft", CHAIR_PROMPT, chair_input)
    stages.append(("CHAIR_DRAFT", draft["started_at"], draft["ms"], "SUCCESS"))
    memo = draft["text"]

    # 5. Compliance review
    review = review_memo(memo, fact_sheet, "compliance_review")
    status = "SUCCESS" if review["approved"] else "FAILED"
    stages.append(("COMPLIANCE_REVIEW", review["reply"]["started_at"], review["reply"]["ms"], status))
    reviews = [review]

    # 6. Sent back? The Chair fixes it once, then Compliance checks again
    calls = [analyst, risk, draft, review["reply"]]          # every AI call, to add up tokens
    if not review["approved"]:
        problems = "\n".join(f"- {issue}" for issue in review["issues"])
        fix_input = (f"{chair_input}\n\n"
                     f"COMPLIANCE SENT YOUR DRAFT BACK. Fix ONLY these problems "
                     f"and return the full corrected memo:\n{problems}\n\n"
                     f"YOUR DRAFT:\n{memo}")
        fixed = ask_ai("chair_revision", CHAIR_PROMPT, fix_input)
        stages.append(("CHAIR_REVISION", fixed["started_at"], fixed["ms"], "SUCCESS"))
        memo = fixed["text"]

        review = review_memo(memo, fact_sheet, "compliance_review_2")
        status = "SUCCESS" if review["approved"] else "FAILED"
        stages.append(("COMPLIANCE_REVIEW_2", review["reply"]["started_at"], review["reply"]["ms"], status))
        reviews.append(review)
        calls += [fixed, review["reply"]]

    return {
        "portfolio_id": portfolio_id,
        "portfolio_name": portfolio["portfolio_name"],
        "investment_style": portfolio["investment_style"],
        "fact_sheet": fact_sheet,
        "analyst": analyst["text"],
        "analyst_tools": analyst["tools_called"],
        "risk": risk["text"],
        "risk_tools": risk["tools_called"],
        "draft_memo": draft["text"],
        "memo": memo,
        "revised": len(reviews) == 2,
        "approved": review["approved"],
        "compliance": [
            {"approved": r["approved"], "issues": r["issues"], "note": r["note"]} for r in reviews
        ],
        "token_usage": sum(call["tokens"] for call in calls),
        "stages": stages,
    }
