# 准备 FunASR ONNX 模型

> **[Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API)** ——
> 自部署的抖音 / TikTok / B 站数据接口服务：REST、MCP 和 Web 控制台，身份池自维护。
> [文档首页](../README.zh-CN.md) · [English](../en/18-funasr-models.md)

转写服务在本机运行。**SenseVoiceSmall INT8 ONNX** 负责识别，**FSMN-VAD** 找出有说话的片段。
SenseVoiceSmall 自动识别普通话、粤语、英语、日语和韩语。容器从宿主机的只读挂载加载模型。

## 准备模型文件

可以在[引导式安装脚本](../../install/README.md)中开启离线转写，或选择**管理 → 11 开启或关闭转写**。
脚本会下载约 242 MB 的文件，逐一校验 SHA-256，并给容器设置模型文件的读权限。

手动安装时，为模型根目录选一个绝对路径，按下表的相对路径放置文件。下载链接固定到 ModelScope 的具体提交。
如果本机已有相同的模型文件，可以直接只读挂载该目录。

| 文件 | 固定版本下载 | SHA-256 |
|---|---|---|
| `sensevoice/am.mvn` | [iic/SenseVoiceSmall-onnx](https://modelscope.cn/models/iic/SenseVoiceSmall-onnx/resolve/4e95991ddb34c70e9b94f026d62ac82a9d941ae1/am.mvn) | `29b3c740a2c0cfc6b308126d31d7f265fa2be74f3bb095cd2f143ea970896ae5` |
| `sensevoice/config.yaml` | [iic/SenseVoiceSmall-onnx](https://modelscope.cn/models/iic/SenseVoiceSmall-onnx/resolve/4e95991ddb34c70e9b94f026d62ac82a9d941ae1/config.yaml) | `f71e239ba36705564b5bf2d2ffd07eece07b8e3f2bbf6d2c99d8df856339ac19` |
| `sensevoice/model_quant.onnx` | [iic/SenseVoiceSmall-onnx](https://modelscope.cn/models/iic/SenseVoiceSmall-onnx/resolve/4e95991ddb34c70e9b94f026d62ac82a9d941ae1/model_quant.onnx) | `21dc965f689a78d1604717bf561e40d5a236087c85a95584567835750549e822` |
| `sensevoice/chn_jpn_yue_eng_ko_spectok.bpe.model` | [iic/SenseVoiceSmall](https://modelscope.cn/models/iic/SenseVoiceSmall/resolve/70514a3da51f1160f51d18449dab6128bbd4928b/chn_jpn_yue_eng_ko_spectok.bpe.model) | `aa87f86064c3730d799ddf7af3c04659151102cba548bce325cf06ba4da4e6a8` |
| `vad/am.mvn` | [damo/speech_fsmn_vad_zh-cn-16k-common-onnx](https://modelscope.cn/models/damo/speech_fsmn_vad_zh-cn-16k-common-onnx/resolve/9e08ccbfe15c79d0f4b41247c5ed4266031ac362/am.mvn) | `6820fef9687708c4fc3fab2530179c8fcea6262daa25514380056cd8f6eb1754` |
| `vad/config.yaml` | [damo/speech_fsmn_vad_zh-cn-16k-common-onnx](https://modelscope.cn/models/damo/speech_fsmn_vad_zh-cn-16k-common-onnx/resolve/a158155ef9e81f405c052f40b6d1ad43b87e6215/config.yaml) | `2ef334f2d7776edd86ed696296774f87550206c256bfabc597872ad861831589` |
| `vad/model_quant.onnx` | [damo/speech_fsmn_vad_zh-cn-16k-common-onnx](https://modelscope.cn/models/damo/speech_fsmn_vad_zh-cn-16k-common-onnx/resolve/f436483dfd1bf3eb1b410133ff86ecc9e10abc4a/model_quant.onnx) | `5289eb2aa3c9af2d7a4284bcfa7c3ceb81d360814ed4203239b6c5d0569da8a1` |

## 用项目运行时做离线加载测试

文件存在不等于 ONNX Runtime 一定能加载它们。下面的检查会构建当前项目的 sidecar，
再在断网、非 root 和只读挂载条件下加载 SenseVoiceSmall 和 FSMN-VAD：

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

成功时最后一行是：

```text
SIDECAR_BACKEND_OK
```

部分虚拟化环境可能同时打印 ONNX Runtime 的 CPU vendor 警告；只要命令退出码为 0 且
出现上述成功行，就不影响这次模型加载检查。

## 接入 Compose

转写镜像应与 API 和 worker 使用同一版本的代码。升级已有部署前，先准备模型挂载，再等进行中的转写任务结束。

把宿主机绝对路径写入仓库根目录的 `.env`，再加一个两侧共用的口令：

```ini
DTK_TRANSCRIBER_URL=http://transcriber:9200
DTK_TRANSCRIBER_TOKEN=<openssl rand -hex 24 的输出>
DTK_TRANSCRIBER_MODEL_PATH=/Users/your-name/funasr-onnx
DTK_TRANSCRIBER_THREADS=2
DTK_TRANSCRIBER_JOB_HISTORY=64
DTK_TRANSCRIBER_PROGRESS_LOG_SECONDS=30
```

`DTK_TRANSCRIBER_MODEL_PATH` 是 Compose 插值读的，而插值不看根目录 `.env`，除非用
`COMPOSE_ENV_FILES=.env` 指明。不带它，上面那一行会被忽略，Docker 改挂一个空的
`docker/models/funasr-onnx`。检查 Compose 展开结果：

```bash
COMPOSE_ENV_FILES=.env docker compose -p dtk -f docker/compose.yml \
  --profile downloader --profile transcriber config
```

确认 `transcriber` 的 volume 来源是刚准备的绝对路径，并挂载到
`/models/funasr:ro`。随后才能启动转写服务——连同下载器一起，因为它转写的就是下载器存下的视频：

```bash
COMPOSE_ENV_FILES=.env docker compose -p dtk -f docker/compose.yml \
  --profile downloader --profile transcriber up -d --build
```

`--build` 是在本机构建 sidecar。Release 也会把它发布为
`evil0ctal/douyin_tiktok_download_api-transcriber`，tag 和应用镜像一致：在 `.env` 里把
`DTK_TRANSCRIBER_IMAGE` 设成这个名字，就可以拉取而不用构建。转写功能之前的 Release 没有这个 tag。

## 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `offline sensevoice model is missing model_quant.onnx` | 路径多套了一层，或下载了非量化仓库 | 修正目录层级，并确认使用本文列出的 ONNX 仓库 |
| ONNX 文件只有一百多字节 | 下载到 Git LFS 指针，没有下载实际对象 | 安装 Git LFS，运行 `git lfs pull` 和 `git lfs fsck` |
| 报错缺少 `am.mvn` 或 `chn_jpn_yue_eng_ko_spectok.bpe.model` | 只手工下载了模型和配置 | 下载该模型仓库的全部文件 |
| `Permission denied` | 宿主机目录或文件不允许容器内 UID 10001 读取 | 给目录增加遍历权限、给模型文件增加读取权限；不要把它们改成全局可写 |
| Sidecar 启动时尝试联网 | 模型路径无效，或换成了会自动下载模型的其他封装 | 使用本地绝对路径和本文的两个 ONNX 模型；正式容器不应依赖下载回退 |
| 健康状态是 `degraded`，容器里的模型目录是空的 | `DTK_TRANSCRIBER_MODEL_PATH` 写在根目录 `.env` 里，但运行 Compose 时没带 `COMPOSE_ENV_FILES=.env`，于是挂上了默认的 `docker/models/funasr-onnx` | 带上 `COMPOSE_ENV_FILES=.env` 运行 Compose，或者用安装脚本生成的 `dtkctl`，它总会带上 |
| 平时几秒就完的转写慢了好几倍，或者 `?wait=` 返回 `running` | 同样几个核上还有别的吃 CPU 的容器——通常是 `browser-rpc` 在铸造身份 | 预期内的，它会跑完。见 [转写和浏览器在同一台机器上](./02-installation.md#转写和浏览器在同一台机器上) |
