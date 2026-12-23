"""NeMo Guardrails rails backed by Wauldo verification.

Thin glue: it calls the Wauldo SDK (the single source of verdict logic — we
do NOT re-implement any parsing here) and runs the result through the policy.
Two rails:

- ``wauldo_fact_check``       — verify an answer against its context.
- ``wauldo_verify_citations`` — check the answer is sufficiently cited.

The actions are async and use the async SDK client so they never block NeMo's
event loop, reuse a single client per registration, surface per-claim
evidence, and degrade deliberately (missing context / Wauldo outage) via
``RailConfig`` instead of crashing the generation.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Optional

from pydantic import ValidationError as ResponseValidationError
from wauldo.async_client import AsyncHttpClient
from wauldo.exceptions import ValidationError as RequestValidationError

from ._clients import WauldoClients, client_from_env, close_client
from ._otel import span
from .config import RailConfig
from .policy import PolicyThresholds, RailDecision, decide

logger = logging.getLogger("wauldo_nemo")

ALLOW = "allow"
ANNOTATE = "annotate"
REFUSE = "refuse"

_DECISION_TO_STR = {
    RailDecision.PASS: ALLOW,
    RailDecision.ANNOTATE: ANNOTATE,
    RailDecision.REFUSE: REFUSE,
}


_NOTE_WEAK = "(Note: parts of this answer are only weakly supported by the sources.)"
_NOTE_NO_CONTEXT = "(Note: this answer could not be checked against any source.)"
_NOTE_NO_CLAIMS = "(Note: nothing in this answer could be checked against the sources.)"
_NOTE_ERROR = "(Note: this answer could not be verified.)"
_NOTE_OFF_TOPIC = "(Note: this answer may not address your question.)"
_NOTE_UNDER_CITED = "(Note: parts of this answer are not backed by a cited source.)"


def _resolve_config(
    config: Optional[RailConfig], thresholds: Optional[PolicyThresholds]
) -> RailConfig:
    if config is not None and thresholds is not None:
        raise ValueError("pass either config or thresholds, not both: use RailConfig(thresholds=…)")
    return config or RailConfig(thresholds=thresholds or PolicyThresholds())


def _deadline(config: RailConfig) -> float:
    """Upper bound on the whole call. The SDK honours ``Retry-After``, so
    without it one 429 could hold a response for up to 30 s."""
    backoffs = config.retry_backoff * (2 ** (config.max_retries - 1) - 1)
    return float(config.timeout * config.max_retries + backoffs)


def _on_failure(
    exc: Exception, config: RailConfig, kind: str, request_id: str
) -> tuple[RailDecision, str]:
    """Pick the decision for a check that produced no verdict, and log it.

    An outage is not the caller's fault and follows ``on_error``. A request the
    API *rejects* (bad key, exhausted plan, oversized text…) will keep being
    rejected, and its content may be attacker-controlled, so it follows the
    stricter ``on_rejected``. Only the type and status are logged: exception
    messages can quote the response body, hence user content.
    """
    status = getattr(exc, "code", None)
    if not isinstance(status, int) or not 400 <= status <= 599:
        status = None
    cause = f"http_{status}" if status else type(exc).__name__
    if isinstance(exc, ResponseValidationError):
        # An answer came back but is unreadable: it may have been a block.
        decision, cause = max(config.on_error, RailDecision.ANNOTATE), "invalid_response"
    elif isinstance(exc, RequestValidationError) or (
        status is not None and status < 500 and status not in (408, 429)
    ):
        decision = config.on_rejected
        logger.error(
            "%s rejected (%s) [request_id=%s]: check the API key, plan and input size; "
            "applying on_rejected=%s",
            kind,
            cause,
            request_id,
            decision.name,
        )
        return decision, f"rejected:{cause}"
    else:
        decision = config.on_error
    logger.warning(
        "%s failed (%s) [request_id=%s]: applying %s", kind, cause, request_id, decision.name
    )
    return decision, f"error:{cause}"


def _claims_digest(claims: Any) -> list[dict[str, Any]]:
    """Surface per-claim evidence — the headline explainability that a plain
    pass/fail throws away."""
    out = []
    for c in claims or []:
        out.append(
            {
                "text": c.text,
                "verdict": c.verdict,
                "supported": c.supported,
                "evidence": c.evidence,
                "reason": c.reason,
            }
        )
    return out


def _degraded(decision: RailDecision, note: str) -> dict[str, Any]:
    """Verdict block for the cases where we couldn't actually verify
    (no context, or Wauldo errored). Honest: verdict is ``unverified``."""
    return {
        "decision": _DECISION_TO_STR[decision],
        "verdict": "unverified",
        "action": "review",
        "confidence": 0.0,
        "hallucination_rate": 0.0,
        "supported_claims": 0,
        "total_claims": 0,
        "claims": [],
        "relevance": None,
        "relevance_warning": None,
        "mode": None,
        "mode_warning": None,
        "note": note,
    }


def _chunks_to_str(chunks: Any) -> Optional[str]:
    """Coerce retrieved chunks to one string: text, a ``{"content" | "body" |
    "text": …}`` dict, an object with ``page_content`` (LangChain) / ``text``
    (LlamaIndex), or a sequence of those. Anything else is ignored rather than
    sent as a meaningless ``repr``."""
    if isinstance(chunks, str):
        # NeMo passes an unset variable as its literal name.
        return None if chunks.startswith("$") and chunks[1:].isidentifier() else chunks
    if isinstance(chunks, (list, tuple)):
        return "\n\n".join(filter(None, map(_chunks_to_str, chunks))) or None
    for key in ("content", "body", "page_content", "text"):
        value = chunks.get(key) if isinstance(chunks, dict) else getattr(chunks, key, None)
        if isinstance(value, str):
            return value
    return None


def _resolve_context(source_context: Any, context: Any) -> Optional[str]:
    """Explicit `source_context` wins; otherwise auto-read `relevant_chunks`
    from NeMo's injected context dict (zero-config for RAG bots)."""
    explicit = _chunks_to_str(source_context)
    if explicit and explicit.strip():
        return explicit
    if isinstance(context, dict):
        context = context.get("relevant_chunks")
    return _chunks_to_str(context)


