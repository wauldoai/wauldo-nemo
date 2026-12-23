# wauldo-nemo

[![PyPI](https://img.shields.io/pypi/v/wauldo-nemo.svg)](https://pypi.org/project/wauldo-nemo/)
[![Python](https://img.shields.io/pypi/pyversions/wauldo-nemo.svg)](https://pypi.org/project/wauldo-nemo/)
[![CI](https://github.com/wauldoai/wauldo-nemo/actions/workflows/publish.yml/badge.svg)](https://github.com/wauldoai/wauldo-nemo/actions/workflows/publish.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/wauldoai/wauldo-nemo/blob/main/LICENSE)

Check your RAG bot's answers against their sources, claim by claim, before the
user reads them. `wauldo-nemo` adds [Wauldo](https://wauldo.com) verification to
[NVIDIA NeMo Guardrails](https://github.com/NVIDIA-NeMo/Guardrails) as an
**output rail**: answers the sources contradict or do not back are refused,
weakly supported ones get a note, and you see the evidence behind each verdict.

```
source   Our return policy: 14 days.
answer   Yes, returns are accepted within 60 days.
verdict  refuse (numerical_mismatch)
```

*Independent open-source project by Wauldo. Not affiliated with, sponsored or
endorsed by NVIDIA. NVIDIA and NeMo are trademarks of NVIDIA Corporation.*

## Try it in two minutes

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/wauldoai/wauldo-nemo/blob/main/examples/quickstart.ipynb)
Runs in the browser, or follow along here.

You need Python 3.10 to 3.13 and a Wauldo API key
([create one](https://wauldo.com/studio/keys), [plans and limits](https://wauldo.com/pricing)).
No other LLM key is needed for this step.

```bash
pip install 'wauldo-nemo[nemo]'
export WAULDO_API_KEY=wld_live_...
```

```python
import asyncio

from wauldo_nemo import wauldo_fact_check_action

result = asyncio.run(
    wauldo_fact_check_action(
        bot_message="Yes, returns are accepted within 60 days.",
        source_context="Our return policy: 14 days.",
    )
)
print(result["decision"], result["claims"])
```

The decision is `refuse`, and the claim carries `reason: numerical_mismatch`
with the source sentence as `evidence`.

## Add it to your bot

A NeMo Guardrails app is a folder. You need three files, all available ready to
copy in [`examples/config`](https://github.com/wauldoai/wauldo-nemo/tree/main/examples/config).

**`config/config.yml`** declares your generation model and turns the rail on:

```yaml
models:
  - type: main
    engine: openai
    model: gpt-4o-mini

rails:
  output:
    flows:
      - wauldo verify output
```

**`config/config.py`** registers the action. NeMo runs it automatically,
including from `nemoguardrails chat` and `nemoguardrails server`:

```python
from wauldo_nemo import RailConfig, RailDecision, register


def init(app):
    register(app, config=RailConfig(on_error=RailDecision.ANNOTATE))
```

**`config/rails.co`** decides what the user sees:

```colang
define flow wauldo verify output
  $result = execute wauldo_fact_check(bot_message=$bot_message)

  if $result.decision == "refuse"
    bot refuse unsupported answer
    stop

  if $result.decision == "annotate"
    $bot_message = $bot_message + "\n\n" + $result.annotation

define bot refuse unsupported answer
  "I can't confirm that from the provided sources, so I'd rather not answer."
```

Then, with `OPENAI_API_KEY` set:

```python
from nemoguardrails import Guardrails, RailsConfig

rails = Guardrails(RailsConfig.from_path("config"), use_iorails=False)
response = rails.generate(
    messages=[
        {"role": "context", "content": {"relevant_chunks": "Our return policy: 14 days."}},
        {"role": "user", "content": "Can I return this after 60 days?"},
    ]
)
print(response["content"])
```

`use_iorails=False` selects the engine that runs Colang flows. `LLMRails(config)`
works too, but NeMo deprecated it in 0.25.

Using Colang 2.x? Start from
[`examples/config_colang2`](https://github.com/wauldoai/wauldo-nemo/tree/main/examples/config_colang2).

### Where the sources come from

The rail uses the first of these that is set:

1. `source_context=` passed in the flow;
2. `$relevant_chunks`, set by your retriever or by a `context` message as above.
   With NeMo 0.25 pass one string there: NeMo itself fails on a list;
3. your NeMo knowledge base (the `kb/` folder), searched with the user's question.

With none of them there is nothing to check against, and `on_missing_context`
applies.

## What the user receives

| Decision | When | The user reads |
|---|---|---|
| `allow` | every claim is supported | the answer, unchanged |
| `annotate` | weak support, or no source to check against | the answer, plus a note saying which |
| `refuse` | a claim is contradicted or unsupported | your refusal message |

Thresholds can only make the rail **stricter**. No setting turns a server
`block` into a pass, except shadow mode, which is there to observe.

## When it does not protect you

Read this before going to production.

| Situation | Default | Change it with |
|---|---|---|
| Wauldo unreachable, too slow, HTTP 5xx or 429 (rate limit or quota) | The **unverified answer is delivered** as is. Only `note` and a log line tell. | `on_error=RailDecision.ANNOTATE` (used above) or `REFUSE` |
| Request rejected: bad key, feature outside your plan, oversized text (other HTTP 4xx) | Answer refused, error logged | `on_rejected` |
| No source available | Answer delivered with a note | `on_missing_context` |
| `WAULDO_API_KEY` missing or malformed | `register()` raises | |
| A wrong or poisoned source | An answer that matches it is `verified` | Control what enters your index |
| Clients can send `context` messages to your server | They can supply their own "sources" | Drop that role at your gateway |

The verdict is about support, not truth: it says whether *your sources* back the
answer. It can be wrong both ways, so measure it on your own traffic first.

### Choosing a mode

- **`lexical`** (default) compares wording, numbers, names and negations. It is
  strict: a correct answer that rephrases its source can be refused. It suits
  bots that quote or stay close to their documents.
- **`hybrid`** and **`semantic`** also accept on meaning, which suits free-form
  answers. Availability depends on your [plan](https://wauldo.com/pricing). The
  payload's `mode` tells which one actually ran, and `mode_warning` its caveats.

To compare modes on your account, run
[`benchmarks/verdicts.py`](https://github.com/wauldoai/wauldo-nemo/blob/main/benchmarks/verdicts.py),
ideally with your own answers in `verdicts.jsonl`.

Greetings and "I don't know" replies state nothing your sources can support. When
the API finds no claim in an answer, the rail adds a note saying so;
`on_no_claims=RailDecision.PASS` removes it, but also for very short answers such as
"€99.". The API can still refuse some of these replies when the LLM writes them. To
be sure, handle them with NeMo dialog flows and `define bot` messages: NeMo does not
run output rails on those.

### Roll out in shadow mode

```python
RailConfig(shadow=True)
```

Every answer is checked and logged but none is blocked or annotated. The payload
and the logs keep the real `verdict`, and `original_decision` says what the rail
would have done. Pick a mode and thresholds from that, then enforce.

## Streaming

```yaml
rails:
  output:
    flows:
      - wauldo verify output
    streaming:
      enabled: true
      stream_first: false
```

Keep `stream_first: false`; otherwise NeMo sends the text *before* checking it.
NeMo checks an answer chunk by chunk, so:

- chunks already approved have been delivered when a later one is blocked;
- a block arrives as a JSON `content_blocked` error, not as your refusal message;
- **notes are never shown**, so an `annotate` decision looks like an `allow`. Set
  `on_error` and `on_missing_context` to `RailDecision.REFUSE` if users must not
  receive unverified answers;
- Wauldo is called for each chunk, which counts against your quota.

This applies to Colang 1.0. **Do not stream with Colang 2.x**: NeMo sends the text
without waiting for the rail. Use `generate_async` there.

## Configuration

`RailConfig` rejects invalid values when it is created.

| Field | Default | Effect |
|---|---|---|
| `mode` | `"lexical"` | `lexical`, `hybrid` or `semantic`. |
| `thresholds` | `PolicyThresholds()` | See below. |
| `on_missing_context` | `ANNOTATE` | No source to check against. |
| `on_no_claims` | `ANNOTATE` | The API found nothing to check in the answer. |
| `on_error` | `PASS` | Outage, timeout, HTTP 5xx, 408 or 429. |
| `on_rejected` | `REFUSE` | Any other HTTP 4xx. |
| `timeout` | `8.0` | Seconds allowed for one attempt. |
| `max_retries` | `1` | Number of attempts. Above 1, the total wait is bounded by all timeouts plus backoffs. |
| `retry_backoff` | `0.5` | Base delay between attempts, in seconds. |
| `relevance_mode` | `"fast"` | `None` stops sending the user's question. |
| `min_citation_ratio` | `0.5` | Citation rail: minimum share of cited sentences. |
| `on_insufficient_citations` | `ANNOTATE` | Citation rail: under-cited, or cites a source that does not exist. |
| `shadow` | `False` | Observe without acting. |
| `refuse_template` | `None` | Builds `$result.refuse_message` from `{first_failed_claim}`, `{evidence}` and `{verdict}`. It can quote your sources to the user. |

| `PolicyThresholds` | Default | Effect |
|---|---|---|
| `max_hallucination_rate` | `1.0` | Refuse above this share of unsupported claims. |
| `min_confidence` | `0.0` | Annotate below it. |
| `min_relevance_score` | `0.0` | Apply `on_low_relevance` below it. |
| `on_low_relevance` | `ANNOTATE` | `REFUSE` blocks true but off-topic answers. |
| `strict` | `False` | Refuse what the thresholds would only annotate. Missing sources and errors keep their own settings. |

Environment: `WAULDO_API_KEY`, and optionally `WAULDO_BASE_URL`.

### Relevance

An answer can be true and still not address the question. The rail sends the
user's question along and reports a `relevance` score and verdict, separate from
the factual verdict. It changes nothing until you set a floor:

```python
from wauldo_nemo import PolicyThresholds, RailConfig, RailDecision

RailConfig(
    thresholds=PolicyThresholds(
        min_relevance_score=0.85,
        on_low_relevance=RailDecision.REFUSE,
    )
)
```

If the floor is set but Wauldo returns no score, the answer is annotated.

### Citations

A second rail checks that the answer cites its sources. Pass
`verify_citations=True` to `register()`, copy both the `wauldo check citations`
flow and the `define bot refuse uncited answer` block from the example `rails.co`,
and add the flow to `rails.output.flows`. Leave `rails.output.parallel` off: NeMo
keeps only one note when both rails annotate in parallel.

## Observability

- **Payload**: `$result` holds the decision, verdict, claims with evidence,
  `request_id`, `latency_ms` and `note` (why no verdict was available).
- **Context variables** for later rails or your UI: `$wauldo_decision`,
  `$wauldo_verdict`, `$wauldo_evidence`, `$wauldo_relevance`, `$wauldo_request_id`.
- **Logs**: one line per decision on the `wauldo_nemo` logger, with the fields
  under `extra={"wauldo": ...}`. Answers, questions and sources are not logged.
- **OpenTelemetry**: `pip install 'wauldo-nemo[otel]'` adds `wauldo.fact_check`
  and `wauldo.verify_citations` spans, without message content.

## Data sent to Wauldo

For each check, the bot's answer, the source text and the user's question go to
`https://api.wauldo.com`. Set `relevance_mode=None` to leave the question out. If
they can contain personal data, cover this in your privacy notice and see
[wauldo.com](https://wauldo.com) for the service's terms.

## How it compares

NeMo Guardrails already ships several fact-checking options. Pick what fits:

| | Runs on | Output |
|---|---|---|
| `self check facts` | an LLM you configure (the main one by default) | one pass/block decision |
| AlignScore, Patronus Lynx | a dedicated model you host | one score or decision (Lynx adds its reasoning) |
| **wauldo-nemo** | the hosted Wauldo API | a verdict, reason and evidence **per claim** |

## Troubleshooting

- **`Action 'wauldo_fact_check' not found`**: `config.py` is missing from the
  config folder, or `register()` was not called.
- **`Action 'wauldo_verify_citations' not found`**: pass `verify_citations=True`.
- **The note replaces the answer**: your `rails.co` predates 0.5.0. Replace
  `bot inform answer is weakly supported` with the `$bot_message = ...` line above.
- **Every answer is refused, with `note=rejected:http_401`**: check the API key.
- **`403 security_violation` during generation**: Wauldo is set as the `main`
  model. It verifies answers, it does not write them; use a generation provider.
- **`nemoguardrails` fails to import on Python 3.14**: NeMo supports up to 3.13.

## Contributing

See [CONTRIBUTING.md](https://github.com/wauldoai/wauldo-nemo/blob/main/CONTRIBUTING.md),
and [SECURITY.md](https://github.com/wauldoai/wauldo-nemo/blob/main/SECURITY.md)
to report a vulnerability. Released under the MIT license.
