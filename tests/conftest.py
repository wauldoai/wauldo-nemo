import pytest
from fake_services import FakeServices


@pytest.fixture
def services(monkeypatch):
    fake = FakeServices()
    monkeypatch.setenv("WAULDO_BASE_URL", fake.url)
    monkeypatch.setenv("WAULDO_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    yield fake
    fake.close()
