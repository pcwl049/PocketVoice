# Qwen3-ASR AR1 在 Snapdragon 8s Gen 4 上的实验

这里提供验证过的 Android ARM64 独立 runner 和汇总数据。测试设备为 Redmi Turbo 4 Pro，SM8735 / HTP v73，QAIRT 2.52.1.261105。应用接入方式见本文最后一节。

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

用 qwen3-ar1-17 或 qwen3-ar1-17-256 运行匹配的 1.7B 模型包。runner 输出每个 token、EOS、各阶段耗时及 RPC 设置回执。应用内的热状态选择与逐句轮询释放见下节。

## Android 应用接入

本地接入版本把 W8A16 分块图接到 PocketVoice 原有的 PCM 识别入口。Android
12+ 的 SM8735 设备使用带 QAIRT 2.52.1 的 QNN APK。模型包放到应用
外部文件目录的 models/ 下，使用以下目录名和 qwen3_ar1.txt 内容：

| 目录名 | qwen3_ar1.txt |
|---|---|
| qwen3-asr-0.6b-ar1 | 06-128 |
| qwen3-asr-1.7b-ar1 | 17-128 或 17-256 |

除 runner 所用文件外，应用模型包需包含 tokenizer/vocab.json、
tokenizer/merges.txt 和 tokenizer/tokenizer_config.json。配置的
added_tokens_decoder 应保留原模型的特殊标记映射，其中 <asr_text> 的
ID 为 151704。所有 shared 图直接放在对应模型包目录内。

安装模型包后，使用现有 Qwen3 兼容档入口。两个包同时存在时优先 1.7B。
同级的 qwen3-asr-0.6b CPU 模型可用于初始化失败或片段超出 AR1 预算的
兜底。CPU 模型配置热词时沿用该 CPU 识别路径。单条识别开始时读取 Android
热状态，温度状态为无或轻度时尝试 Turbo 和 9999 µs 轮询，中度以上或读不到
状态时用 Nominal。识别结束会把长轮询恢复到 0 并释放 HTP 性能票。

接入验收使用独立包名的 APK，经现有 TCP 音频协议送入 WAV。0.6B/128、
1.7B/128、1.7B/256 和 0.6B 模型目录自动发现各测 3 例，12 次文本结果与
独立 runner 一致。每次都观察到 Turbo 票和轮询启用，以及识别完成后的轮询
归零。真机未进入中度热状态，实际升温触发的 Nominal 回退尚待验收。

### TCP CANCEL 与 HTP 图内中断

每条音频请求单独持有 QNN 同步中断信号。运行库缺少所需接口或能力时，
仍在图调用边界检查取消。信号触发线程在图调用返回后退出，随后释放信号；
取消期间的图输出不交给解码器，下一条请求重新初始化 KV。

2026-12-02 在 onyx 上用 0.6B/128 验证。发出 7 秒请求 341，看到音频窗
启动后在同一 TCP 连接发送 CANCEL，再发送 5.1 秒请求 342。隔离 Debug
和隔离 Release 的 `layer0_ar1` 都返回 QNN 6031，RPC 轮询归零。341
没有 FINAL；同一连接首个响应属于 342，与各自基准文本的 67 字节完全
相同，随后 400 ms 未见迟到帧。另测空音频、超长音频和 1.7B/128 模型
切换，两个版本均正常 STOP 并关闭监听。单独一轮 Debug 的服务 STOP
也在 `decoder_ar64` 图内触发 6031。两次更早的 TCP 触发只命中图间
边界，保留日志用于复核。

构建使用 `assembleDebug` 和 `assembleRelease`，Gradle 单 worker、JVM
上限 768 MiB，QNN 开启。隔离 Release 禁用故障注入并使用测试签名，
安装前由 `apksigner verify` 验证，安装后与主机 APK 逐次核对 SHA-256。
`scripts/verify_release.bat --static-only` 通过。复现用实验脚本
`pocketvoice-run-apk-graph-abort.ps1 -WireCancel` 和
`pocketvoice-run-apk-signed-release.ps1 -WireCancel`。原始证据见本地
`build/graph-cancel-validation` 下的构建日志、APK、探针与录制目录。
本次覆盖签名测试包的短测；生产签名、自然升温降档与同版前台长测仍待验收。


