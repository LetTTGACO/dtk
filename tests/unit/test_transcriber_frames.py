"""A decoded JPEG and its timestamp on the saved video's playback timeline."""

from __future__ import annotations

import base64
import hashlib
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest
from docker.transcriber import app as sidecar
from fastapi.testclient import TestClient


def test_returns_decoded_frame_at_playback_time(tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is needed to make the test video")
    monkeypatch.setattr(sidecar, "MEDIA_ROOT", tmp_path)
    monkeypatch.setattr(sidecar, "TOKEN", "test-token")
    monkeypatch.setitem(
        sys.modules, "imageio_ffmpeg", SimpleNamespace(get_ffmpeg_exe=lambda: ffmpeg)
    )
    video = tmp_path / "video.mkv"
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=3:sample_rate=16000",
            "-itsoffset",
            "0.5",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=64x64:d=2:r=2",
            "-map",
            "1:v",
            "-map",
            "0:a",
            "-c:v",
            "mpeg4",
            "-c:a",
            "pcm_s16le",
            "-output_ts_offset",
            "7",
            str(video),
        ],
        check=True,
    )
    data = video.read_bytes()
    payload = {
        "path": video.name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "at_ms": 600,
    }

    with TestClient(sidecar.create_app(SimpleNamespace())) as client:
        headers = {"X-Transcriber-Token": "test-token"}
        denied = client.post("/frame", json=payload)
        response = client.post("/frame", json=payload, headers=headers)
        beyond = client.post("/frame", json={**payload, "at_ms": 2500}, headers=headers)
        changed = client.post("/frame", json={**payload, "sha256": "a" * 64}, headers=headers)
        file_digest = hashlib.file_digest
        digests = []

        def count_digest(stream, algorithm):
            digests.append(algorithm)
            return file_digest(stream, algorithm)

        monkeypatch.setattr(sidecar.hashlib, "file_digest", count_digest)
        batch = client.post(
            "/frames", json={**payload, "at_ms": [600, 2500, 500, 600]}, headers=headers
        )
        assert digests == ["sha256"]
        assert (
            client.post("/frames", json={**payload, "at_ms": [0] * 7}, headers=headers).status_code
            == 422
        )

    assert denied.status_code == 401
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "image/jpeg"
    assert response.headers["X-DTK-Actual-Ms"] == "1000"
    assert response.content.startswith(b"\xff\xd8")
    assert beyond.status_code == 404
    assert changed.status_code == 404

    assert batch.status_code == 200
    frames = batch.json()["frames"]
    assert [item["requested_ms"] for item in frames] == [600, 2500, 500, 600]
    assert frames[1] == {"requested_ms": 2500, "error": "FRAME_NOT_FOUND"}
    assert frames[0] == frames[3]
    assert frames[0]["actual_ms"] == 1000 and frames[2]["actual_ms"] == 500
    assert base64.b64decode(frames[0]["jpeg_base64"]) == response.content
