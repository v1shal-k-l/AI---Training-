"""
The insight agent: LLM + tools, traced in MLflow.

    result = run_insight_agent(portfolio_id)
    result["summary"], result["token_usage"], result["mlflow_trace_id"], ...

On failure it raises InsightAgentError with .error_type and .mlflow_trace_id,
so the caller can still save a FAILED run that links to the MLflow trace.
"""

import logging
import threading
import time
from datetime import datetime

import mlflow
import mlflow.langchain
import openai
from langchain.agents import create_agent
from mlflow.entities import SpanType

from ai import config
from ai.llm import get_llm
from ai.prompts import (
    ASSISTANT_PROMPT, ASSISTANT_PROMPT_VERSION, PROMPT_VERSION, SYSTEM_PROMPT, user_message,
)
from ai.tools import ALL_TOOLS

logger = logging.getLogger(__name__)
_setup_lock = threading.Lock()
_agent = None
_mlflow_ready = False


class InsightAgentError(Exception):
    def __init__(self, error_type: str, message: str, mlflow_trace_id: str | None = None):
        super().__init__(message)
        self.error_type = error_type
        self.mlflow_trace_id = mlflow_trace_id


def setup_mlflow() -> None:
    """Point MLflow at the tracking store and turn on LangChain auto-tracing (LLM + tool spans).
    Must run BEFORE any traced function starts, or the root span goes to the default store."""
    global _mlflow_ready
    with _setup_lock:
        if _mlflow_ready:
            return
        try:
            mlflow.set_tracking_uri(config.MLFLOW_TRACKING_URI)
            mlflow.set_experiment(config.MLFLOW_EXPERIMENT)
            mlflow.langchain.autolog()
        except Exception as exc:   # tracing must never take the API down
            logger.warning("MLflow setup failed, continuing without tracing: %s", exc)
        _mlflow_ready = True


def _get_agent():
    global _agent
    with _setup_lock:
        if _agent is None:
            _agent = create_agent(model=get_llm(), tools=ALL_TOOLS, system_prompt=SYSTEM_PROMPT)
    return _agent


def _error_type(exc: Exception) -> str:
    if isinstance(exc, openai.APITimeoutError):
        return "TIMEOUT"
    if isinstance(exc, openai.RateLimitError):
        return "RATE_LIMIT"
    if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return "AUTH_ERROR"
    if isinstance(exc, openai.APIError):
        return "MODEL_API_ERROR"
    return "AGENT_ERROR"


@mlflow.trace(name="insight_agent", span_type="AGENT")
def _traced_run(portfolio_id: int) -> dict:
    mlflow.update_current_trace(tags={
        "portfolio_id": str(portfolio_id),
        "model_id": config.MODEL_ID,
        "prompt_version": PROMPT_VERSION,
        "source": "wam-backend",
    })

    state = _get_agent().invoke({"messages": [{"role": "user", "content": user_message(portfolio_id)}]})
    messages = state["messages"]

    summary = messages[-1].content if messages else ""
    if isinstance(summary, list):  # some providers return content parts
        summary = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in summary)
    summary = summary.strip()
    if not summary:
        raise InsightAgentError("EMPTY_OUTPUT", "Model returned an empty summary")

    tokens = sum((getattr(m, "usage_metadata", None) or {}).get("total_tokens", 0) for m in messages)
    tools_called = [tc["name"] for m in messages for tc in (getattr(m, "tool_calls", None) or [])]

    return {"summary": summary, "token_usage": tokens, "tools_called": tools_called}


def run_insight_agent(portfolio_id: int) -> dict:
    setup_mlflow()
    start = time.perf_counter()
    try:
        result = _traced_run(portfolio_id)
    except Exception as exc:
        trace_id = mlflow.get_last_active_trace_id()
        if isinstance(exc, InsightAgentError):
            exc.mlflow_trace_id = trace_id
            raise
        raise InsightAgentError(_error_type(exc), str(exc), trace_id) from exc

    return {
        **result,
        "model_id": config.MODEL_ID,
        "prompt_version": PROMPT_VERSION,
        "latency_ms": int((time.perf_counter() - start) * 1000),
        "mlflow_trace_id": mlflow.get_last_active_trace_id(),
    }


# =====================================================
# Question-answering mode (any question; used by the evaluation)
# =====================================================

_qa_agent = None


def _get_qa_agent():
    global _qa_agent
    with _setup_lock:
        if _qa_agent is None:
            _qa_agent = create_agent(model=get_llm(), tools=ALL_TOOLS, system_prompt=ASSISTANT_PROMPT)
    return _qa_agent


def answer_question(question: str) -> str:
    """Answer one free-text question. Returns the answer text; the trace holds tools + tokens."""
    setup_mlflow()   # before the trace starts
    return _traced_answer(question)


@mlflow.trace(name="qa_agent", span_type="AGENT")
def _traced_answer(question: str) -> str:
    mlflow.update_current_trace(tags={
        "model_id": config.MODEL_ID,
        "prompt_version": ASSISTANT_PROMPT_VERSION,
        "source": "wam-backend",
    })
    state = _get_qa_agent().invoke({"messages": [{"role": "user", "content": question}]})
    content = state["messages"][-1].content
    if isinstance(content, list):
        content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return content.strip()


# =====================================================
# Copilot (Ask AI panel) - same read-only QA agent, returns run details for ai_runs
# =====================================================

COPILOT_HISTORY_TURNS = 6   # how many earlier messages the agent sees (keeps tokens small)