### HTP 投票与轮询的离线回归

在 Debian 使用 QAIRT 2.52.1 头文件和模拟的 QNN 接口执行
`QNN_HEADERS=/path/to/QAIRT/include/QNN bash scripts/test_mobile_ar1_utterance_vote.sh`。
测试直接运行 APK 使用的投票类，覆盖低热状态下的 Turbo 与 9999 µs 轮询、
中度及更高热状态和读数错误时的 Nominal、禁用轮询、配置失败与异常退出。
模拟的轮询设置部分失败时，先请求清零，再降到 Nominal；如果清零失败，
析构时会在销毁投票 ID 前重试。已单线程编译并链接 Android arm64 原生库。
此处验证配置调用及顺序。自然升温时的设备状态与新版签名包仍待真机核验。

### 同一新版签名 APK 的短测与前台长测

2026-12-02 重新测试提交 `237ba85` 的隔离 Release，安装前后核对相同
APK 指纹。首轮取消落在图调用边界，段 341 正常取消和清零轮询，随后
同一连接恢复。第二轮在 `decoder_ar64` 捕获 6031，取消段无输出，
下一段恢复的 67 字节文本与基准相同。空音频、25 秒超长音频、
识别中 STOP、0.6B→1.7B 切换及两次关闭监听全部通过。
原始记录位于 `build/graph-cancel-validation/signed-release-237ba85-short-20261202-161708/`。

同一文件通过长测工具的短测、音频、参考文本及模型清单预检后开始前台
运行。测试开启识别 trace、关闭 RPC 轮询，间隔约 25 秒发送 5.1 秒
录音。25 条连续识别和参考文本一致，最后一条在 641.7 秒返回。
Android 事件记录在第约 11 分钟暂停测试 Activity，工具终止并确认
卸载隔离包、移除转发及关闭监听。本轮未达到 30 分钟和结尾 STOP
门槛。部分样本的响应 P50/P95 为 878/895 ms，热状态持续为 0。
三次同进程资源采样的最大 RSS 高水位为 598,544 KiB，最大采样 PSS
为 124,527 KiB。归档位于
`build/graph-cancel-validation/signed-release-237ba85-soak-20261202-161756/`。

Git 中的[同包验收记录](evidence/signed-release-237ba85-lifecycle.json)保留了安装包与夹具指纹、短测结果及长测的 25 条响应耗时和温度读数。

长测工具在失败时记录测试 Activity 的暂停事件。若确认同一次系统启动、
本轮启动的隔离服务仍存在且进程身份匹配，会先尝试 STOP，再移除转发、
卸载隔离包并验证清理。启动后还未监听的情况单独记录服务和监听退出，
达时长后的 STOP 仍要求原生引擎与前台服务两条日志。主机模拟已覆盖
正常 1800 秒末尾 STOP、离开前台、STOP 出错、进程更换、启动未监听
和系统启动标识变化。同包复测中，31/31 条识别与参考一致，最后一条于 816.2 秒返回。最近任务界面进入前台，测试 Activity 于 18:03:44.647 暂停。工具在同一进程发出 STOP，2.78 秒内确认引擎、服务及监听退出，随后验证转发已移除、隔离包已卸载。该轮验证了中断清理；连续 1800 秒仍待验收。逐条读数见上述同包验收记录的 `soak_retry`。

长测工具现在将每次请求开始的单调时间写入 `responses.jsonl` 的 `request_at_s`，并在成功摘要中保存 `final_request_started_at_s`。两者都从本轮长测起点计秒。`elapsed_s` 和 `end_request_at_s` 仍指响应返回时刻。生成离线报告用 `python scripts/report_ar1_release_soak.py <长测目录> <同一 APK 的短测目录> --cpu-hz 100`（100 是本机型实测的时钟节拍）。报告要求末条请求起始至少 1800 秒，并核对回包文本、正常 STOP 日志及 30 秒确认时限。旧格式用响应返回时刻减去其耗时得到起点下界；下界不足时无法用旧回执证明通过。以上调整只涉及 PC 端测试工具。

