"""Failure handling over real HTTP: the SDK client against a local server."""

import asyncio
import gc
import logging
import threading
import time
import warnings

import pytest
from fake_services import BAD, CONTEXT, GOOD

from wauldo_nemo import PolicyThresholds, RailConfig, RailDecision, register
from wauldo_nemo import wauldo_fact_check_action as fact_check
from wauldo_nemo import wauldo_verify_citations_action as check_citations


class FakeRails:
    def __init__(self):
        self.actions = {}

    def register_action(self, action, name):
        self.actions[name] = action


def check(text=BAD, context=CONTEXT, **config):
    return asyncio.run(fact_check(text, context, config=RailConfig(**config)))


# ── who decides when there is no verdict ─────────────────────────────────


@pytest.mark.parametrize("status", [400, 401, 402, 403, 413, 422])
def test_rejected_requests_are_refused_by_default(services, status):
    services.status = status
    out = check()
    assert out["decision"] == "refuse"
    assert out["note"] == f"rejected:http_{status}"


@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_outages_follow_on_error(services, status):
    services.status = status
    assert check()["decision"] == "allow"
    out = check(on_error=RailDecision.REFUSE)
    assert out["decision"] == "refuse"
    assert out["note"] == f"error:http_{status}"


def test_on_rejected_is_configurable(services):
    services.status = 401
    assert check(on_rejected=RailDecision.PASS)["decision"] == "allow"


def test_unreadable_verdict_is_never_silently_allowed(services):
    services.raw_body = {"action": "block"}
    out = check()
    assert out["decision"] == "annotate"
    assert out["note"] == "error:invalid_response"
    assert check(on_error=RailDecision.REFUSE)["decision"] == "refuse"


def test_citation_rail_uses_the_same_failure_rules(services):
    services.status = 401
    assert asyncio.run(check_citations(GOOD))["decision"] == "refuse"
    services.status = 503
    assert asyncio.run(check_citations(GOOD))["decision"] == "allow"


def test_user_content_stays_out_of_the_logs(services, caplog):
    caplog.set_level(logging.DEBUG, logger="wauldo_nemo")
    config = RailConfig(refuse_template="{first_failed_claim} {evidence}")
    assert asyncio.run(fact_check(BAD, CONTEXT, "secret question", config=config))["refuse_message"]
    services.status = 500  # the fake echoes the text in its error body
    check()
    logged = " ".join(str(vars(record)) for record in caplog.records)
    assert len(caplog.records) >= 3
    for private in ("1999", "Mozilla", "secret question", "test-key"):
        assert private not in logged


# ── latency bound ────────────────────────────────────────────────────────


def test_sub_second_timeout_is_honoured(services):
    services.delay = 1.5
    start = time.perf_counter()
    assert check(timeout=0.3)["note"].startswith("error:")
    assert time.perf_counter() - start < 1.2


def test_retry_after_cannot_exceed_the_deadline(services):
    services.status, services.headers = 429, {"Retry-After": "20"}
    start = time.perf_counter()
    out = check(timeout=0.3, max_retries=2, retry_backoff=0.1)
    assert out["note"].startswith("error:")
    assert time.perf_counter() - start < 2


# ── one registration, many event loops ───────────────────────────────────


def test_rail_keeps_blocking_across_event_loops_and_threads(services):
    rails = FakeRails()
    register(rails, config=RailConfig(on_error=RailDecision.PASS))
    action = rails.actions["wauldo_fact_check"]
    decisions = []

    def call():
        result = asyncio.run(action(BAD, CONTEXT))
        decisions.append(getattr(result, "return_value", result)["decision"])

    for _ in range(3):
        call()
    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert decisions == ["refuse"] * 11


def test_dropped_rails_leave_no_open_session(services, caplog):
    rails = FakeRails()
    register(rails)
    asyncio.run(rails.actions["wauldo_fact_check"](GOOD, CONTEXT))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        del rails
        gc.collect()
    assert not [w for w in caught if "Unclosed" in str(w.message)]
    assert "Unclosed" not in caplog.text


# ── startup checks ───────────────────────────────────────────────────────


@pytest.mark.parametrize("key", [None, "", "  \n"])
def test_missing_api_key_fails_at_registration(monkeypatch, key):
    monkeypatch.delenv("WAULDO_BASE_URL", raising=False)
    monkeypatch.delenv("WAULDO_API_KEY", raising=False)
    if key is not None:
        monkeypatch.setenv("WAULDO_API_KEY", key)
    with pytest.raises(ValueError, match="WAULDO_API_KEY"):
        register(FakeRails())


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("WAULDO_BASE_URL", "api.wauldo.com"),
        ("WAULDO_BASE_URL", "ftp://api.wauldo.com"),
        ("WAULDO_API_KEY", "wld_live_a\nb"),
        ("WAULDO_API_KEY", "wld_live_é"),
    ],
)
def test_malformed_settings_fail_at_registration(services, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        register(FakeRails())


def test_api_key_whitespace_is_stripped(services, monkeypatch):
    monkeypatch.setenv("WAULDO_API_KEY", "test-key\n")
    assert check(GOOD)["verdict"] == "verified"


def test_config_and_thresholds_together_are_refused(services):
    with pytest.raises(ValueError, match="not both"):
        register(FakeRails(), config=RailConfig(), thresholds=PolicyThresholds(strict=True))


@pytest.mark.parametrize(
    "options",
    [
        {"timeout": 0},
        {"timeout": -1},
        {"timeout": None},
        {"timeout": float("nan")},
        {"max_retries": 0},
        {"retry_backoff": -1},
        {"mode": "lexcal"},
        {"on_error": "refuse"},
        {"on_missing_context": 2},
        {"min_citation_ratio": 50},
        {"thresholds": {}},
    ],
)
def test_invalid_rail_config_is_refused(options):
    with pytest.raises(ValueError, match=next(iter(options))):
        RailConfig(**options)


@pytest.mark.parametrize(
    "options",
    [
        {"max_hallucination_rate": 40},
        {"max_hallucination_rate": "0.4"},
        {"min_confidence": float("nan")},
        {"min_relevance_score": True},
        {"on_low_relevance": "refuse"},
    ],
)
def test_invalid_thresholds_are_refused(options):
    with pytest.raises(ValueError, match=next(iter(options))):
        PolicyThresholds(**options)
