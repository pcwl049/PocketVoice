<div align="center">

# PocketVoice

**面向 VRChat ChatBox 的全离线双端语音转文字桥接工具**

PC 负责收音与 VAD 分段 · 手机 NPU 负责本地离线 ASR · 毫秒级直推 VRChat OSC ChatBox

[![C++23](https://img.shields.io/badge/C%2B%2B-23-00599C?logo=cplusplus&logoColor=white)](https://en.cppreference.com/w/cpp/23)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Android%20arm64-2ea44f)](#源码构建)
[![NPU](https://img.shields.io/badge/Qualcomm-QNN%20HTP%20%2F%20QAIRT%202.52-3253DC)](#qnn--htp-兼容性)
[![UI](https://img.shields.io/badge/Android%20UI-Jetpack%20Compose-4285F4?logo=jetpackcompose&logoColor=white)](#android-端)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](#许可证)

</div>

---

```text
Windows PC (WASAPI + FireRedVAD / Silero)
    │  USB ADB Forward / TCP (27000) · 二进制分帧协议 (wire_codec)
    ▼
Android 端 (Qualcomm QNN HTP / ONNX Runtime / CPU Fallback)
    │  返回识别文本 + 情绪 + 事件 + Segment ID
    ▼
Windows PC (过滤 / 格式化 / 队列去重) ──► VRChat OSC (/chatbox/input & /typing)
```

## 核心特性

- **完全离线，把算力卸载到手机 NPU**：无需云端 API、不占 PC 显卡/CPU 算力，手机端通过 Qualcomm QNN HTP 在 DSP 上跑本地 ASR 模型。
- **现代 C++23 双端架构**：PC 端（MSVC `/std:c++23`）与 Android Native（NDK r29 / Clang 21 `-std=c++23`）共享基于 `std::span<const std::byte>` + `std::expected` 的强边界协议编解码器（`src/common/wire_codec.h`）与类型安全配置解析器（`src/common/config.h`）。
- **多后端与自动兜底**：支持 SenseVoice QNN（默认生产）、FireRedASR2-CTC QNN / CPU、Paraformer QNN / XNNPACK、Qwen3-ASR 等多种路线，模型缺失或 NPU 初始化失败时自动平滑回退 CPU。
- **QAIRT 2.52.1 HTP 特性适配**：兼容 QAIRT 2.52.1 编译并向下兼容已部署的 QNN 2.x（如 2.32 / 2.44）运行时；FireRed QNN Direct 路径支持版本化 Context Binary 缓存与可选 HTP 图优化（DLBC 权重压缩、VTCM retention、cached weights）。
- **开箱即用的双端控制面**：
  - **Windows 端**：WASAPI 麦克风 / 播放回环采集、FireRedVAD（内置 Silero VAD 兜底）、预滚缓冲、WebView2 状态页（默认 `http://127.0.0.1:8766/`）、ChatBox 过滤/情绪 emoji/防重复/自动清空队列。
  - **Android 端**：Jetpack Compose V4 面板、前台常驻服务（`PARTIAL_WAKE_LOCK` + `START_STICKY`）、SAF ZIP 模型包安全导入、后端策略热切换、音频内容哈希缓存。

> 完整历史变更见 [`CHANGELOG.md`](CHANGELOG.md)。大型模型文件、QAIRT SDK 与第三方二进制库不纳入 Git 仓库，需按下方指引单独准备。

---

## 快速上手（预览包）

1. **安装手机端**：在 Android 设备（`arm64-v8a`）安装 `app-signed.apk`（或发布包内的 Android APK）。
2. **导入模型**：打开 App → **高级 → 导入模型包**，选择对应后端的 ZIP 模型包（默认推荐 SenseVoice QNN），或手动部署到 `/sdcard/Android/data/com.stt.mobile/files/models/<模型目录>/`。
3. **启动手机服务**：确认界面识别到的实际后端，点击启动（监听 `TCP 27000`）。
4. **连接电脑**：USB 连接手机并开启 USB 调试，在 Windows 运行 `stt_pc.exe`（自动通过 ADB 建立端口转发）。
5. **打开 VRChat**：在游戏内开启 **OSC** 与 **ChatBox**，在 PC 控制页选择录音设备（或播放回环）即可开始说话。

---

## Android 识别后端

在 App「高级 → 后端策略」中可切换偏好策略。**界面显示的“实际使用”为最终生效后端**，缺失模型或 NPU 不可用时会自动尝试回退。

| 策略 | UI 名称 | 推理后端 | 模型目录与必需文件 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `auto` | 自动 | 自动探测可用模型 | 按优先级扫描 `models/` | 默认策略 |
| `standard` | 标准中文 | **SenseVoice QNN** | `models/sensevoice/`：`tokens.txt` + `libmodel.so` 或 `model.bin` | **当前默认生产路径**，支持 `language=auto`、ITN、情绪与事件标签 |
| `firered_qnn` | FireRed NPU | **FireRedASR2-CTC QNN** | `models/fire-red-asr2-ctc-qnn/`：`libmodel.so` 或 `model.onnx` + `tokens.txt`（可选 `cmvn.txt`） | HTP 路径，`libmodel.so` 优先，失败回退 ORT QNN EP / CPU |
| `firered` | FireRed CPU | FireRedASR2-CTC CPU | `models/fire-red-asr2-ctc/`：`model.int8.onnx` + `tokens.txt` | 界面明确选择 CPU，缺少模型时提示先导入 |
| `fast` | 极速 | Paraformer QNN | `models/paraformer-qnn/`：`libencoder.so`、`libpredictor.so`、`libdecoder.so`、`tokens.txt` | HTP 分段 CIF 路径 |
| `mixed` | 兼顾中英 | Paraformer XNNPACK | `models/paraformer-offline/`：`model.int8.onnx` 或 `model.onnx` + `tokens.txt` | XNNPACK 加速，失败回退 CPU |
| `rescue` | 兼容兜底 | Qwen3-ASR CPU | `models/qwen3-asr-0.6b/`：`conv_frontend.onnx`、`encoder.int8.onnx`、`decoder.int8.onnx`、`tokenizer/` | 兼容兜底路径 |
| `zipformer_qnn` | Zipformer（实验性） | Zipformer-CTC QNN | `models/zipformer-ctc-qnn/`：`libmodel.so` 或 `model.bin` + `tokens.txt` | 实验性路径，不建议用于生产 |

> 代码同时保留 Zipformer-CTC CPU（`models/zipformer-ctc/`）、传统 Paraformer CPU 与 Qwen3-ASR QNN（实验性，默认关闭启动诊断探针，需调试时通过 `-PsttQwenProbes=true` 开启）。

---

## PC 端命令行参数

```text
--audio-loopback       使用 Windows 系统播放回环作为输入
--audio-device-id ID   指定录音设备 ID
--list-audio-devices   列出可用录音设备并退出
--chatbox-dry-run      仅输出格式化结果，不向 VRChat 发送 OSC
--simulate-input       使用模拟音频输入进行联调
--no-webview           仅运行后台采集与 HTTP 状态接口（默认 http://127.0.0.1:8766/）
```

---

## QNN / HTP 兼容性与可选调优

默认目标平台为 Qualcomm SM8735（骁龙 8s Gen 4）：

```text
soc_id: 85   |   dsp_arch: v73   |   vtcm_mb: 8
```

不同芯片必须在模型目录中放置覆盖文件（`qnn_soc_id.txt` / `qnn_dsp_arch.txt` / `qnn_vtcm_mb.txt`）或通过环境变量（`STT_QNN_SOC_ID` / `STT_QNN_DSP_ARCH` / `STT_QNN_VTCM_MB`）调整，**切勿在 SM8735 上使用 `v79`**。

### 运行时库要求
QNN 推理需要匹配设备架构与 SDK 版本的运行时库：`libQnnHtp.so`、`libQnnSystem.so`、`libQnnHtpNetRunExtensions.so`、`libQnnHtpV*Stub.so`，以及与版本严格匹配的 `libQnnHtpV*Skel.so`（通常取自设备 `/vendor/lib/rfsa/adsp/` 或对应 QNN 版本包）。

### FireRed QNN Direct 高级选项（默认关闭）
在 FireRed Direct 模型目录下放置 `qnn_ep_options.json` 可按需开启缓存与 QAIRT 2.52.1 HTP 图优化（建议在目标机型实测验证后再启用）：

```json
{
  "context_binary_cache": true,
  "dlbc_weights": false,
  "vtcm_retention": false,
  "cached_weights": false
}
```

- `context_binary_cache`：启用版本化 Context Binary 缓存（按模型指纹 + QNN 版本 + SoC/DSP + 图选项绑定，不匹配或损坏自动重建），显著缩短二次冷启动耗时。
- `dlbc_weights` / `vtcm_retention` / `cached_weights`：对应 QAIRT 2.52.1 `QnnHtpGraph.h` 的权重带宽压缩、跨推理 VTCM 保留与 TCM 权重钉住选项。

---

## 源码构建

### Windows PC 端

**依赖**：
- Visual Studio 2022 / 2026 Build Tools（支持 C++23，已验证 MSVC 14.52 / `cl 19.52`）+ Windows SDK
- `Microsoft.Web.WebView2` NuGet 包（位于 `%USERPROFILE%\.nuget\packages\microsoft.web.webview2\`）
- `sherpa-onnx` Windows x64 共享库（默认 `third_party\sherpa-onnx-v1.12.39-win-x64-shared-MD-Release`）
- `models\silero_vad.onnx`（编译期嵌入 `stt_pc.exe` 作为兜底）与可选 `models\fireredvad\`

```powershell
scripts\build_pc.bat
# 产物：build\pc\stt_pc.exe
```

> 若未自动探测到 MSVC / Windows SDK，可手动设置 `VS_DIR`、`MSVC_VER`、`WIN_SDK`、`WIN_SDK_VER`。

### Android 端

**依赖**：
- Android SDK（Platform 34 + Build-Tools）
- Android NDK（推荐 **r29** / Clang 21，完整支持 C++23；向下兼容 r27c）
- `sherpa-onnx` Android `arm64-v8a` 预编译库（`third_party/lib/android/arm64-v8a[-qnn]`）
- QNN APK 构建需 Node.js 和 Qualcomm QAIRT SDK **2.52.1**。打包脚本从同一 SDK 取 Android HTP 库和 v73 Skel。SM8735 设备可直接使用 APK 内置运行时。

```powershell
$env:ANDROID_HOME     = "<Android SDK 路径>"
$env:ANDROID_NDK_ROOT = "<Android NDK 路径>"
$env:QNN_SDK_ROOT     = "<QAIRT SDK 路径>"
$env:ADB              = "$env:ANDROID_HOME\platform-tools\adb.exe"

# 构建 QNN APK（默认）
scripts\build_mobile_apk.bat
if ($LASTEXITCODE -eq 0) { & $env:ADB install -r build\mobile-apk\app-signed.apk }

# 构建纯 CPU APK
scripts\build_mobile_apk.bat --cpu

# 产物：build\mobile-apk\app-signed.apk
```

Linux 环境对应脚本：

```bash
scripts/build_mobile_apk_linux.sh       # build/mobile-linux/PocketVoice-Android-cpu.apk
scripts/build_mobile_apk_qnn_linux.sh   # build/mobile-linux/PocketVoice-Android-qnn.apk
```

---

## 测试与验证

```powershell
# 静态检查与快速回归
scripts\verify_release.bat --static-only

# 跳过 QNN 真机的完整回归
scripts\verify_release.bat --no-qnn

# PC 核心 C++23 原生单元测试（协议编解码 / 配置解析 / 音频队列 / 嵌入 VAD 等）
scripts\test_wire_codec.bat
scripts\test_config.bat
scripts\test_runtime_state.bat
scripts\test_embedded_vad_model.bat

# 真机单条 WAV 端到端测试（需 adb forward tcp:27000 tcp:27000）
node scripts\send_wav_to_phone.js test_audio\zh-intro.wav 127.0.0.1 27000
```

---

## 已知限制

- **异步启动**：Android 前台服务调用 `nativeStart()` 后界面会先显示运行中，模型加载与 `TCP 27000` 监听在后台 native 线程完成，初始化结果以随后刷新的状态与日志为准。
- **队列策略**：Android native 识别队列容量为 1，推理忙碌时新到达的音频段会被丢弃并记录 `Audio queue full`，避免积压导致延迟雪崩。
- **端口对齐**：Android 端固定监听 `27000`；PC 端通过 `config.json`（`network.port`）配置连接与 ADB forward 端口，运行前需保证两端一致。
- **设备差异**：QNN HTP 的实际可用性与延迟高度依赖目标 SoC、vendor Skel、QAIRT 版本与模型转换参数的匹配，切勿跳过真机 WAV 验收直接发布新组合。

---

## 许可证

本项目采用 **Apache License 2.0** 开源。第三方依赖与预训练模型遵循各自协议，详见 [`THIRD_PARTY_NOTICES.txt`](THIRD_PARTY_NOTICES.txt) 与 [`licenses/`](licenses/)。
