# PocketVoice

PocketVoice 是给 VRChat ChatBox 使用的本地离线语音转文字工具。

```text
Windows 收音 -> VAD/分段 -> USB/TCP -> Android 本地识别 -> OSC ChatBox
```

截至 **2026 年 9 月 7 日**，项目处于预览阶段：

- Android 控制面板已经从 WebView 迁移到 Jetpack Compose。
- SenseVoice QNN 是当前默认的生产路径。
- Zipformer QNN 保留为明确标注的实验性路径：`Zipformer（实验性）`。
- 模型、QNN/QAIRT SDK 和第三方二进制库不放入 Git 仓库，需要单独准备。

完整的历史变更见 [`CHANGELOG.md`](CHANGELOG.md)。

## 当前功能

### Windows PC 端

- 使用 WASAPI 采集默认录音设备，也可以在控制页面或命令行选择具体录音设备。
- 支持 Windows 播放回环模式，用系统播放音频作为输入。
- 默认使用 FireRedVAD；模型不可用时回退到 Silero VAD。
- 支持预滚缓冲、语音起止检测、最短/最长语音段限制、静音结束判定和多段合并。
- 通过 ADB USB forward 与 Android 的 TCP `27000` 端口通信。
- 接收 Android 返回的文本、情绪、事件和 segment id。
- 通过 OSC `/chatbox/input` 发送 ChatBox 文本，并发送 `/chatbox/typing` 输入状态。
- 支持文本过滤、格式化、情绪 emoji、长度限制、重复文本去重、发送队列、暂停/恢复、自动清空和手动清空。
- 自带本地 WebView2 状态页和 HTTP 控制接口，默认地址为 `http://127.0.0.1:8766/`。
- 状态页显示手机连接、OSC、Typing、ChatBox 队列、最近文本、情绪、音频设备和事件日志。

常用 PC 参数：

```text
--audio-loopback       使用 Windows 播放回环
--audio-device-id ID   指定录音设备
--list-audio-devices   列出可用录音设备后退出
--chatbox-dry-run      不实际发送 OSC，只打印 ChatBox 结果
--simulate-input       使用模拟输入
--no-webview            仅运行后台和 HTTP 状态服务
```

### Android 端

- 使用 Jetpack Compose 渲染深色全屏控制面板，不再依赖 Android WebView 页面或 JavaScript bridge。
- 状态面板显示服务状态、实际识别后端、TCP 端口、最近文本、识别耗时、音频长度、模型路径、缓存命中和最近日志。
- 支持开始/停止服务、清空日志、后端策略选择、模型包导入和识别缓存开关。
- 设置面板使用 Material 3 bottom sheet；策略切换会停止服务、重新解析模型并自动重启。
- 通过 Storage Access Framework 选择 ZIP 模型包，解压时会清理路径并阻止目录穿越。
- QNN model library 无法直接从外部存储 `dlopen` 时，会复制到应用内部目录。
- 使用前台服务、低重要性常驻通知、`PARTIAL_WAKE_LOCK` 和 `START_STICKY` 保持识别服务运行。
- Android 13 及以上请求通知权限；应用服务使用 `dataSync` 前台服务类型。
- 运行状态每 500ms 从 native runtime snapshot 轮询，停止状态以 native 服务完成为准。

界面动画包括：

- 背景光晕缓慢漂移。
- 状态圆点呼吸动画。
- 按钮按压缩放反馈。
- 最近识别文本淡入和上移。
- 识别指标更新动画。
- 日志行和设置面板的进入动画。

## Android 识别后端

App 的「高级 -> 后端策略」提供以下策略。**策略是选择偏好，界面上的“实际使用”才是最终生效的 backend**；模型缺失或 QNN 初始化失败时，代码可能使用 CPU fallback。