def _resolve_query(query: Any, context: Any) -> Optional[str]:
    """Explicit `query` wins; otherwise auto-read the user's question from
    NeMo's injected context dict (`last_user_message` in Colang 1.0 flows,
    `user_message` when streaming) — zero-config relevance for chat bots."""
    candidates = [query]
    if isinstance(context, dict):
        candidates += [context.get("last_user_message"), context.get("user_message")]
    for candidate in candidates:
        text = _chunks_to_str(candidate) if isinstance(candidate, str) else None
        if text and text.strip():
            return text
    return None


def _relevance_digest(relevance: Any) -> Optional[dict[str, Any]]:
    """Flatten the SDK's `RelevanceResult` (score / verdict / rationale) so the
    payload stays a plain dict consumable from Colang."""
    if relevance is None:
        return None
    return {
        "score": relevance.score,
        "verdict": relevance.verdict,
        "rationale": relevance.rationale,
    }


def _log_decision(kind: str, payload: dict[str, Any]) -> None:
    """Emit one structured log per decision. ``extra={"wauldo": {...}}`` keeps
    it formatter-agnostic — plain logging, structlog, or a JSON formatter the
    caller already runs all pick it up. Fields quoting the conversation or the
    sources are dropped: logs must not become a copy of user content."""
    skip = {
        "claims",
        "uncited_sentences",
        "refuse_message",
        "annotation",
        "relevance",
        "mode_warning",
    }
    record = {k: v for k, v in payload.items() if k not in skip}
    record["relevance_score"] = (payload.get("relevance") or {}).get("score")
    logger.info(kind, extra={"wauldo": record})


def _finalize(
    payload: dict[str, Any],
    config: RailConfig,
    request_id: str,
    latency_ms: Optional[float],
    kind: str,
    annotation: str,
) -> dict[str, Any]:
    """Attach correlation fields and the user-facing ``annotation`` (set only
    when the decision is ``annotate``), apply shadow mode, and log — the single
    exit path for every rail return. Shadow never blocks the user (decision forced to
    ``allow``) but the real verdict stays in the payload + the log."""
    payload["request_id"] = request_id
    payload["latency_ms"] = latency_ms
    # What the rail decided, which shadow mode would otherwise hide.
    payload["original_decision"] = payload["decision"]
    shadowed = config.shadow and payload["decision"] != ALLOW
    if shadowed:
        payload["decision"] = ALLOW
        payload.pop("refuse_message", None)
    payload["shadowed"] = shadowed
    payload["annotation"] = annotation if payload["decision"] == ANNOTATE else None
    _log_decision(kind, payload)
    return payload


