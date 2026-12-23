# Changelog

All notable changes to wauldo-nemo.

## [0.5.0] - Unreleased

Makes the rail dependable in the real NeMo Guardrails runtime. **Update your
`rails.co` when upgrading** (see the first two fixes).

### Fixed
- **Annotating erased the answer.** The example flow used `bot inform ...`, which
  replaces the message, so users received only the note. The flow now appends
  `$result.annotation` to `$bot_message`.
- **The literal text `$relevant_chunks` was sent as the source** when the variable
  was unset. It now counts as missing context, and the example flow no longer
  passes it.
- **The rail stopped blocking when used from several event loops** (threads,
  `asyncio.run()` per request): the shared HTTP session failed and `on_error=PASS`
  let every answer through. There is now one client per event loop.
- **Streaming**: the actions rejected the arguments NeMo passes, so streamed
  answers ended in an error.
- **Knowledge base**: without dialog flows NeMo does not publish the chunks of the
  `kb/` folder, and answers went unchecked. The rail now looks them up.
- `timeout` below 1 second disabled the timeout. With retries, `Retry-After` could
  exceed any bound; the whole call now has a deadline.
- `bot $result.refuse_message` looped, as the refusal was itself checked.
- NaN scores passed every threshold, and citations of sources that do not exist
  passed the citation rail.
- Logs could contain claims, evidence or API response bodies.

### Added
- `RailConfig.on_rejected`, and `rejected:http_<status>` / `error:http_<status>`
  notes.
- `RailConfig.on_no_claims`, a `no_claims` note, and its own annotation when an
  answer states nothing to check (a greeting, "I don't know").
- `examples/quickstart.ipynb`, a notebook that needs no generation LLM.
- `annotation`, `original_decision`, `mode` and `mode_warning` in the payload.
- `examples/config/config.py`, which makes `nemoguardrails chat` and `server` work,
  and a Colang 2.x example.
- Tests of the examples through the real runtime, and `benchmarks/verdicts.py`.

### Changed
- **HTTP 4xx responses other than 408 and 429 are refused by default**
  (`on_rejected`). They used to follow `on_error`, so a wrong key silently disabled
  verification.
- **`register()` raises `ValueError` without a usable `WAULDO_API_KEY`** or with a
  malformed `WAULDO_BASE_URL`, and when given both `config` and `thresholds`.
- `RailConfig` and `PolicyThresholds` reject invalid values.
- A verdict that cannot be parsed is at least annotated.
- Requires Python 3.10+, `wauldo>=0.25.1` and, for the `nemo` extra,
  `nemoguardrails>=0.24.1,<0.27`.

## [0.4.0] - 2026-06-11

Relevance gating — catch off-topic-but-true answers. No breaking changes;
relevance is informational by default and the gate is opt-in.

### Added
- **Relevance in the payload**: the fact-check rail sends the user's question
  (auto-read from NeMo's `$last_user_message`, or explicit `query=`) and the
  payload carries a `relevance` block (`score` / `verdict` / `rationale`),
  decoupled from the factual verdict. `$wauldo_relevance` joins the context
  updates for downstream rails.
- **`PolicyThresholds.min_relevance_score`** (+ `on_low_relevance`): opt-in
  relevance floor. Escalate-only — it can annotate or refuse an
  off-topic-but-true answer, never soften a factual block. If the floor is set
  but relevance couldn't be computed, the response is annotated (the gate is
  never silently skipped).
- **`RailConfig.relevance_mode`** (default `"fast"`, server-side embedding
  cosine, no LLM cost): set to `None` to disable relevance entirely.

### Changed
- Requires `wauldo>=0.20.0` (adds `query` / `relevance_mode` on `fact_check`).

## [0.3.0] - 2026-06-09

Production observability + Ops-rollout features. No breaking changes; all new
fields default to the previous behaviour.

### Added
- **Shadow / audit mode** (`RailConfig.shadow`): call Wauldo and log the verdict
  but never block — `decision` is forced to `allow` while the real verdict stays
  in the payload (`shadowed: True`). Roll out on real traffic before enforcing.