| 策略 | UI 名称 | 主要后端 | 模型目录和基本文件 | 状态 |
|---|---|---|---|---|
| `auto` | 自动 | 按可用模型自动选择 | 见下方模型目录 | 默认策略 |
| `standard` | 标准中文 | SenseVoice QNN | `models/sensevoice/`：`tokens.txt` + `model.bin` 或 `libmodel.so` | 当前默认生产路径 |
| `firered` | FireRed 精准 | FireRedASR2-CTC CPU | `models/fire-red-asr2-ctc/`：`model.int8.onnx` + `tokens.txt` | CPU 路径 |
| `firered_qnn` | FireRed NPU | FireRedASR2-CTC QNN | `models/fire-red-asr2-ctc-qnn/`：`model.onnx` + `tokens.txt`；可带 `libmodel.so` | HTP 路径，model-lib 优先 |
| `fast` | 极速 | Paraformer QNN | `models/paraformer-qnn/`：`libencoder.so`、`libpredictor.so`、`libdecoder.so`、`tokens.txt` | QNN 路径 |
| `mixed` | 兼顾中英 | Paraformer XNNPACK，失败时 CPU | `models/paraformer-offline/`：`model.int8.onnx` 或 `model.onnx` + `tokens.txt` | CPU/XNNPACK 路径 |
| `rescue` | 兼容兜底 | Qwen3-ASR CPU | `models/qwen3-asr-0.6b/`：`conv_frontend.onnx`、`encoder.int8.onnx`、`decoder.int8.onnx`、`tokenizer/` | 兼容兜底路径 |
| `zipformer_qnn` | **Zipformer（实验性）** | Zipformer-CTC QNN | `models/zipformer-ctc-qnn/`：`libmodel.so` 或 `model.bin` + `tokens.txt` | 仅建议真机测试，不建议生产使用 |

代码还保留以下自动识别/兼容路径：

- Zipformer-CTC CPU：`models/zipformer-ctc/`，需要 `model.int8.onnx`、`bbpe.model` 和 `tokens.txt`。
- 传统 Paraformer CPU：模型目录中存在 `encoder.int8.onnx`、`decoder.int8.onnx` 和 `tokens.txt`。
- Qwen3-ASR QNN：代码已实现，但当前存在 HTP KV cache 兼容问题，自动选择时仅作为最后的尝试路径，不建议作为生产配置。

### 模型和后端注意事项

- SenseVoice 配置启用 `language=auto` 和 ITN，并从返回 JSON 中读取情绪/事件信息。
- Paraformer 是 CIF/非 CTC 解码路径，不能按 Zipformer/FireRed 的逐帧 CTC 规则处理。
- FireRedASR2-CTC 使用独立的 CTC 前端和 greedy 解码；QNN 版本支持静态 QDQ 模型和 QAIRT model-lib。
- FireRed QNN 会优先尝试 `libmodel.so` model-lib；初始化失败时再尝试 ORT QNN EP。
- Paraformer XNNPACK 初始化失败时回退 CPU，并在运行状态中标记 CPU fallback。
- 识别缓存默认关闭；开启后按音频内容 hash 缓存，最多保留有限条目，关闭缓存会清空已有缓存。

## QNN/HTP 兼容性

QNN APK 目前主要针对 Qualcomm Android 的有限测试环境。SM8735 的默认 HTP 配置为：

```text
soc_id: 85
dsp_arch: v73
vtcm_mb: 8
```

不要把 `v79` 作为 SM8735 配置使用。不同 SoC 必须匹配设备实际 HTP 架构和对应的 Skel/Stub 库。每个模型目录可以放置以下覆盖文件：

```text
qnn_soc_id.txt
qnn_dsp_arch.txt
qnn_vtcm_mb.txt
```

也可以使用以下环境变量覆盖：

```text
STT_QNN_SOC_ID
STT_QNN_DSP_ARCH
STT_QNN_VTCM_MB
```

QNN 运行时通常需要：

