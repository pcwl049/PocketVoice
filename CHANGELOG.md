# PocketVoice 更新记录

本文按 Git 历史整理功能演进，当前记录截至 **2026 年 9 月 7 日**。

## 2026-09-07

### Android Compose dashboard

对应提交：`c17d538`

- Android dashboard 从 WebView/HTML 页面迁移到 Jetpack Compose。
- 保留原有深色、全屏、卡片式视觉设计，并补齐状态 chip、启动/停止卡片、最近识别文本、指标、模型信息和日志区域。
- 加入设置 bottom sheet，支持后端策略、ZIP 模型导入和识别缓存开关。
- 用 `ComposeUiHost` 将 Compose UI 与现有 Java service/native 控制边界隔离。
- 增加按钮按压反馈、状态 pulse、背景漂移、文本/指标更新和日志进入动画。
- 增加 Compose 语义标签和按钮角色，便于 UI 自动化和辅助功能定位。

### Android service and lifecycle

- `MainActivity` 改为 `ComponentActivity`，正确提供 Compose 的 lifecycle owner。
- STT 服务继续由 foreground service 持有，不因 Activity 重建而停止。
- 使用常驻低重要性通知、`dataSync` 前台服务类型、partial wakelock 和 `START_STICKY`。
- 停止操作等待 native/service 完成后再回到 `等待`，避免页面长期卡在 `停止中`。
- 后端策略切换会停止服务、重新解析模型并自动重启。
- QNN model library 从外部存储复制到应用内部目录后再加载。
- Android 13+ 请求通知权限。

### QNN build and lifecycle hardening

- Android 构建改为 Gradle wrapper + Kotlin/Compose + CMake。
- Windows、Linux CPU、Linux QNN 构建脚本统一走 Gradle Compose APK 流程。
- QNN 构建支持从环境变量和常用本地 QAIRT/QNN 位置查找 SDK header。
- 调整 QNN backend 初始化和 CPU fallback 的状态展示。
- QNN HTP 默认目标修正为 SM8735 的 `soc_id=85`、`dsp_arch=v73`、`vtcm_mb=8`。

## 2026-09-02

### FireRed QNN model-lib

对应提交：`1076335`、`d1e0897`、`1b3a448`

- 增加 FireRedASR2-CTC QAIRT model-lib HTP 路径。
- 使用 `composeGraphs` 直接执行静态化图，绕过部分 ORT QNN EP 算子验证限制。
- 修复 token 表解析。
- 修复 uint8 输入、NTF `1030 x 80` 输入布局和 alpha/量化相关处理。
- FireRed QNN model-lib 初始化失败时保留 ORT QNN EP fallback。

## 2026-09-01

### SM8735 QNN runtime and acceptance

对应提交：`bc3098e`、`53d53b4`

- 修复 SM8735 环境下 QNN ABI、runtime stack、模型准备和 `im.qnn` 配置问题。
- 将 `libQnnSystem.so` 纳入 QNN APK runtime。
- 为 HTP `soc_id`/`dsp_arch` 增加按模型覆盖文件。
- 增加 SenseVoice QNN 和 Paraformer QNN 真机切换/基准脚本。
- 真机脚本包含 HyperOS 屏幕常亮、forward warm-up、请求节流、root preferences 权限修复和 native 初始化等待。
- 增加 QNN startup smoke、backend 名称检查和基准文本/CER 对比流程。

## 2026-08-31

### FireRed backend and evaluation tools

对应提交：`3c3cb61`、`3d2d8d3`、`9e23b88`

- 增加 FireRedASR2-CTC ORT QNN EP backend。
- 增加多模型 CER evaluation 工具。
- README 增加 FireRed、SenseVoice、Paraformer 等移动端 backend 矩阵。
- 完善 QNN model、HTP 配置和参考推理 gate。

## 2026-06-20

### PC UI and ChatBox filtering

对应提交：`f74a131`

