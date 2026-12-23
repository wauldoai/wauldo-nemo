"""SDK client construction and per-event-loop reuse."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import weakref
from typing import Any
from urllib.parse import urlsplit

from wauldo.async_client import AsyncHttpClient

from .config import RailConfig

logger = logging.getLogger("wauldo_nemo")

DEFAULT_BASE_URL = "https://api.wauldo.com"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _settings_from_env() -> tuple[str, str | None]:
    """Read and check ``WAULDO_BASE_URL`` / ``WAULDO_API_KEY``.

    Raises ``ValueError`` on anything that would make every request fail: that
    must surface at startup, not as unverified answers on user traffic. A
    self-hosted ``WAULDO_BASE_URL`` may legitimately need no key.
    """
    custom_url = os.environ.get("WAULDO_BASE_URL", "").strip()
    api_key = os.environ.get("WAULDO_API_KEY", "").strip()
    if not api_key and not custom_url:
        raise ValueError(
            "WAULDO_API_KEY is not set. Create a key at https://wauldo.com/studio/keys "
            "and export it before registering the Wauldo rails."
        )
    if not api_key.isascii() or any(c.isspace() or not c.isprintable() for c in api_key):
        raise ValueError("WAULDO_API_KEY contains whitespace or invalid characters")
    base_url = custom_url or DEFAULT_BASE_URL
    parts = urlsplit(base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"WAULDO_BASE_URL must start with https://, got {base_url!r}")
    if parts.scheme == "http" and parts.hostname not in _LOCAL_HOSTS:
        logger.warning("WAULDO_BASE_URL is not https: the API key and content travel in clear text")
    return base_url, api_key or None


def _build_client(config: RailConfig, base_url: str, api_key: str | None) -> AsyncHttpClient:
    return AsyncHttpClient(
        base_url=base_url,
        api_key=api_key,
        # The SDK annotates int but hands the value to aiohttp, which takes
        # floats. Truncating would turn 0.5 into 0, i.e. "no timeout".
        timeout=config.timeout,  # type: ignore[arg-type,unused-ignore]
        max_retries=config.max_retries,
        retry_backoff=config.retry_backoff,
    )


def client_from_env(config: RailConfig) -> AsyncHttpClient:
    """Build a single client; the caller closes it."""
    return _build_client(config, *_settings_from_env())


async def close_client(client: Any) -> None:
    """Best-effort close: cleanup must never mask a verdict."""
    try:
        await client.close()
    except Exception as exc:  # noqa: BLE001
        logger.debug("closing the Wauldo client failed: %s", type(exc).__name__)


class WauldoClients:
    """One client per running event loop.

    An aiohttp session only works on the loop that created it. Sync servers and
    ``asyncio.run()`` per request use several loops, so a single shared client
    would error from the second loop on, and the rail would fail open.
    """

    def __init__(self, config: RailConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        # Read once, so a bad environment fails at registration.
        self._base_url, self._api_key = _settings_from_env()
        self._clients: dict[asyncio.AbstractEventLoop, AsyncHttpClient] = {}
        # Runs when the rails are garbage-collected, or at interpreter exit.
        weakref.finalize(self, _discard_all, self._clients)

    def get(self) -> AsyncHttpClient:
        """Return the client bound to the running loop, creating it if needed."""
        loop = asyncio.get_running_loop()
        with self._lock:
            for dead in [known for known in self._clients if known.is_closed()]:
                _discard(self._clients.pop(dead))
            client = self._clients.get(loop)
            if client is None:
                client = _build_client(self._config, self._base_url, self._api_key)
                self._clients[loop] = client
            return client


def _discard_all(clients: dict[asyncio.AbstractEventLoop, AsyncHttpClient]) -> None:
    for client in clients.values():
        _discard(client)
    clients.clear()


def _discard(client: Any) -> None:
    """Release a client's sockets without awaiting: its loop may be closed."""
    session = getattr(getattr(client, "_transport", None), "_session", None)
    connector = getattr(session, "connector", None)
    if session is None or connector is None:
        return
    try:
        # `close()` needs a running loop; `_close()` is its synchronous part.
        connector._close()
        session.detach()
    except Exception as exc:  # noqa: BLE001
        logger.debug("discarding a stale Wauldo session failed: %s", type(exc).__name__)