### AR1 显式 CPU 回退

当 AR1 包旁同时安装完整 Qwen CPU 包和旧 QNN 包时，通用模型探测会优先尝试旧 QNN，即使传入空的运行时目录。热词优先走 CPU、AR1 初始化失败和单句推理失败这三条路径现在直接创建 Qwen CPU recognizer，沿用 CPU 模型目录、热词、线程数和解码配置。单句重试仍是局部实例，下一句继续使用原 AR1 服务。普通模型启动仍沿用原探测顺序。

Debian 宿主回归测试编译实际 `stt_engine.cpp`，用同置的三套文件夹具和记录调用的后端工厂覆盖八种情况。修改前的三条显式回退各调用一次旧 QNN 工厂再调用 CPU；修改后均只调用一次 CPU。健康 AR1、取消、缺少 CPU 包、CPU 创建失败及普通探测也通过。运行 `bash scripts/test_mobile_ar1_cpu_fallback.sh`；可用 `SHERPA_INCLUDE` 和 `KNF_INCLUDE` 指定库头文件目录。此测试测路由、取消及失败传播；识别结果由测试工厂提供。

ARM64 QNN 的隔离 Release 已串行构建并通过 APK v2 验签，安装包位于 `build/graph-cancel-validation/cpu-routing-release-20261202/app-release.apk`（SHA-256 `fbde0416d178291490ffd4d98692545b95d3adb53bb6df20ad12816125e660dd`）。包名为 `com.stt.mobile.ar1validation`，使用与旧验收包相同的测试证书。该新包尚待真机短测和连续前台长测；原签名包及其两次中断记录单独保留。

### 当前验收包的模型与证据

`build/graph-cancel-validation/cpu-routing-release-20261202/run-acceptance.ps1` 默认在宿主预检，加 `-Run` 才安装测试包。短测逐件核对 0.6B/128、1.7B/128 图包和 tokenizer；长测核对 0.6B 与短测使用的是同一模型，且 APK 安装文件是同一签名产物。长测最后一条请求须在 1,800 秒后开始，首尾各有同进程资源采样，正常 STOP 后核对隔离包、监听端口、ADB 转发及暂存目录均已清理。首 Head 计时按实际样本数报告。

0.6B 的短测和长测固定使用 `baseline-manifest.json` 原版 Head（SHA-256 `b4b539ed3047591ec9687ed4d118b2e6dbf38d8742a127715d8c1138b408a38d`）。研究侧 ASCEND 全量对照为 1,315 条、1,410 段，原版 Head 相对 BF16 增加 60/11,614 个编辑，即 **+0.517 个百分点**，高于路线的 +0.5 研究目标。独立覆盖版 Head（`72815aefb913a3318a122f1b074b10a3a6b62b337fca434bcf3461a855c5e20d`）的 **+0.362 个百分点**来自另一套图包。该图包改变了部分 token 序列，若用于 APK 应生成与该图包绑定的短测和长测夹具。

短测的真机图中断 6031 用例属于取消路径，验收取消段无输出、轮询归零和同连接恢复。stager 只部署 AR1 图包，签名包的实际 CPU 模型回退仍缺真机验证。三条显式 CPU 路由目前由宿主后端工厂回归覆盖。

**CPU 回退输入对照。** 在 Debian 用 Sherpa-ONNX 1.13.7、两线程和 APK 同配方的 0.6B CPU ONNX 模型重放 `zh-short-alt.wav` 及冻结的 `capacity-speech-8p4.wav`。两条均返回非空文本，容量夹具的 134,400 帧 SHA-256 与 1.7B 短测一致。两次解码耗时约 2.65、4.20 秒，仅代表该 Debian 运行。`python scripts/replay_ar1_cpu_fallback_reference.py <CPU模型目录> <正常WAV> <容量WAV>` 可复算，归档记录三个 ONNX、三个 tokenizer 文件、两个输入与原始文本的来源。Android 的运行时、后处理及耗时还要在签名包上验证。[CPU 宿主回执](cpu-fallback-reference.json)