- 改进 PC WebView2 状态页面。
- 增加录音设备选择菜单和设备状态。
- 增加 ChatBox 文本过滤、格式化、长度处理和去重。
- 增加发送队列的暂停、恢复、清空、自动清除和状态统计。
- 增加手机连接、OSC、Typing、ChatBox 和事件日志展示。

## 2026-06-17

### 1.1 mobile candidate and QNN packaging

对应提交：`56a2442`、`d825108`

- 准备 1.1 Android mobile candidate。
- 增加 Qwen3-ASR CPU/QNN 代码、tokenizer 和文本后处理。
- 增加模型包打包脚本。
- 移除硬编码 QNN SDK 路径，改用环境配置。
- 补充 Qualcomm QAIRT/QNN notice 和发布包许可证处理。

## 2026-06-12

### Portable build scripts

对应提交：`19f8183`

- 统一 Windows 构建脚本的根目录、SDK、NDK、ADB、Visual Studio 和 Windows SDK 探测。
- 增加跨脚本环境初始化。
- 改进 PC、Android、QNN、模型推送和测试脚本的可移植性。

## 2026-06-11

### FireRedVAD and branding

对应提交：`ce24c11`、`f33273a`

- 增加 FireRedVAD ONNX 流式前端，并保留 Silero fallback。
- 增加 PocketVoice PC/Android 图标和品牌资源。
- README 增加 Windows 录音设备选择说明。
- 为 VAD、模型推送、WAV 回归和发布打包流程补充检查。

## 2026-06-10

### Runtime defaults and cache controls

对应提交：`4dc8e3e`

- 增加 Android 运行状态 snapshot。
- 增加识别缓存开关、命中统计和最近识别历史。
- 改进 PC 音频 buffer、VAD、ChatBox formatter 和相关测试。
- 增加音频 buffer 回归测试。

## 2026-06-09

### Preview foundation

对应提交：`b9547a7`、`8a94c12`、`8acbbdb`、`759a0b3`、`8d219dd`、`aa0e568`、`df537b0`、`cc4a971`

- 建立 PocketVoice Windows -> Android -> VRChat ChatBox 的预览版链路。
- 增加 PC WebView2 状态页、日志和预览包打包。
- 增加 Android 常驻 STT foreground service。
- 增加应用图标并修复 adaptive/legacy icon 的白色圆角问题。
- 增加 ChatBox 文本格式化和第三方许可证/notice。

## 当前已知限制

- QNN 依赖设备 SoC、HTP 架构、QAIRT/QNN SDK、runtime 和 vendor Skel 的精确匹配。
- 当前默认 HTP 配置针对 SM8735 (`85/v73`)；其他设备必须单独配置和验收。
- QNN 模型和第三方 runtime 不随源码仓库发布。
- Qwen3 QNN 当前存在 HTP KV cache 兼容问题，不作为生产推荐路径。
- Zipformer QNN 仅用于实验和真机测试，界面必须显示 `Zipformer（实验性）`。
- `test_mobile_qnn_backends.sh` 的策略切换需要 rooted Android；普通 App 使用不要求 root。
- foreground service 启动和 native engine 初始化是异步的，启动失败时可能存在短暂的运行状态窗口，应同时查看 native 状态和日志。
- Android native `AudioJobQueue` 容量为 1，识别繁忙时会丢弃新请求并记录 `Audio queue full`。
- `rescue` 不是绝对的 CPU 锁定；邻近 Qwen3 QNN 模型包可能被 native 自动探测。
- QNN runtime/Skel 缺失在当前真机脚本中主要产生 warning；预期 backend 不匹配或部分响应也可能继续生成结果文件。
- 真机脚本默认只覆盖 SenseVoice QNN 和 Paraformer QNN；pressure suite 允许降低 `--min-responses`，部分响应通过不能代表全量通过。
- Android native server 固定监听 `27000`，而通用 `NetworkConfig` 默认值仍为 `18080`；发布配置必须显式保证 PC 端口和 ADB forward 与 Android 端口一致。
