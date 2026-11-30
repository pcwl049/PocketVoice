# Qwen3-ASR AR1 在 Snapdragon 8s Gen 4 上的实验

这里提供验证过的 Android ARM64 独立 runner 和汇总数据。测试设备为 Redmi Turbo 4 Pro，SM8735 / HTP v73，QAIRT 2.52.1.261105。PocketVoice APK 仍使用其原有 Qwen 后端。

## 128 槽真机结果

两款模型各测 90 条 ASCEND 中文、英文及中英混说音频，四档共 720 次识别。以下对照是 Nominal 基线到 Turbo + 9,999 µs RPC 轮询。每个设置对基线均为 90/90 完整 token 和 EOS 一致。

| 模型 | AR1 P50 / P95，ms/token | 热整句 P50，ms |
|---|---:|---:|
| 0.6B | 43.58 / 53.16 → 31.88 / 34.96 | 685.18 → 483.89 |
| 1.7B | 72.18 / 81.56 → 56.02 / 60.11 | 1044.47 → 817.75 |

0.6B 快速档还复用每句相同的量化 KV 初始化数据。电池数据为有效放电窗口的整机积分，0.6B 快速档对基线的配对批次能耗比中位数为 0.742（4 对），1.7B 为 1.016（5 对）。进程 CPU 时间约增至基线的 3.4 倍。接电后的窗口已剔除。

1.7B 256 槽另测了 24 条边界样本，Nominal 长轮询和 Turbo 长轮询均为 24/24 完整 token 和 EOS 一致。Turbo 的 AR1 P50 最低（79.42 ms），Nominal 长轮询的 AR1 P95 最低（89.15 ms）。

合并图和 W4 首块出现了 token 变化。跨图查表保持输出一致，整句收益很小。仅在 AR1 开启长轮询减少了短批的进程 CPU 时间，同时增加首 token 延迟，单组电池对照未显示节能。数据见 [results.json](results.json)。

## 构建与运行

在 Windows 使用 Android NDK 29、QAIRT 2.52.1.261105。指定 SDK 位置后从此目录构建：

    .\build-windows.ps1 -Output <build-directory>

runner 接受以下参数：

    <runner> <runtime-dir> <bundle-dir> <max-new-tokens> <rerank> prefill <wav> [wav ...]

模型包与 QAIRT 库需自行准备。runner 读取以下布局：

- 运行时目录包含匹配设备的 libQnnHtp.so、libQnnSystem.so 及其 HTP 依赖，Android 提供 libcdsprpc.so。
- 模型包包含 audio_cnn.bin、audio_window.bin、head.bin、embedding.fp16、mel_filters.f32、rope.raw、norm.raw、prefix.i32 和 suffix.i32。
- shared-0.bin 至 shared-6.bin 各包含 layer0_ar1 和 decoder_ar64 两个图。若单独存放，用 PV_QWEN_CONTEXTS 指定目录。量化 KV 初始化数据位于模型包的 block-0 至 block-6 子目录。
- 0.6B 和 1.7B 的宽度、128/256 槽图和输入资源必须分别匹配相应 runner。输入使用 16 kHz 单声道 PCM WAV。

实测快速档在 Android shell 运行前设置：

    export LD_LIBRARY_PATH="$RUNTIME_DIR" ADSP_LIBRARY_PATH="$RUNTIME_DIR"
    export QWEN_HTP_SHARED_IO=1 QWEN_HTP_PERFORMANCE=turbo
    export PV_QWEN_CONTEXTS="$CONTEXT_DIR" PV_QWEN_SEED_MODE=1
    export PV_RPC_CONTROL_US=100 PV_RPC_POLL_US=9999
    ./qwen3-ar1-06 "$RUNTIME_DIR" "$BUNDLE_DIR" 64 1 prefill "$WAV"

用 qwen3-ar1-17 或 qwen3-ar1-17-256 运行匹配的 1.7B 模型包。runner 输出每个 token、EOS、各阶段耗时及 RPC 设置回执。自动热回退和 APK 生命周期内的轮询释放仍需集成和真机验证。