- **Structured logging**: every decision emits one `logging` line with
  `extra={"wauldo": {...}}` (request_id, decision, verdict, hallucination_rate,
  latency_ms, shadowed, note) — formatter-agnostic, no forced JSON.
- **`request_id` + `latency_ms`** in every returned payload, to correlate a NeMo
  turn with its Wauldo log line.
- **OpenTelemetry** (optional `[otel]` extra): the verify call becomes a
  `wauldo.fact_check` span with verdict attributes. No-op when not installed.
- **Evidence in context**: the registered rail returns a NeMo `ActionResult`, so
  downstream rails / `$history` / UIs can read `$wauldo_evidence`,
  `$wauldo_verdict`, `$wauldo_decision`, `$wauldo_request_id`.
- **`RailConfig.refuse_template`**: optional refusal message rendered from the
  failed claim (`{first_failed_claim}` / `{evidence}` / `{verdict}`).
- `benchmarks/overhead.py`: measures the adapter's local overhead (~0.06 ms p50).

### Changed
- CI now runs `mypy --strict` (with `ruff`) and the package is fully typed under
  strict mode.

## [0.2.1] - 2026-06-08

### Fixed
- **Broken fresh install**: the dependency was `wauldo[async]`, but that extra
  does not exist on the SDK (it never pulled aiohttp). A clean
  `pip install wauldo-nemo` therefore shipped without aiohttp and the async
  rails `ImportError`ed on the first real call. Now depends on `aiohttp>=3.9`
  directly.

## [0.2.0] - 2026-06-07

### Fixed
- **No-context crash**: with `wauldo>=0.19.1` (where `source_context` is required),
  the rail raised `ValueError` whenever the context was empty (e.g. NeMo
  `$relevant_chunks` unset). It now returns `decision="annotate"` /
  `note="no_context"` via `RailConfig.on_missing_context`, never crashing.
- **Event-loop blocking**: the action used the *sync* SDK client inside an async
  action, blocking NeMo's loop for the whole round-trip. Now uses the **async**
  client (`AsyncHttpClient`), and reuses a single client per `register()`.

### Added
- **Fail-fast retries** (`RailConfig.max_retries`, default `1`): the rail sits in
  the response hot path, so the SDK's default 3-retry backoff would add ~3s to
  *every* response during a Wauldo outage before `on_error` fired. The default is
  now a single attempt — `timeout` is the real upper bound on added latency.
  Outage-added latency measured 3.15s → 0.01s. Raise `max_retries` to trade
  latency for resilience.
- **Failure policy** (`RailConfig.on_error`): fail-open (default, flag and pass) or
  fail-closed (`RailDecision.REFUSE`) when Wauldo is unreachable.
- **Per-claim evidence**: the fact-check action now returns `claims[]` (each with
  `verdict` / `evidence` / `reason`), not just counts.
- **Citation rail** `wauldo_verify_citations` (`POST /v1/verify`) — flags
  under-cited answers. Enable with `register(rails, verify_citations=True)`.
- `RailConfig` — operational config (mode, missing-context, fail-open/closed,
  timeout, citation thresholds). `register(..., config=...)`; `thresholds=` still
  accepted for the common case.

### Changed
- Dependency bumped to `wauldo[async]>=0.19.1` (pulls aiohttp).
- `register()` now takes `config` / `verify_citations`; the action signatures take
  `config` (the `thresholds=` shortcut still works).

## [0.1.0] - 2026-06-07

### Added
- `wauldo_fact_check_action` — async NeMo Guardrails action that verifies a bot
  message against its retrieved context via `wauldo.HttpClient.fact_check()` and
  returns a rail decision (`allow` / `annotate` / `refuse`).
- `register(rails, thresholds=...)` — wire the action onto an `LLMRails` instance
  under the name `wauldo_fact_check`.
- `policy.decide()` + `PolicyThresholds` — framework-agnostic mapping from a
  fact-check result to a `RailDecision`. Honesty invariant: thresholds only
  escalate the server's verdict, never downgrade it.
- Runnable example output rail under `examples/config/` (`config.yml` + `rails.co`).

> Requires `wauldo>=0.19` (first SDK version exposing `HttpClient.fact_check`).