- `libQnnHtp.so`
- `libQnnSystem.so`
- `libQnnHtpNetRunExtensions.so`
- 与设备 HTP 架构匹配的 `libQnnHtpV*Stub.so`
- 设备供应商提供的 `libQnnHtpV*Skel.so`

QNN model-lib 的 Skel 通常应来自设备 vendor 路径，例如 `/vendor/lib/rfsa/adsp/`，不能简单用另一代 HTP 架构的库替代。

## 使用前需要

- Windows 电脑。
- Android 手机，建议使用 arm64-v8a。
- USB 数据线和可用的 ADB。
- VRChat，并开启 OSC / ChatBox。
- PocketVoice 预览包。
- 已准备好的 Android 模型包；QNN 后端还需要匹配的 QNN runtime 和 HTP 库。

## 预览版使用流程

1. 解压 PocketVoice 预览包。
2. 在手机上安装 `PocketVoice-Android.apk`。
3. 使用 Android App 的「高级 -> 导入模型包」导入包含顶层目录的 ZIP，或按模型目录要求手动部署。
4. 使用 USB 连接手机和电脑，并允许 USB 调试。
5. 打开手机端 PocketVoice，确认实际 backend 后启动服务。
6. 在电脑上运行 `PocketVoice.exe`。
7. 在 PC 控制页面选择录音设备，或使用默认设备/播放回环。
8. 进入 VRChat，确认 OSC / ChatBox 已开启。

## 源码构建

源码构建需要准备本地依赖。大型 SDK、模型和第三方二进制库不放入 Git 仓库。

### PC

需要：

- Visual Studio 2022 或 Build Tools，包含 C++ 工具链。
- Windows SDK。
- WebView2 NuGet 包。
- sherpa-onnx Windows 依赖。
- FireRedVAD 模型目录；没有 FireRedVAD 时准备 Silero VAD fallback。

构建：

```powershell
scripts\build_pc.bat
```

如果自动检测 Visual Studio 失败，可以手动设置：

```powershell
$env:VS_DIR = "<Visual Studio installation path>"
$env:MSVC_VER = "14.xx.xxxxx"
$env:WIN_SDK = "<Windows SDK root>"
$env:WIN_SDK_VER = "10.0.xxxxx.0"
scripts\build_pc.bat
```

输出：

```text
build\pc\stt_pc.exe
```

### Android APK

需要：

- Android SDK、build-tools 和 Android 34 platform。
- Android NDK，推荐 r27c 或项目可用的兼容版本。
- sherpa-onnx Android arm64 库。
- QNN 构建还需要 Qualcomm QAIRT/QNN SDK 和对应的 runtime 库。

建议设置：

```powershell
$env:ANDROID_HOME = "<Android SDK path>"
$env:ANDROID_NDK_ROOT = "<Android NDK path>"
$env:QNN_SDK_ROOT = "<QAIRT or QNN SDK path>"
$env:ADB = "$env:ANDROID_HOME\platform-tools\adb.exe"
```

Windows 构建脚本默认构建 QNN APK，使用 `--cpu` 构建 CPU APK：

```powershell
scripts\build_mobile_apk.bat
scripts\build_mobile_apk.bat --cpu
```

Linux 环境也提供对应脚本：

```bash
scripts/build_mobile_apk_linux.sh
scripts/build_mobile_apk_qnn_linux.sh
```

输出目录：

```text
build/mobile-apk/app-signed.apk
build/mobile-linux/PocketVoice-Android-cpu.apk
build/mobile-linux/PocketVoice-Android-qnn.apk
```

Android 构建使用 Gradle wrapper，Compose 和 native CMake 由 `src/mobile/app/build.gradle` 统一构建；QNN 开关通过 `-PsttUseQnn=true/false` 传入。

### QNN 和模型工具

```powershell
scripts\build_qnn_android.bat
scripts\push_sensevoice_qnn_model.bat
scripts\push_zipformer_ctc_model.bat
scripts\package_model_packs.ps1
```