def _refuse_message(template: str, claims: list[dict[str, Any]], verdict: str) -> Optional[str]:
    """Render ``config.refuse_template`` from the first unsupported claim. A bad
    template must never crash the generation — on error we log and skip it."""
    failed = next((c for c in claims if not c.get("supported")), {})
    try:
        return template.format(
            first_failed_claim=failed.get("text", ""),
            evidence=failed.get("evidence") or "",
            verdict=verdict,
        )
    except (KeyError, IndexError, ValueError, AttributeError, TypeError) as exc:
        logger.warning("invalid refuse_template (%r): skipping refuse_message", exc)
        return None


async def wauldo_fact_check_action(
    bot_message: str,
    source_context: Any = None,
    query: Optional[str] = None,
    *,
    context: Any = None,
    client: Optional[AsyncHttpClient] = None,
    config: Optional[RailConfig] = None,
    thresholds: Optional[PolicyThresholds] = None,
) -> dict[str, Any]:
    """Verify ``bot_message`` against its context and return a rail verdict.

    ``source_context`` is the ground-truth to check against. If omitted, it is
    auto-read from NeMo's injected ``context`` dict (``relevant_chunks``) — so
    a RAG bot needs no extra wiring. NOTE: ``context`` is reserved by NeMo
    (it injects the conversation context dict), which is why the explicit
    argument is ``source_context``.

    ``query`` is the user's question, used by the server to compute a
    ``relevance`` block (decoupled from the factual verdict — a verified
    answer can still be off-topic). If omitted, it is auto-read from the
    context (``last_user_message``). Disable with
    ``RailConfig(relevance_mode=None)``.

    Returns a dict consumable from Colang with a ``decision`` of
    ``allow`` / ``annotate`` / ``refuse``, plus the per-claim ``claims``
    (each with ``evidence`` / ``reason``), ``relevance``
    (``score`` / ``verdict`` / ``rationale``, or ``None``) and ``annotation``,
    the sentence to append to the answer when the decision is ``annotate``.
    """
    config = _resolve_config(config, thresholds)
    request_id = uuid.uuid4().hex[:12]
    kind = "wauldo_fact_check"

    if not bot_message or not bot_message.strip():
        return _finalize(
            _degraded(RailDecision.PASS, "empty_message"), config, request_id, None, kind, ""
        )

    resolved = _resolve_context(source_context, context)
    # No ground-truth context → nothing to verify against.
    if not resolved or not resolved.strip():
        return _finalize(
            _degraded(config.on_missing_context, "no_context"),
            config,
            request_id,
            None,
            kind,
            _NOTE_NO_CONTEXT,
        )

    resolved_query = _resolve_query(query, context) if config.relevance_mode else None

    own_client = client is None
    client = client or client_from_env(config)
    t0 = time.perf_counter()
    with span("wauldo.fact_check") as sp:
        sp.set_attribute("wauldo.request_id", request_id)
        try:
            relevance_args = (
                {"query": resolved_query, "relevance_mode": config.relevance_mode}
                if resolved_query
                else {}
            )
            result = await asyncio.wait_for(
                client.fact_check(bot_message, resolved, mode=config.mode, **relevance_args),
                _deadline(config),
            )
        except Exception as exc:  # noqa: BLE001 — network / HTTP status / timeout / bad body
            latency_ms = round((time.perf_counter() - t0) * 1000, 1)
            failure, note = _on_failure(exc, config, kind, request_id)
            payload = _degraded(failure, note)
            sp.set_attribute("wauldo.decision", payload["decision"])
            sp.set_attribute("wauldo.note", note)
            return _finalize(payload, config, request_id, latency_ms, kind, _NOTE_ERROR)
        finally:
            if own_client:
                await close_client(client)

        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        decision = decide(result, config.thresholds)
        # Nothing to check is not weak support. Only where the server says
        # `review` and no threshold of the caller's asked for more.
        no_claims = (
            result.total_claims == 0
            and result.action == "review"
            and decision == RailDecision.ANNOTATE
            and config.thresholds.min_relevance_score <= 0.0
        )
        if no_claims:
            decision = config.on_no_claims
        claims = _claims_digest(result.claims)
        relevance = _relevance_digest(result.relevance)
        payload = {
            "decision": _DECISION_TO_STR[decision],
            "verdict": result.verdict,
            "action": result.action,
            "confidence": result.confidence,
            "hallucination_rate": result.hallucination_rate,
            "supported_claims": result.supported_claims,
            "total_claims": result.total_claims,
            "claims": claims,
            "relevance": relevance,
            "relevance_warning": result.relevance_warning,
            "mode": result.mode,
            # `mode` is what the server ran, not necessarily what was asked;
            # `mode_warning` states its limits.
            "mode_warning": result.mode_warning,
            "note": "no_claims" if no_claims else None,
        }
        if config.thresholds.min_relevance_score > 0.0 and relevance is None:
            # The floor is armed but no score was computed — `decide()` already
            # escalated to ANNOTATE; say WHY, so logs/traces can tell
            # "relevance disabled by config" from "score unavailable".
            payload["note"] = (
                "relevance_floor_set_but_disabled"
                if config.relevance_mode is None
                else "relevance_floor_set_but_unavailable"
            )
            sp.set_attribute("wauldo.relevance_gate_reason", payload["note"])
        if config.refuse_template and decision == RailDecision.REFUSE:
            payload["refuse_message"] = _refuse_message(
                config.refuse_template, claims, result.verdict
            )
        sp.set_attribute("wauldo.decision", payload["decision"])
        sp.set_attribute("wauldo.verdict", result.verdict)
        sp.set_attribute("wauldo.hallucination_rate", result.hallucination_rate)
        sp.set_attribute("wauldo.total_claims", result.total_claims)
        if relevance is not None:
            sp.set_attribute("wauldo.relevance_score", relevance["score"])
            sp.set_attribute("wauldo.relevance_verdict", relevance["verdict"])

    # Factually fine on its own → only the relevance gate can have flagged it.
    off_topic = (
        relevance is not None
        and result.action == ALLOW
        and result.confidence >= config.thresholds.min_confidence
    )
    annotation = _NOTE_OFF_TOPIC if off_topic else _NOTE_NO_CLAIMS if no_claims else _NOTE_WEAK
    return _finalize(payload, config, request_id, latency_ms, kind, annotation)