同包真机容量用例需要另起一轮，先在隔离应用的 1.7B AR1 图包旁暂存 `qwen3-asr-0.6b` CPU 模型，再启动 1.7B。普通输入先确认走 AR1。容量音频应完成四次 Head、触发 `AR1 token budget exhausted before EOS`，随后记录 `qwen3_asr_cpu` 初始化和 `Qwen3 AR1 utterance retried on CPU`，并在原连接收到非空响应。下一条普通输入继续与同轮 1.7B AR1 基准对齐。原短测仍单独保留无 CPU 资产时的拒绝及恢复结果。

使用 `verify_ar1_release_short.ps1 -CpuFallbackModel <CPU模型目录>` 启用独立用例，APK、冻结模型清单、暂存器和容量 WAV 参数沿用原短测，使用新的回执目录。主机预检先按 Debian 回执核对六个 CPU 文件的摘要。实际运行只安装测试用 1.7B/128 和 CPU 资产，暂存后再核对设备上的文件。用同一连接发送 401（AR1）、411（容量触发 CPU）和 412（AR1 恢复），并按同一进程、段号、返回文本和日志核对顺序。该模式的回执用于 CPU 回退，连续前台长测仍使用标准短测回执。

短测在监听关闭、ADB 转发移除、暂存目录清理且隔离包确实卸载后写入
`cleanup.json`。新长测启动前检查标准短测的清理回执。三项设备测试结束后，
执行 `python -B scripts/report_ar1_release_soak.py <长测目录> <标准短测目录> --cpu-receipt <CPU回退目录>`
生成联合报告。报告核对同一签名 APK 和设备、两轮短测的 1.7B 图包清单、
CPU 模型清单，以及原始日志中四次 Head、CPU 重试和恢复 AR1 的顺序。

也可向 `verify_ar1_release_acceptance.ps1` 传入
`-CpuFallbackModel <冻结 CPU 模型目录>`。统一入口先做模型预检，
完成标准短测和连续长测后，以同一签名 APK 单独运行 CPU 回退短测，
将回执写入 `cpu-fallback/` 并加入联合报告。加 `-PreflightOnly` 可在
宿主机检查三组输入。

长测为每个请求分配独立段号，沿用冻结的音频数据和预期文本。
报告按段号将请求前后的 Android 热状态与同一 PID、线程的 QNN
投票日志对应，并单列样本覆盖率。旧签名包两轮中断记录分别可
归属 22/31 和 20/25 条投票，42 条均为 Turbo、禁用轮询。
旧记录的热状态在请求返回后采样，保留为单独汇总。现有签名包
未在原生投票日志中记录决策时的热状态或走 Nominal 的原因。
因此请求前后的热状态和投票档只能作为联合观测。自然热降档
的归因仍需要原生决策采样与原因回执。

后续诊断构建在开启 `ar1-trace.txt` 时，随请求写入
`HTP decision`，包含原生采样的热状态、分支原因、QNN 投票结果与
RPC 轮询设置。系统热档选择、强制 Nominal、采样失败、Turbo 投票
拒绝及 RPC 配置失败分别记录。长测采集器会保留这条记录。
宿主测试核对诊断字段，并检查原有 QNN 调用、轮询复位和释放顺序。
已用独立产物 `build/graph-cancel-validation/h05-native-thermal-release-20261203/app-release.apk`
增量构建并通过 APK v2 验签。与原验收包的对比中，非签名载荷仅
`libstt_native.so` 有变化，测试证书相同。新包的标准短测、配对长测
夹具和独立 CPU 回退均通过宿主预检。两份签名包各自保留。
[构建与验签回执](evidence/h05-native-thermal-release.json)

12 月 3 日，同一诊断 APK 已通过标准真机短测。首轮四次 wire CANCEL 都
在图边界生效，均在原套接字恢复，但没有图内中断。探针加入两个较早的
音频阶段触发点后，同包复测的段 349 取得 QNN 6031 与轮询复位证据，
段 350 在同一套接字返回参考文本。空输入、超长、STOP、同进程切换
1.7B、容量耗尽后恢复及卸载检查也通过。原始回执位于
`build/graph-cancel-validation/h05-native-thermal-release-20261203/acceptance-20261203-071507/short/`。