QNN SDK 路径应通过 `QNN_SDK_ROOT` 或 `QNN_SDK` 提供。不要把 SDK、模型或本机绝对路径写入源码、提交或发布包之外的文档。

## 测试和验收

快速静态检查：

```powershell
scripts\verify_release.bat --static-only
```

跳过 QNN 设备测试但运行其他回归：

```powershell
scripts\verify_release.bat --no-qnn
```

完整发布验证会包含静态检查、PC CPU/WAV 回归、QNN startup smoke 和 QNN Android WAV 测试；QNN 测试需要设备、模型、SDK 和 ADB。

常用单项检查：

```powershell
node scripts\verify_release.test.js
node scripts\mobile_qnn_integration.test.js
node scripts\qnn_startup_smoke.test.js
node scripts\test_mobile_qnn_backends.test.js
```

真机 QNN 验收脚本：

```powershell
scripts\test_qnn_startup_smoke.bat
scripts\test_qnn_pc_wav_suite.bat
```

跨平台的后端切换/基准脚本：

```bash
scripts/test_mobile_qnn_backends.sh
```

该脚本会检查模型文件、启动 native server、建立 `tcp:27000` forward、等待 `Initialized OK`，并支持 `standard -> sensevoice_qnn` 与 `fast -> paraformer_qnn` 的基准路径。由于 HyperOS 的限制，它的策略切换需要 root 修改应用 preferences，并执行 `chown`/`restorecon`。

开发阶段已在 SM8735 Android 环境完成 SenseVoice QNN 启动、TCP `27000` 通信、Compose 页面状态同步以及开始/停止、设置、模型导入选择器和动画的视觉检查；其他 SoC、模型包和 QNN 版本仍需单独验收。

## 验收边界和已知限制

- Android 服务启动是异步的：foreground service 在调用 `nativeStart()` 后会先记录为运行中，而模型初始化和 TCP server 启动仍在 native 线程中进行。模型缺失、QNN 初始化失败或端口启动失败时，页面可能短暂显示“启动中/监听中”，应以随后出现的错误状态和日志为准。
- Android native 识别队列容量为 1。识别线程忙碌时，新的音频请求会被丢弃并记录 `Audio queue full`，不会无限堆积。
- `rescue` 策略主要控制 Java 层的模型目录选择；如果 `qwen3-asr-0.6b` 旁边同时存在完整的 `qwen3-asr-0.6b-qnn` 包，native 自动探测可能仍优先尝试 Qwen3 QNN。因此它不是严格的“强制 CPU”开关。
- `test_mobile_qnn_backends.sh` 的 QNN runtime/Skel 缺失目前以 warning 为主；活动 backend 与预期不一致时也会告警后继续，并不是所有失败都会让脚本退出非零。
- 该脚本默认只验收 `standard -> sensevoice_qnn` 和 `fast -> paraformer_qnn`，不覆盖 FireRed、Zipformer、Qwen3 或所有 Compose 控件。
- Android pressure suite 支持 `--min-responses`。将其设置为小于发送数量时可以用于诊断部分响应，但不能当作“所有请求均成功”的完整验收。
- QNN 相关的实际结果受设备 SoC、vendor Skel、QNN/QAIRT 版本、模型转换参数和运行时库组合影响；源码中的静态检查不能替代目标设备上的完整 WAV/压力测试。
- Android native server 当前固定监听 `27000`；PC 端使用 `config.json`/`src/common/config.h` 的 `network.port` 并据此建立 ADB forward。当前通用配置默认值是 `18080`，发布或运行前必须确认 PC 端口、ADB forward 和 Android 端口一致。

## 许可证

PocketVoice 采用 Apache License 2.0。二进制包内包含的第三方组件和模型文件遵循各自许可证，详见 `THIRD_PARTY_NOTICES.txt` 及 `licenses/`。
