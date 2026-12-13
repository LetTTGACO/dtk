"""Signed Standard Webhooks delivery to DNS-validated, public HTTPS callbacks."""

from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import json
import socket
import time
from contextlib import aclosing
from typing import Any
from urllib.parse import urlsplit

import httpx

MAX_PAYLOAD = 256 * 1024
TIMEOUT = 10
GLOBAL_UNICAST_V6 = ipaddress.IPv6Network("2000::/3")
SPECIAL_V4 = ipaddress.IPv4Network("192.0.0.0/24")
SPECIAL_V6 = (ipaddress.IPv6Network("2001::/23"), ipaddress.IPv6Network("3fff::/20"))


class CallbackError(Exception):
    def __init__(self, reason: str, *, retryable: bool = False):
        super().__init__(reason)
        self.reason, self.retryable = reason, retryable


def callback_url(value: str) -> httpx.URL:
    try:
        parsed = urlsplit(value)
        url = httpx.URL(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or "@" in parsed.netloc
            or "%" in parsed.netloc
            or "#" in value
            or "\\" in value
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value)
            or parsed.port == 0
        ):
            raise ValueError
        host = url.raw_host.decode().lower().rstrip(".")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if "." not in host or host.endswith(
                (".localhost", ".local", ".internal", ".home.arpa")
            ):
                raise ValueError from None
        else:
            if not is_public(address):
                raise ValueError
        return url
    except (ValueError, httpx.InvalidURL):
        raise CallbackError("invalid_url") from None


def is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return is_public(address.ipv4_mapped)
        if (
            address not in GLOBAL_UNICAST_V6
            or address.sixtofour
            or address.scope_id
            or any(address in block for block in SPECIAL_V6)
        ):
            return False
    elif address in SPECIAL_V4:
        return False
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_private
        and not address.is_loopback
        and not address.is_link_local
    )


def signing_key(secret: str) -> bytes:
    if secret.startswith("whsec_"):
        try:
            key = base64.b64decode(secret[6:], validate=True)
        except ValueError:
            pass
        else:
            if 24 <= len(key) <= 64:
                return key
    raise ValueError("Invalid signing secret")


async def send_signed(
    url: str,
    subscription_id: str,
    webhook_id: str,
    data: dict[str, Any],
    secrets: list[str],
    *,
    read_challenge: bool = False,
) -> tuple[int, bytes]:
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(body) > MAX_PAYLOAD:
        raise CallbackError("payload_too_large")
    timestamp = str(int(time.time()))
    signed = f"{webhook_id}.{timestamp}.".encode() + body
    signatures = [
        base64.b64encode(hmac.digest(signing_key(secret), signed, "sha256")).decode()
        for secret in secrets
    ]
    headers = {
        "Content-Type": "application/json",
        "webhook-id": webhook_id,
        "webhook-timestamp": timestamp,
        "X-MCP-Subscription-Id": subscription_id,
        "webhook-signature": " ".join(f"v1,{signature}" for signature in signatures),
    }
    return await post_callback(url, body, headers, read_challenge=read_challenge)


async def post_callback(
    value: str,
    body: bytes,
    headers: dict[str, str],
    *,
    read_challenge: bool,
) -> tuple[int, bytes]:
    async def connect() -> tuple[int, bytes]:
        url = callback_url(value)
        host = url.raw_host.decode()
        records = await asyncio.get_running_loop().getaddrinfo(
            host,
            url.port or 443,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
        addresses = list(dict.fromkeys(ipaddress.ip_address(record[4][0]) for record in records))
        if not addresses:
            raise CallbackError("dns_failed", retryable=True)
        if any(not is_public(address) for address in addresses):
            raise CallbackError("non_public_address")

        # A numeric URL pins the dial to an address from that DNS answer. HTTPX
        # still checks the certificate against the original hostname via httpcore.
        # A transport handles exactly one hop and avoids logging callback URLs.
        async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
            for address in addresses:
                try:
                    request = httpx.Request(
                        "POST",
                        url.copy_with(host=str(address)),
                        content=body,
                        headers={
                            **headers,
                            "Host": url.netloc.decode(),
                            "Accept-Encoding": "identity",
                        },
                        extensions={"sni_hostname": host.rstrip(".")},
                    )
                    async with aclosing(await transport.handle_async_request(request)) as response:
                        if 300 <= response.status_code < 400:
                            raise CallbackError("redirect")
                        reply = bytearray()
                        if read_challenge and response.is_success:
                            async for chunk in response.aiter_raw():
                                reply.extend(chunk)
                                if len(reply) > 4096:
                                    raise CallbackError("challenge_failed")
                        return response.status_code, bytes(reply)
                except httpx.ConnectError:
                    continue
        raise CallbackError("connection_failed", retryable=True)

    try:
        return await asyncio.wait_for(connect(), timeout=TIMEOUT)
    except (TimeoutError, httpx.TimeoutException):
        raise CallbackError("timeout", retryable=True) from None
    except socket.gaierror:
        raise CallbackError("dns_failed", retryable=True) from None
    except httpx.TransportError:
        raise CallbackError("connection_failed", retryable=True) from None