同包前台长测 **68/68** 条匹配文本和首 Head，末条在第 1,801.10 秒发出，
无 Activity 暂停。请求 P50/P95 为 1,061.92/1,161.21 ms，首 Head 为
191/202 ms。STOP 在 2.11 秒内确认，监听、转发、暂存和安装状态均按隔离
验收要求清理。进程 RSS 高水位 598,916 KiB，采样最大 PSS 125,669 KiB。
充电期间电池 36.1–37.9 °C，68 次原生决策均为热档 0、Turbo 且关闭轮询，
本轮没有自然热降档，也没有放电能耗样本。

独立 CPU 回退复用同包和同一 1.7B 图包。模型传输中断后重新校验已上传
文件并继续。段 411 在四次 Head 后触发容量回退，同一连接获得 CPU 文本，
段 412 恢复 HTP，正常 STOP 后通过卸载检查。联合报告可从
`build/graph-cancel-validation/h05-native-thermal-release-20261203/PocketVoice-H05-signed-APK-acceptance-20261203.zip`
解包后运行 `python -B scripts/report_ar1_release_soak.py soak short --require-current-evidence --cpu-hz 100 --cpu-receipt cpu-fallback` 复算。
[联合验收摘要](evidence/h05-signed-apk-acceptance-20261203.json)

复现时在 `src/mobile` 使用 `gradlew.bat --offline --no-daemon --max-workers=1
--init-script <隔离签名配置> -PsttUseQnn=true -PsttQwenProbes=false :app:assembleRelease`。
隔离配置沿用原验收包的 Release 测试证书及 `com.stt.mobile.ar1validation` 包名。

长测报告的 `native_htp_thermal` 汇总原生采样和分支原因。只有相邻
两条成功请求分别记录低热档（0/1）接受 Turbo 和高热档（2–6）因
系统热状态接受 Nominal，才在 `natural_downshifts` 中记一笔。
缺行、强制档、投票拒绝或其他线程的日志不会计入。报告保留 Turbo
使用的轮询配置，供区分隔离长测和正式启用轮询的运行。

新长测的正式验收要求每条回复都有同 PID、线程和段号的首 Head
完成记录，并在本轮识别成功前出现。每条回复后保存筛选过的日志，
与最终进程日志互补，避免只依赖结束时仍留在 logcat 的尾部。
报告会拒绝只有缓存回复、缺少首 Head 或关联到
其他段号的回执。Debian 已用实际 C++ 服务和冻结 PCM 验证连续
三个不同段号的协议往返，并验证响应段号不匹配会被拒绝。

当前长测为每条请求保留发出前的顶层 Activity、屏幕状态、锁屏状态及
进程身份，在最后一条回复后再保留一次同类读数。成功采集仍会留下空的
`foreground-events.log`，表示系统事件查询已执行且没有匹配的暂停记录。
严格报告要求这些回执完整，并拒绝有暂停记录、读数显示锁屏或进程身份
变化的归档。早期归档仍可沿用原来的非严格报告入口。

### 0.6B 覆盖版 Head 验收候选

`prepare_ar1_covered_head_fixture.py <冻结清单> <M0 ZIP> <覆盖版实验目录> <原配对回执目录> <FINAL 音频帧> <新夹具目录>` 生成独立的 `manifest.json`、暂存资产清单和预期响应。它比对覆盖版 `covered.bin` 与全量 ASCEND 回执的摘要，核对短测 WAV、真机 runner WAV 和长测协议帧的 PCM，并重读原版、覆盖版 runner 日志。实际 81,600 帧对应的 17 个 token（含 EOS）逐项相同，因此沿用原 APK 的预期文本。派生夹具仍须由同一签名 APK 的短测和长测实证。

用 `prepare_ar1_release_stager.py --model-06-head <设备上已校验的覆盖版 Head>` 生成候选 stager，其余参数沿用冻结配置。然后给 `verify_ar1_release_acceptance.ps1` 传入该 stager、候选 `-ModelManifest` 和 `-FixtureReceipt`，APK、1.7B 容量夹具及音频帧沿用原版验收配置。覆盖版 Head 只暂存到隔离测试路径，结束后清理。原版 Head 保留为默认配置。
