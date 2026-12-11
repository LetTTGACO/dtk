# Preparing the FunASR ONNX models

> **[Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API)** —
> a self-hosted Douyin, TikTok and Bilibili data API: REST, MCP and a web
> console, with an identity pool that maintains itself.
> [All docs](../README.md) · [中文](../zh/18-funasr-models.md)

The transcriber runs locally with **SenseVoiceSmall INT8 ONNX** for recognition and
**FSMN-VAD** for speech detection. SenseVoiceSmall automatically recognises Mandarin, Cantonese,
English, Japanese and Korean. The container loads its models from the host's read-only mount.

## Prepare the files

In the [guided installer](../../install/README.md), enable offline transcription or select
**Manage → 11 Enable or disable transcription**. The installer downloads approximately 242 MB
of files, checks each SHA-256 hash, and makes the model directories readable by the container.

For manual setup, choose an absolute path for the model root and put each file below at its
listed relative path. The links point to fixed revisions of the ModelScope repositories.
If you already have these exact model files, you can reuse the directory as a read-only mount.

| File | Pinned download | SHA-256 |
|---|---|---|
| `sensevoice/am.mvn` | [iic/SenseVoiceSmall-onnx](https://modelscope.cn/models/iic/SenseVoiceSmall-onnx/resolve/4e95991ddb34c70e9b94f026d62ac82a9d941ae1/am.mvn) | `29b3c740a2c0cfc6b308126d31d7f265fa2be74f3bb095cd2f143ea970896ae5` |
| `sensevoice/config.yaml` | [iic/SenseVoiceSmall-onnx](https://modelscope.cn/models/iic/SenseVoiceSmall-onnx/resolve/4e95991ddb34c70e9b94f026d62ac82a9d941ae1/config.yaml) | `f71e239ba36705564b5bf2d2ffd07eece07b8e3f2bbf6d2c99d8df856339ac19` |
| `sensevoice/model_quant.onnx` | [iic/SenseVoiceSmall-onnx](https://modelscope.cn/models/iic/SenseVoiceSmall-onnx/resolve/4e95991ddb34c70e9b94f026d62ac82a9d941ae1/model_quant.onnx) | `21dc965f689a78d1604717bf561e40d5a236087c85a95584567835750549e822` |
| `sensevoice/chn_jpn_yue_eng_ko_spectok.bpe.model` | [iic/SenseVoiceSmall](https://modelscope.cn/models/iic/SenseVoiceSmall/resolve/70514a3da51f1160f51d18449dab6128bbd4928b/chn_jpn_yue_eng_ko_spectok.bpe.model) | `aa87f86064c3730d799ddf7af3c04659151102cba548bce325cf06ba4da4e6a8` |
| `vad/am.mvn` | [damo/speech_fsmn_vad_zh-cn-16k-common-onnx](https://modelscope.cn/models/damo/speech_fsmn_vad_zh-cn-16k-common-onnx/resolve/9e08ccbfe15c79d0f4b41247c5ed4266031ac362/am.mvn) | `6820fef9687708c4fc3fab2530179c8fcea6262daa25514380056cd8f6eb1754` |
| `vad/config.yaml` | [damo/speech_fsmn_vad_zh-cn-16k-common-onnx](https://modelscope.cn/models/damo/speech_fsmn_vad_zh-cn-16k-common-onnx/resolve/a158155ef9e81f405c052f40b6d1ad43b87e6215/config.yaml) | `2ef334f2d7776edd86ed696296774f87550206c256bfabc597872ad861831589` |
| `vad/model_quant.onnx` | [damo/speech_fsmn_vad_zh-cn-16k-common-onnx](https://modelscope.cn/models/damo/speech_fsmn_vad_zh-cn-16k-common-onnx/resolve/f436483dfd1bf3eb1b410133ff86ecc9e10abc4a/model_quant.onnx) | `5289eb2aa3c9af2d7a4284bcfa7c3ceb81d360814ed4203239b6c5d0569da8a1` |

## Test an offline load with the project runtime

Build the sidecar from this checkout and load both models as a non-root user with read-only mounts and no network:

```bash
MODEL_ROOT=/Users/your-name/funasr-onnx

docker build \
  -f docker/Dockerfile.transcriber \
  -t dtk-transcriber:model-check \
  .

docker run --rm \
  --network none \
  --read-only \
  --tmpfs /tmp:size=256m,mode=1777 \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --user 10001:10001 \
  -e DTK_TRANSCRIBER_MODEL_DIR=/models/funasr \
  -e DTK_TRANSCRIBER_THREADS=2 \
  -v "$MODEL_ROOT:/models/funasr:ro" \
  dtk-transcriber:model-check \
  python -c 'from app import _validate_models, FunASRBackend; _validate_models(); FunASRBackend(); print("SIDECAR_BACKEND_OK")'
```

The final line on success is:

```text
SIDECAR_BACKEND_OK
```

Some virtualized environments also print an ONNX Runtime CPU vendor warning.
It does not invalidate this model-loading check when the command exits with zero
and prints the success line above.

## Connect the models to Compose

Use the transcriber image built from the same revision as the API and worker. For an existing deployment, prepare the model mount and let live transcription jobs settle before upgrading.

Add the absolute host path to `.env` at the repository root, with a token both
sides will share:

```ini
DTK_TRANSCRIBER_URL=http://transcriber:9200
DTK_TRANSCRIBER_TOKEN=<output of: openssl rand -hex 24>
DTK_TRANSCRIBER_MODEL_PATH=/Users/your-name/funasr-onnx
DTK_TRANSCRIBER_THREADS=2
DTK_TRANSCRIBER_JOB_HISTORY=64
DTK_TRANSCRIBER_PROGRESS_LOG_SECONDS=30
```

`DTK_TRANSCRIBER_MODEL_PATH` is read by Compose interpolation, which does not
look at the root `.env` unless `COMPOSE_ENV_FILES=.env` says so. Without it the
line above is ignored and Docker mounts an empty `docker/models/funasr-onnx`
instead. Inspect the resolved Compose configuration:

```bash
COMPOSE_ENV_FILES=.env docker compose -p dtk -f docker/compose.yml \
  --profile downloader --profile transcriber config
```

Confirm that the `transcriber` volume source is the absolute path just prepared
and that it is mounted at `/models/funasr:ro`. The transcription service can
then be started — with the downloader, since what it transcribes is a video the
downloader stored:

```bash
COMPOSE_ENV_FILES=.env docker compose -p dtk -f docker/compose.yml \
  --profile downloader --profile transcriber up -d --build
```

`--build` builds the sidecar on this machine. Releases also publish it as
`evil0ctal/douyin_tiktok_download_api-transcriber`, with the same tags as the
application image: set `DTK_TRANSCRIBER_IMAGE` to that name in `.env` and pull
instead of building. A release from before transcription has no such tag.

## Common problems

| Symptom | Cause | Fix |
|---|---|---|
| `offline sensevoice model is missing model_quant.onnx` | The path has an extra directory level, or the unquantized repository was downloaded | Correct the layout and use the ONNX repositories listed here |
| An ONNX file is only about a hundred bytes | It is a Git LFS pointer, not the object | Install Git LFS, then run `git lfs pull` and `git lfs fsck` |
| `am.mvn` or `chn_jpn_yue_eng_ko_spectok.bpe.model` is missing | Only the model and configuration were downloaded by hand | Download every file in that model repository |
| `Permission denied` | Host permissions prevent UID 10001 in the container from reading the files | Grant directory traversal and file read permission; do not make the models world-writable |
| The sidecar tries to use the network at startup | The local path is invalid, or a different wrapper with automatic downloads was substituted | Use an absolute local path and the two ONNX models in this guide; production must not rely on a download fallback |
| Health is `degraded` and the model directory in the container is empty | `DTK_TRANSCRIBER_MODEL_PATH` sits in the root `.env`, but Compose was run without `COMPOSE_ENV_FILES=.env`, so the default `docker/models/funasr-onnx` was mounted | Run Compose with `COMPOSE_ENV_FILES=.env`, or through the install script's `dtkctl`, which always sets it |
| A transcription that normally takes seconds takes many times longer, or `?wait=` comes back `running` | Another CPU-bound container is on the same cores — usually `browser-rpc` minting identities | Expected, and it finishes. See [when transcription and the browser share a host](./02-installation.md#when-transcription-and-the-browser-share-a-host) |
