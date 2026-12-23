"""End-to-end turns through the real NeMo Guardrails runtime, using the shipped
example config. What matters here is the text the end user receives."""

import asyncio
import json
import shutil
import threading
from pathlib import Path

import pytest
from fake_services import BAD, CONTEXT, GOOD, WEAK

pytest.importorskip("nemoguardrails")

from nemoguardrails import LLMRails, RailsConfig  # noqa: E402

from wauldo_nemo import RailConfig, RailDecision, register  # noqa: E402

EXAMPLES = Path(__file__).parent.parent / "examples"
REFUSAL = "I can't confirm that from the provided sources, so I'd rather not answer."
QUESTION = {"role": "user", "content": "When was Rust first released?"}
WITH_CONTEXT = [{"role": "context", "content": {"relevant_chunks": CONTEXT}}, QUESTION]


class FakeEmbeddings:
    """Keeps NeMo from downloading a real embedding model."""

    engine_name = "fake"

    def __init__(self, embedding_model=None, **kwargs):
        self.model = embedding_model

    def encode(self, documents):
        return [[float(len(d) % 7 + 1), float(len(d) % 5 + 1), 1.0] for d in documents]

    async def encode_async(self, documents):
        return self.encode(documents)


@pytest.fixture(scope="module", autouse=True)
def fake_embeddings():
    from nemoguardrails.embeddings.providers import register_embedding_provider

    register_embedding_provider(FakeEmbeddings, "fake")


@pytest.fixture
def build(services, tmp_path):
    """Build rails from a shipped example, pointed at the fake LLM."""

    def _build(config=None, *, example="config", output="", flows=(), kb=None, **options):
        folder = tmp_path / "config"
        shutil.copytree(EXAMPLES / example, folder)
        yml = (folder / "config.yml").read_text()
        yml = yml.replace(
            "model: gpt-4o-mini",
            "model: gpt-4o-mini\n    parameters:\n      base_url: " + services.url + "/v1\n"
            "  - type: embeddings\n    engine: fake\n    model: fake",
        )
        yml = yml.rstrip() + "".join(f"\n      - {flow}" for flow in flows) + "\n" + output
        (folder / "config.yml").write_text(yml)
        if kb:
            (folder / "kb").mkdir()
            (folder / "kb" / "facts.md").write_text(kb)
        rails = LLMRails(RailsConfig.from_path(str(folder)))
        if config or options:
            register(rails, config=config, **options)
        return rails

    return _build


def ask(rails, messages=WITH_CONTEXT):
    return asyncio.run(rails.generate_async(messages=messages))["content"]


# ── what the user reads ──────────────────────────────────────────────────


def test_supported_answer_is_delivered_untouched(services, build):
    assert ask(build()) == GOOD


def test_unsupported_answer_is_replaced_by_the_refusal(services, build):
    services.answer = BAD
    assert ask(build()) == REFUSAL


def test_weak_answer_is_kept_and_annotated(services, build):
    services.answer = WEAK
    text = ask(build())
    assert text.startswith(WEAK)
    assert text.endswith("only weakly supported by the sources.)")


def test_no_context_says_the_answer_was_not_checked(services, build):
    text = ask(build(), [QUESTION])
    assert text.startswith(GOOD)
    assert text.endswith("could not be checked against any source.)")
    assert services.checks == []  # "$relevant_chunks" must not be sent as a source


def test_outage_is_visible_to_the_user_with_the_example_config(services, build):
    services.answer, services.status = BAD, 503
    assert ask(build()).endswith("could not be verified.)")


def test_rejected_key_does_not_deliver_unverified_answers(services, build):
    services.answer, services.status = BAD, 401
    assert ask(build()) == REFUSAL


def test_shadow_mode_delivers_the_original_answer(services, build):
    services.answer = BAD
    assert ask(build(RailConfig(shadow=True))) == BAD
    assert services.checks


def test_refuse_template_is_shown_once(services, build):
    services.answer = BAD
    config = RailConfig(refuse_template="Not confirmed: {first_failed_claim}")
    assert ask(build(config)) == f"Not confirmed: {BAD}"
    assert len(services.checks) == 1


def test_a_refusal_does_not_exempt_the_next_turn(services, build):
    services.answer = BAD
    rails = build()
    assert ask(rails) == REFUSAL
    follow_up = [*WITH_CONTEXT, {"role": "assistant", "content": REFUSAL}, QUESTION]
    assert ask(rails, follow_up) == REFUSAL
    assert len(services.checks) == 2


def test_both_rails_annotate_the_same_answer(services, build):
    services.answer = WEAK
    text = ask(build(flows=["wauldo check citations"]))
    assert text.startswith(WEAK)
    assert "weakly supported" in text and "not backed by a cited source" in text


def test_citation_rail_can_refuse(services, build):
    config = RailConfig(on_insufficient_citations=RailDecision.REFUSE)
    rails = build(config, flows=["wauldo check citations"], verify_citations=True)
    assert ask(rails) == "I'd rather not answer without citing sources for that."


# ── where context and question come from ─────────────────────────────────


def test_question_is_sent_for_relevance(services, build):
    ask(build())
    assert services.checks[0]["query"] == QUESTION["content"]
    assert services.checks[0]["source_context"] == CONTEXT


def test_knowledge_base_is_used_without_dialog_flows(services, build):
    services.answer = BAD
    assert ask(build(kb=f"# Rust\n\n{CONTEXT}\n"), [QUESTION]) == REFUSAL
    assert CONTEXT in services.checks[0]["source_context"]


# ── event loops ──────────────────────────────────────────────────────────


def test_sync_generate_from_several_threads_keeps_blocking(services, build):
    services.answer = BAD
    rails, answers = build(), []

    def call():
        answers.append(rails.generate(messages=WITH_CONTEXT)["content"])

    for _ in range(4):  # one after the other: NeMo itself is not thread-safe
        thread = threading.Thread(target=call)
        thread.start()
        thread.join()
    assert answers == [REFUSAL] * 4


# ── streaming ────────────────────────────────────────────────────────────

STREAMING = "    streaming:\n      enabled: true\n      stream_first: false\n"


def stream(rails, messages=WITH_CONTEXT):
    async def collect():
        return [chunk async for chunk in rails.stream_async(messages=messages)]

    return "".join(asyncio.run(collect()))


def test_streaming_delivers_a_supported_answer(services, build):
    assert stream(build(output=STREAMING)) == GOOD


def test_streaming_blocks_without_leaking(services, build):
    services.answer = BAD
    text = stream(build(output=STREAMING))
    assert "1999" not in text
    assert json.loads(text)["error"]["code"] == "content_blocked"


def test_streaming_checks_against_the_knowledge_base(services, build):
    services.answer = BAD
    text = stream(build(output=STREAMING, kb=f"# Rust\n\n{CONTEXT}\n"), [QUESTION])
    assert "1999" not in text


# ── other ways to run it ─────────────────────────────────────────────────


def test_guardrails_facade(services, build, tmp_path):
    guardrails = pytest.importorskip("nemoguardrails.guardrails.guardrails")
    build()  # writes the config folder
    config = RailsConfig.from_path(str(tmp_path / "config"))
    services.answer = BAD
    rails = guardrails.Guardrails(config, use_iorails=False)
    assert ask(rails) == REFUSAL


@pytest.mark.parametrize(
    ("answer", "expected"), [(GOOD, GOOD), (BAD, REFUSAL), (WEAK, WEAK + "\n\n(Note:")]
)
def test_colang_2_example(services, build, answer, expected):
    services.answer = answer
    text = ask(build(example="config_colang2"))
    assert text.startswith(expected)
