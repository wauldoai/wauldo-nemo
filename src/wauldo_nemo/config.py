"""Operational configuration for the rails — separate from the verdict
mapping (`policy.PolicyThresholds`), which only decides how a *successful*
fact-check maps to a decision.

`RailConfig` covers the operational concerns a production guardrail must
answer explicitly:

- **What if there's no ground-truth context?** You can't fact-check against
  nothing. Default: annotate ("unverified"), never crash.
- **What if Wauldo is unreachable?** A guardrail must fail *deliberately*.
  Default: fail-open, so a verification outage doesn't take the whole bot
  down. The unverified answer is delivered as is; only the payload `note` and a
  log line tell. Use `ANNOTATE` to warn the user, `REFUSE` to fail closed.
- **What if Wauldo rejects the request?** (bad key, exhausted plan, oversized
  text.) Retrying won't help and the cause may be hostile input. Default: refuse.
- **Timeout** on the verification round-trip.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from .policy import PolicyThresholds, RailDecision, check_decision, check_ratio

_MODES = ("lexical", "hybrid", "semantic")


@dataclass(frozen=True)
class RailConfig:
    """Operational config for the Wauldo rails."""

    thresholds: PolicyThresholds = field(default_factory=PolicyThresholds)
    mode: str = "lexical"

    #: Relevance computation mode sent along with the query (``"fast"`` =
    #: server-side embedding cosine, sub-ms, no LLM cost). Relevance is only
    #: computed when a query is available (explicit argument or auto-read from
    #: NeMo's ``$last_user_message``). Set to ``None`` to disable relevance
    #: entirely — no query is sent and the response carries ``relevance: None``.
    relevance_mode: Optional[str] = "fast"

    #: No context to verify against → can't fact-check. Default: annotate.
    on_missing_context: RailDecision = RailDecision.ANNOTATE

    #: The answer states nothing that can be checked: a greeting, an "I don't
    #: know", but also a very short answer ("€99.") or code. Default: annotate,
    #: like the server's own ``review``. PASS drops the note from small talk and
    #: lets those short answers through unflagged.
    on_no_claims: RailDecision = RailDecision.ANNOTATE

    #: Wauldo unreachable / errored. Default fail-open (PASS) so a
    #: verification outage doesn't break the bot; REFUSE = fail-closed.
    on_error: RailDecision = RailDecision.PASS

    #: Wauldo answered with a client error (HTTP 4xx other than 408/429, or a
    #: request the SDK refuses to send). Permanent until someone acts, and
    #: possibly triggered on purpose, so it is stricter than ``on_error``.
    on_rejected: RailDecision = RailDecision.REFUSE

    #: Hard timeout (seconds) on a SINGLE verification attempt.
    timeout: float = 8.0

    #: Number of verification attempts before giving up and applying
    #: ``on_error``. Default 1 (single attempt, fail fast) — a guardrail sits
    #: in the response hot path, so retrying a down/slow Wauldo with backoff
    #: would add that backoff to *every* response before fail-open/closed
    #: kicks in. Raise it only if you'd rather wait than degrade. With the
    #: default, ``timeout`` is the real upper bound on added latency.
    max_retries: int = 1

    #: Backoff base (seconds) between attempts when ``max_retries`` > 1.
    retry_backoff: float = 0.5

    #: Citation rail: minimum ratio of cited sentences before a response is
    #: flagged as under-cited.
    min_citation_ratio: float = 0.5

    #: Citation rail: what to do when citations are insufficient.
    on_insufficient_citations: RailDecision = RailDecision.ANNOTATE

    #: Shadow / audit mode. When True, the rail still calls Wauldo and the real
    #: verdict rides in the returned payload (``verdict`` / ``hallucination_rate``
    #: / ``claims``) and the structured log — but the ``decision`` is forced to
    #: ``allow`` so the bot is NEVER blocked. Run it on real traffic to measure
    #: the rail before enforcing. The payload also carries ``shadowed: True``.
    shadow: bool = False

    #: Optional refuse-message template. When set, the fact-check action builds a
    #: ``refuse_message`` field from the failed claims, so a Colang flow can do
    #: ``bot $result.refuse_message`` instead of a static line. Placeholders:
    #: ``{first_failed_claim}`` / ``{evidence}`` / ``{verdict}``. Default None →
    #: behaviour unchanged.
    refuse_template: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.thresholds, PolicyThresholds):
            raise ValueError(f"thresholds must be a PolicyThresholds, got {self.thresholds!r}")
        if self.mode not in _MODES:
            raise ValueError(f"mode must be one of {_MODES}, got {self.mode!r}")
        for name in (
            "on_missing_context",
            "on_no_claims",
            "on_error",
            "on_rejected",
            "on_insufficient_citations",
        ):
            check_decision(name, getattr(self, name))
        check_ratio("min_citation_ratio", self.min_citation_ratio)
        if not _is_finite(self.timeout) or self.timeout <= 0:
            raise ValueError(f"timeout must be a positive number of seconds, got {self.timeout!r}")
        if not isinstance(self.max_retries, int) or self.max_retries < 1:
            raise ValueError(f"max_retries counts attempts, minimum 1, got {self.max_retries!r}")
        if not _is_finite(self.retry_backoff) or self.retry_backoff < 0:
            raise ValueError(f"retry_backoff must be >= 0, got {self.retry_backoff!r}")


def _is_finite(value: object) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value)
