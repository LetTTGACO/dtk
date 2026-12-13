"""Validation and signing of outbound MCP callbacks."""

import base64
import hashlib
import hmac
import json
import socket

import pytest

from dtk.services import mcp_callback as callbacks


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org",
        "https://localhost",
        "https://127.0.0.1/a",
        "https://[::1]/",
        "https://192.0.2.1",
        "https://user@example.com/test",
        "https://example.org/foo#token",
    ],
)
def test_callback_target_restrictions(url):
    with pytest.raises(callbacks.CallbackError):
        callbacks.callback_url(url)


async def test_mixed_resolution_rejected_before_post(monkeypatch):
    import asyncio

    async def resolve(*args, **kwargs):
        return [(socket.AF_INET, 0, 0, "", (ip, 443)) for ip in ("1.1.1.1", "127.0.0.1")]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    with pytest.raises(callbacks.CallbackError, match="non_public_address"):
        await callbacks.post_callback(
            "https://example.org/callback", b"{}", {}, read_challenge=False
        )


async def test_callback_signature_covers_exact_body(monkeypatch):
    key = b"k" * 32
    payload = {"name": "collection.ready", "eventId": "evt", "data": {"title": "Example"}}

    async def verify(url, body, headers, *, read_challenge):
        assert headers["X-MCP-Subscription-Id"] == "sub"
        assert json.loads(body) == payload
        prefix = ("evt." + headers["webhook-timestamp"] + ".").encode()
        sig = hmac.new(key, prefix + body, hashlib.sha256).digest()
        assert headers["webhook-signature"] == "v1," + base64.b64encode(sig).decode()
        return 200, b""

    monkeypatch.setattr(callbacks, "post_callback", verify)
    await callbacks.send_signed(
        "https://example.org/callback",
        "sub",
        "evt",
        payload,
        ["whsec_" + base64.b64encode(key).decode()],
    )
