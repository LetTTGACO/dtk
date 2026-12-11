"""Short-lived authorization for one version of a stored media file."""

from __future__ import annotations

import hmac
import json
import re
from time import time
from uuid import UUID

TTL_SECONDS = 15 * 60
_TOKEN = re.compile(r"([0-9]{1,12})\.([0-9a-f]{64})\.([0-9a-f]{64})")


def _signature(secret: str, download_id: UUID, name: str, expires: int, sha256: str) -> str:
    payload = json.dumps(["dtk:stored-file:v1", str(download_id), name, expires, sha256])
    return hmac.digest(secret.encode(), payload.encode(), "sha256").hex()


def issue(secret: str, download_id: UUID, name: str, sha256: str) -> tuple[str, int]:
    expires = int(time()) + TTL_SECONDS
    signature = _signature(secret, download_id, name, expires, sha256)
    return f"{expires}.{sha256}.{signature}", expires


def verify(secret: str, download_id: UUID, name: str, token: str) -> str | None:
    match = _TOKEN.fullmatch(token)
    if match is None:
        return None
    expires_text, sha256, signature = match.groups()
    expires = int(expires_text)
    if expires <= time():
        return None
    expected = _signature(secret, download_id, name, expires, sha256)
    return sha256 if hmac.compare_digest(signature, expected) else None
