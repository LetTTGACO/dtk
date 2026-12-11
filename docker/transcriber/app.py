"""Small internal API around an offline FunASR ONNX transcription pipeline."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
import subprocess
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from threading import BoundedSemaphore
from typing import Annotated, Any, BinaryIO, Literal, Protocol, TypedDict

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

MEDIA_ROOT = Path(os.getenv("DTK_TRANSCRIBER_MEDIA_ROOT", "/var/lib/dtk/media"))
MODEL_PATH = Path(os.getenv("DTK_TRANSCRIBER_MODEL_DIR", "/models/funasr"))
TOKEN = os.getenv("DTK_TRANSCRIBER_TOKEN", "")
WORKERS = max(1, int(os.getenv("DTK_TRANSCRIBER_WORKERS", "1")))
QUEUE_SIZE = max(1, int(os.getenv("DTK_TRANSCRIBER_QUEUE", "8")))
JOB_HISTORY_SIZE = max(
    WORKERS + QUEUE_SIZE,
    1,
    int(os.getenv("DTK_TRANSCRIBER_JOB_HISTORY", "64")),
)
THREADS = max(1, int(os.getenv("DTK_TRANSCRIBER_THREADS", "2")))
PROGRESS_LOG_SECONDS = max(5.0, float(os.getenv("DTK_TRANSCRIBER_PROGRESS_LOG_SECONDS", "30")))
#: The worker gives up on a job after this long, so a decode still running past
#: it has no caller left. It is also what stops one file ffmpeg cannot finish
#: from holding a worker until the container restarts.
DECODE_TIMEOUT_SECONDS = max(60, int(os.getenv("DTK_TRANSCRIBER_TIMEOUT_SECONDS", "3600")))
MODEL_NAME = "sensevoice-small-onnx-int8"
MAX_FRAME_BATCH = 6
SAMPLE_RATE = 16_000
VAD_WINDOW_SECONDS = 300
MAX_SEGMENT_SECONDS = 30
SENSEVOICE_TAG = re.compile(r"<\|[^>]+\|>")
log = logging.getLogger("uvicorn.error.transcriber")
log.setLevel(logging.INFO)


def _safe_error(exc: BaseException) -> str:
    message = str(exc).replace(str(MEDIA_ROOT), "<media-root>")
    return message.replace(str(MODEL_PATH), "<model-root>")[:300]


ProgressCallback = Callable[[float, float], None]
StageCallback = Callable[[str], None]
SegmentCallback = Callable[[str], None]


class TranscriptSegment(TypedDict):
    start_ms: int
    end_ms: int
    text: str


class JobCancelled(Exception):
    """Raised from a progress callback to stop a backend whose job was cancelled."""


class Backend(Protocol):
    def transcribe(
        self,
        path: Path | int,
        progress: ProgressCallback | None = None,
        stage: StageCallback | None = None,
        segment: SegmentCallback | None = None,
    ) -> dict[str, Any]: ...


def _first_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "preds", "value"):
            if key in value:
                return _first_text(value[key])
    if isinstance(value, list | tuple) and value:
        return _first_text(value[0])
    return ""


def _segments(value: Any) -> list[tuple[int, int]]:
    if isinstance(value, dict):
        for key in ("segments", "value", "timestamps"):
            if key in value:
                return _segments(value[key])
        return []
    if not isinstance(value, list | tuple) or not value:
        return []
    if len(value) == 1 and isinstance(value[0], list | tuple | dict):
        nested = _segments(value[0])
        if nested:
            return nested
    found: list[tuple[int, int]] = []
    for item in value:
        if isinstance(item, list | tuple) and len(item) >= 2:
            try:
                start, end = int(item[0]), int(item[1])
            except (TypeError, ValueError):
                continue
            if 0 <= start < end:
                found.append((start, end))
    return found


class FunASRBackend:
    def __init__(self) -> None:
        from funasr_onnx import Fsmn_vad, SenseVoiceSmall
        from imageio_ffmpeg import get_ffmpeg_exe

        # Resolve and execute `-version` during backend startup. A wheel missing
        # its platform binary therefore degrades health immediately instead of
        # failing only after a user submits a transcription.
        self._ffmpeg_exe = get_ffmpeg_exe()
        common = {"device_id": -1, "quantize": True, "intra_op_num_threads": THREADS}
        self._asr = SenseVoiceSmall(str(MODEL_PATH / "sensevoice"), batch_size=1, **common)
        self._vad = Fsmn_vad(str(MODEL_PATH / "vad"), batch_size=1, **common)

    def _decode(self, path: Path | int) -> Any:
        import numpy as np

        input_args = ["-i", str(path)]
        subprocess_options: dict[str, Any] = {}
        if isinstance(path, int):
            input_args = ["-protocol_whitelist", "fd", "-fd", str(path), "-i", "fd:"]
            subprocess_options["pass_fds"] = (path,)

        try:
            completed = subprocess.run(
                [
                    self._ffmpeg_exe,
                    "-v",
                    "error",
                    "-nostdin",
                    *input_args,
                    "-map",
                    "0:a:0",
                    # Keep sample indexes relative to media playback when the audio starts late.
                    "-af",
                    "aresample=async=1:first_pts=0",
                    "-ac",
                    "1",
                    "-ar",
                    str(SAMPLE_RATE),
                    "-f",
                    "f32le",
                    "-",
                ],
                check=False,
                capture_output=True,
                timeout=DECODE_TIMEOUT_SECONDS,
                **subprocess_options,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"ffmpeg timed out after {DECODE_TIMEOUT_SECONDS}s decoding the audio track"
            ) from None
        if completed.returncode != 0:
            detail = completed.stderr.decode("utf-8", errors="replace").strip()
            if any(
                "Stream map " in line and " matches no streams." in line
                for line in detail.splitlines()
            ):
                return np.empty(0, dtype=np.float32)
            raise RuntimeError(detail or "ffmpeg could not decode the first audio track")
        return np.frombuffer(completed.stdout, dtype=np.float32).copy()

    def transcribe(
        self,
        path: Path | int,
        progress: ProgressCallback | None = None,
        stage: StageCallback | None = None,
        segment: SegmentCallback | None = None,
    ) -> dict[str, Any]:
        if stage:
            stage("decode")
        audio = self._decode(path)
        duration = len(audio) / SAMPLE_RATE
        if progress:
            progress(0.0, duration)

        intervals = []
        window_size = VAD_WINDOW_SECONDS * SAMPLE_RATE
        for offset in range(0, len(audio), window_size):
            if stage:
                stage("vad")
            window = audio[offset : offset + window_size]
            for start_ms, end_ms in _segments(self._vad(window)):
                start = offset + start_ms * (SAMPLE_RATE // 1000)
                end = offset + min(len(window), end_ms * (SAMPLE_RATE // 1000))
                intervals.append((start, end))

        segments: list[TranscriptSegment] = []
        if intervals and stage:
            stage("asr")
        max_segment_size = MAX_SEGMENT_SECONDS * SAMPLE_RATE
        for start, end in intervals:
            for segment_start in range(start, end, max_segment_size):
                segment_end = min(end, segment_start + max_segment_size)
                raw = self._asr(
                    audio[segment_start:segment_end], language="auto", textnorm="withitn"
                )
                text = SENSEVOICE_TAG.sub("", _first_text(raw)).strip()
                if text:
                    segments.append(
                        {
                            "start_ms": round(segment_start * 1000 / SAMPLE_RATE),
                            "end_ms": round(segment_end * 1000 / SAMPLE_RATE),
                            "text": text,
                        }
                    )
                    if segment:
                        segment(text)
                if progress:
                    progress(segment_end / SAMPLE_RATE, duration)
        return {
            "text": "\n".join(item["text"] for item in segments),
            "segments": segments,
            "duration_ms": round(duration * 1000),
        }


class SourceFingerprint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size: int = Field(gt=0, strict=True)


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    download_id: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    )
    path: str = Field(min_length=1, max_length=1024)
    model: Literal["sensevoice-small-onnx-int8"] = MODEL_NAME
    source: SourceFingerprint | None = None


PlaybackTime = Annotated[int, Field(ge=0, le=2**53 - 1, strict=True)]


class FrameSource(SourceFingerprint):
    path: str = Field(min_length=1, max_length=1024)


class FrameRequest(FrameSource):
    at_ms: PlaybackTime


class FrameBatchRequest(FrameSource):
    at_ms: list[PlaybackTime] = Field(min_length=1, max_length=MAX_FRAME_BATCH)


def _validate_models() -> None:
    required = {
        "sensevoice": (
            "model_quant.onnx",
            "config.yaml",
            "am.mvn",
            "chn_jpn_yue_eng_ko_spectok.bpe.model",
        ),
        "vad": ("model_quant.onnx", "config.yaml", "am.mvn"),
    }
    for component, files in required.items():
        for name in files:
            if not (MODEL_PATH / component / name).is_file():
                raise RuntimeError(f"offline {component} model is missing {name}")


def _media_file(relative: str) -> Path:
    """Resolve a caller's path inside the media root, or refuse it.

    Normalize, then check the prefix. The first version resolved the path and
    called relative_to, which is just as safe, and CodeQL reported it as path
    injection on the PR that added this file: it recognizes this shape as a
    sanitizer and not that one. Symlinks are resolved before the check, so a
    link inside the root that points out of it is still refused.
    """
    if os.path.isabs(relative) or ".." in Path(relative).parts:
        raise HTTPException(status_code=400, detail="path must be relative to the media root")
    root = os.path.realpath(MEDIA_ROOT)
    candidate = os.path.realpath(os.path.join(root, relative))
    if not candidate.startswith(root + os.sep):
        raise HTTPException(status_code=400, detail="media path is unavailable or escapes root")
    if not os.path.isfile(candidate):
        raise HTTPException(status_code=400, detail="media path is not a file")
    return Path(candidate)


class MediaSourceUnavailable(Exception):
    """The saved media is missing or its bytes differ from the recorded source."""


@contextmanager
def _verified_media_file(path: Path, source: SourceFingerprint) -> Iterator[BinaryIO]:
    # The downloader can atomically replace this pathname. Decode using the
    # same open file that passed the checksum, even if that happens meanwhile.
    try:
        with path.open("rb", buffering=0) as stream:
            if (
                os.fstat(stream.fileno()).st_size != source.size
                or hashlib.file_digest(stream, "sha256").hexdigest() != source.sha256
            ):
                raise MediaSourceUnavailable("source video no longer matches the recorded file")
            stream.seek(0)
            yield stream
    except OSError:
        raise MediaSourceUnavailable("source video is unavailable") from None


def _decode_frame(descriptor: int, at_ms: int) -> tuple[bytes, int]:
    from imageio_ffmpeg import get_ffmpeg_exe

    seconds, millis = divmod(at_ms, 1000)
    try:
        # Read the same open file we hashed. A new download can replace its
        # pathname while this request is running.
        frame = subprocess.run(
            [
                get_ffmpeg_exe(),
                "-hide_banner",
                "-nostdin",
                "-nostats",
                "-v",
                "info",
                "-ss",
                f"{seconds}.{millis:03}",
                "-copyts",
                "-start_at_zero",
                "-threads",
                "1",
                "-protocol_whitelist",
                "fd",
                "-fd",
                str(descriptor),
                "-i",
                "fd:",
                "-map",
                "0:V:0",
                "-filter_threads",
                "1",
                "-vf",
                "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease,showinfo",
                "-frames:v",
                "1",
                "-fps_mode",
                "passthrough",
                "-c:v",
                "mjpeg",
                "-q:v",
                "3",
                "-threads",
                "1",
                "-f",
                "image2pipe",
                "pipe:1",
            ],
            capture_output=True,
            pass_fds=(descriptor,),
            timeout=10,
            check=False,
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        raise HTTPException(status_code=503, detail="frame decoder is unavailable") from None

    # showinfo keeps the source PTS after seeking. Read its rational time base
    # because FFmpeg can round the printed pts_time on long videos.
    time_base = re.search(
        rb"\[Parsed_showinfo_\d+ @ [^\]]+\] config in time_base: (\d+)/(\d+)", frame.stderr
    )
    pts = re.search(rb"\[Parsed_showinfo_\d+ @ [^\]]+\] n:\s*0\s+pts:\s*(\d+)", frame.stderr)
    if frame.returncode or not frame.stdout or not time_base or not pts:
        raise HTTPException(status_code=404, detail="no video frame at or after the requested time")
    actual_ms = round(Fraction(int(pts[1]) * int(time_base[1]) * 1000, int(time_base[2])))
    return frame.stdout, actual_ms


@contextmanager
def _open_frame_source(request: FrameSource) -> Iterator[BinaryIO]:
    try:
        path = _media_file(request.path)
    except HTTPException:
        raise HTTPException(status_code=404, detail="source video is unavailable") from None
    try:
        with _verified_media_file(path, request) as stream:
            yield stream
    except MediaSourceUnavailable as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


def _loggable(value: object) -> str:
    """One log line per event, whatever a caller put in a field.

    The ids logged here are pattern-checked by the request model, so this
    changes nothing for a valid request; it exists so that no field taken from
    a request can start a forged line, which is what CodeQL asks of log calls.
    """
    return str(value).replace("\r", " ").replace("\n", " ")


def create_app(backend: Backend | None = None) -> FastAPI:
    jobs: dict[str, dict[str, Any]] = {}
    terminal_jobs: OrderedDict[str, None] = OrderedDict()
    queue: asyncio.Queue[tuple[JobRequest, Path, dict[str, Any]]] = asyncio.Queue(
        maxsize=QUEUE_SIZE
    )
    state: dict[str, Any] = {"backend": backend, "detail": ""}
    frame_slot = BoundedSemaphore()

    def forget_job(job_id: str, expected: dict[str, Any] | None = None) -> None:
        if expected is not None and jobs.get(job_id) is not expected:
            return
        jobs.pop(job_id, None)
        terminal_jobs.pop(job_id, None)

    def remember_terminal(job_id: str, job: dict[str, Any]) -> None:
        # A final result already contains the whole transcript. Keeping its
        # provisional copy doubles the largest field in every retained job.
        job["partial_text"] = ""
        terminal_jobs[job_id] = None
        terminal_jobs.move_to_end(job_id)
        while len(terminal_jobs) > JOB_HISTORY_SIZE:
            expired_id, _ = terminal_jobs.popitem(last=False)
            jobs.pop(expired_id, None)

    async def run_worker() -> None:
        while True:
            request, path, job = await queue.get()
            started = time.monotonic()
            heartbeat: asyncio.Task[None] | None = None

            # The backend runs in a thread that asyncio cannot interrupt, so a
            # cancelled job used to keep its worker until the last segment was
            # recognised - and with one worker, every queued job waited for
            # audio nobody wanted any more. Each callback is a point where the
            # backend can be stopped instead.
            def stop_if_cancelled(target: dict[str, Any]) -> None:
                if target["state"] == "cancelled":
                    raise JobCancelled

            def record_progress(
                processed_seconds: float,
                duration_seconds: float,
                target: dict[str, Any] = job,
            ) -> None:
                stop_if_cancelled(target)
                processed_ms = max(0, round(processed_seconds * 1000))
                duration_ms = max(0, round(duration_seconds * 1000))
                target["processed_ms"] = (
                    min(processed_ms, duration_ms) if duration_ms else processed_ms
                )
                target["media_duration_ms"] = duration_ms or None
                target["progress_percent"] = (
                    round(min(99.9, processed_ms * 100 / duration_ms), 1) if duration_ms else None
                )
                target["progress_revision"] += 1

            def record_stage(
                name: str,
                target: dict[str, Any] = job,
                job_id: str = request.id,
                download_id: str | None = request.download_id,
            ) -> None:
                stop_if_cancelled(target)
                if target.get("stage") == name:
                    return
                target["stage"] = name
                target["progress_revision"] += 1
                log.info(
                    "transcriber.job.stage job_id=%s download_id=%s stage=%s",
                    job_id,
                    download_id or "unknown",
                    name,
                )

            def record_segment(text: str, target: dict[str, Any] = job) -> None:
                stop_if_cancelled(target)
                if not text:
                    return
                previous = target["partial_text"]
                target["partial_text"] = f"{previous}\n{text}" if previous else text
                target["progress_revision"] += 1

            async def report_progress(
                target: dict[str, Any] = job,
                job_id: str = request.id,
                download_id: str | None = request.download_id,
                began: float = started,
            ) -> None:
                while True:
                    await asyncio.sleep(PROGRESS_LOG_SECONDS)
                    if target["state"] != "running":
                        return
                    log.info(
                        "transcriber.job.progress job_id=%s download_id=%s stage=%s "
                        "elapsed_ms=%d processed_ms=%s duration_ms=%s progress_percent=%s",
                        job_id,
                        download_id or "unknown",
                        target.get("stage") or "starting",
                        round((time.monotonic() - began) * 1000),
                        target.get("processed_ms") or 0,
                        target.get("media_duration_ms") or "unknown",
                        (
                            target.get("progress_percent")
                            if target.get("progress_percent") is not None
                            else "unknown"
                        ),
                    )

            try:
                if job["state"] == "cancelled":
                    continue
                job["state"] = "running"
                job["started_at"] = datetime.now(UTC).isoformat()
                log.info(
                    "transcriber.job.started job_id=%s download_id=%s",
                    request.id,
                    request.download_id or "unknown",
                )
                heartbeat = asyncio.create_task(report_progress())

                def transcribe(
                    source: SourceFingerprint | None = request.source, media_path: Path = path
                ) -> dict[str, Any]:
                    backend = state["backend"]
                    callbacks = (record_progress, record_stage, record_segment)
                    if source is None:
                        return backend.transcribe(media_path, *callbacks)
                    with _verified_media_file(media_path, source) as stream:
                        return backend.transcribe(stream.fileno(), *callbacks)

                result = await asyncio.to_thread(transcribe)
                if job["state"] != "cancelled":
                    job.update(result)
                    job["finished_at"] = datetime.now(UTC).isoformat()
                    job["processed_ms"] = result.get("duration_ms")
                    job["media_duration_ms"] = result.get("duration_ms")
                    job["progress_percent"] = 100.0
                    job["state"] = "done"
                    job["progress_revision"] += 1
                    remember_terminal(request.id, job)
                    log.info(
                        "transcriber.job.done job_id=%s download_id=%s elapsed_ms=%d "
                        "duration_ms=%s",
                        request.id,
                        request.download_id or "unknown",
                        round((time.monotonic() - started) * 1000),
                        result.get("duration_ms"),
                    )
            except Exception as exc:
                if job["state"] != "cancelled":
                    job["state"] = "failed"
                    job["finished_at"] = datetime.now(UTC).isoformat()
                    # Returned to API callers, so it gets the same scrubbing as the
                    # log line: ffmpeg names the file it could not read.
                    job["error"] = _safe_error(exc)
                    job["progress_revision"] += 1
                    remember_terminal(request.id, job)
                    log.error(
                        "transcriber.job.failed job_id=%s download_id=%s stage=%s elapsed_ms=%d "
                        "error_type=%s detail=%s",
                        request.id,
                        request.download_id or "unknown",
                        job.get("stage") or "starting",
                        round((time.monotonic() - started) * 1000),
                        type(exc).__name__,
                        _safe_error(exc.__cause__ or exc),
                    )
            finally:
                if heartbeat is not None:
                    heartbeat.cancel()
                    await asyncio.gather(heartbeat, return_exceptions=True)
                if job["state"] == "cancelled":
                    forget_job(request.id, job)
                queue.task_done()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if state["backend"] is None and not state["detail"]:
            try:
                _validate_models()
                log.info(
                    "transcriber.model.loading model=%s threads=%d quantized=true",
                    MODEL_NAME,
                    THREADS,
                )
                state["backend"] = await asyncio.to_thread(FunASRBackend)
                log.info("transcriber.model.ready model=%s", MODEL_NAME)
            except Exception as exc:
                state["detail"] = _safe_error(exc)
                log.error(
                    "transcriber.model.degraded error_type=%s detail=%s",
                    type(exc).__name__,
                    _safe_error(exc),
                )
        workers = [asyncio.create_task(run_worker()) for _ in range(WORKERS)]
        log.info(
            "transcriber.service.ready model_ready=%s workers=%d queue_capacity=%d",
            state["backend"] is not None and not state["detail"],
            WORKERS,
            QUEUE_SIZE,
        )
        try:
            yield
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    app = FastAPI(title="DTK Transcriber", docs_url=None, redoc_url=None, lifespan=lifespan)

    def authorize(x_transcriber_token: str | None = Header(default=None)) -> None:
        supplied = (x_transcriber_token or "").encode()
        if TOKEN and not hmac.compare_digest(supplied, TOKEN.encode()):
            raise HTTPException(status_code=401, detail="invalid transcriber token")

    @app.get("/health")
    async def health(_: None = Depends(authorize)) -> dict[str, Any]:
        ready = state["backend"] is not None and not state["detail"]
        return {
            "status": "ok" if ready else "degraded",
            "model": MODEL_NAME,
            "workers": WORKERS,
            "queued": queue.qsize(),
            "running": sum(job["state"] == "running" for job in jobs.values()),
            "retained_terminal_jobs": len(terminal_jobs),
            "terminal_job_limit": JOB_HISTORY_SIZE,
            "detail": state["detail"],
        }

    @app.post("/frame", response_class=Response)
    def frame(request: FrameRequest, _: None = Depends(authorize)) -> Response:
        if not frame_slot.acquire(blocking=False):
            raise HTTPException(status_code=429, detail="frame decoder is busy")
        try:
            with _open_frame_source(request) as stream:
                jpeg, actual_ms = _decode_frame(stream.fileno(), request.at_ms)
        finally:
            frame_slot.release()
        return Response(jpeg, media_type="image/jpeg", headers={"X-DTK-Actual-Ms": str(actual_ms)})

    @app.post("/frames")
    def frames(request: FrameBatchRequest, _: None = Depends(authorize)) -> dict[str, Any]:
        if not frame_slot.acquire(blocking=False):
            raise HTTPException(status_code=429, detail="frame decoder is busy")
        try:
            with _open_frame_source(request) as stream:
                results = []
                for at_ms in request.at_ms:
                    stream.seek(0)
                    try:
                        jpeg, actual_ms = _decode_frame(stream.fileno(), at_ms)
                    except HTTPException as exc:
                        results.append(
                            {
                                "requested_ms": at_ms,
                                "error": "FRAME_NOT_FOUND"
                                if exc.status_code == 404
                                else "FRAME_UNAVAILABLE",
                            }
                        )
                    else:
                        results.append(
                            {
                                "requested_ms": at_ms,
                                "actual_ms": actual_ms,
                                "jpeg_base64": base64.b64encode(jpeg).decode("ascii"),
                            }
                        )
                return {"frames": results}
        finally:
            frame_slot.release()

    @app.post("/jobs", status_code=202)
    async def submit(request: JobRequest, _: None = Depends(authorize)) -> dict[str, Any]:
        if state["backend"] is None or state["detail"]:
            raise HTTPException(status_code=503, detail=state["detail"] or "model unavailable")
        existing = jobs.get(request.id)
        if existing is not None:
            return existing
        path = _media_file(request.path)
        job = {
            "id": request.id,
            "download_id": request.download_id,
            "state": "queued",
            "stage": "queued",
            "model": request.model,
            "text": None,
            "segments": [],
            "duration_ms": None,
            "processed_ms": 0,
            "media_duration_ms": None,
            "progress_percent": None,
            "partial_text": "",
            "progress_revision": 0,
            "error": None,
        }
        jobs[request.id] = job
        try:
            queue.put_nowait((request, path, job))
        except asyncio.QueueFull:
            jobs.pop(request.id, None)
            raise HTTPException(status_code=429, detail="transcription queue is full") from None
        log.info(
            "transcriber.job.queued job_id=%s download_id=%s queue_depth=%d",
            _loggable(request.id),
            _loggable(request.download_id or "unknown"),
            queue.qsize(),
        )
        return job

    @app.get("/jobs/{job_id}")
    async def get_job(job_id: str, _: None = Depends(authorize)) -> dict[str, Any]:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="no such job")
        return job

    @app.delete("/jobs/{job_id}")
    async def cancel(job_id: str, _: None = Depends(authorize)) -> dict[str, Any]:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="no such job")
        if job["state"] in ("queued", "running"):
            job["state"] = "cancelled"
            job["progress_revision"] += 1
            remember_terminal(job_id, job)
            log.info(
                "transcriber.job.cancelled job_id=%s download_id=%s",
                _loggable(job_id),
                _loggable(job.get("download_id") or "unknown"),
            )
            return job
        # DELETE doubles as an acknowledgement after the durable API has
        # stored a terminal result. This keeps the normal path near-empty,
        # while the bounded cache still supports worker restart recovery.
        response = dict(job)
        forget_job(job_id)
        return response

    return app


app = create_app()