def _citation_payload(decision: RailDecision, note: str) -> dict[str, Any]:
    """Citation payload for the cases where nothing could be checked."""
    return {
        "decision": _DECISION_TO_STR[decision],
        "citation_ratio": 0.0,
        "has_sufficient_citations": False,
        "phantom_count": 0,
        "uncited_sentences": [],
        "note": note,
    }


async def wauldo_verify_citations_action(
    bot_message: str,
    sources: Optional[list[dict[str, Any]]] = None,
    *,
    client: Optional[AsyncHttpClient] = None,
    config: Optional[RailConfig] = None,
) -> dict[str, Any]:
    """Check ``bot_message`` is sufficiently cited (POST /v1/verify).

    ``decision`` is ``allow`` when citations meet ``min_citation_ratio``,
    otherwise ``config.on_insufficient_citations``. A citation of a source
    that does not exist (``phantom_count``) is never sufficient.
    """
    config = config or RailConfig()
    request_id = uuid.uuid4().hex[:12]
    kind = "wauldo_verify_citations"
    if not bot_message or not bot_message.strip():
        return _finalize(
            _citation_payload(RailDecision.PASS, "empty_message"),
            config,
            request_id,
            None,
            kind,
            "",
        )
    own_client = client is None
    client = client or client_from_env(config)
    t0 = time.perf_counter()
    with span("wauldo.verify_citations") as sp:
        sp.set_attribute("wauldo.request_id", request_id)
        try:
            result = await asyncio.wait_for(
                client.verify_citation(
                    bot_message, sources=sources, threshold=config.min_citation_ratio
                ),
                _deadline(config),
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = round((time.perf_counter() - t0) * 1000, 1)
            failure, note = _on_failure(exc, config, kind, request_id)
            sp.set_attribute("wauldo.decision", _DECISION_TO_STR[failure])
            sp.set_attribute("wauldo.note", note)
            return _finalize(
                _citation_payload(failure, note), config, request_id, latency_ms, kind, _NOTE_ERROR
            )
        finally:
            if own_client:
                await close_client(client)

        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        decision = (
            RailDecision.PASS
            if result.has_sufficient_citations and not result.phantom_count
            else config.on_insufficient_citations
        )
        payload = {
            "decision": _DECISION_TO_STR[decision],
            "citation_ratio": result.citation_ratio,
            "has_sufficient_citations": result.has_sufficient_citations,
            "phantom_count": result.phantom_count or 0,
            "uncited_sentences": result.uncited_sentences,
            "note": None,
        }
        sp.set_attribute("wauldo.decision", payload["decision"])
        sp.set_attribute("wauldo.citation_ratio", result.citation_ratio)

    return _finalize(payload, config, request_id, latency_ms, kind, _NOTE_UNDER_CITED)


def _action_result(payload: dict[str, Any]) -> Any:
    """Wrap a rail payload in NeMo's ``ActionResult`` so the verdict is both the
    action's return value (``$result``) AND written into the conversation
    context — downstream rails / ``$history`` / a UI can read ``$wauldo_evidence``.
    Falls back to the plain dict if NeMo isn't importable (keeps tests dep-free)."""
    try:
        from nemoguardrails.actions.actions import ActionResult
    except Exception:  # noqa: BLE001
        return payload
    evidence = [
        c["evidence"]
        for c in payload.get("claims", [])
        if not c.get("supported") and c.get("evidence")
    ]
    return ActionResult(
        return_value=payload,
        context_updates={
            "wauldo_decision": payload["decision"],
            "wauldo_verdict": payload.get("verdict"),
            "wauldo_evidence": evidence,
            "wauldo_relevance": payload.get("relevance"),
            "wauldo_request_id": payload.get("request_id"),
        },
    )


def _to_nemo(payload: dict[str, Any], injected: dict[str, Any]) -> Any:
    """Return what the calling NeMo path expects.

    When streaming, NeMo runs the action itself instead of the Colang flow
    (recognisable by the ``model_name`` it injects) and only accepts a
    ``RailOutcome``."""
    if "model_name" not in injected:
        return _action_result(payload)
    from nemoguardrails.actions.rail_outcome import RailOutcome

    make = RailOutcome.block if payload["decision"] == REFUSE else RailOutcome.allow
    return make(reason=payload.get("verdict"), metadata=payload)


def _registered_kb(rails: Any) -> Any:
    """The knowledge base NeMo injects in flows but not when streaming.
    ``Guardrails`` wraps the ``LLMRails`` that holds it."""
    runtime = getattr(getattr(rails, "rails_engine", rails), "runtime", None)
    return getattr(runtime, "registered_action_params", {}).get("kb")


async def _search_kb(kb: Any, question: Optional[str]) -> Any:
    """Fetch the knowledge-base chunks NeMo put in the prompt. Without dialog
    flows it never publishes them as ``$relevant_chunks``, so repeat its search."""
    if kb is None or not question:
        return None
    try:
        return await kb.search_relevant_chunks(question)
    except Exception as exc:  # noqa: BLE001 — falls back to on_missing_context
        logger.warning("knowledge base lookup failed (%s)", type(exc).__name__)
        return None


def register(
    rails: Any,
    *,
    config: Optional[RailConfig] = None,
    thresholds: Optional[PolicyThresholds] = None,
    fact_check: bool = True,
    verify_citations: bool = False,
) -> None:
    """Register the Wauldo rails on an ``LLMRails`` / ``Guardrails`` instance.

    Pass a `RailConfig` for full control, or just `thresholds` for the common
    case. This only makes the actions available: your Colang config must also
    declare the flows that call them (see ``examples/config``).

    Raises ``ValueError`` if ``WAULDO_API_KEY`` is missing.
    """
    config = _resolve_config(config, thresholds)
    clients = WauldoClients(config)

    if fact_check:
        # `context` and `kb` are injected by NeMo; `source_context` lets a flow
        # pass the ground-truth explicitly. `**injected` absorbs the extra
        # arguments NeMo adds when streaming.
        async def _fact_check(
            bot_message: str = "",
            source_context: Any = None,
            query: Optional[str] = None,
            context: Any = None,
            kb: Any = None,
            **injected: Any,
        ) -> Any:
            if not (_resolve_context(source_context, context) or "").strip():
                kb = kb or _registered_kb(rails)
                source_context = await _search_kb(kb, _resolve_query(query, context))
            payload = await wauldo_fact_check_action(
                bot_message,
                source_context,
                query,
                context=context,
                client=clients.get(),
                config=config,
            )
            return _to_nemo(payload, injected)

        rails.register_action(_fact_check, name="wauldo_fact_check")

    if verify_citations:

        async def _verify_citations(
            bot_message: str = "",
            sources: Optional[list[dict[str, Any]]] = None,
            **injected: Any,
        ) -> Any:
            payload = await wauldo_verify_citations_action(
                bot_message, sources, client=clients.get(), config=config
            )
            return _to_nemo(payload, injected)

        rails.register_action(_verify_citations, name="wauldo_verify_citations")