def run_copilot(question: str, portfolio_id: int | None = None, history: list[dict] | None = None) -> dict:
    """Answer one Copilot question.
    history: earlier chat as [{"role": "user"|"assistant", "content": "..."}], oldest first.
    On failure raises InsightAgentError (.error_type, .mlflow_trace_id)."""
    setup_mlflow()
    start = time.perf_counter()
    try:
        result = _traced_copilot(question, portfolio_id, (history or [])[-COPILOT_HISTORY_TURNS:])
    except Exception as exc:
        trace_id = mlflow.get_last_active_trace_id()
        if isinstance(exc, InsightAgentError):
            exc.mlflow_trace_id = trace_id
            raise
        raise InsightAgentError(_error_type(exc), str(exc), trace_id) from exc

    return {
        **result,
        "model_id": config.MODEL_ID,
        "prompt_version": ASSISTANT_PROMPT_VERSION,
        "latency_ms": int((time.perf_counter() - start) * 1000),
        "mlflow_trace_id": mlflow.get_last_active_trace_id(),
    }


@mlflow.trace(name="copilot", span_type="AGENT")
def _traced_copilot(question: str, portfolio_id: int | None, history: list[dict]) -> dict:
    mlflow.update_current_trace(tags={
        "model_id": config.MODEL_ID,
        "prompt_version": ASSISTANT_PROMPT_VERSION,
        "source": "wam-copilot",
        "history_turns": str(len(history)),
        **({"portfolio_id": str(portfolio_id)} if portfolio_id else {}),
    })
    # On a portfolio's page, tell the agent which one "my portfolio" means
    content = question if portfolio_id is None else f"(I am looking at portfolio_id {portfolio_id}.) {question}"

    # Memory: earlier turns go first, so the agent can follow up ("compare those two").
    # The system prompt (read-only rules) still comes before all of them.
    conversation = [{"role": t["role"], "content": t["content"]} for t in history]
    conversation.append({"role": "user", "content": content})

    state = _get_qa_agent().invoke({"messages": conversation})
    messages = state["messages"][len(history):]   # only this turn's messages (for tokens + tools)

    answer = messages[-1].content if messages else ""
    if isinstance(answer, list):
        answer = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in answer)
    answer = answer.strip()
    if not answer:
        raise InsightAgentError("EMPTY_OUTPUT", "Model returned an empty answer")

    tokens = sum((getattr(m, "usage_metadata", None) or {}).get("total_tokens", 0) for m in messages)
    tools_called = [tc["name"] for m in messages for tc in (getattr(m, "tool_calls", None) or [])]
    return {"answer": answer, "token_usage": tokens, "tools_called": tools_called}


# =====================================================
# Agent steps for Trace Explorer - read from MLflow (single source of truth)
# =====================================================

def _preview(value, limit: int = 300) -> str:
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def mlflow_steps(mlflow_trace_id: str | None) -> list[dict]:
    """The agent's model calls and tool calls from its MLflow trace, oldest first.
    [] for runs without a trace (seeded runs) or if MLflow can't be read."""
    if not mlflow_trace_id:
        return []
    setup_mlflow()
    try:
        trace = mlflow.get_trace(mlflow_trace_id)
    except Exception as exc:
        logger.warning("Could not read MLflow trace %s: %s", mlflow_trace_id, exc)
        return []
    if trace is None:
        return []

    steps, llm_calls = [], 0
    for span in sorted(trace.data.spans, key=lambda s: s.start_time_ns):
        if span.span_type in (SpanType.CHAT_MODEL, SpanType.LLM):
            llm_calls += 1
            name, kind = f"LLM_CALL_{llm_calls}", "llm"
        elif span.span_type == SpanType.TOOL:
            name, kind = f"TOOL: {span.name}", "tool"
        else:
            continue    # skip LangGraph's internal wrapper spans
        end_ns = span.end_time_ns or span.start_time_ns
        steps.append({
            "span_name": name,
            "type": kind,
            "started_at": datetime.fromtimestamp(span.start_time_ns / 1e9),
            "duration_ms": int((end_ns - span.start_time_ns) / 1e6),
            "status": "FAILED" if "ERROR" in str(getattr(span.status, "status_code", "")) else "SUCCESS",
            "input": _preview(span.inputs) if kind == "tool" else None,
            "output": _preview(span.outputs) if kind == "tool" else None,
        })
    return steps


_experiment_id = None


def mlflow_trace_url(mlflow_trace_id: str | None) -> str | None:
    """Link that opens this trace in the MLflow UI, or None (old runs have no trace)."""
    global _experiment_id
    if not mlflow_trace_id:
        return None
    if _experiment_id is None:
        setup_mlflow()
        try:
            exp = mlflow.get_experiment_by_name(config.MLFLOW_EXPERIMENT)
            _experiment_id = exp.experiment_id if exp else None
        except Exception as exc:
            logger.warning("Could not look up MLflow experiment: %s", exc)
        if _experiment_id is None:
            return None
    return (f"{config.MLFLOW_UI_URL}/#/experiments/{_experiment_id}/traces"
            f"?selectedEvaluationId={mlflow_trace_id}&traceId={mlflow_trace_id}")


def tag_trace(mlflow_trace_id: str | None, **tags) -> None:
    """Add tags after the run, e.g. tag_trace(tid, run_id=42) once ai_runs has the row."""
    if not mlflow_trace_id:
        return
    setup_mlflow()
    try:
        for key, value in tags.items():
            mlflow.set_trace_tag(mlflow_trace_id, key, str(value))
    except Exception as exc:   # a missing tag must never fail the request
        logger.warning("Could not tag MLflow trace %s: %s", mlflow_trace_id, exc)
