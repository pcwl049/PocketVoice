# Qwen3-ASR AR1 在 Snapdragon 8s Gen 4 上的实验

下文用 `$EVIDENCE` 指报告归档根目录，`$EXPERIMENT_SCRIPTS` 指本地实验脚本目录，`$DEBIAN_BUILDS` 指 Debian 转换产物目录。仓库内的复现工具见本文末尾。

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

## ASCEND 全量精度与基线复现

以研究提交 `41485cb` 重建 0.6B、1.7B 的 128 槽 runner 和 1.7B 的 256 槽 runner，三者与归档二进制逐字节一致。128 槽两款模型各取归档中的 90 条，分别复跑 Nominal 和 Turbo + 9,999 µs。256 槽单独复跑 24 条边界样本的两个档位。合计 408 次，token 序列和停止原因全部匹配。全量评测中的重叠 90 条也分别和两款模型的 Nominal 归档逐条匹配。

全量评测使用 CAiRE/ASCEND 官方 test 划分（修订 `737e9800ae31be9932ba8464c80366559bd28424`）。两款 128 槽 HTP 模型以 Nominal 运行，对照为本地 Hugging Face 模型的 BF16 greedy 解码。双方生成上限均为 64 token，共用参考文本、计分归一化和分段清单。对超过 6.3 秒的 95 条音频作近等长、无重叠分段，共得到 1,410 段，逐字节核对确认分段覆盖了原始 PCM。

| 模型 | 全量 MER | 中文 CER（685 条） | 英文 WER（257 条） | 混说 MER（373 条） |
| --- | ---: | ---: | ---: | ---: |
| 0.6B | 12.05% → 12.57% | 8.07% → 8.40% | 22.18% → 22.49% | 13.14% → 13.86% |
| 1.7B | 11.40% → 11.18% | 7.28% → 7.42% | 21.48% → 21.48% | 12.62% → 12.04% |

表中箭头从 BF16 指向 HTP。全量 MER 按全部参考计分单位汇总。0.6B 全量 MER 增幅为 0.517 个百分点，略高于 0.5 个百分点的研究目标。1.7B 的 BF16 样本 `00361` 有一段达到 64 token 上限，正式结果保留该样本。其余 1,314 条音频均在双方正常结束，HTP 的全量 MER 高 0.009 个百分点。

用原计分器重新核对 0.6B 的全部 1,315 条、1,410 段。BF16 和 HTP 分别为 1,400 和 1,460 处编辑，共 11,614 个参考计分单位。0.5 个百分点最多容许净增 58 处，实际净增 60 处。按一条录音各段最早发生分歧的位置分组，正文标记前 48 条、正文首位 55 条、后续 508 条，分别净增 16、15、29 处编辑。另有 704 条所有段的 token 完全相同，计分文本也相同。该分组定位首次分歧的位置，后续编辑可能受同一条录音的多处变化影响。重算入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-ascend-first-difference.py <archive> <score_ascend.py> <output>`，逐条结果为 `ascend-06-first-difference.json`。AgentIO 请求 `c8e98f52-527e-4d36-963f-5fde892a6f8d` 独立复核精确门槛和分层口径。

从正文前分歧组选择 8 条诊断录音，在 Debian 用相同 BF16 checkpoint 重放。逐条跑自由 greedy、强制原 BF16 语言 token 和只强制真机语言 token 三组。前两组均逐 token 复现冻结 BF16 的 7 条进入比较。仅替换语言 token 后，`00989` 完整复现 HTP token 和 EOS；`00226` 的编辑数同样从 6 到 12，后续序列仍不同；`00025` 从 9 到 2，HTP 为 1；`00553` 从 5 到 7，HTP 为 0；另三条分数未动。七条均以 EOS 完成。`00199` 的 Debian 自由 greedy 在索引 23 与冻结 BF16 不同，保留回执并排除该条的干预比较。结果说明语言 token 足以复现个别反例，也存在必须追踪正文生成的反例。全量计分口径和门槛保持原样。复现入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-language-token-control.py <staged-cases-dir> <checkpoint>`，输入清单和 8 条 WAV 存在 Debian 的 `qwen06-language-token-control-Wh39hi53/`，逐条回执为 `ascend-06-language-token-control.json`。

正文分歧另选 12 条单段诊断录音。在中文、英文、混说各自的正文首位和后续分歧组，各取编辑数改善最大及恶化最大的一条。Debian 用原 0.6B checkpoint 自由生成，10 条逐 token 复现冻结 BF16；`00159` 和 `00297` 的自由对照不同，留档并排除干预比较。对其余 10 条只在共享前缀后的首个不同位置换入 HTP token，再恢复 BF16 greedy。10 条均 EOS，7 条完整复现 HTP token，9 条复现 HTP 的编辑数。强制前两路在同一前缀的分数完全一致，HTP token 在 BF16 全词表排第 2 的有 9 条、第 3 的有 1 条。结果为诊断选样，不能估算全量收益。命令用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-body-token-control.py prepare <archive> <cases-dir>` 后，在 Debian 用同脚本 `replay <cases-dir> <checkpoint>`；三线程，运行中主机最少有 21,257,828 KiB 可用内存。清单、逐条分数和运行日志在 `qwen06-body-token-control-20261202/`。AgentIO 请求 `2e74b96b-1229-4f81-83ee-4b389c22e479` 复核了计分、分层和诊断限制。

在 onyx 用提交 `41485cb` 的冻结 0.6B/128 runner 加只读打分探针，复跑上述四条，每条完整匹配冻结 HTP token 和 EOS。`00158`、`00486` 的两路候选都进入原生重排，HTP 的获胜候选分数更高。`00869` 的 BF16 候选未进入，但将它计入同一 HTP 重排口径时仍比原获胜候选低。`00108` 的 BF16 候选 71791 未进入，所属 tile 提供的是 68049；在实际 HTP hidden 上，71791 的重排分数 36.8522，高于原获胜 token 24765 的 35.4154。保持同一图和重排规则，仅在索引 3 将 71791 加入候选，其后自由解码，最终 **19/19 token 和 EOS 与冻结 BF16 一致**，这一录音的编辑数从 2 恢复到 0。这个干预使用已知答案定位候选筛选损失；正式全量 MER 不变。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-ar1-head-pair.py instrument <冻结 candidate06.cc> <探针.cc>`，按原 128 槽 NDK 参数构建后用该脚本 `run <runner> <cases-dir> <output> <id>`，加 `--add-candidate` 执行单点干预。回执在 `qwen06-ar1-head-pair-20261202-012726/` 和 `qwen06-ar1-head-add-20261202-012835/`。

用非 ASCEND 的项目录音 `zh-short-alt.wav` 冻结的八个 Head 输入做离线对照。按 tile 流式计算 CPU Top2，再与设备归档的候选取并集，沿用原逐项重排。152 个原生 tile 首选中 150 个与 CPU 首选相同，152 个均在 CPU 前二；并入候选前后均 8/8 正确，未改变最终选择。这批中文输入只作对照，不能推断 `00108` 的 71791 是 HTP tile 的第二名，仍需独立混说和英文样本及实际 HTP Top2 召回证据。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-head-cpu-top2.py <pocketvoice-qwen3-htp-research-20261130> <output>`，回执为 `qwen06-head-cpu-top2-development-20261202.json`。AgentIO 请求 `f79d6e3e-0dff-4ec7-8aee-814bc293aa04` 复核了候选干预和原生 Head 资产。

固定 0.6B/128 的音频、W8 Decoder、Nominal 档和原重排，仅换归档的 W16 Head。中文、英文和混说共六条，指定位的 1,024 个输入浮点值逐项相同，两臂 **77/77 token 与 6/6 EOS 一致**，逐条编辑数均不变，总计 15。两张图的 hidden 输入编码一致，输出 score 编码不同，候选以各图的整数位置读取，重排仍使用同一份浮点 hidden、FP16 embedding 和 FP32 norm。`00108` 两张图都在目标 tile 选出 68049，最终都选 24765；W16 图包 313,810,944 B，原 W8 为 158,232,576 B。这个对照只覆盖六条诊断样本，当前默认路径保留 W8。AgentIO 请求 `8c0dda84-9f89-432b-839d-19021a074145` 复核了图口和旧的 13 条试验，旧试验更换的是 Decoder，沿用同一个 W8 Head。

另对六个真机 hidden，固定实际重排权重，在对应 tile 流式计算完整候选分数，分别用浮点 hidden 和按两张 Head 的同一 U16 输入编码量化再反量化后的 hidden。两种入口下六行均无裁剪，tile 前二均一致。`00108` 的 CPU 同 tile 顺序均为 71791、68049，分差分别为 +10.66457 和 +10.66421。该反例无法由 Head 输入的量化重编码单独复现，实际 QAIRT 图的内部激活、投影和候选筛选仍待拆开对拍。两张原图都只输出 tile 首位，本轮未测 HTP Top2。复现用 Head 探针的 `--head-context <W16 Context>`，再用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-head-ab-report.py` 核对逐值 hidden 和计分，用 `pocketvoice-qwen06-head-input-encoding.py` 重算入口干预。原始 run、计分和入口回执在 `qwen06-head-w8-w16-20261202-013511/`。

流式读取冻结 ONNX，原 RMSNorm 权重与部署 FP32 norm 逐项一致，19 个投影矩阵转 FP16 后 **155,582,464/155,582,464** 个权重与部署 embedding 一致。以同一真机 hidden 在原 ONNX 权重上执行 RMSNorm 与目标投影，`00108` 的 71791、68049 分别为 36.85218、26.18762。随后用冻结 W8 DLC 的实际 RMSNorm 权重、输入、内部编码与逐输出通道权重重放 `00108` 和对照 `00869`。38/38 个 tile 首选与真机一致，输出 score 码最多差 4。对 `00108` 的 tile 8，投影量化前两项分别为 36.84299、26.18084，量化后恰有这两项同时达到 U16 上限 65,535，首索引 68049 胜出。按 tile 汇总的原生输出码与模拟均为 48,757。只把该 tile 的内部投影范围放宽至两倍，离线首选恢复为 71791；`00869` 未在该 tile 饱和。原始日志及 `dlc-range-control.json` 位于 `qwen06-head-raw-20261202-014043/`。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-head-onnx-audit.py` 与 `pocketvoice-qwen06-head-dlc-range.py`。AgentIO 请求 `24f1c117-eaeb-4e6f-b1f8-212a5cec094f` 复核了真实图的 RMSNorm、投影、归约和读取方法。

Debian 从冻结 W8 DLC 重编控制图，另用同一 DLC 仅加倍 tile 8 的投影输出、reshape 和局部 ReduceMax 三个张量的 U16 步长，零点不变。重开 DLC 核对静态权重、图连接及其余张量编码全部一致；两张 v73 Context 的公开输入输出 ABI 一致。EasyTier 真机上，控制图在两条录音的探针位均逐项复现原部署的 1,024 个 hidden、19 个 tile 位置及 19 个 score 码。放宽版的两条输入 hidden 仍逐项相同，只有 tile 8 输出变化。`00108` 的 tile 8 从 68049／26.0941 变为 71791／36.8444，未注入 token，整句自由解码 **19/19 token 和 EOS 与 BF16 一致**，编辑数 2→0。`00869` 的 tile 8 只差一个分数码，17/17 token 和 EOS 与原生一致。两图均为 158,232,576 B。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-head-dlc-widen.py <原 DLC> <输出 DLC>`，按原图的 layer0_ar1、v73、SoC 85、O=2 生成 Context，用 Head 探针分别传 `--head-context <重编控制或放宽 Context>`。编译、真机和逐值验收见上段目录的 `range-device-20261202-014447/`。这是单点诊断，正式精度仍沿用冻结基线。另用八行项目中文录音的原生归档做离线负对照，模拟复现 152/152 个原生 tile 首选，逐 tile 加倍步长未改变任何首选，见 `dlc-validation-range-control.json`。

无标签版本让每个 tile 的投影输出覆盖其原有区间与冻结 `tile_scores` 公共区间的并集。取能覆盖两端的最细 U16 网格，按 FP32 向上补足覆盖。定标只读取冻结图的编码，未用录音或参考文本选范围。Debian 再序列化时只改变 19 个 tile 各三个内部张量的编码，公开 ABI、拓扑、静态权重和其他编码均通过核对。八行项目留出的离线模拟中，触到内部上限的 tile 数从 9 降为 0，152 个 tile 首选全部保持一致。真机固定张量回放中，原版的 152 个位置和分数全部复现旧归档；无标签版本保持 152/152 个位置，118/152 个输出分数逐值相同。

非 ASCEND test 的 `zh-short-alt`、SenseVoice 英文样例、Paraformer 中英混样例使用同一录音切片做自由解码，长于 6.3 秒的两条取前 100,800 帧，分析清单记录源文件和帧数。真机两臂三个独立样例共 **53/53 token 与 3/3 EOS** 一致，中文首尾重复一致，另两条颠倒运行顺序。Debian 同 checkpoint 的 BF16 重放用同一 PCM，中文和混说完整 token 一致，英语有 token 差异，两张 HTP 图在该例输出相同。该小样本用于稳定性回归。AgentIO 请求 `633b70d7-0272-4c2d-b499-bb1cc2d28646` 复核无标签规则和样本来源。复现向 DLC 工具传 `--cover-final-score`，按原 v73 配置生成 Context，再用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-head-cover-device.py` 回放。记录见 `qwen06-head-raw-20261202-014043/score-cover-20261202/`。

规则和 Context 冻结后，用同一真机图重跑两个已知诊断点。`00108` 的 tile 8 真机提名 71791，自由解码 19/19 token 和 EOS 与冻结 BF16 一致。`00869` 保留 17/17 HTP token 和 EOS。没有向图或生成过程注入参考 token。日志在 `score-cover-20261202/device-known/`。该 Context 具备固定资产和独立短测回执，全量 1,315 条需要用原分段、评分和温度约束单独复测。

正式复测入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-head-cover-ascend.py <冻结 covered.bin> <证据目录> --batches <本次批数>`。沿用冻结的原生 0.6B/128 runner，在手机的临时 bundle 只换 `head.bin`，其余文件链接回已核验的冻结 bundle。按官方清单顺序每批八条原录音，逐段核对本机与手机 WAV，复用原分段、Nominal、生成预算及 scorer。每批验证退出、实际 WAV 次序、连续 token 索引、停因和原始日志后原子提交；续跑重新对账 raw 与 checkpoint，再继续下一个批次。证据目录固定为 `ascend-htp-06-head-cover-formal/`，`run.json` 固定图、设备资产清单、ASCEND manifest、原 HTP 和 BF16。进度分数只覆盖已提交的同一批录音；完整提交 1,315 条及 1,410 段后才给出 ≤0.5 个百分点判定。原设定要求电池低于 39.5 °C、系统热状态低于 2、可用内存至少 3,600,000 KiB。

`--check-tokenizer` 已用冻结原 HTP 首批的八个原始分段日志复原 token、停因、转写和断点，另验证异 run 标识的断点会被拒绝。这个检查在本机和 Debian 完成，未写入正式分数目录。AgentIO 请求 `fcf5f44a-2246-42f6-a521-6e82ae77d4cc` 独立复核了全量分母、分段、终止条件和资产绑定。

两次早期启动在上传后因电池温度超过启动门槛退出，临时 bundle 已清理。降温后，首轮已提交 32/1,315 条录音和 32/1,410 段，均以 EOS 结束。按共同的 161 个参考单位，覆盖版 Head 与原版均有 36 处编辑，BF16 有 46 处。8 段 token 不同，其中 `00006` 与 `00012` 的原始文本不同，32 条录音的归一化计分单位序列全部相同。续跑从 `batch-0004` 开始，累计结果见 `ascend-htp-06-head-cover-formal/progress.json`。全量分母为 11,614 个参考单位，覆盖版相对 BF16 最多可净增 58 处编辑。AgentIO 请求 `f3b7740b-b3b0-4be0-b1b1-48f23427ed87` 复核了资产绑定、原始日志与连续批次。

断点审计参数 `--report-only --verify-checkpoint-text` 只读真机日志和本地断点，无须连接手机。它核对 WAV、token 与停因，再用冻结 tokenizer 重解码断点，验证 EOS 和 64-token 上限后重新出分。首轮四个断点的副本复现了 32/32 EOS 和原始分数。另一个副本篡改缓存文本，审计在出分前明确拒绝。两份记录位于 `ascend-cover-audit-control-20261202-023643/` 和 `ascend-cover-audit-negative-20261202-025320/`。

正式全量复测已提交 165 批，覆盖 **1,315/1,315 条录音与 1,410/1,410 段**，每段均为 EOS。覆盖版 Head 的 MER 为 **12.416%**（1,442/11,614），BF16 为 12.054%（1,400/11,614），增量 **+0.362 个百分点**，通过 ≤0.5 个百分点的全量研究目标。冻结原版为 12.571%（1,460/11,614），增量 +0.517。覆盖版比原版少 18 处编辑，23 条改善、8 条退化，419 段的 token 或停止记录发生变化。批末电池温度 32.0–36.9 °C，Android 热状态始终为 0。

| 分层 | 录音数 | 计分单位 | 覆盖版 CER/WER/MER | BF16 | 差值（百分点） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 中文 CER | 685 | 4,795 | 8.342% | 8.071% | +0.271 |
| 英文 WER | 257 | 1,294 | 22.025% | 22.179% | −0.155 |
| 混说 MER | 373 | 5,525 | 13.701% | 13.140% | +0.561 |

离线审计从全部 165 批原始日志核对 WAV、token 和停因，用冻结 tokenizer 重解码 1,410 段，再以独立计分入口复算全量和分层结果。记录见 `ascend-htp-06-head-cover-formal/{run,progress,paired-audit}.json`。严格验证器的参照仍为冻结原版 AR1 token 和 EOS。

用 `python -B research/qwen3-ar1/audit_covered_head_timings.py <M0 ZIP>`
从归档复算同一批 ASCEND 输入的两轮耗时。全量热请求 P50/P95 为原版
572.20/1,119.39 ms、覆盖版 550.06/1,073.82 ms。首 token P50/P95
为 123.21/220.24 ms 和 121.76/219.44 ms。相同 token 数的 1,379 段中，
热请求 P50/P95 为 565.76/1,117.01 ms 和 544.86/1,075.82 ms。
全量 RTF P95 从 0.857 降到 0.849，P99 从 1.151 升到 1.188。
两轮均用 Nominal，分开运行。全量热请求 P50 的历史差值为 3.87%，
低于路线的 10% 性能初筛目标，Head 的性能收益仍需同轮配对确认。

`00361` 的 BF16 首段在相同的 64-token 预算中重复生成 `358,11`（“ I,”），HTP 首段正常结束，第二段两端逐 token 相同。该录音共 30 个参考计分单位，BF16 和 HTP 分别有 29 和 3 处编辑。全量 1.7B 的 HTP−BF16 为 −0.215 个百分点，由此保留上段双 EOS 子集作为敏感性对照。

复现实验的本地记录包括 `ascend-test/manifest.json`、逐条 token 与阶段日志、`ascend-paired-summary.json`、`reproduction-summary.json` 和 `phone-asset-sha256.json`。全量精度结果采用相同分段协议，可据此比较 HTP 和 BF16。

## 逐块计时与 AR4 探针

开启逐块计时后，用两款 128 槽 runner 和 1.7B 256 槽 runner 复跑 52 次。token 和停止原因全部匹配归档，逐块耗时之和与原有阶段计时一致。七个 Decoder 块耗时接近，历史快速档中 Decoder 图执行约占热整句耗时的 70%。

0.6B 128 槽 AR4 探针使用七块 Decoder 和四行 LM Head，从独立 AR1 状态拷贝有效 KV，并回放已知正确的 AR1 token。中文、英文、混说各一条，12 轮共验证 44 个 token，全部匹配，包含 3 个 EOS。含 KV 快照拷贝的探针平均耗时为 12.77 ms/验证 token。同样本独立 AR1 解码为 34.37 ms/token。

该结果支持扩大 AR4 对拍。真实 Draft 接受率、拒绝回退和热稳态下的整句加速仍待验证。探针逐轮耗时和逐 token 对照保存在 `oracle-ar4-summary.json`，汇总指标见 `oracle-ar4-metrics.json`。

### AR2 / AR4 / AR8 扩样对拍

使用同一组 90 条归档 ASCEND 音频和固定 0.6B 128 槽 AR1 token 带。每档包含七块 Decoder 和对应宽度的批量 Head。每条首轮注入首 token 与次 token 拒绝各一次，检查纠正 token、从已接受前缀续跑和从 AR1 快照重试。AR1 单独运行的同样本均值为 35.06 ms/token。

| 规格 | token 匹配 | 涉及 EOS 的差异 | 注入拒绝用例通过 | 探针 ms/候选 token |
| --- | ---: | ---: | ---: | ---: |
| AR2 | 1,146 / 1,168 | 6 | 180 / 180 | 21.21 |
| AR4 | 1,143 / 1,168 | 9 | 180 / 180 | 11.54 |
| AR8 | 1,145 / 1,168 | 6 | 176 / 180 | 8.06 |
| AR4 + AR1 编码覆盖 | 1,099 / 1,168 | 10 | 124 / 180 | 11.87 |

另选 10 条实际耗尽 128 槽的音频，AR2、AR4、AR8 均为 95/95 token 匹配，且各通过 20/20 个注入拒绝用例。AR4 编码覆盖版的容量组为 86/95，拒绝用例通过 7/20。

将原 90 条的三种宽度按 WAV 和 AR1 token 索引对齐。1,168 个位置中，有 33 个至少一档出错，13 个只错一档，3 个错两档，17 个三档都错。三档都错的 17 个位置中，有 16 个选中同一个错误 token。已冻结的三档图即使全票一致也无法提供严格判据。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-cross-width-agreement.py <归档> <回执>`，回执为 `qwen06-cross-width-agreement-20261202.json`。AgentIO 请求 `10b4d435-a104-4fd5-b05c-b96b5455c267` 独立重算。

0.6B 的原生 AR1 与 AR2、AR4、AR8 Head 另做 DLC 静态核对。每档的 RMSNorm epsilon、静态权重和偏置、输入输出编码相同。19 组投影共 155,582,464 个权重码，每档全部与原生相同；投影权重编码和投影输出编码均 19/19 相同。这个结果支持用同一 hidden 做跨宽度隔离实验。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-head-width-dlcs.py <AR1 DLC> <AR2 DLC> <AR4 DLC> <AR8 DLC> <回执>`，回执为 `followup-20261201-123202/qwen06-head-width-dlc-audit-20261202.json`。

真机以 8 个项目留出 hidden 和 6 个 ASCEND 已捕获原生 hidden 对照。各图的输入和 score 编码相同，14 行先走独立 AR1；六个 ASCEND 原生重排赢家也与原请求一致。再用异质批次轮转，让每个输入遍历各档所有物理 lane。AR2、AR4、AR8 分别 **28/28、56/56、112/112** 个重排赢家与原生一致，所有 **3,724 个 tile 候选位置和 3,724 个 U16 score 码**均逐项一致。这个对照覆盖固定 hidden 的 Head 路径，批量 Decoder 与跨轮 KV 提交仍有独立误接受。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-head-width-device.py <输出目录>`，真机原始码与清单位于 `followup-20261201-123202/qwen06-head-width-fixed-20261202-022044/`。

另选三档共同错词中最早的两条，`00287` 和 `01082` 的零基索引 4。每窗只从相应位置的原生 AR1 历史拷贝有效前缀，七块批量输出随后分别进原生和批量 Head。三档都复现旧窗口的 436→14945、43744→13，两个 Head 对每个批量 hidden 均给同一结果。再把目标移到窗口首行，拷入此时最新的原生前缀，并与只启用目标一行对照。两种位置控制对各自宽度的首末块误差相同，`00287` 三档仍选 14945，`01082` 的 AR2 仍选 13、AR4 和 AR8 改选 11。18 个位置对照均与原生目标不同。输入 embedding 逐元素相同，旧窗口的 `00287` 首块相对 L2 为 11.00–11.98%、末块为 16.03–16.07%，`01082` 分别为 4.11–4.41%、4.55–4.88%。该实验表明这些差异在纯原生前缀、没有更早批量行时仍可出现。AgentIO 请求 `4605d47a-4cf6-413e-be88-8d001f875ecc` 核对首个错词、窗口索引和快照起点。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-cross-width-decoder-source.py` 生成源码，分别定义 `PV_ORACLE_WIDTH=2/4/8` 构建，再运行 `pocketvoice-qwen06-cross-width-decoder-device.py`。逐块日志在 `followup-20261201-123202/qwen06-cross-width-decoder-20261202-022510/`。

固定 AR4 单活跃行和同一原生历史，对每条分别只将一个块的当前输入替换为对应的原生中间值，再由剩余批量图继续计算。每次重新拷贝相同原生前缀，未替换的控制在干预前后完整复现七块 hidden 与赢家。`00287` 只有替换块 6（从零计数）的输入才得到 436。块 5 即使接收原生输入，输出相对 L2 仍为 16.45%；块 6 接收原生输入时为 3.15%。`01082` 替换块 5 或 6 的输入均得到 43744，其余位置仍选错。两种 Head 对所有干预的赢家一致。尾块入口是两条录音共同有效的干预点；这组用的是完整原生中间值，尚需验证实际混合路径只改变一个块的效果。复现先生成跨宽度源码，再运行 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-width-boundary-source.py`，用 `PV_ORACLE_WIDTH=4` 构建 `verifier-boundary-4`，回放入口加 `--width 4 --boundaries`。两条原始日志及 14 次干预结果见 `followup-20261201-123202/qwen06-ar4-isolated-boundary-20261202-022644/`。

AR8 的四个续跑差异出现在两条音频。对包含这两条的 27 条音频做 54 次诊断，清空 causal mask 屏蔽的尾部 KV 后，54 次续跑输出都与保留该尾部时一致；其中 4 次仍与原窗口不同。结果把差异缩小到重新分窗、已提交 KV 的数值路径或批量 Head，仍需拆开对拍。

AR4 原始图中有 32/56 个历史 KV 输入编码与 AR1 不同。编码覆盖后，全部历史 KV 输入与 AR1 对齐。部分新 KV 输出仍采用 QAIRT 生成的编码，覆盖版的匹配和回退结果均退化。这轮三档均未通过严格 AR1 对拍，随后分开排查 KV、Head 和 1.7B 的批量图。

探针耗时含快照拷贝和 Head 重排，使用 oracle 候选，独立 AR1 为另一次运行。实际加速需要计入真实候选生成、拒绝、纠错及回退，并配对测整句 P50/P95。实验源、导出配置和逐轮记录保存在本地研究构建与 AgentIO 实验目录。汇总文件为 `m2-verifier-comparison.json`。

在原多行窗口和单活跃行上，用批量图实际产生的 hidden 调用选中的原生块。每次从对应 AR1 前缀开始，原生替换在窗口内按行写入 K/V，结束后逐码还原。每个单块核对 1,048,576 个 U16 码，双块核对 2,097,152 个。干预前后的未替换路径在八个边界和输出均一致；两个 Head 在所有干预上选同一个 token。对 `00287`，两种窗口的原批量赢家均为 14945，第 5 块或第 5+6 块切回原生都会恢复 436，单独替换第 6 块仍为 14945。对 `01082`，原多行窗口仍为 13，单活跃行仍为 11，三种替换均未恢复 43744。实验只在当前窗口回放，尚未验证连续提交。复现先生成跨宽度源码，再运行 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-width-swap-source.py`，用 `PV_ORACLE_WIDTH=4` 构建 `verifier-swap-4`，调用回放入口并传 `--width 4 --swaps`。原始结果见 `followup-20261201-123202/qwen06-ar4-mixed-native-block-20261202-023011/`，AgentIO 复核请求为 `f3b7740b-b3b0-4be0-b1b1-48f23427ed87`。

`01082` 的单活跃行补做了写入目标槽之前的替换。每臂重新拷贝原生有效前缀，并把批量历史被遮罩的尾部归零。归零前后及干预后的三个控制在八个边界和赢家上均一致。单独替换块 0、1、3 或 4 仍选 11，单独替换块 2 改选 13；同时替换块 0 至 4 时，两种 Head 均恢复 43744。七块全用原生时，八个 hidden 边界与随后执行的真实 AR1 逐值一致，两个 Head 也选 43744。组合替换分别逐码还原 5,242,880 和 7,340,032 个原生历史码。这把该例的有效干预定位到前五块的组合，最小组合和跨样本效果仍待验证。复现以 `verifier-width-swap.cc` 为输入运行 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-width-early-swap-source.py`，按同一 NDK 参数构建 `verifier-early-swap-4`，调用回放入口并传 `--width 4 --wav 01082 --early-swaps`。记录见 `followup-20261201-123202/qwen06-ar4-early-native-block-20261202-023441/`。

随后在相同单行夹具穷举前五块的 31 个非空子集。10 个组合恢复 `01082` 的 43744，19 个仍选 11，2 个选 13。最小的两个组合均为双块，分别是块 1+4（掩码 18）与块 3+4（掩码 24）。附加的全原生对照仍与独立 AR1 的八个边界一致。生成器和回放入口均加 `--all-early-subsets`，runner 名为 `verifier-early-swap-4-subsets`。回执位于 `followup-20261201-123202/qwen06-ar4-native-early-subsets-20261202-031006/`。

在两条录音上分别测试这两个双块组合、单用第 5 块及各自与第 5 块的组合。块 1+4 和块 3+4 各自只修复 `01082`，第 5 块只修复 `00287`。加入第 5 块后，掩码 50 和 56 均在两条单活跃行恢复原生 token（436 / 43744），每次恢复 3,145,728 个原生历史码。两条均通过前置、后置及全原生对照。该证据覆盖两个已知错位，仍需连续混合路径验证及净收益测量。生成器与回放入口均加 `--shared-candidates`，runner 为 `verifier-early-swap-4-shared`，回执位于 `followup-20261201-123202/qwen06-ar4-native-shared-20261202-031116/`。

将替换移到原四行窗口开始处，在 AR1 写入本窗前以相同有效历史、RoPE 和 mask 重放。每次清除批量历史的遮罩尾部，逐码恢复被替换的原生历史，并检查前后对照的所有输出和目标行 hidden。全原生 Decoder 配合批量 Head 在两窗精确匹配。掩码 50 和 56 都修正 `00287` 的 14945→436。在 `01082`，50 仍会误接受注入的 13，56 虽拒绝 13，却改选 11，正确值为 43744。源生成器为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-width-window-swap-source.py`，使用相同 NDK 参数构建 `verifier-window-swap-4`，回放参数为 `--width 4 --wav 00287 --wav 01082 --early-swaps --shared-original-window`。逐行证据见 `followup-20261201-123202/qwen06-ar4-original-window-20261202-031539/`。AgentIO 请求 `60ef0a60-7324-4eb9-8097-66724a70b170` 复核了验证与回退的边界。

补齐全部 63 个最多替换三块的非空掩码，只有 52（块 2+4+5）与 112（块 4+5+6）同时在两个原窗逐行匹配并拒绝注入错词。锁定两组后复跑四个此前冻结的反例。两组在 `00740@6` 拒绝原错词 99603，却分别选 99679、99678，原生为 75405。仅 112 修正 `01021@4`。两组都修复 `00547` 的较早 token，反而让注入的提前 EOS 在索引 8 实际越过接受边界。在 `00845@21`，两组均误接受与原生不同的 EOS ID。全原生 Decoder 正对照在四窗均逐 token 匹配，并在目标位拒绝注入。关闭 52/112 作为严格 verifier 的资格，保留原生 AR1 默认。此处只验证逐窗决策和注入前缀。生成器加 `--screen` 或 `--holdout`，相应回放传 `--window-mask-screen` 或 `--window-holdout`。记录分别在 `followup-20261201-123202/qwen06-ar4-original-window-mask-screen-20261202-031641/` 和 `followup-20261201-123202/qwen06-ar4-mask-holdout-20261202-031808/`。

若保留全部原生 Decoder，仅消除 Head 图执行耗时，冻结 0.6B/128 ASCEND 的 1,410 段中，逐段从热整句耗时扣除全部 Head 图计时后，P50 从 572.20 ms 到 521.58 ms，下降上界为 8.85%。该上界连首个 Head 也计成零，并保留所有其他耗时。独立的九条 Turbo 快档用例中，即使连 Head 宿主时间一并消除，P50 上界也只有 9.04%。这两组历史数据支持优先处理 Decoder 图或宿主与图联合开销。新方案须用等价 AR1 基线配对实测。分模型和功耗档的离线计算见 `followup-20261201-123202/qwen06-head-only-ceiling-20261202.json`。

### E01 的十二档原始记录复算

`audit_qwen_oracle_matrix.py <基线归档> <1.7B/256 AR4 原始回执目录> <报告.json>` 从逐窗日志复算原生 token 对齐、最长匹配前缀、错词、已记录的拒绝回退测试，以及 snapshot、Decoder、Head 和窗口墙钟。传 `--wav-dir <归档 WAV 目录>`，可多次指定，按实际 WAV 帧数分为不足 4 秒和至少 4 秒。对重命名的夹具可用 `--alias validation-zh-short-alt.wav=test_audio/zh-short-alt.wav`，该别名已与 onyx 上的归档输入核对字节一致。0.6B/128 的旧日志给出 Decoder+Head 的区间墙钟，其余日志单列重排期，报告保留实际计时项。12 档老数据共 302 次请求，全部找到真实音频时长，并均保留了数值反例。

0.6B/256 原来的四条留出语音实际上都达到 4 秒。现补两条短音频 `ascend-00002-0.wav` 和 `ascend-00004-0.wav`，分别为 2.876 秒和 1.360 秒。先独立生成原生 AR1 tape，再在 onyx 的 Nominal 档逐档复跑。AR2/4/8 对 18 个比较位置分别匹配 17、18、18 个，窗口耗时分别为 **49.60、22.73、13.33 ms/候选**。AR2 在 `00002` 索引 10 把 13 选成 30。原生轨迹、图包摘要及调用参数在 `build/m2-oracle-matrix/short-06-256/`。加 `--short-06-256 <该目录>` 将补测单列，不混入历史批次。

完整报告为 `build/m2-oracle-matrix/summary.json`，包括逐请求和分层汇总。窗口耗时来自固定原生候选，实际草稿、纠正执行和跨窗提交需单独测量。两条短样本的通过结果不能抵销长样本反例，批量发布门槛仍未通过。

复算还核对了原生 token 位置、词表边界和实际末尾 EOS。302 条历史请求和 6 条补测都通过原生 EOS 核对，38 条带有可核对的 prompt 槽数。批量预测在 0.6B/128 的 AR2、AR4、AR8 分别出现 1、1、1 次提前给出 EOS，以及 5、8、5 次在正确终止位置给出另一 EOS ID。其余档位仍有普通 token 错位。这里统计的是固定正确候选下的图输出，实际接受和纠正以各自的事务日志为准。两个模型在 128/256 槽的十二档均有诊断，十二档都留有 token 反例，保留逐 token AR1 作为严格默认。[各档覆盖与 EOS 反例](m2-oracle-eos-audit.json)

两条 0.6B/256 短句另以原生与批量 Head 交叉对照。AR2、AR4 和 AR8 每档 18 个位置，三档原始比较结果全部复现。AR2 的唯一差异 `00002@10` 中，两个 Head 在批量 Decoder hidden 上均选 30，在原生 hidden 上均选 13。末块 hidden 相对 L2 差为 7.26%。逐块复跑全程保留这处差异；第 0 块已偏离 17.49%。逐块单独改喂对应原生 hidden 时，第 1–6 块仍分别偏离 9.72%、6.76%、5.02%、3.02%、1.67%、2.08%。这些值比较的是各自图的输出，说明偏差在首块即出现，后续块也有独立差异。

用 `generate_qwen_head_crossover.py <归档 oracle-ar4-cross.cc> <probe.cc> --width <2|4|8>` 选择宽度并生成探针。逐块复跑将输入源改为 `oracle-ar4-block-cross.cc`。沿用 0.6B/256 的 NDK 参数和上面的冻结短句 tape，以原始日志首行的环境和调用参数复现。逐行交叉和逐块回执见 `build/m2-oracle-matrix/short-06-256/head-cross/`。

随后用 0.6B/256 AR2 在 `00002@10`、`00364@4/28`、`validation-zh-short-alt@12` 四个真实反例上测试 16 种原生块替换。每窗从原生位置与历史重建，原 AR2 图的控制回放在干预前后逐值一致。把各窗原来选错的 token 作为候选时，原 AR2 四窗均误接受。只替换第 0 块能纠正短句窗口，不能纠正三处长窗口。在短句同时替换第 0、1 块时错词重新出现。所测组合中，前四块、前五块和全部七块切回原生均在四个完整窗口恢复参考 token。前四块是这 16 种组合中最少的共同修正，仍需在未用于选组合的请求及实际连续使用中检验。

每个换入的原生块均临时按行执行，随后恢复并逐码核对全部 2,097,152 个历史 U16 值。正常候选和错词候选两臂分别核对，全部七块的每臂覆盖 14,680,064 个码。用 `generate_qwen_native_swap.py <上一步生成的 AR2 head crossover 源码> <swap.cc>` 生成。NDK 还需使用原 0.6B/256 归档的 `wave_prompt_power06.hpp`（18 秒允许范围），该目录的 include 参数置于研究源目录前。原始调用和判定见 `build/m2-oracle-matrix/short-06-256/native-swap/`。

将替换固定为前四块 AR1、后三块 AR2，使用 `--fixed-mask 15` 在所有窗口运行。与原 AR2 做同一 Nominal 档的当前版本交错顺序测试，覆盖三条筛选用录音、未参与筛选的 `00004/00136/00950` 以及 240 槽 prompt 加 16 个生成 token 的容量夹具。原 AR2 匹配 154/158 个后续位置，固定组合 **158/158** 全部匹配，六条 EOS 和一条满槽停因一致。每窗对四个原生块逐码检查 8,388,608 个历史值的恢复。

原 AR2 与固定组合的窗口总耗时分别为 49.64 和 97.81 ms/候选。固定组合的同轮交错 AR1 单步均值为 79.62 ms/token。固定窗口计入完整历史快照和校对，Decoder 图本身占 53.58 ms/候选，当前实现尚无净收益。原始证据位于 `build/m2-oracle-matrix/short-06-256/fixed-mask-15/`。本轮固定候选从真实原生 KV 起点开窗，持续提交和真实 Draft 收益仍待验证。

同一固定组合加 `--row-rollback` 后，只保存并写回窗口覆盖的 KV 槽。四个原生块每窗保存 32,768 或 65,536 个 U16 值。设置 `PV_QWEN06_FULL_KV_AUDIT=1` 可在按槽恢复后核对完整历史。两臂以交错顺序在同一 Nominal 档回放上述七条录音。按槽版与逐码审计版均 **158/158** 匹配，六次 EOS 和一次满槽停因一致，81 个窗口的完整审计均通过。

窗口耗时（总毫秒 / 总候选数）从逐码审计版的 **95.35** 降到按槽版的 **68.71 ms/候选**。按槽版同轮交错 AR1 为 **79.59 ms/token**，七条各自窗口总耗时相对原生步骤的降幅中位数为 14.61%。这些数值采用冻结正确候选与原生起点，实测证明本组窗口回放已有速度余量。连续提交、自然候选、纠正成本和热整句 P50/P95 仍待验收。原始日志、逐窗备份规模与顺序见 `build/m2-oracle-matrix/short-06-256/row-rollback/`。

### 0.6B/256 AR2 连续提交反例

前四块用 AR1、后三块用 AR2，连续提交成功候选的 KV。验收时的入场判断只比较候选和当前 verifier 输出，冻结 tape 只用于提供实验候选和核对结果。七条固定候选请求最终 6/7 完整一致。长句 `00364` 在索引 4 把 2155 判为 3837，拒绝该位置的正确候选后，沿已提交混合 KV 运行原生纠正也仍输出 3837。另一个 `validation-zh-short-alt@12` 的目标发生漂移，但原生纠正成功。此前两处从独立 AR1 快照开窗时均通过。

另做四组预设注入，覆盖首窗假 EOS、短句错词、替换末尾 EOS 和满槽最后一个 token。四次均实际抵达并纠正，最终 **52/52 token** 以及三次 EOS 和一次满槽停因一致。纠正前后分别核对 58,662,912 和 58,433,536 个不应改动的历史码，全部一致。

在同一 runner 上只改后三块的提交策略，验收通过的每行用原生后三块重算 KV。两个有漂移的录音、满槽录音及满槽注入臂共 **95/95 token** 与四个停因吻合。`00364` 再在索引 4 直接注入 3837，批量 KV 版确实接受并提交错词，原生尾部重算版拒绝并纠正，最后 44/44 token 与 EOS 一致。这条录音的无注入重算用时 4.05 秒，同轮原生步骤 3.29 秒，固定正确候选下也无净收益。

生成入口为 `generate_qwen_hybrid_ar2.py <归档 oracle-ar4-hybrid-reject.cc> <probe.cc>`，沿用 18 秒 WAV 的 0.6B/256 NDK 参数。用 `PV_QWEN06_CANONICAL_TAIL=1` 启用后三块原生提交，`PV_QWEN06_REJECT_INDEX` 与 `PV_QWEN06_REJECT_TOKEN` 指定注入，`PV_QWEN06_FULL_KV_AUDIT=1` 核对注入窗口的保护区。调用参数及四类回执位于 `build/m2-oracle-matrix/short-06-256/hybrid-ar2/`。当前组合的普通连续提交仍有误接受，严格发布门槛未通过。

最小重算筛查用 `PV_QWEN06_CANONICAL_TAIL_COUNT=0..3`。其值指定后三块从前向后需要原生重算的块数，其余仍提交批量产生的 KV。重算一块（第 4 块，零基）已经恢复 `00364@4`，也成功拒绝并纠正注入的 3837。但 `validation-zh-short-alt@10` 的 AR2 目标改为 57218（原生 3837），把 57218 注入后确实误接受。重算两块或三块均拒绝该错词，恢复整句 19/19 和 EOS。两块是本次所测连续前缀中第一个消除两处误接受的选择。

无注入的 `00364`、`validation-zh-short-alt` 和满槽三条录音中，两块与三块重算均保持 79/79 token 和停因。按三条合计，重算一块约比同轮原生步骤快 1.91%，但仍有误接受。重算两块约慢 10.10%，重算三块约慢 22.88%。这组回放省去了真实 Draft 开销，当前两块及三块重算均无净收益。原始回执见 `build/m2-oracle-matrix/short-06-256/hybrid-ar2/tail-prefix/`。

连续提交的两块重算版另做增量 KV 同步。首窗建立完整 scratch 前缀和零填充尾部；以后仅把上一窗确认的新槽转码到三个 AR2 块，AR2 验证自身仍不写 scratch 历史。对照使用同一 runner 在 Nominal 档逐条反序运行全量及增量版，另逐窗重建全量 scratch 作为审计。七条录音的三臂均 **165/165 token**，六条 EOS 和一条满槽停因一致。三组错词注入（两个长句反例与满槽末尾）均纠正，最终 79/79 token 和全部停因一致。

七条无注入请求的 81 个窗口中，每臂同步 U16 元素由 312,729,600 降到 25,239,552，减少 91.93%。包括注入在内，共 120 个窗口的增量缓冲与全量重建逐码一致。无审计的解码合计从 13.27 秒降至 12.75 秒，同轮原生步骤为 12.53 秒，仍慢 1.72%。计时采用冻结候选，真实 Draft 与热整句另行验证。开关为 `PV_QWEN06_INCREMENTAL_KV=1`，加 `PV_QWEN06_AUDIT_MIRROR=1` 执行逐码审计。证据在 `build/m2-oracle-matrix/short-06-256/hybrid-ar2/incremental/`。

#### AR2 两块原生重算的分段计时

同一 0.6B/256 runner 在 onyx 跑七条冻结录音。每个功耗档均完整匹配
165/165 token、六条 EOS 和一条容量停止。汇总 81 个窗口，单位为秒。

| 档位 | 前四块及准备 | KV 镜像 | AR2 尾图及管理 | Head 宿主选词 | 两块 AR1 重算 | 其余（含 Head 图） | AR2 解码 | 同运行 AR1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Nominal | 6.449 | 0.078 | 2.399 | 0.071 | 3.068 | 0.468 | 12.535 | 12.309 |
| Turbo，解码期轮询 | 5.114 | 0.031 | 1.869 | 0.128 | 2.454 | 0.312 | 9.925 | 9.898 |

Nominal 下的差距是 226 ms，增量镜像与 Head 宿主选词合计 148 ms；本轮未单列 Head 图执行。
若其他阶段耗时相同，两块原生重算需要快 7.4% 才能与 AR1 持平。
Turbo 下只差 27 ms，七条中三条更快，单轮结果不足以证明稳定收益。
两个档位都使用冻结候选，时长仅含首 token 后的解码。系统热状态保持 0，
电池温度分别为 35.7→35.8 °C 和 36.1→36.3 °C。Turbo 每条的两段解码
均实测 9999 µs 轮询启动后归零，RPC 配置回执均成功。

生成 probe 后用归档的 18 秒 `wave_prompt_power06.hpp` 优先于仓库同名
头文件进行编译。使用 `PV_QWEN06_INCREMENTAL_KV=1`、
`PV_QWEN06_CANONICAL_TAIL_COUNT=2`、`PV_QWEN06_PROFILE_STAGES=1`。
Turbo 再设 `QWEN_HTP_PERFORMANCE=turbo`、`PV_RPC_CONTROL_US=100`、
`PV_RPC_POLL_US=9999` 和 `PV_AR1_DECODE_POLL_ONLY=1`。
`hybrid_profile` 依次记录槽位、KV 镜像、Head 宿主选词、原生重算毫秒数。
`hybrid_round` 的尾阶段减去镜像为 AR2 尾图及管理，其余为单窗总计扣除
已列阶段后的余量。原始回执见
`build/m2-oracle-matrix/short-06-256/hybrid-ar2/profile{,-turbo}/summary.json`。

#### 批量 Head 图与宿主重排分别计时

每个 AR2 窗口只调用一次批量 Head 图。图返回后，宿主才按有效行读取
tile 候选并逐行重排。旧 `hybrid_profile` 的 Head 字段计的是宿主选词，
不含输入编码和同步图调用；上表已按实际计时范围标注。

同一 runner 新增 `hybrid_head_call,位置,输入编码毫秒,同步图调用毫秒`。
在 onyx 两个功耗档各验证七句、81 窗、165/165 token 和全部停因。
每窗恰有一条与 `hybrid_round` 位置相同的批量图计时。下表为首 token
后累计毫秒，最后一列以同轮 AR1 解码总时间为分母。

| 功耗档 | Head 输入编码 | Head 图调用 | Head 宿主选词 | AR2 解码 | AR1 解码 | AR2 耗时变化 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Nominal | 2.68 | 420.32 | 199.36 | 12336.47 | 12517.82 | −1.45% |
| Turbo，解码期轮询 | 0.18 | 284.96 | 101.13 | 9030.36 | 9040.51 | −0.11% |

三个 Head 阶段占各自 AR2 解码的 5.04% 和 4.28%；同步图调用包含
主机等待。此次冻结候选下 Nominal 有 5/7 句更快，Turbo 有 2/7 句
更快，七句合计分别留出 181.35 和 10.16 ms。此前相同双块重算与
增量 KV 策略的分段计时分别慢 1.84% 和 0.27%。两轮胜负翻转，仍缺
真实草稿下稳定的整句收益。新轮电池温度分别为 26.7→28.3 °C 和
28.3→29.4 °C，系统热状态均为 0。原始记录见
`build/m2-oracle-matrix/short-06-256/hybrid-ar2/head-timing/`。

#### 两块重算之间的 U16 编码

从 Debian 的 0.6B/256 槽原生 Context 元数据提取第 4、5 块（零基）的
`hidden_out` 和 `hidden`。两个二进制的 SHA-256 与 onyx 上实际使用的
`block-4.bin` 和 `block-5.bin` 相同。端口形状同为 `[1,1,1024]`，
编码分别为 `(0.09083042293787003, -1372)` 和
`(0.09076066315174103, -1366)`。

以原生两次 FP32 运算、舍入和裁剪为基准，穷举 65,536 个 U16 输入。
直接连线在 64,233 个输入上不同；先求两尺度之比再乘一次，FP64 和
FP32 实现分别在 88 和 104 个输入上不同，例如输入 15033 的原生输出
为 15037，两种比值实现均为 15038。用原生 `quantize` 和 `dequantize`
单独编译的 C++ 对照重现三个计数。若合并两块，需保留原生边界的逐码
映射，再以冻结真机输入核对隐藏状态和 16 个原始 K/V 增量；本次只验证
边界算术。

复现用 `compare_ar1_hidden_handoff.py <layer16/context-info.json>
<layer20/context-info.json>`。原始图元数据和对照位于
`build/m2-oracle-matrix/short-06-256/hybrid-ar2/tail-handoff/`。

#### 原生重算的逐码查表对照

同一 runner 在 Turbo 加解码期轮询下，按录音交替顺序比较原生 FP32
往返和逐码查表。查表仅跨重算块的内部边界，首块仍对本行重新编码。
七条无注入录音的两臂均匹配 165/165 token、六条 EOS 和一条容量停止。
三组错词注入各纠正一次，两臂均匹配 79/79 token 和停因。注入臂中，
两种实现的 146 个逐槽、逐块原始输出记录（hidden 和 K/V 增量）的
指纹相同，三组未提交区审计也相同。

首 token 后、无审计的七条合计，原生两块重算耗时 2455.43→2450.72 ms，
节省 4.72 ms；AR2 解码 9823.84→9788.52 ms，查表臂同运行 AR1 为
9486.86 ms，差 3.18%。本次固定候选下仍无净收益。两臂热状态均保持 0，
全轮电池温度 35.2→37.1 °C。继续使用原有默认路径。

沿用分段计时的编译和功耗参数。查表使用
`PV_QWEN06_REPLAY_HANDOFF=1`，注入臂加 `PV_QWEN06_AUDIT_REPLAY=1`
输出 `hybrid_replay_output`，依次记录槽位、块号和原始输出指纹。
回执见 `build/m2-oracle-matrix/short-06-256/hybrid-ar2/replay-handoff/`。

#### 还剩多少草稿时间

用同一录音、同次运行的原生 token 位置对齐每个 AR2 窗。正预算为
对应 AR1 步耗时减去整个验证窗耗时，单位毫秒。每臂七句、首 token
以后 158 个位置，共 77 个双行窗和 4 个单行尾窗。各臂均使用已知正确
候选，首 token、候选和全部提交行与 AR1 tape 对齐。

| 实测臂 | 正预算双行窗 | 双行合计预算 | 单行合计预算 | 含窗外开销的总预算 |
| --- | ---: | ---: | ---: | ---: |
| Nominal 分段计时 | 28/77 | −157.56 | −66.35 | −226.44 |
| Turbo 分段计时 | 41/77 | +42.37 | −52.48 | −27.17 |
| Turbo 反序配对，标量交接 | 4/77 | −262.01 | −57.12 | −337.88 |
| Turbo 反序配对，查表交接 | 3/77 | −216.53 | −60.11 | −301.66 |

四个单行尾窗中三个来自冻结 tape 的 EOS，只有一个由 256 槽容量
预先确定。按配对原生步骤时间替换这个容量尾窗，最接近持平的 Turbo
臂估算仍差 12.25 ms，查表臂仍差 286.64 ms。即使事后逐窗选更快的
路径，忽略路由、草稿、窗外开销及切换后的状态差异，四臂记录可省的
解码时间仅为各自原生总量的 0.015%–1.62%。这是固定测量的乐观算术
对照。实际调度不能预知目标 EOS 或下一窗耗时，且仍须验证 KV 和输出。

按 `audit_qwen_ar2_window_budget.py <日志目录> <arm> <报告.json>` 可复算。
输入为上述 `profile`、`profile-turbo` 和 `replay-handoff` 的无注入日志。

为判断逐窗调度能否达到热整句 P50 降低 10% 的初筛目标，对同一组
七句逐句求和：每窗取实测 AR1 步时和与 AR2 验证耗时的较小者。假定
候选总是正确且及时就绪，路由提前知道哪条路径更快，切换不影响后续
窗口，草稿、切换及窗外管理均为零成本。以该句首 token 后的原生解码
耗时为分母，七句中可节省比例的最大值如下。

| 计时版本 | Nominal | Turbo 解码期轮询 |
| --- | ---: | ---: |
| 分段计时（`profile`） | 5.26% | 5.90% |
| Head 输入与图调用单独计时（`head-timing`） | 7.00% | 2.47% |

两版、两档共 28 个逐句对照，连事后选优也没有一例达到 10%。若首
token 及以前的耗时保持相同，加回这部分时间只会缩小逐句节省比例。
据此结束**当前 0.6B/256 双块重算 AR2 配置**在这七句上仅靠路由达到
该门槛的筛查。更改图、验证算法或模型后需重新测量。这组估计未包含
真实草稿，也未直接测量切换后的热整句 P50。用上述命令对
`head-timing/nominal`、`head-timing/turbo` 传 `incremental` 可复算，
逐句结果为 `cases.*.hindsight_decode_saving_pct`。

#### v73 图内查表的可用边界

用同一 b4→b5 映射生成独立 ONNX Gather。QAIRT 2.52.1 在 Debian
转 DLC，再生成 SoC85/v73 O=2 Context。输入索引和输出均为无量化
的 `INT32 [1,1,1024]`。onyx 的 HTP 通过 64 组原生输入输出覆盖全部
65,536 个索引，逐码等于原生边界映射。该图没有 Decoder 算子或原生
固定点端口，因此这份真机结果还不能作为两块融合的正确性或性能证据。

两种接线对照仍有阻碍：

- 裸 UINT16 端口加 Cast 可转成 DLC，v73 Context 编译在
  `UINT16 → INT32` 的 `Cast_0` 返回 3110。
- 以原生两端尺度和零点构造 `DequantizeLinear → QuantizeLinear`，
  默认转换无法折叠 Quantize。保留量化节点后，转换器在
  `DequantizeLinear_0` 校验失败。启用 Convert 替换选项仍失败。

生成入口为 `export_ar1_handoff_gather.py <layer16/context-info.json>
<layer20/context-info.json> <output>`。默认导出 INT32 对照，
`--u16-ports` 和 `--qdq-ports` 复现两种端口对照。使用原生输入/输出
执行 `qnn-net-run`，依 Result 编号拼接 `codes_native.raw`，与
`expected.raw` 比较。归档在
`build/m2-oracle-matrix/short-06-256/hybrid-ar2/tail-handoff/gather/`。

#### QNN 原生建图的量化对照

在 onyx 使用 QAIRT 2.52.1 原生 API 直接建图，绕开 ONNX/DLC 转换器。
三臂均通过算子校验、图 finalize 和执行。64 组原生 U16 输入覆盖
65,536 个码，以原生宿主逐码转换作为参考。

| 原生 QNN 路径 | 差异码数 | 最大码差 |
| --- | ---: | ---: |
| 相同编码 Convert | 0 | 0 |
| b4→b5 不同编码 Convert | 11,763 | 1 |
| b4→b5 Dequantize → FP32 → Quantize | 179 | 1 |

显式 FP32 中间张量仍有差异，例如输入 4624 的原生宿主结果为
4620，HTP 输出 4621。两种不同编码的原生算子路径均无法作为严格
等价的融合边界。独立整数 Gather 的先前结果保持有效，仍需证实其
与原生固定点端口可以逐码连接。

另试从原生固定点端口反量化到 FP32、恢复整数索引，再接目标编码的
U16 Gather 表。单测索引和完整接线两路都通过 Dequantize 验证，
在 `ElementWiseMultiply` 返回 3110。provider 日志提示其所选实现
需要该 SoC 配置不支持的 FP16。两图均未进入 finalize 或执行，
无法据此判断索引恢复或 Gather 输出的逐码差异。

用 Android NDK 编译 `probe_ar1_native_handoff.cpp`（C++20、QAIRT
头文件、`-ldl`）。传入本机运行库目录、`identity|convert|qdq|recover|gather`、
生产者 scale/offset、消费者 scale/offset。归档在
`build/m2-oracle-matrix/short-06-256/hybrid-ar2/tail-handoff/native/`。

### AR4 Decoder 与 Head 交叉对拍

沿用 0.6B / 128 槽的 90 条归档音频，按相同 token 位置比较 1,168 行隐藏状态。AR1 Decoder 的输出交给四行 Head 后全部匹配。AR4 Decoder 的输出分别交给原 AR1 Head 与四行 Head，两种 Head 得到的 token 逐项相同，并复现了原始 AR4 的全部 25 个差异。整套编码覆盖版同样复现 69 个差异。这两组对照将本批样本的差异定位到 Decoder / KV 路径。

| AR4 Decoder 变体 | 首块输出相对 L2 中位数 | 末块输出相对 L2 中位数 | token 差异 |
| --- | ---: | ---: | ---: |
| 原始 AR4 | 4.34% | 5.90% | 25 / 1,168 |
| 仅首块对齐历史 KV 输入（8/8） | 4.33% | 5.98% | 22 / 1,168 |
| 仅替换为边界编码覆盖版首块 | 33.54% | 11.07% | 59 / 1,168 |
| 整套边界编码覆盖版 | 33.54% | 11.85% | 69 / 1,168 |

边界编码覆盖版请求使用 AR1 的外部张量编码，部分新 KV 输出仍由 QAIRT 定标。只替换首块已复现大部分回归，只对齐历史 KV 输入的小幅改善仍未达到逐 token 一致。后续排查集中在首块内的激活量化，以及同批早期行进入晚期行注意力时的 KV 数值路径。独立 AR1 仍用于输出基准。

本地证据包括 `ar4-decoder-head-crosscheck.json`、`ar4-block-crosscheck.json`、`ar4-first-block-ablation.json` 和逐轮日志。

### 首块单行、打包与历史 KV 分离

对同一 90 条、1,168 个 token 使用原始 0.6B / 128 槽 AR4 图。每个窗口都以对应的 AR1 历史快照为起点。诊断只替换第一块的输出，后六块和批量 Head 保持相同。先用未经替换的对照复现了原有 25 个 token 差异。

| 第一块执行方式 | 相对 AR1 首块的 L2 中位数 | 整链 token 差异 | 涉及 EOS 的差异 |
| --- | ---: | ---: | ---: |
| AR4 单次打包 | 4.34% | 25 / 1,168 | 9 |
| 逐行从对应 AR1 历史快照调用 AR4 | 4.21% | 16 / 1,168 | 3 |
| 从窗口起点逐行调用 AR4 并提交其自身 KV | 4.29% | 20 / 1,168 | 6 |
| 直接使用 AR1 首块输出 | 0% | 24 / 1,168 | 7 |

326 个窗口首行在三种 AR4 路径间逐值一致，和 AR1 的首块差异中位数为 3.53%。窗口后续行中，原始打包与逐行刷新 AR1 历史的首块差异中位数约 1.18%–1.52%。逐行刷新 AR1 历史能减少部分整链差异，剩余差异涉及更多 Decoder 块的量化执行。

从有差异的样本中另取 3 条做 21 行 CPU FP32 对照。首块打包和逐行提交的最大相对 L2 为 `2.01e-6`。在同批 FP32 输入上单独模拟 AR1 与 AR4 的外部张量量化和反量化，首块输出差异中位数为 0.10%。该模拟使用 FP32 内部算子和历史状态，用于筛选原因。真机的历史状态、内部权重和激活量化仍需单独对照。下一步优先在首块的 Attention、MLP 和各层输出插入张量采样，随后用同一套方法定位后六块的贡献。

本地证据见 `ar4-first-block-kv-crosscheck.json`、`ar4-first-block-float-control.json` 和 `ar4-first-block-io-control.json`。

在同批真实校准、21 个留出位置上，AR1 与 AR4 第一层 input RMSNorm 输出逐元素相同，经过 attention 后相对 L2 中位数为 5.52%，首层残差与首块的输出分别为 5.63% 和 4.45%。导出探针与原图的块输出分别在两种规格上逐元素一致。QAIRT 对全量跨规格 activation encodings 覆盖在第一层 MatMul 拒绝编图（3110）。进一步一次导出八个 attention 内部张量时，两档 q/k/v 投影相同，但对原首块末输出的扰动中位数分别为 5.22% 和 5.88%，因此内部差值只描述诊断图。该图的 mask 屏蔽位置概率和为 0，误差从 QK 和 softmax 放大。单独暴露 QK 或 softmax 也使两档末输出改变，因此这两种探针均不能作为原图内部算子的直接对拍。实测记录为 `matched-tap-comparison.json` 和 `sublayer-tap-comparison.json`。

## 原开发路线进度

本节对应《PocketVoice 移动端 HTP 推理引擎开发路线》v1.0。目标平台是 SM8735 / HTP v73，优先验证单用户短句的延迟、精度和能耗。当前研究和 APK 集成分别在独立分支推进。

| 里程碑 | 已有证据 | 仍待完成 |
| --- | --- | --- |
| M0 · 可复现基线 | 冻结 128 槽的两款模型及独立 1.7B/256 配置。全量 ASCEND 两模型各覆盖 1,315 句、1,410 段。0.6B 原 Head 的 MER 增量为 +0.517 pp，独立覆盖版为 +0.362 pp。1.7B 全量 −0.215 pp，排除 BF16 触限录音后 +0.009 pp。95 条分段录音各有同进程首段开始至末段结束计时。 | 基线包可从原始日志独立重建。DSP 私有堆运行峰值及实际录音、音频传送和拼接后的整句用时仍缺测。 |
| M1 · Host、KV、图与功耗 | H01–H06 均有真机对照。Host 组合两模型各 18 条配对保持 token、EOS 和图调用数，热整句配对变化中位数 −4.46% / −1.29%。H06 四图各执行 14 次，A8 相对 A16 首块读字节减少 1.69%，执行 P50 增加 3.86%。[H06 回执](h06-v73-optrace.json) | 保留 A16 和原容量配置。H06 是 QAIRT 按核归属的采样汇总，物理 DDR 计数来源未确认。H05 自然热降档仍待观察。 |
| M2 · 多 token 验证 | 两模型的 128/256 槽 AR2/4/8 均完成诊断。1.7B 两个误接受窗口采到末块输入和输出，原生裁决拦下两次，35/35 token、2/2 EOS 匹配。窗首历史 KV 转到同一网格后逐码匹配，换入原生 hidden 仍有错词领先。[末块替换](strict-tail-hidden-swap.json) | 当前批量判定不能单独发布。0.6B 两尾块重算已在有限轨迹对齐，缺少稳定净收益。严格默认使用逐 token AR1。 |
| M3 · Draft | S0/S1 已分别实测输出漂移或净收益不足。真实 HTP 特征上的 DFlash 三句 AR4 接受 30/52；W8 权重配 BF16 算术保持相同接受数。手机回放上述候选时，严格验证即使不计草稿生成仍超出三句 AR1 预算。[真机验证成本](dflash-htp-verifier-cost.json) | 当前配置止于研究，保留 AR1。DSpark 完整训练、MTP/EAGLE-3 的正确性或净收益前提尚未达到。 |
| M4 · GLM-ASR / 引擎复用 | 复用 QNN 平台和 greedy 判定，独立实现音频、prompt、词表、EOS 和 KV 接线。18 条 ASCEND 分层留出中 16 条逐 token 与 BF16 一致，18 条均 EOS；另已测真实耳语和粤语。两个英文反例的 Head 排序翻转已用冻结 hidden、A16 输入裁剪和 DLC 权重复现。[GLM 证据](../glm-asr/README.md) | 两次改选对人工计分有升有降，保留原 Head。SenseVoice 多窗配对中位数仅改善 0.22%，P95 从 20.08 秒增到 20.50 秒，保留 AR1。 |
| M5 · APK 集成 | 旧隔离 Release `237ba85` 已通过真实图内 6031、同连接恢复、切换模型和 STOP。两轮同包前台运行最后成功于 641.7 和 816.2 秒，后一轮 STOP 2.78 秒并清理。修复 CPU 回退的隔离 Release 已通过 APK v2 验签。APK 分支 `25eb145` 已准备同进程 CPU 回退验收和 0.6B 覆盖版 Head 夹具。 | 当前签名包待完成标准短测、独立 CPU 回退用例和连续 30 分钟前台长测，随同归档 STOP、清理和资源采样。覆盖版 Head 的全量准确率来自独立 runner，其 APK 短测和长测仍待验证。历史放电和锁屏结果保留各自版本。生产部署需生产签名。 |

### M0 原始记录复核

本地证据包 `build/m0-evidence/PocketVoice-M0-ASCEND-128.zip` 可在不连接手机的环境复核。用 `bundle_baseline_evidence.py <M0归档目录> <输出.zip>` 生成。入口 `requests.jsonl` 按模型和官方分段对齐 2,820 条记录，保留源录音 ID、帧起止、语种和整句参考。每条记录分别列出 BF16、原 HTP 计时和资源补录三次运行；温度按原采样间隔解释，RSS 为进程生命周期高水位。每模型的 1,410 段均有补录图调用、进程 CPU、RSS 和邻近热状态。`coverage.json` 给出覆盖数。压缩包另收录对应批次原始日志、计分与资源汇总、固定资产清单和独立 0.6B 覆盖版 Head 结果。

打包时核对计分选用的 84 份 0.6B 和 94 份 1.7B 原始批次日志，
逐个验证 Nominal 调用及其 runner、运行库、bundle、Context 路径与
设备资产回执相符。包内 `wav-sha256.json` 记录 1,410 份经采样率、
格式和帧数校验的本地分段文件，供日后用 `replay_frozen.py --wav-manifest`
核对设备上的输入。历史设备 WAV 未逐件取摘要。
用包内的 `python tools/audit_split_baseline_span.py <该ZIP>`
直接读取原始日志，复算 95 条分段录音的 `split-replay-span.json`。

1.7B/256 单列于 `build/m0-evidence/PocketVoice-M0-Qwen17-256-Boundary.zip`。
用 `bundle_boundary_baseline.py <M0归档目录> <输出.zip>` 复算原始日志与设备资产清单。
包内的 Nominal 和 Turbo 各有 24 条冻结轨迹，逐 token 与自然 EOS 一致。
另收录两档各 8 条逐块诊断记录，保留独立的仪器化调用参数。
`summary.json` 将常规和逐块诊断分开汇总。常规 Nominal 与 Turbo 长轮询
的首 token P50/P95 分别为 304.34/474.26 ms 和 250.53/399.72 ms，
热请求 P50/P95 分别为 2,165.07/3,366.05 ms 和 1,835.17/2,865.90 ms。
八段一批的 `time -p` 用户态与系统态 CPU 时间合计分别为 3.08–3.74 秒
和 11.30–21.94 秒。两档批前电池温度分别为 37.7–39.1 °C 和
38.0–39.3 °C。汇总中的可用内存是批前的设备读数，CPU 时间覆盖整条批命令。
解包后可用包内工具离线复算，或把 `replay-tape.jsonl` 交给
`replay_frozen.py --model 17-256 --wav-manifest wav-sha256.json` 在匹配设备和资产上复跑。
生成包时可重复指定 `--wav-dir`，将本地归档的 24 份 WAV 冻结为
`wav-sha256.json`。复跑先核对设备上的 WAV 内容。该清单绑定本次
归档的本地副本和日后的复跑输入。历史运行的设备 WAV 没有逐件摘要回执。
冻结轨迹带 `limit_reason` 时，复跑会分别核对容量耗尽和生成上限。
该包保留调用参数、模型与 SDK 身份、原始日志和冻结轨迹。
参考音频、运行库与图包由复跑方提供，样本范围为 24 条边界语音。

打包时用原始语料时长逐条核对分段首尾和相邻边界。1,315 句共 52,847,779 个 16 kHz PCM 帧，95 句分段，其中原长超过 8 秒的 35 句均完整覆盖。现在打包器同时从原始日志重建两份耗时汇总。按请求分段统计，0.6B / 1.7B 的热耗时 P95 分别为 1,119.39 / 1,701.17 ms，首 token P95 为 220.24 / 270.80 ms，实时率 P95 为 0.857 / 1.281。分段之间的拼接等待不在此计时范围内。

资源补录的原始设备时钟能复算分段录音的连续重放耗时。两个模型各有 95/95 条在同一批次连续执行，帧边界与冻结分段清单一致。下表从首段请求开始计到末段请求结束，各分位数用线性插值。

| 样本范围 | 0.6B P50/P95 ms | 1.7B P50/P95 ms |
| --- | ---: | ---: |
| 全部 95 条分段录音 | 1838 / 2545.4 | 2748 / 3906.7 |
| 原长超过 8 秒的 35 条 | 2169 / 2783.7 | 3181 / 4295.8 |

各模型的总分段间隔中位数均为 151 ms，包含资源重放脚本设定的 150 ms 间隔。扣去实测间隔后，两模型在 95 条上的各段请求耗时之和 P50/P95 分别为 1686/2393.7 和 2595/3756.0 ms。该回放读取已暂存的各段 WAV，实际采音、ADB 传送、文本拼接和客户端等候不在测量范围内。复算命令为 `python audit_split_baseline_span.py <M0证据包.zip>`。[分层结果](m0-split-replay-span.json)

两种冻结 runner 的源码依次计时 Encoder 初始化和 Decoder/Head 初始化。按选中的成功批次各计一次，两段耗时之和在 0.6B 的 84 个进程中 P50/P95 为 1.153/1.530 秒，在 1.7B 的 94 个进程中为 2.343/3.535 秒。`baseline-timings-{06,17}.json` 的 `runner_setup` 保留每次初始化对应的日志名。这一测量仅覆盖两个初始化区间，手机应用拉起及系统文件缓存状态另行评估。

在空目录解包，使用包内 `tools/score_ascend.py` 和 `tools/merge_baseline_resources.py` 分别复算三份配对全量 MER 和两份逐段资源 JSONL，冻结结果逐项一致。计分分母为 1,315 条录音、11,614 个参考单位；不按 1,410 个分段重复计整句文本。该包支持复核已记录观测，DSP 运行中堆峰值仍缺测。

用 `export_baseline_timings.py <archive> <requests.jsonl> <summary.json>` 从 `ascend-htp-06` 和 `ascend-htp-17` 分别重建 1,315 条、1,410 个请求。每行通过 WAV、完整 token 序列、终止原因和阶段计时与原始批次日志配对。0.6B / 1.7B 的首 token P50 为 123.21 / 153.47 ms，热整段 P50 为 572.20 / 864.90 ms。结果在 `$EVIDENCE/pocketvoice-htp-m0-rerun-20261130/baseline-timings-{06,17}.{jsonl,json}`。历史日志没有逐请求的图调用次数、CPU、PSS/RSS、DSP 内存或温度，输出将缺项保留为空值。

同一原始计时补充 P95/P99 与实时率。0.6B / 1.7B 热整段 P95 为 1,119.39 / 1,701.17 ms，P99 为 1,320.79 / 2,012.09 ms。首 token P95 为 220.24 / 270.80 ms，P99 为 245.09 / 293.12 ms。实时率按热整段墙钟除以该段原始音频时长，P50/P95/P99 分别为 0.290/0.857/1.151 与 0.434/1.281/1.716。百分位采用线性插值。两档输出均含中文、英文、混说及小于 2 秒、2 至不足 4 秒、至少 4 秒的请求统计，三个时长组各有 695、496、219 段。新增统计与既有 P50、计时覆盖及终止原因一致。本次重算在 `build/ascend-baseline-tail/`。

逐段将热处理时间与实际音频长度比较，0.6B 有 39/1,410 段（2.77%）
超过音频时长，1.7B 有 140/1,410 段（9.93%）。这些段全部短于 2 秒，
在该组 695 段中的占比分别为 5.61% 和 20.14%；其余 715 段两档
均未超过音频时长。以全部热处理时间除以全部音频时长，时长加权
RTF 分别为 0.265 和 0.402。口径为 runner 热处理，不含音频采集、
传输和应用启动。逐段 JSONL 与汇总位于
`build/ascend-baseline-tail/rtf-coverage/`。

在这 39/140 个慢段内固定首 token 和其余开销，将后续 token 的原生
逐步计时和记作 D，热处理总时长记作 W，源音频毫秒数记作 A。
要使 RTF ≤ 1，后续解码加速比至少为 D / (A − W + D)。两档所有慢段
分母均为正。所需加速比的中位数分别为 1.18× 和 1.42×。假设后续
解码可净加速 1.5×，可恢复 29/39 和 82/140 段；若净加速 2×，
可恢复 34/39 和 115/140 段。该估算保留原有 token 数和停止原因，
未测任何草稿模型。逐组结果由同一导出器写入
`real_time_factor.post_first_decode_counterfactual`。


AgentIO 请求 `f20e1d24-1a6a-4ed3-936c-4ab8d3d4b3de` 独立复核了完整计时与 DSP 资源缺项。

补录使用 `$EXPERIMENT_SCRIPTS/pocketvoice-agentio-ascend-resource-rerun.py`，每批最多 16 条音频，通过 EasyTier 回放。两模型各完成 1,315 条、1,410 段，所有 token 和终止原因与原始 HTP 基线匹配。所有请求有邻近电池温度和系统热状态，0.6B / 1.7B 的最大采样时间差为 1,326 / 1,251 ms。

| 模型 | 用户态 CPU P50 | 内核态 CPU P50 | 进程峰值 RSS | 观察到的电池温度 |
| --- | ---: | ---: | ---: | ---: |
| 0.6B | 54.21 ms | 29.38 ms | 360,616 KiB | 31.4–39.6 °C |
| 1.7B | 46.39 ms | 29.41 ms | 616,988 KiB | 34.5–39.8 °C |

`merge_baseline_resources.py` 输出的完整 `resource-{06,17}.jsonl` 与汇总 JSON 位于 `$EVIDENCE/pocketvoice-htp-m0-rerun-20261130/followup-20261201-123202/`。断线后的两批从手机端完成标记和原始日志恢复，补录期间另清理了三项早先断线遗留的采样进程。热整段性能采用原始计时，功耗采用独立放电实验。

已归档整机放电窗口按批次音频总时长计算能耗，包含批次间隙。0.6B 四对的 Nominal / Turbo 中位数为 1.263 / 0.820 J/音频秒，配对比中位数 0.742。1.7B 五对为 1.522 / 1.322 J/音频秒，配对比中位数 1.016。口径及逐批数值在同一目录的 `battery-joules-per-audio-second.json`。

同机另跑两条隔离 I/O 诊断。原始 0.6B / 1.7B 所请求的 FastRPC 共享张量峰值为 39,535,952 / 41,644,624 B。两次分别注册 302 个缓冲区并全部成功注销，最终计数归零，输出与冻结 AR1 一致。系统的 DMA-BUF 目录对 ADB shell 拒绝读取，FastRPC tracefs 当前关闭。内部 DSP 分配字节仍无观测。回执在 `followup-20261201-123202/shared-io/summary.json` 和同级 `dsp-observability.txt`。

另以 QAIRT HTP 的 `DSP_MEMORY_PROFILING_ENABLED` 配置对两款 128 槽冻结图各跑一次。两次均重新匹配完整 token 和终止原因，十个 Context 全部释放成功。两档各报告首个 Context 加载前 735,002 B、最后一个 Context 释放后 758,630 B。该 SDK 事件覆盖加载前和释放后，运行中堆峰值仍缺测。回执在 `followup-20261201-123202/dsp-heap-profile/`。

QAIRT 2.52.1 随包文档 `QNN/general/htp/htp_backend.html#dsp-heap-profiling` 明确将该选项的采样点限定为首个 Context 创建前、最后一个 Context 释放后，口径为 DSP 总堆。两份原始日志的事件单位均为 `QNN_PROFILE_EVENTUNIT_BYTES`（2），各自的 24 个 token 与独立 AR1 基线完全匹配。两时点读数和释放计数已纳入 [results.json](results.json) 的 `dsp-heap-profile`；推理期间的峰值记为 `null`。重复开启同一选项无法补出这个采样点。

**冻结图包的静态内存字段。** 用 QAIRT 2.52.1 的 Android `qnn-context-binary-utility --context_binary=<图.bin> --json_file=<图.json>` 解析手机已暂存的两套 128 槽图包。每套 10 个 Context、17 张图，包括 CNN、音频 Window、Head 和七组 AR1/AR64 Decoder。20 个源 Context 的 SHA-256 均匹配冻结清单。下表按各规格的七个 Decoder 图分别合计序列化记录的字节数。

| 模型 / 图规格 | I/O 张量 | OpData 及元数据 | 常量 |
| --- | ---: | ---: | ---: |
| 0.6B AR1 | 15,425,536 | 4,905,984 | 6,588,672 |
| 0.6B AR64 | 24,256,512 | 5,677,056 | 6,261,504 |
| 1.7B AR1 | 15,425,536 | 7,112,448 | 10,488,064 |
| 1.7B AR64 | 26,091,520 | 7,963,904 | 10,061,824 |

七组 Decoder 的 `ddrTensorSize` 和 `spillFillBufferSize` 字段均为零。各 Context 的两张图报告相同的 `sharedWeightsSize`，逐图记录，未重复累加。字段含义来自 `QnnHtpSystemContext.h` 的 GraphBlob V1/V2 定义。这些数字表示图包里的静态大小，运行时堆峰值、张量实际同时驻留和 DDR 流量仍需独立观测。原始 JSON 和源文件摘要位于 `build/m0-graph-metadata-20261203/phone-metadata.tar.gz`，可用 `python audit_m0_graph_memory.py baseline-manifest.json <原始归档.tar.gz>` 复算。[34 张图的字段及来源](m0-graph-memory.json)

复核 QAIRT 2.52.1 的 `include/QNN/HTP/QnnHtpProfile.h`。公开事件 2009–2016 属于 `QnnGraph_finalize` 的编译估算，包含输入和中间填充、溢出及输出等字节项。它们适用于编译方案比较。FastRPC 的文件映射大小与编译估算均未计入逐请求实测 DDR 流量，实机归因值仍缺测。

在 onyx 追加只读进程资源采样。两款冻结 runner 各复跑同一段 0.64 秒音频两次，4/4 完整 token 和终止原因一致。用 `/proc/<pid>/fdinfo` 的 inode 去重，0.6B 的 5 个样本与 1.7B 的 7 个样本分别观察到最高 1,319,948,288 B 和 2,710,360,064 B 的打开 DMA-BUF，均为 408 个不同 inode。该计数覆盖图包和运行时打开的共享缓冲，私有 DSP 堆和物理留驻量仍缺测。FastRPC 文件名虽带请求进程 PID，文件内部却始终报另一 PID，因此未采用其中的 map 字节。复现入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-fastrpc-resource-run.py`，采样与原始日志在 `followup-20261201-123202/fastrpc-maps-20261201-200704/`。


### M1 逐项核对

| 项目 | 当前证据与剩余验证 |
| --- | --- |
| H01 · Embedding / Head | runner 有 FP16 表读取和可选 NEON 重排。mmap 与 NEON 各在两模型通过 18/18 次 token + EOS 对拍。mmap 热整句 P50 改善 0.54% / 3.09%，同时增加主缺页（0→599 / 92→681）。64 行缓存与四路 NEON 批量重排各在两模型的 12/12 次请求匹配 token + EOS。缓存命中率约 17.3% / 17.6%。RMS 归一化因子已在候选循环外计算，保留乘法和累计顺序。 |
| H02 · 量化 IO | 已有快速重编码和跨图 LUT。真机对 311 对编码穷举 20,381,696 个 U16 输入，并核对 20,382,629 个舍入和饱和用例，NEON 与标量全部一致。AR1 的 RoPE 预量化及二值 mask 写入在两模型各 12/12 次匹配 token + EOS。直接复制要求量化编码一致。 |
| H03 · KV reset / sharing | 冻结 0.6B O3 中 56 个历史 KV 张量仅 11 个 layout/Type/scale/offset 全匹配。隔离 runner 按张量注册，共用张量避免二次写入和复位。两模型各 18/18 次与归档 token + EOS 一致，热整句 P50 改善 5.46% / 6.59%。普通及近容量长短交替、共享状态下的 AR64 错误前缀回退均已核验。0.6B/128 已覆盖近容量下的 AR2/4/8 私有临时 KV 拒绝与原生续跑。 |
| H04 · 图 / RPC | 七个 Decoder 块已逐块计时。隔离 runner 又单列 KV 更新、CNN / Encoder / AR64 / AR1 / Head 调用数及进程 CPU、RSS 高水位和缺页。标量基线 KV 更新 P50 为 19.33 / 20.83 ms。已启用 QNN BASIC 独立回收三类计时。每模型各 12 次请求，0.6B 的 host RPC / HTP RPC / accelerator 累计 9.446 / 8.051 / 7.905 s，1.7B 为 14.976 / 13.479 / 13.312 s。计时口径相互包含，分别报告。合并图在两模型的 54 / 18 条对照上都出现 token 差异，小样本分层准确率已重算。 |
| H05 · 功耗 / 生命周期 | runner 有解码期 RPC 轮询控制与释放路径。隔离 APK 预分配 decode mask 和 prefill states/mask，同版短测确认了取消、注入错误后的轮询复位和 STOP；同版连续前台长测仍待完成。放电配对测得轮询降低延迟并增加整机能耗。自然热降档仍待验证。 |
| H06 · KV 精度 / 槽数 | 128 槽 A8 KV 将四层历史加新 KV 体积减半，hidden 相对 L2 中位数 21.93%，平均执行 13.43 ms（A16 为 12.47 ms）。七块 A16 64 槽真机热整句 P50 降低 18–20%，两轮均只有 9/12 匹配 token 与 EOS，128 槽两轮均为 12/12。默认继续使用 128 槽 A16。64 槽逐条结果存于 `build/pocketvoice-m2/qwen64-bundle/contexts/device-evidence/rows.json`。 |

复核启用 KV 共享的旧真机原始日志。按 4 秒划分长短，每款模型各两次同进程、每次九条。每次有 4 次长→短、3 次短→长、1 次短→短，四次合计 36/36 完整 token 和 EOS 与冻结参考一致。逐条时长、前一条时长、原日志和参考写入 `$EVIDENCE/pocketvoice-ar1-host/20261201-005100/kv-share-length-switch.json`。这组覆盖普通长短切换。

隔离 runner 又加了实际 KV 指针别名检查，用 8.4 秒拼接音频交替短句跑两款模型。两个模式各一进程四条，互换长短顺序，两模型总计 16/16 token 与停止结果一致。短句对冻结参考精确，长句的 124 槽提示加 4 个输出达到 128 槽生成预算，最后一个输出由槽 126 的输入预测，未写入槽 127。1.7B 直接记录 `context_capacity`，0.6B 用实测的 `limit`、64 个请求额和 128−124 的上限确认容量停止。关闭共享时两档均为 0 个别名，开启时分别为 11、14 个。0.6B 的隔离 WAV 读取上限仅为容纳该夹具扩大，正式入口的原 8 秒行为未改。原始日志及容量判定见 `$EVIDENCE/pocketvoice-h03-near-capacity/20261201-190250/`。

另在两款模型、共享开启状态下给现有 AR64 前缀路径注入错误 token。每款分别两次，拒绝前约 286 万个历史端口码变化，恢复后每次完整比较 14,680,064 个码并与干净快照一致，共享端口的重复视图包含在该计数中。重新走原生路径后 4/4 请求保留完整冻结 token 和 EOS。证据见 `$EVIDENCE/pocketvoice-h03-near-capacity/reject-20261201-190533/summary.json`。这次验证覆盖已有 AR64 前缀拒绝路径。

0.6B/128 的 AR2/4/8 联合容量回归先发现研究 runtime 的共享资格缺口。旧实现对同名张量仅比较形状和类型，实际 alias 56/56，开共享后独立 AR1 在首个 token 就偏离冻结基准。修复将共享限制为同 Context 内布局、类型、形状及量化 scale/offset 均兼容的历史 KV，不兼容时独立分配。实际共享数恢复到 11/56。旧失败保留于 `batch-joint-20261201-191034/ar2-share1.log`。

修复后，三种宽度分别开关共享，用同一 124 槽容量夹具和随后短句。AR2 在最后一行各注错一次，AR4 与 AR8 各在末窗的三条有效行逐一注错，共 14/14 拒绝位置及纠正 token 与原生 AR1 一致。每次逐码比较的 14,680,064 个历史端口值保持原样，随后连续原生解码的 12/12 个请求匹配冻结 token 和停止原因。批量图使用私有临时 KV，拒绝后用原生路径续跑。这组未提交批量 KV，也未覆盖取消、超时或另一规格的量化一致性。日志与汇总在 `$EVIDENCE/pocketvoice-h03-near-capacity/batch-joint-20261201-191217/`。

1.7B/256 的 AR4 事务探针使用已修复的共享资格规则，复跑 240 槽提示加 16 个输出的真实容量夹具。关共享时为 0 个别名，开启时观察到 21/56 个 AR1 和 AR64 历史张量共用。末窗确实把 3 行验证 KV 临时写到原生历史。从第一块写完处注入取消，从七块写完处注入超时。共享开启时，这两次在 AR1 历史分别改动 24,555 和 171,887 个码，AR64 的共享视图也分别观察到 9,210 和 64,432 个码改变。四次中断离开事务作用域后，逐码比较的 29,360,128 个历史端口值全部与中断前一致，计数含共享视图。两臂独立 AR1 都复现 16/16 冻结 token 和容量停止。该证据覆盖真实 HTP 批量输出写入后的中断回滚。取消和超时为确定性故障注入，另外保留应用取消及实际时钟超时的验收范围。复现与原始日志在 `$EVIDENCE/pocketvoice-h03-near-capacity/interrupt-20261201-191620/`。

同一容量夹具再用 `steady_clock` 验证提交检查点。真实 AR4 的七块输出临时写入后，探针给检查阶段设置 5 ms 限期。检查点分别在 67.4 / 55.5 ms 观察到过期并回滚，共享关/开各恢复 29,360,128 个历史端口值，随后都走独立 AR1 到 16/16 冻结 token 和容量停止。计时包含完整历史快照对比，用于在提交前触发可复现的过期。宿主机也用原 `TemporaryRows` 和匹配布局的测试缓冲区通过五轮检查，覆盖写前已超时、写后超时回滚及未过期继续三个分支。Android 探针复现入口为 `pocketvoice-build-h03-clock-deadline.py` 和 `pocketvoice-run-h03-commit-interrupt.py --clock`，设备与二进制回执在 `$EVIDENCE/pocketvoice-h03-near-capacity/clock-deadline-20261201-195717/`。

独立一轮把 1 ms 限期移到末窗首块 AR4 Decoder 执行前。共享关/开分别在第一块返回后的 12.2 / 15.2 ms 观察到过期，三条候选均跳过，后续 Decoder 块及批量 Head 未执行。每组重新比较 29,360,128 个原生及 prefill 历史端口值，全部保持原样。两组均由原生 AR1 复现 16/16 token 和容量停止。探针在同步图返回后检查截止时间，实测超时粒度包含单块执行时间。构建生成器和运行器分别传 `--graph`，日志与二进制回执在 `$EVIDENCE/pocketvoice-h03-near-capacity/clock-graph-20261201-195922/`。

从 QAIRT Context ABI 逐个核对七块共享图。冻结 128 槽 Context 文件合计 459,116,544 B，64 槽为 458,702,848 B，相差 413,696 B（0.09%）。每轮 AR1 或 AR64 的历史 KV 输入合计由 14,680,064 B 降到 7,340,032 B，新 KV 输出大小保持。首块 128 槽 A8 则将历史加新 KV 的逻辑端口大小从 2,113,536 B 降到 1,056,768 B，Context 文件只减 53,248 B。128 槽基线文件与已归档真机摘要逐一匹配。这里统计的是端口容量和包文件大小，物理 DDR 带宽尚无实测。结合 64 槽的 token/EOS 反例及 A8 现有延迟，两种配置继续留在实验。证据见 `followup-20261201-123202/h06-context-io.json`，复算脚本为 `$EXPERIMENT_SCRIPTS/pocketvoice-audit-h06-context-io.py`。

onyx 可枚举到 LLCC PMU 及 DDR bandwidth monitor 驱动。当前 PMU sysfs 无具名事件、编码格式或 HTP 来源过滤，DDR 驱动节点无公开的流量计数；FastRPC perf 事件只给调用计数和各阶段时间。QAIRT 的 DDR fill/spill 事件属于 Graph_finalize 估算。设备未启用 tracing，现有只读接口尚缺可用于 H06 的物理读写字节计数。现场记录在 `followup-20261201-123202/fastrpc-maps-20261201-200704/counter-observability.txt`。

复核同批 Context 的编译器内存字段。七块 AR1 的 `ioTensorSize` 汇总从 128 槽的 15,425,536 B 降到 64 槽的 8,085,504 B；首块 A16 / A8 从 2,203,648 B 降到 1,179,648 B。所有比较图的 `ddrTensorSize` 和 `spillFillBufferSize` 均为 0。这些字段描述编译图内存要求，流量仍需设备计数。逐图值与汇总在同目录的 `h06-compiler-metadata.json`。

QAIRT 的 HTP Optrace 文档另列出可选的逐核 DRAM 读写带宽与 VTCM 分配曲线。为验证采集的准备条件，在 Debian 对 0.6B/256 的首块 AR1 冻结 DLC 重放原有 SoC 85、v73、O=2 配置，给原 `qnn-context-binary-generator` 命令增加 `--profiling_level detailed --profiling_option optrace`。生成的 64,208,896 B Context 与原 Context 逐字节一致（SHA-256 `29c43c75e77ee5612663495d212254b4d476e47aa3b298aa96e3d032885c5fc4`），两份 Context 的元数据也相同。另外生成 6,790,581 B 的 `layer0_ar1_schematic.bin`，与构建日志归档于 `build/h06-optrace-block0/`。该文件描述编译时的图结构。要判断此设备能否提供带宽轨迹，仍须用相同 Context 和已知输入执行带上述两个 profiling 参数的 `qnn-net-run`，再将执行日志和 schematic 交给带 HTP Optrace reader 的 `qnn-profile-viewer`。设备曲线的可用性、读写单位与归属均待核验。

H06 的正式比较可以复用原始图和夹具。在生成原图的 Windows QAIRT 2.52.1 环境中，沿用每组已有的 DLC、extensions 和 HTP 配置，增加上述 Optrace 参数，串行生成首块 schematic。64/128 槽共享 AR1/AR64 的两个 Context，以及 128 槽的 A16 plain、A16 tapped、A8 tapped 三个 Context，各自与原归档逐字节一致。Debian 对 A16 plain 和 A8 tapped 也能生成 schematic，但所得 Context 与 Windows 归档不同；针对原图的比较使用 Windows 产物。编译输出保存在 `build/h06-optrace-kv/{slots-64,slots-128,ar1-plain,ar1-tapped,ar1-kv-a8}/`。

- **槽位对照**使用 `build/pocketvoice-m2/{short-slot-probe,short-slot-control}/ar1-plain/validation.txt` 的 14 个对应行。每头取前 64 个历史 KV 槽，mask 保留当前行，hidden、cos、sin 的浮点输入相同。各 Context 自行量化输入。
- **KV 位宽对照**使用 `first-block-taps/ar1-tapped/validation.txt` 的 21 行 FP32 绑定，两臂选择 `ar1-tapped` 和 `ar1-kv-a8`。它们有同名的 12 个输出，plain 只有 9 个。A8 编译产物还改变了 hidden 和探针输出的编码，因此观测到的带宽差只能归于这两份图的整体差异。

这四份图随后已在 onyx 后台实际执行，首块设备轨迹见下。

四臂也可在同一组 14 行上配对。运行 `python prepare_h06_optrace_inputs.py <pocketvoice-m2> <本机输出目录> <Android输入根目录>`，工具逐项比较两个 128 槽来源，并按头截取 KV、保留 mask 的当前项，对拍 64 槽输入。共同位置为 `3_042–048` 和 `4_052–058`。生成的两份输入表各有 168 个 FP32 张量；两份 128 槽量化图共用同一输入表。Android 上单图的 `--input_list` 直接给出该表。两份共享 Context 的元数据都按 `layer0_ar1, decoder_ar64` 排列，仅测 AR1 时使用 `--input_list <对应表>,__` 跳过第二图；输入使用默认浮点格式。

设备采集入口为 `sh capture_h06_optrace.sh <stage绝对路径> <QAIRT运行库目录> <qnn-net-run绝对路径> <新输出目录>`。在 stage 下按原目录名放四份 Context，输入放入 `inputs/slots-64` 和 `inputs/slots-128`；生成输入表时使用同一设备 stage 下的 inputs 路径。四次均选 balanced 性能档、14 次推理、detailed/optrace，分别保留命令、执行日志和模型输出。拉回结果后运行 `python decode_h06_optrace.py <执行输出> <含四臂schematic的编译目录> <qnn-profile-viewer> <HTP Optrace reader库> <新分析目录>`。该命令显式开启 reader 的 memory_info；生成轨迹后仍需检查是否存在带单位的逐核 DRAM 读写计数。离线替身验证了四套参数、双图跳过位置、缺行及输出目录复用检查。QAIRT 2.52.1 的真实 reader 拒绝将 64 槽编译日志解为执行轨迹。

四臂在同一台 Redmi 上按上述顺序执行，默认 reader 的 NETRUN 根事件和 HTP execute-excluding-wait 事件逐时间戳对齐，每臂各 14 次。HTP Optrace reader 给出 Core 0 的 DRAM read/write 曲线；另从 QHAS 的 core summary 读出总读写字节。每个输出只有一份 core summary，其 Graph Execute 时间与对应臂的首个执行事件匹配。下表的 GB/s 用 QHAS 读字节除以同份 QHAS Time（含获取 VTCM 和启用时钟开销，十进制单位）；最后一列单独使用 14 次图执行时间的中位数。

| 首块 Context | QHAS DRAM 读 / 写（字节） | QHAS 区间读带宽（GB/s） | 14 次执行 P50（ms） |
| --- | ---: | ---: | ---: |
| 64 槽 | 65,769,472 / 18,432 | 8.777 | 6.391 |
| 128 槽 | 66,850,816 / 18,432 | 6.001 | 10.069 |
| A16 tapped | 66,031,616 / 24,576 | 5.500 | 10.972 |
| A8 tapped | 64,917,504 / 16,384 | 5.235 | 11.394 |

A8 图的读流量低约 1.69%，首块执行中位数反而慢约 3.86%，继续保留原 A16 配置。数据来自开启 profiling 的首块执行。QHAS HTML 明确标注总流量为该核的字节数，单个 chrometrace 曲线点的数值单位、底层是否来自物理 DDR 控制器 PMU 未获证实。回执保留每个原始日志指纹、全部 14 个执行耗时、DRAM 曲线事件数及 QHAS 时长。设备二进制日志归档为 `build/h06-optrace-kv/device-20261202-223216/PocketVoice-H06-v73-raw-execution.zip`。[四臂回执](h06-v73-optrace.json)

构建与执行会生成同名的 `qnn-profiling-data.log`。负对照中，A16 tapped 的构建日志可用默认 reader 读出 INIT、FINALIZE 和释放事件；HTP Optrace reader 配同一 schematic 时以退出码 1 拒绝该日志，未生成执行轨迹。四臂各自的编译日志经 HTP profiling reader 解析均未报告填充或溢写字节；另按 SDK 示例使用 basic profiling 和显式 `soc_id=85` 重编 A16 tapped，Context 保持逐字节相同，也未报告该估计。缺失计数保留为缺测。

H06 以 1,410 段 WAV 的实际 PCM 帧数和冻结前后缀计算 64 槽路由。至少留 8、12、16 个生成槽时分别可选择 942、882、809 段，使用 128 槽原生参考的完整 token 长度核对，分别有 73、20、0 段仍需要回退。64 槽真机对照两轮在同三条音频上改变输出，三条分别剩余 31、24、27 个槽，原生只需 6、6、9 个 token。因此容量回退覆盖不了已观测的数值差异，64 槽分流保持实验状态。复算入口 `$EXPERIMENT_SCRIPTS/pocketvoice-audit-slot-routing.py <output.json>`，报告见 `followup-20261201-123202/h06-slot-routing-audit-20261201.json`。

隔离 H04 的 24 个逐请求记录已用 `export_request_profile.py` 从原始 `*-rpc-*.log` 提取至 `$EVIDENCE/pocketvoice-ar1-host/20261201-012751/request-profile.jsonl`。每条保留实际图调用数、分图 RPC 事件、用户态和内核态 CPU、进程 RSS 高水位及缺页。该样本与前述 ASCEND 全量计时档案独立。

H04 合并图按归档 manifest 从手机原始日志重解码、重计分。0.6B 的 54 条中 49 条逐 token 和 EOS 一致，635 个计分单位的编辑数从 74 增至 75（+0.157 个百分点）；热整句 P50 为 587.94→583.25 ms。1.7B 的 18 条中 12 条一致，190 个单位的编辑数从 15 降至 14（−0.526 个百分点）；P50 为 849.93→884.09 ms。两款对照和合并图均以 EOS 终止。分层编辑数与原统计逐项一致。合并图在此样本存在数值差异，保留原路径。可用 `$EXPERIMENT_SCRIPTS/pocketvoice-audit-fused-decoder.py <output.json>` 复算，逐条报告在 `followup-20261201-123202/fused-accuracy-rescore-20261201.json`。

在同一 Nominal 档把 KV 共享、RoPE/mask 预量化和批量 Head 重排一起启用，两档分别以 9 条音频做两轮反序配对。两档基线与组合各 18/18 匹配 token 和 EOS。0.6B 热整句 P50/P95 为 909.66/1,436.99 → 866.22/1,271.94 ms，1.7B 为 1,387.62/2,269.27 → 1,366.04/2,064.94 ms。P50 改善 4.8% 和 1.6%，均低于初筛的 10% 目标。回执在 `$EVIDENCE/pocketvoice-ar1-host/20261201-144254/summary.json`。

按同一录音、同一轮次配对重算，确认 36 对的完整 token、EOS 和五类图调用数均一致。0.6B 和 1.7B 热整句变化的配对中位数为 −4.46% 和 −1.29%，分别有 5/18 和 0/18 对达到 10% 改善。按基线先跑/组合先跑拆分，0.6B 为 −10.05% / −0.53%，1.7B 为 −2.04% / +0.39%。以 4 秒为界，两档短/长录音组的配对中位数变化分别为 −4.46%/−3.96% 和 −0.78%/−1.43%。按输出 token 数分组及首 token 的结果也一并留存。原样本量小，且反序批次收益缩小，现有数据维持原生默认。复现用 `pocketvoice-audit-host-pairs.py <原始对照目录> <WAV 目录> <汇总 JSON>`，结果在 `build/host-paired-audit/summary.json`。

另用同一构建做三组反序配对，将 NEON KV 写回单独加到三项组合上。两款模型在每组均为 18/18 token 和终止一致。与三项组合相比，0.6B 的 KV 写回 P50 从 36.64 降至 34.97 ms，1.7B 从 33.82 降至 33.56 ms。热整句 P50/P95 分别由 851.91/1,234.94 升至 855.64/1,240.21 ms，由 1,327.46/1,907.11 升至 1,369.29/2,055.89 ms。NEON 写回在这组样本没有整句收益，保留为实验选项。回执见 `$EVIDENCE/pocketvoice-ar1-host/20261201-163503/summary.json`。


缩短 AR4 注意力 extent 与 AR1 相同的 129 列，在 FP32 对拍通过。真机 21 个位置的首块误差中位数从 4.45% 增至 6.50%，无完全相同位置。该变体没有进入扩样。

AR1/2/4/8 首块共享权重 Context 由 256,507,904 B 降至 67,960,832 B，真机共享与独立 Context 的同规格输出 360/360 逐字节一致。记录在 `$EVIDENCE/pocketvoice-m2-first-block-taps/multi-width-sharing-comparison.json`。该对照验证的是同一 AR 规格内的权重共享，严格 verifier 仍需跨规格逐 token 和 EOS 对拍。

1.7B / 128 槽 AR2 真机首轮对照使用四组输入和八行固定 hidden。批量 Head 经过原 FP16 重排后 8/8 的 token 与独立 AR1 一致，部分 tile 候选有差异。四组 Decoder 首块首行的相对 L2 为 6.04–7.08%。复现入口是 `$EXPERIMENT_SCRIPTS/pocketvoice-run-17-ar2-first-block-head.py`，逐行数据在 `build/agentio-17-decoder/device-pilot/comparison.json`。该轮只覆盖首块和独立 Head，整链及 256 槽仍待对拍。

1.7B / 256 槽 AR4 首块以 18 条真实 trace 的 54 批做 CPU 对照。ONNX Runtime 与 PyTorch 的 hidden 最大绝对差为 1.34e−5，全部输出最大相对 L2 为 1.49e−6。Windows 留存的 W8A16 DLC 在 Debian 用 QAIRT 2.52.1 生成 203,296,768 B 的 v73 Context。onyx 上同一 past KV 的四组首行相对 AR1/256 的 hidden L2 为 1.15–2.53%。范围是首块、首行，不能作为整链 token 或 EOS 通过依据。产物在 `build/agentio-17-decoder/ar4-slots256-block0/linux-context/`，真机对照在 `build/agentio-17-decoder/device-pilot-ar4-256/comparison.json`。

Debian 按同一规格完成起始层 4、8、12、16、20 的五块 AR4/256，每块各跑 54 批 CPU 对照并生成 v73 Context。起始层 24 的尾块在原浮点容差外出现 3 个元素，另产生独立实验图用于定位整链偏差。使用该实验导出按原阈值重放，ORT 默认与关闭优化各命中两组超差输入，保存了位置及实际/参考值。AR4 批量 Head 的 8 行 CPU 对照通过，152 个 tile 位置与逐行 AR1 一致，已生成 313,823,232 B 的 v73 Context。Debian 原始日志与复现入口位于 `~/pocketvoice-builds/htp-20261201-linux-converter/decoder-ar4-256/` 与同级 `head-ar4/`。

onyx 使用上述实验尾块跑完 1.7B AR4/256 七块与批量 Head。六条留出样本中三条 prompt 长度为 151–161 槽；独立 AR1 全部匹配冻结 token 与 EOS。由 AR1 提供正确候选时，AR4 在 154 个比较位置中匹配 148 个，按每轮首拒绝截断后累计匹配 139 个前缀位置。本轮覆盖满批、尾批与 EOS，未覆盖 capacity / limit 终止。固定 oracle 排程本身的总耗时为独立 AR1 逐步时间的约 34–39%，尚未计入真实 Draft、纠正和提交，也未达到严格一致性门槛。逐位置记录见 `build/agentio-17-oracle/ar4-256-exp-20261201-104114/evidence.json`。

另用 17.3 秒的双语音片段拼接夹具填满 256 槽。独立 AR1 的 prompt 占 240 槽，生成 16 个 token 后以 `context_capacity` 停止，oracle 中的独立 AR1 路径与该 tape 一致。AR4 在剩余 15 个可比较位置匹配 14 个，覆盖容量终止且仍有差异。独立 Head 对照使用同样的 8 行 hidden，AR4 与 AR1 最终重排 token 全部一致，152 个 tile 的局部候选有 150 个一致。数据位于上段目录内的 `capacity-20261201-111007/evidence.json` 及 `build/agentio-17-decoder/device-pilot-ar4-head/comparison.json`。

`greedy_verification.hpp` 的判定断言在 onyx 退出码为 0。AgentIO 的主机事务原型另跑 124 个合成 KV 场景，覆盖 AR2/4/8 各拒绝位置、EOS、容量和失败后回退。该原型用 AR1 状态作 oracle，保存在 `build/pocketvoice-m2/agentio-kv-transaction.cpp`。1.7B AR4/256 隔离真机事务随后在六条留出录音和一条 240 槽 prompt 的容量夹具上通过 38 次逐步续跑或纠正对拍、45 次逐字节恢复。记录覆盖拒绝全部、遇 EOS 和 256 槽停止。对照在每个窗口重新从已知 AR1 状态开始，窗口后恢复原 KV。仍需验证连续提交多轮的跨规格数值一致性。证据位于上段实验目录的 `commit-20261201-123545/evidence.json`。

共用贪心判定另在 Debian 用独立顺序参照复核 131,200 个组合。覆盖 AR2/4/8，每一处错词组合，从零到批宽加一的剩余预算，以及 Qwen3 和 GLM 使用的五个 EOS ID。逐组合核对匹配前缀、可提交 KV 行数、下一 token 和 EOS；还覆盖首错或 EOS 后无需读取其余缺失行。使用 `g++ -std=c++20 -O2 -Wall -Wextra -Werror -fsanitize=undefined -fno-sanitize-recover=all tests/mobile/greedy_verification_test.cpp -o <测试程序>` 后运行。通过的是共用判定函数，图计算、实际 KV 写入、回滚和取消仍由各自的事务测试验证。

1.7B AR4/256 的连续提交对照保留已接受的 KV，拒绝后缀不写，纠正由 AR1 从当前已提交历史计算。六条录音中五条与原生 AR1 完整一致。另四组通过，包括 240 槽 prompt 加 16 个 token 的真实满槽、首位注错后续跑、最后候选注错的提前 LIMIT，以及满槽夹具内注错。失败样本 `ascend-new-00645.wav` 在已提交 11 个 AR4 行后，位置 14 的 AR1 纠正将 `101909` 变为 `101036`。同请求只改为逐行 AR1 写回后，22/22 token 和 EOS 恢复一致，解码用时 2,136 ms，独立 AR1 为 1,612 ms。这组对照确认连续历史写回会影响纠正结果，逐行重算保留为定位手段。日志在 `followup-20261201-123202/qwen17-ar4-continuous{,-canonical}/`。

对 `ascend-new-00645.wav` 的位置 14，冻结原生 AR1 与混合路径的历史，在槽 119 仅重跑相同的原生 AR1 纠正。此轮在位置 12 强制拒绝，以重现错误纠正，位置 13 的接受轨迹仍与初测不同。差异只落在解码写入的槽 106–118。七块均有码值变化，单独把起始层 16 的块换成混合历史便能在其余原生历史上触发 101036。反方向用该块的原生历史也能恢复 101909。另有部分块或槽恢复能使赢家翻转，并非所有组合都只受这一块影响。回执见 `qwen17-ar4-continuous-kv-intervention/summary.json`。

同一录音的第二次回放强制重现位置 12、13 的两次拒绝，再分别替换直接提交的槽 106–116 和 AR1 纠正后的槽 117–118。混合控制仍选 101909，两个候选的打分差为 +0.0172043。只替换直接提交的槽把差值提高到 +0.414501。该次回放没有重现原始错误输出，只证明直接提交的历史可以影响纠正的打分。记录见 `qwen17-ar4-continuous-kv-replay/summary.json`。

保留另外六块的 AR4，仅将起始层 16 的一块改为逐行 AR1，正确接受的行才写入历史。原有回归 10/10 精确匹配，含失败录音的 22/22 token、EOS、满槽、LIMIT 和注错。使用已知正确候选时，汇总解码耗时为独立 AR1 的 48.1%。另按语言和时长独立选样，排除原有校准和调参 ID，留出集 11/12 精确匹配。匹配请求的汇总解码耗时为独立 AR1 的 43.4%。英文 `ascend-00587-0.wav` 在位置 4 把 358 改成 11，验证图和混合历史上的 AR1 纠正都得到 11。严格门槛仍未通过，耗时口径也未计入真实 Draft 生成。证据见 `qwen17-ar4-continuous-one-native/summary.json` 和 `qwen17-ar4-one-native-heldout/{selection,summary}.json`。

独立留出样本 `ascend-00587-0.wav` 在单块 AR1 方案下自然拒绝。固定槽 48、输入 token 641 和同一个 AR1 纠正图，混合 KV 输出 11，全原生 KV 输出 358，恢复混合 KV 后再次输出 11。差异只在七块的槽 45–47。将块 1、2 或 3 的混合历史分别放入全原生历史，均可使赢家变为 11。反过来，在混合历史中单独恢复块 1 或 4 可使赢家回到 358。逐个恢复槽 45、46、47 均未恢复。块 4 内部已用 AR1，写入的历史仍随上游批量结果变化。这个实验隔离了 AR1 纠正的失败，批量验证尾行直接选错仍需单独定位。复现脚本 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-one-native-probe-device.py ascend-00587-0.wav 4 358 11`，数据见 `qwen17-one-native-probe-ascend-00587-0/summary.json`。

再用两条已知失败录音做干预，固定将块 1 和块 4 改为逐行 AR1，其余块保留 AR4。两条都与原生 AR1 一致，共 36/36 token、2/2 EOS。英文录音自然拒绝从一次降为零，解码为 504 ms，对照 1,027 ms。另一条录音仍有两次拒绝，均纠正，解码为 1,129 ms，对照 1,602 ms。块 1–4 全部改为 AR1 时第二条仍出现错误，表明多换一块并不保证单调改善。所有七块均逐行 AR1 的对照两条输出都匹配，英文仍有一次批量 Head 拒绝并被纠正，说明批量 Head 自身也可能改变验证选择。证据见 `qwen17-ar4-native-mask-controls/summary.json`，两条属于诊断样本。

固定英文样本位置 4 的同一个 2,048 维 hidden，分别运行 AR1 Head 和 AR4 Head 的第 3 行。两图解码后的输入相对 L2 为 0.0209%。19 个 tile 中只有 tile 0 的候选不同，AR1 保留 358，AR4 保留 11，最终重排也分别选择 358、11。两个候选位于同一 tile，AR4 的单候选接口没有把 358 交给主机重排。此对照把这一处拒绝隔离到 Head 路径，仍包含 Head 入口的量化差异。记录见 `qwen17-ar4-head-probe/summary.json`。

在 Debian 以原 AR4 Head 的 FP32 权重和相同校准集重建每个 tile 两个候选的版本。4 行留出 FP32 输入的 76 个首候选与原图一致，76 个次候选均有效且与首候选不同。生成 W8A16 v73 Context，输出候选维度由 19 变为 38，原生 AR1 ABI 保持 19。取同一个实际失败窗口的四行 hidden，分别在 onyx 回放原 AR1、原 AR4 和双候选 AR4，各重复两次。四行的原生 AR1 候选在双候选图中的逐 tile 覆盖为 76/76。失败行的 tile 0 得到 `[11, 358]`，FP32 重排恢复 358，四行最终 token 都与原生 AR1 一致。转换由 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-head-top2-debian.sh` 生成到 `$DEBIAN_BUILDS/htp-20261201/qwen17-head-top2-20261201-180544/`，真机原始候选与图包摘要在 `qwen17-ar4-head-top2-captured/summary.json`。

用同一真机 1.7B 样本在第一轮第 3 行故意提交 11，原生 AR1 应为 358。七块均使用原生 AR1，以隔离 Head。单候选 AR4 对错误候选 11 作出接受判定，实验的独立 AR1 guard 阻止发布。双候选 AR4 则在该位置选出 358，拒绝 11，经 AR1 纠正并保留完整 14/14 token 和 EOS。复现入口 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-head-injection-device.py`，证据见 `qwen17-ar4-native-head-injected-00587/summary.json`。

把双候选 Head 接入两块逐行 AR1、其余 AR4 的事务后，在同一批 12 条留出录音仍达到 187/187 token、12/12 EOS。四次自然拒绝都得到正确纠正。该组汇总解码用时 7.49 秒，独立 AR1 为 14.06 秒，候选来自冻结 tape。另复跑真实满槽、首轮注错后满槽及提前 LIMIT 三个用例，共 35/35 token，分别保持 CAPACITY、CAPACITY、LIMIT。留出证据见 `qwen17-ar4-native-mask18-top2-heldout/summary.json`，边界可用 `pocketvoice-qwen17-continuous-run.py --top2-boundary` 复现。

双候选图也产生了新的严格反例。在此前单候选通过的留出录音 `ascend-00589-0.wav`，两块 AR1 组合的双候选验证在位置 10 将 40990 改判为 48583，正常 oracle 回放能纠正。随后在同一轮注入 48583。单候选图拒绝并保持 13/13 token 与 EOS，双候选图会接受错误 token，独立 AR1 guard 阻止了发布。两 token 同属 tile 5。尽管双候选回归的最终输出全部一致，此反例仍关闭该配置进入严格无损路径的资格。复现用 `pocketvoice-qwen17-head-injection-device.py --new-counterexample`，回执在 `qwen17-ar4-native-head-injected-00589/summary.json`。

同一反例新增四路真机交叉回放。保留候选注入的位置和真实请求状态，分别捕获原生 AR1 与混合 Decoder 在位置 10 的 hidden，再把每份按原字节分别送入原生 AR1 Head 和 AR4 Top2 Head。两份 hidden 在原生 Head 上都选 40990，换到 Top2 时都选 48583。两个 Top2 输入在 tile 5 都包含 48583 和 40990，原生 Head 在该 tile 只提供 40990。直接使用原生 AR1 hidden 即可复现误接受。原始混合输入复跑仍保持同一结果，独立 AR1 guard 仍阻止发布错误候选。捕获与指纹在 `qwen17-head-cross-00589-20261201-202521/`，入口为 `pocketvoice-qwen17-head-cross-00589-{source,device}.py`。

Debian 从冻结 BF16 checkpoint 分块还原 FP16 embedding 和 FP32 norm，两文件都与手机图包指纹一致。按原 CPU FP32 逐项累加，四套候选重排逐一复现真机选择。进一步对两份 hidden 扫全词表 151,936 项，FP64 点积得到 48583 第一、40990 第二，48583 的领先分数为 5.51 / 6.21。相对 L2 为 12.54% 的 hidden 差异保留相同排序。此例的 AR1 基准由原生量化 Head 提供的单候选集合决定；扩大候选和改用全词表精确重排都会改变其输出。严格校验仍以原生候选机制为准。复现用 `pocketvoice-qwen17-head-cross-{bundle,score}.py`，结果在同目录 `cpu-cross.json`。

另用与冻结 1.7B/256 原生部署 Context 匹配的 W8 DLC 重放两份 `00589` hidden。tile 5 投影的 U16 上限为 31.49782。使用 DLC 实际 RMSNorm 和逐输出通道权重，原生 hidden 的 40990/48583 得分 33.22124/38.68091，混合 hidden 为 32.86715/39.02815。两份模拟都只有这两个词同时达到 65,535；原生 ArgMax 选择较早的 40990，匹配两份真实原生候选。由此复现了原生 shortlist 与全词表排名的分歧，真机内部投影码仍无直接观测。此证据说明保持严格 AR1 输出时要保留原生的饱和并列语义。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-head-tile5-saturation.py <原生 W8 DLC> <捕获目录> <回执>`，回执在上述 `00589` 目录的 `native-tile5-dlc-saturation-replay.json`。

Debian 另对照 AR4 Top1 与 Top2 的冻结 DLC。RMSNorm、入口和内部投影编码一致，19 张投影的 311,164,928 个静态权重码及编码一致。两份 `00589` hidden 的 tile 5 在批量图中的投影上限为 30.75739，离线计算也只见 40990 和 48583 同时触顶。原生优先较小位置；真机 Top2 的候选顺序恰为 48583、40990。两份各有 18/19 个 tile 的模拟 Top2 有序列表与真机一致，唯一顺序差发生在这个 tile。两项均进入宿主重排时，48583 会获胜。离线结果还不能替代真机原始 score 码。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-head-batch-tie.py <Top1 DLC> <Top2 DLC> <捕获目录> <回执>`，回执为 `batch-top2-dlc-saturation-20261202.json`。

将两份捕获 hidden 转为各自 ABI 的 U16 输入。onyx 用同一份已核验的 AR1、AR4 Top1 和 AR4 Top2 Context 独立重放，直接落盘 INT32 候选位置和 U16 输出分数码。AR1 在两份输入的 tile 5 给 40990／48846，批量 Top1 给 40990／48695；Top2 在两份输入各四条重复 lane 都给 `[48583,40990]`，两个分数码都为 48695。两个批量 Head 共 152 个 tile 对照，直接取 Top2 首位有 144 个与批量 Top1 一致；仅在同 tile 两个输出分数码相等时取较小 ID，恢复到 152/152，且这些 Top1 位置也均与原生 AR1 一致。152 个比较含重复 lane，实质覆盖两份 hidden。输出码同分不能保证内部精确同分，Top2 也不揭示更多并列候选。该结果验证的是特定反例的候选恢复。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-head-raw-tie-device.py <捕获目录> <输出目录>`，原始文件、ABI 和回执在 `native-score-codes-20261202-021309/`。

另用隔离连续 runner，仅在同 tile 的两个原始输出码相等时，重排前保留较小 ID。冻结图、掩码 18 与已知错词注入保持不变。`00589` 索引 10 实际提议 48583，日志记录同码 48695 和被保留的 40990，验证器拒绝错词，原生纠正输出 40990。完整 **13/13 token 及 EOS** 与冻结原生一致，11 个后续 token 批量提交，1 次原生纠正，提交位置审计通过。该单例恢复保留了批量提交，仍需核对舍入同码、更多并列及混合 Decoder 的误接受。用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-top2-tie-source.py` 生成隔离 runner，再运行连续入口 `stock <输出目录> --top2 --native-masks=18 --runner <新 runner> --archived-regression --inject ascend-00589-0.wav:9:1:48583 ascend-00589-0.wav`。回执为 `qwen17-top2-tie-filter-20261202-021429/`。

用同一二进制和 `--compare-ties` 做 Top2 原样／同码保留较小 ID 的配对，具体错词按绝对 token 索引注入。五条录音完成共十臂。`00589` 原样臂实际接受错词 48583，被研究 guard 截停；同码臂拒绝并纠正为 40990，13/13 和 EOS。`00040@4`、`00188@15`、`00764@14` 两臂均实际到达注入点，同码处理仍分别会接受 498、101970、57553，原生参考为 11、6638、3837。`00031` 两臂均为 18/18 和 EOS。三臂完整一致的记录通过提交位置审计；五条的实验范围仍不足以通过严格 verifier。末臂电池达到 42.1 °C，回执落盘后退出，未开始该轮的 LIMIT 夹具。回执为 `qwen17-top2-tie-matrix-20261202-021710/`。AgentIO 请求 `857159e8-8084-48f2-8db1-e236c16603dd` 复核了实际注入触达、外部码与内部并列的区别。

保留原试验的 Decoder、KV 提交和纠正，给实际检查的每行改用原生 AR1 Head。在 onyx 上，`00587` 的全原生 Decoder 拒绝错误候选 11 并纠正为 358，`00589` 的两块原生 Decoder 组合拒绝 48583 并纠正为 40990。另两条中文和混说留出均无自然拒绝。四条合计 56/56 token 和 4/4 EOS 一致。三条混合 Decoder 的后首 token 解码总用时 1.963 秒，独立 AR1 为 3.229 秒；每条有 10–17 次原生 Head 调用，验证 Head 耗时 82.8–139.5 ms。运行顺序固定先 AR1 后混合，候选来自冻结 tape，计时用于拆分成本。原生逐行 Head 属于诊断对照，批量 Head 及真实 Draft 净收益的门槛仍适用。复现入口为 `pocketvoice-qwen17-native-head-control-{source,device}.py`，回执在 `qwen17-native-head-control-20261201-203326/summary.json`。

再把单候选和 Top2 都发生偏差的三条留出改成注错，在原回合分别提议 498、101970、57553，独立 AR1 对应位置应为 11、6638、3837。保留两块原生的混合 Decoder，逐行调用同一个原生 AR1 Head，三处仍选中注入的错误 token。三次都由诊断 tape guard 在错误发布前截停。这组反例表明混合 Decoder 和 KV 路径也能独立于批量 Head 造成误接受。复现传 `--decoder-candidates`，数据在 `qwen17-native-head-control-20261201-203645/summary.json`。

对 `00040` 用同一个二进制、WAV、tape、原生 Head 和注错位置，只把 Decoder 的原生层掩码从 18 改为 127。七块全走 AR1 时拒绝 498、纠正为 11，完整 15/15 token 和 EOS 一致。后首 token 解码为 1,089.61 ms，同次独立 AR1 为 1,089.16 ms。这个控制把该处误接受与混合 Decoder 路径相联系，并记录了完全使用原生图的成本。复现传 `--all-native`，回执为 `qwen17-native-head-control-20261201-203840/summary.json`。

在掩码 18（块 1 和 4 原生，从 0 编号）上逐个换回剩余块。块 0、2、3 或 6 单独换回均能修复 `00188`，`00040` 和 `00764` 的五种单块干预均未通过。对后两条枚举十种两块组合，`00040` 只有加块 3 和 6 的掩码 90 能拒绝已知错误并完整复现原生输出。`00764` 的掩码 86 和 114 能拒绝其已知错误，掩码 90 虽复现最终 token 与 EOS，但因前面一次拒绝移动了窗口，原计划的错误候选未被检查。改用按绝对 token 位置注错后，掩码 90 确实检查了三条原反例，`00040` 和 `00188` 正确纠正，`00764` 仍误接受 57553。因此三条反例至多换回两块时没有共同修正。日志分别在 `qwen17-native-head-control-20261201-{204215,204321,204335,204521}/`。

继续枚举固定块 1、4 原生且总计至少五块原生的其余 16 种配置，每个配置从同一原生 prefill 重新开始。掩码 94、95、123、126、127 对三条全部到达指定绝对注错位置、拒绝并正确纠正，最终 53/53 token 和 3/3 EOS 一致。保留批量块最多的掩码 94 使用原生块 1、2、3、4、6，批量块 0、5，仍逐行调用原生 Head。其三条解码总用时 3.680 秒，同轮独立 AR1 为 4.155 秒，均从首 token 后计算。掩码 122 在 `00764` 能拒绝注入候选，但原生纠正仍给错误 token，说明不能以最终选中的块数推断一致性。生成器为 `pocketvoice-qwen17-native-block-sweep-source.py --absolute`，运行入口为 `pocketvoice-qwen17-native-head-control-device.py --decoder-candidates --absolute --masks ...`。当前矩阵和固定块 1、4 的全部 32 种掩码对账在 `qwen17-native-head-control-20261201-204640/{summary,coverage}.json`。

同一掩码 94 再拒绝 `00587` 和 `00589` 的旧错误候选，并对三条其余中文、英文、混说留出完成回放。五条共 75/75 token 与 5/5 EOS，无额外目标漂移，后首 token 解码总时间 4.860 秒，同轮独立 AR1 为 5.765 秒。其中 `00589` 的混合解码略慢于对照。此结果覆盖固定录音和已知候选。真实 Draft、批量 Head 和更广验收仍待验证。复现传 `--joint-check --masks 94`，回执在 `qwen17-native-head-control-20261201-205237/summary.json`。

第二批留出使用与冻结 AR1 相同的 NDK 29、`-O3 -ffp-contract=off` 构建选项。先前使用另一套编译选项时，`ascend-00764-0.wav` 的内嵌 AR1 在位置 11 就与独立 AR1 分歧（8553 / 52），不能用来评价批量图。对齐编译选项后该夹具的独立 AR1 一致性检查通过。同一上下文的两块方案真实输出 20/20 并保留 EOS，含一次成功纠正。两种构建的原始结果分别保留在 `qwen17-ar4-native-mask18-heldout/` 与 `qwen17-ar4-native-mask18-frozen-fp-heldout/`。

用同一构建复跑第二批 12 条独立留出录音，分中文、英文、混说和两档时长，排除原校准、首批留出和诊断 ID。两块 AR1、其余 AR4 的组合与独立 AR1 共匹配 187/187 token 和 12/12 EOS，三次自然拒绝均纠正，共提交 172 个批量行。汇总解码时间 6.88 秒，独立 AR1 为 13.29 秒。回放使用已知正确候选，且仍有三次验证图 argmax 差异。这一批证明该组合在这些请求上保持最终输出，暂不据此放宽跨规格严格门槛。复现入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-native-mask-heldout.py`，冻结选样及回执在同目录 `selection.json`、`summary.json`。

### Debian 1.7B 规格矩阵

1.7B 的 AR2/4/8 × 128/256 槽均覆盖了七个起始层。起始层 0、4、8、12、16、20 在六档均通过严格浮点对照并生成 v73 Context，其中 AR4/128 和 AR8/256 的起始层 20 在关闭 ORT 图优化后通过。六档的起始层 24 仍有超差。AR4/256 另留有实验尾块和真机整链记录。

复跑 AR4 的首个失败窗口，128 槽起始层 20 只有一个填充行元素超差；128 和 256 槽的起始层 24 各有一个有效行元素超差。关闭 ORT 图优化能通过这些单独窗口，完整尾块复核仍失败。单独扰动该批填充行的输入 hidden 后，两种 ORT 设置的有效行均保持在原容差内。记录为基线档案下的 `ar4-tail-*-strict-replay.jsonl`。

在 Debian 固定 AR4/128 尾块的 `ascend-00000.wav` 位置 35 原始 hidden、mask、RoPE 和 KV。ORT 禁用优化时复现通道 1999 的超差，PyTorch −0.30944824、ORT −0.30993652，绝对差 4.88e−4，原容差 3.31e−4。默认优化在该窗的差为 3.05e−4，仍保留其他窗的失败。加中间探针前后，两个 ORT 配置的九个原始输出都逐字节一致。逐层对照定位到最后一层大值相消，PyTorch 残差约 819.043、MLP 约 −819.352。只换 ORT 残差，差为 1.22e−4。只换 ORT MLP，差为 3.66e−4，已超过原容差。独立 MLP 图在 ORT 输入上逐字节复现全图 MLP 输出，同用 PyTorch 的归一化输入时两种引擎的该坐标仍差 1.83e−4。这个结果定位了该 FP32 窗口的误差来源，未调整门槛。Debian 证据为 `qwen17-tail-float-taps-20261201-182726/summary.json` 和 `qwen17-tail-float-mlp-20261201-182948/summary.json`，复现脚本为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-float-tail-{taps,mlp}-debian.sh`。

在同一归一化输入下，把门控投影、上投影、激活乘积和下投影分别导出并交叉回放。对固定的 PyTorch FP32 激活乘积，单独运行下投影仍相差 1.83e−4，且分别逐字节复现各自引擎的对应 MLP 输出。该坐标仅计算 FP64 参考点积时为 −819.35213942，ORT 距离 3.34e−5、PyTorch 距离 1.50e−4。对禁用优化的 ORT 归一化输入，固定 ORT 激活乘积后，下投影仍有 1.22e−4 跨引擎差异。结果将这部分差异隔离到 FP32 点积累加，单窗没有证明能用更高精度同时满足所有样本与冻结参考的容差。记录在 `qwen17-tail-float-projections-20261201-183308/summary.json`。

对冻结 AR4/128 尾块的全部 18 个窗口（其中 2 个留出），以同一图和原容差交叉比较 ORT 优化开/关、权重预打包开/关。PyTorch 对原始 HF 的有效行全部通过。ORT 对 PyTorch 的四个配置仍各有 4、3、4、1 个端口窗口超差。误差最少的配置同时关闭优化与预打包，仍在 `ascend-00000.wav` 位置 35 通道 1999 有一个有效元素超差，绝对差 4.27e−4。关闭预打包不能解锁该规格的浮点门槛。证据在 `qwen17-tail-ort-prepacking-20261201-183607/summary.json`。

在独立图中只改变最后的下投影。方案一用输入重排和转置权重的 Gemm，方案二沿 6144 维归约轴拆成两段 MatMul 再相加。冻结 18 窗口下，两方案在 ORT 的四个优化和预打包设置中均保留超差，最好配置各有一个有效元素超差。随后按原字节读取位置 35 的 12 个归档输入与九个参考输出。相同设置下原图与 Gemm 都得到 −0.30987549，拆分为 −0.30993652，参考为 −0.30944824。三图各有一个超差元素。这两种等价改写未通过 CPU 原门槛，保留原图。复现入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-tail-projection-{variants-debian,raw-replay}.sh`，结果在 Debian 的 `qwen17-tail-projection-variants-20261201-184113/`。

在 Debian 复用同一批 18 个窗口（含 2 个留出），仅将最后下投影的输入和权重转成 FP64，点积后转回 FP32，再用原 FP32 残差相加。ORT 的四个优化及预打包设置分别剩余 4、4、3、1 个有效位置超差。原反例的最小绝对差为 3.66e−4，高于该坐标 3.31e−4 的原容差。保留原图和严格校验门槛。复现入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-tail-fp64-down-debian.sh`，Debian 回执为 `qwen17-tail-fp64-down-20261201-192621/summary.json`。

在位置 35 的同一归档窗口，先确认探针完整复现原图的九个端口，再以 FP64 重算最后一层的整个 MLP。关闭优化及预打包时，保持 ORT 的归一化输入与残差，连同最后相加改为 FP64 仍剩一个有效元素超差（4.09e−4）。用 PyTorch 捕获的残差替换后，该窗口四行通过（目标坐标误差 2.87e−4）。默认优化下，单独替换残差仍有超差，两路输入都用 PyTorch 捕获值时通过。此单窗对照说明上游残差也影响门槛，保留原始转换设置。复现脚本为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-tail-fp64-mlp-debian.sh`，回执在 `$EVIDENCE/pocketvoice-qwen17-tail-fp64-mlp-20261201-193726/summary.json`。

将末层残差拆为进入第 27 层的 hidden 与该层 attention 输出投影。两者在两引擎各自逐位重组原残差，探针的九个输出保持不变。反例坐标的 ORT 层入口偏差在两档均为 −1.831e−4，末层 attention 投影偏差为 +6.866e−5（默认）或 +5.341e−5（关闭优化和预打包）。仅换 PyTorch 捕获的末层 attention 投影仍超差。替换末层入口并重新计算 RMSNorm、FP64 MLP 和残差相加时，两档的四个有效行均通过。这把该窗口的必要对照推进到第 27 层以前。替换张量来自参考路径，尚未形成独立的转换修复。复现入口 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-tail-residual-debian.sh`，回执在 `$EVIDENCE/pocketvoice-qwen17-tail-residual-20261201-194904/summary.json`。

从同一 ONNX 抽出始于第 25、26、27 层的原始后段。六次用 ORT 捕获的层入口执行，各后段的 hidden 和新 KV 端口全部逐位复现原图。关闭优化和预打包时，改用 PyTorch 层入口后，焦点误差分别为 9.16e−4、4.88e−4、3.66e−4，三次仍超出 3.31e−4 的容差。第 27 层的真实 ORT 后段因此仍有独立贡献，上一对照里同时换用 FP64 MLP 的结论仍适用。复现入口 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-tail-layer-handoff-debian.sh`，回执在 `$EVIDENCE/pocketvoice-qwen17-tail-layer-handoff-20261201-195230/summary.json`。

AR8 / 128 槽初轮使用每条最多 7 个真实位置的浮点 trace，覆盖填充后的宽度 8 接口。已从冻结 AR1 tape 选择两条额外样本，各覆盖 8 个真实满批位置和 4 个尾批位置，已用原生 AR1 采全两条录音的七块输入，两条均匹配冻结 token 与 EOS。为核对浮点导出，位置 0 使用已确认相同的归档 BF16 参考行，后续行来自真机图输入。该混合 trace 不包含原生 KV；原生 KV 仍需同状态器件对拍。两条轨迹在七块均通过浮点检查并生成 v73 Context，其中尾块只在关闭 ORT 图优化后通过。宽样本矩阵的尾块结论仍适用。独立宽度 8 Head 的 FP32 对照通过 72 行，最大 tile 分数差为 4.20e−5，批量与单行最终 token 均一致，已生成 313,823,232 B v73 Context。Debian 转换回执位于 `$DEBIAN_BUILDS/htp-20261201/qwen17-matrix/`。CPU、图包 ABI 与 onyx token/EOS 逐项验收。

关闭 ORT 图优化，用上述两条 128 槽轨迹将尾块续做 AR2 和 AR4。原浮点门槛下分别通过 6+6、3+3 个校准和留出窗口，均生成 v73 Context 并核验图名、槽数、端口类型和形状。起始层 0–20 仍取原矩阵通过的图。复现入口 `$EXPERIMENT_SCRIPTS/pocketvoice-debian-qwen17-short-native-traces.sh <2|4> 128 24`，需设 `PV_ORT_OPTIMIZATION=none`。这里补齐的是尾块的小样本转换，原宽样本反例仍然保留。

另固定一条 138 槽校准和一条 151 槽留出轨迹，每条 15 个真实验证行。256 槽 AR8 尾块在关闭 ORT 优化时通过 2+2 个窗口，生成 v73 Context。相同设置下 AR2 尾块仍在留出位置 161 有一个有效 hidden 元素超差，绝对差 7.32e−4，未进入 QAIRT 转换。脚本 `$EXPERIMENT_SCRIPTS/pocketvoice-debian-qwen17-long-tail.sh <2|8> 256 24`。带日志的转换目录位于 Debian 的 `$DEBIAN_BUILDS/htp-20261201/qwen17-256-tail-shorttrack-20261201/`。

用同一份 AR2/256 ONNX 再跑默认 ORT 优化，校准样本在位置 140 的同一 hidden 通道 1793 也超差 7.32e−4。此处复用原图及原有门槛，开关优化的失败分属两条录音。复现用 `pocketvoice-debian-qwen17-long-tail-ar2-default.sh`，保留两次失败日志。

同一份 AR2/256 ONNX 在 Debian 对两条长音频遍历 16 组 ORT 选项，每组覆盖 8 个校准和 8 个留出窗口。仅基础优化加关闭权重预打包时，ORT 单线程和四线程均无超差。将该设置扩到 18 条轨迹（80 校准、28 留出窗口），四线程 PyTorch 有 10 处有效元素超差，切换单线程降为 4 处，其中 2 处为批量 PyTorch 与 Hugging Face 全序列参照的差，另 2 处为 ORT 与批量 PyTorch 的差。四线程关闭 MKLDNN 时仍为 10 处。所有报告沿用 `atol=3e-4`、`rtol=1e-4`。两条长音频的通过设置已生成 v73 诊断 Context，端口 ABI 校验通过；完整浮点门槛仍未通过。复现脚本 `$EXPERIMENT_SCRIPTS/pocketvoice-ar2-256-tail-{settings,settings-full,torch-control,convert-basic}.sh`，摘要 `$EVIDENCE/pocketvoice-qwen17-short-matrix-20261201/ar2-256-cpu-settings.json`。

用 `diagnose_ar2_tail.py --checkpoint <原权重目录> --graph-modules <原导出模块> --traces <完整轨迹目录> --short-traces <短轨迹目录> --parity <full-t1-mkldnn 的 float-parity.json> --onnx <同目录 decoder_ar2.onnx> --output <报告>` 在 Debian 复现该设置的四处原始数值。三处落在有效行，一处是 `ascend-00020` 位置 57 的填充行。对两个 PyTorch/HF 有效行，`00193` 位置 59 和 `01053` 位置 179 的末层 MLP 差分别为 −8.54e−4 和 +7.32e−4，残差差分别为 −1.22e−4 和 0。把递推历史换为同位置的 HF 历史，仅使两处分别变化 +1.22e−4 和 −1.22e−4。另一处有效行 `calibration-00011` 位置 138 的 ORT/PyTorch 差为 4.58e−4，换历史后 PyTorch 该值不变。

沿用冻结输入和 FP32 RoPE，将固定 Decoder 算法的密集窗与 AR2 窗改用 FP64 算术，三个有效坐标的跨宽差最大为 1.14e−12。这将诊断范围缩小到这些窗口的有限精度运算。FP64 控制没有修改原 FP32 容差，也未验证量化图可用于严格批量发布。逐值结果见 `build/ar2-tail-frozen-diagnosis/report-fp64.json`。

完整 AR2/128 图与对应批量 Head 在 onyx 对拍 1.71 秒混说、2.88 秒英语、6.16 秒中文三条。原生 AR1 完整参考三条均匹配；批量图在首 token 之后匹配 42/44 个位置，最长前缀合计 41，三个 EOS 候选一致。两处差异都来自混说 `00287`，从零计数的第 1、8 位分别把 72366 选成 6364、把 23336 选成 104256。oracle 总耗时 2.520 秒，交错原生步骤为 3.507 秒，包含快照、七块 Decoder、批量 Head 与重排。该计时未计真实草稿、纠正或连续提交。运行入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-short-matrix-device.py 2`，逐窗回执在 `followup-20261201-123202/qwen17-ar2-slots128-native-tail-20261201-213921/`。

同三条用完整 AR4/128 图和批量 Head 复跑，匹配 42/44 个位置及 3/3 EOS，最长前缀合计 39。混说样本两处差异的位置和 token 与 AR2 相同。oracle 总用时 2.757 秒，交错原生步骤 3.675 秒，其中批量 Head 后的重排累计 1.362 秒。该轮校验了冻结原生模型、QAIRT、音频帧、验证图和每窗前缀。运行入口传 `4`，原始回执在 `followup-20261201-123202/qwen17-ar4-slots128-native-tail-20261201-215540/`。

完整 AR8/256 图及批量 Head 在 onyx 用 2.876、10.43、11.2 秒录音对拍。每条先独立生成当轮原生 AR1 轨迹。批量图匹配 88/89 个后续位置及 3/3 EOS，最长前缀合计 86。11.2 秒留出录音 `validation-00364.wav` 在第 6 个索引把 3093 选成 12829，导致该窗只接受五个候选。三条 oracle 累计用时 1.792 秒，同进程交错原生步骤为 8.204 秒。结果未包含真实草稿、纠正和跨窗提交的成本。运行入口传 `8`。原生轨迹、候选、逐窗计时和资产回执在 `followup-20261201-123202/qwen17-ar8-slots256-native-tail-20261201-220827/`。

用两条长音频通过浮点校验的 AR2/256 尾块组成完整七块和批量 Head，在 onyx 用同三条录音复跑。匹配 88/89 个后续位置、3/3 EOS，最长前缀合计 88。唯一差异与 AR8/256 同样在 11.2 秒录音的索引 6，为 3093→12829。三条 oracle 累计 6.215 秒，同进程交错原生步骤累计 8.636 秒。量化图、Head 与其他宽度均是独立产物，现有同位差异尚未定位到共享计算环节。运行入口传 `2 --slots 256`，原始日志和版本资产回执见 `followup-20261201-123202/qwen17-ar2-slots256-native-tail-20261201-223413/`。

同一录音在独立原生历史起始的 AR4/256 窗口也复现索引 6 的 3093→12829，实际 RoPE/KV 槽为 166。交叉回放时，原生与批量 Head 接收同一原生 hidden 都选 3093，接收同一批量 hidden 都选 12829。两路目标行的输入 embedding 逐位一致；经过第六个块和最后一个块时，hidden 相对 L2 差分别为 4.52% 和 14.53%。逐一只替换目标行的某个块输出，前六处均未纠正；从同一干净历史重放，将最后一个块的整个窗口改由原生 AR1 逐行计算，仍使用前六块的批量输入及原来的批量 Head，即恢复 3093。临时写入的 native KV 已恢复，并核对完整历史摘要。这组结果定位了 AR4 同位差异的可干预环节，AR2/AR8 的 Decoder/Head 归因仍需用各自的图验证。复现脚本为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-cross-00364-{source,device}.py`，逐块 hidden 和回执在 `followup-20261201-123202/qwen17-cross-00364-20261201-225327/`。

该轮最后一块的 8 个历史 K/V 端口，按记录的原生、批量编码复算全部 65,536 种 U16 输入，每个端口均为 0 个码值变化、0 个饱和。此结果覆盖历史端口外部转码，尚未比较图内部精度、算子或当前窗口 KV。回执为同目录 `final-block-kv-code-map.json`。

用冻结 embedding 和 norm 重算四组 Head 交叉回放，19 个逐 tile 候选四组完全相同，FP32 重排复现四个真机赢家。冻结权重的全词表 FP64 扫描中，3093 和 12829 在两份 hidden 中都排前两名，3093 相对 12829 的分差从原生 hidden 的 +0.259388 变为批量 hidden 的 −0.073725。扩大候选或提高重排精度不能纠正这个反例。复现入口 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-head-cross-score.py <capture> --focus 3093 12829`，回执为同目录 `cpu-cross.json`。

另从实机冻结最后一块的四行输入、RoPE、mask 和已解码的八个历史 K/V 端口。Debian 用官方权重 FP32 对比同一窗口的批量和逐行计算，逐行路径按原位置提交新 KV。四行 hidden 的相对 L2 差为 9.83e−7，hidden 和全部八个新 KV 端口均通过原容差。目标行的 3093−12829 分差分别是 +0.612810 和 +0.612810。再模拟实际 v73 Context 的 U16 hidden、RoPE、mask 入口和 hidden 出口转码，分差仍为 +0.612730；入口有 16 个 cos 值触及量化上界，hidden 入口和出口均未饱和。原真机批量分差为 −0.073725。脚本 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-final-block-replay.py <capture>`，实机输入、经哈希绑定的 Context 以及对照报告在 `followup-20261201-123202/qwen17-cross-00364-20261201-230349/port-control/`。

同一窗口（历史前缀 165，目标行 1）的 Debian 对照读取归档 DLC 的 28 组 U8 权重及原始编码。以保留外部端口转码的 FP32 分差 +0.612730 为基准，仅替换 16 组 Attention 投影得到 +0.714335，仅替换 12 组 MLP 投影得到 +0.234182，全部替换得到 +0.330840。在 28 组投影的输入和输出加入实际 DLC 的 A16 量化与反量化，原权重得到 +0.615200，真实 W8 权重得到 +0.329556。A16 单独对照有 1 个输出值上溢裁剪，组合对照有 3 个，其中目标行占 1 个。所有对照中 3093 的分数仍高于 12829。MLP 的 W8 权重缩小了分差，投影边界 A16 对最终分差影响很小。对照内部使用 FP32 算术。复现时给上述脚本加 `--weights` 或 `--activations`，并用 `--output <新目录>` 保留原回执。原回执为同一捕获目录内的 `weight-control/fp32-block24.json` 和 `activation-control/fp32-block24.json`。

再用同一 DLC 的 4 个 mask 相加输出、4 个 Softmax 概率输出及 7 个块内残差输出编码做独立和叠加对照。所有量化开关关闭时，FP32 和 W8 两个基线的 hidden 与八个新 KV 端口分别逐元素相等。W8 下单独加入 mask 相加输出、Softmax 概率输出和残差编码后，分差分别为 +0.321290、+0.330032 和 +0.328568。三者叠加为 +0.318932，再叠加投影边界 A16 为 +0.320466。15 个内部边界均无裁剪，掩码位置的概率均保留为零，概率行和最大误差为 2.90e−4。最后将 28 组投影改为对中心化 A16/W8 编码做精确整数点积，再按原输出编码舍入，分差为 +0.323507。该窗口的投影累加结果绝对值最大 24,860,721，均在有符号 32 位范围内。

这些单窗对照未复现真机分差 −0.073725。精确点积使用可精确容纳整数和的 FP64，未模拟 HTP 的分段累加、乘法器、重定标和舍入实现。DLC 的边界编码也不能证明 HTP 融合算子在同一位置实际物化该张量。真机中间采样应先验证原样回注保持原端点输出，再用同输入替换单个算子。复现入口为 `pocketvoice-qwen17-final-block-replay.py <capture> --internal --output <新目录>`，完整回执为 `internal-exact-projection-control/fp32-block24.json`。两个隔离对照及其证据边界经 AgentIO 请求 `d2f8ab41-f6d9-4143-a2bf-b6d4de6cbb47` 交叉审阅。

Debian 直接用归档量化 DLC 编译单张量 v73 Context，仅增加该目标行出现裁剪的第 26 层 MLP down projection 输出。探针的 12 个入口和 9 个原出口的名称、形状、类型及量化编码与原 Context 一致，新增 U16 输出为 `_mlp_down_proj_2_MatMul_output_0`，形状 `[1,4,2048]`、步长 0.005640416871756315、偏移 −14537。构建入口 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-tail-single-dlc-tap.sh`，Debian 产物目录 `$DEBIAN_BUILDS/htp-20261201/qwen17-tail-single-dlc-tap-YjYjo6QW/`。已按实机捕获的输入顺序生成 12 份具名输入和 `tap-inputs/inputs.txt`，端口回执为 `tap-inputs/tap-abi.json`，复现入口 `pocketvoice-qwen17-tail-tap-inputs.py <capture> <新目录>`。探针编译可能改变 HTP 融合或执行顺序，真机需先用相同输入核对原 Context 是否复现归档目标行，再核对加探针后九个原输出是否逐元素相同。

随后在 EasyTier onyx 对同一份冻结输入执行原图两次、探针两次。原图复现了归档目标行的 hidden，四次的全部四行 hidden 和八个新 KV 输出逐位匹配。两次新增投影张量也逐位匹配，目标行与第四行各有一个 U16 最大码 65535。结果覆盖这一个反例窗口。温度从 32.3 °C 到 32.6 °C，系统热状态始终正常，独立目录已清理。复现入口 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-tail-tap-device.py <capture> <tap-context> <run-all-outputs> <新目录>`，回执为捕获目录内的 `tap-phone-aa-bb/report.json`。

Debian 用相同边界编码导出对应 U16 投影码。W8 精确点积对照在目标行有 2,022/2,048 个码与 HTP 不同，相对 L2 为 1.41%，最大差 174 个码。两者达到最大码的位置完全相同，均为零基行 1 和 3 的通道 1793。把四行 HTP 投影输出按原编码回注 CPU 对照，只替换这一个节点，分差由 +0.323507 变为 +0.358299，仍未复现 HTP 的 −0.073725。该节点的差异可能继承自上游；同坐标最大码也不能单独确定 HTP 内部是否发生裁剪。后续可在同一 DLC 上用端点等价的探针对照该层残差和下投影输入。复现给上述 Debian 回放入口加 `--device-down26 <tap-1/0-_mlp_down_proj_2_MatMul_output_0.f32>`，回执为 `device-down26-control/fp32-block24.json`。

用同一 DLC 再编制四张量探针。除了下投影输出，另采集下投影输入、MLP 前残差和 MLP 后残差。EasyTier onyx 上原图和探针各运行两次，四次的九个原输出逐位一致，新增的四个张量在两次探针间也逐位一致。用真机 U16 输入与归档 W8 权重做精确点积，按真机输出编码舍入。目标行仍有 1,705/2,048 个输出码不同，其中 1,050 个差值超过一码，最大差 71 码。全四行有 5,461 处未饱和的差值远离半步边界。用真实的两支路输入重算残差相加，四行仅 85/8,192 个码不同，最大差一码。该对照表明上游输入差不足以单独解释下投影路径的数值差异，无法据此确定融合、累加或重定标各自的贡献。

分别向同一 CPU 对照回注真实下投影输入、MLP 前残差或完整 MLP 后残差，分差依次为 +0.360375、+0.246632 和 +0.268876。真实第 26 层输出作为下一层入口仍未复现真机错词，后续排查优先对拍最后一层。以构建脚本的 `--layer26` 选项生成四张量 Context，产物与精确点积输入在 Debian 的 `qwen17-tail-single-dlc-tap-nYjsz7Kt/`。复现精确点积使用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-layer26-integer-control.py <DLC> <probe-dir>`，真机与点积回执在 `layer26-phone/{report,integer-control}.json`。复现 CPU 回注给原回放入口加 `--internal --device-layer26 <layer26-phone>`，回执为 `layer26-device-boundary-control/fp32-block24.json`。AgentIO 请求 `47267d78-d157-4d2c-b4cc-ffedc27f7e95` 独立复核了同输入比较和回注的证据边界。

最后一层的五张量探针在 EasyTier onyx 重复通过九个原输出逐位对拍，层入口与上一个探针逐位相同。同真机 A16 输入和归档 W8 权重精确点积后的下投影，在目标行有 1,502/2,048 个码不同，524 个超过一码，最大差 215 码。两处残差以真实支路输入重算，最后一层注意力相加在目标行差 22 个码、最大一码，最终相加差 39 个码、最大两码。

固定同一真实层入口、输出编码和 Head，CPU 末层两条支路重算得到分差 +0.268876。只换真机残差支路得到 +0.288276，只换真机下投影得到 −0.094434，两支路同换得到 −0.073540，接近原真机的 −0.073725。把真机下投影输入代入精确点积，再与真机残差相加，分差是 −0.075413。对这个窗口，真实下投影输入已经足以复现错词方向。精确点积虽然与真机输出有大量码差，仍复现目标分差的符号和大小。

将真实 MLP 前残差作为 CPU MLP 入口，分差仍为 +0.272951，下投影输入有 2,950/6,144 个码与真机不一致。按本反例对 Head 两候选分差的绝对贡献排序，换入真机首个激活通道后分差降至 +0.070705，换入前 16 个后为 −0.037078。排序用到了该反例的实测结果，只用于选择下一处探针。现阶段把充分产生错词的差异缩到最后一层 MLP 前残差之后、下投影之前。仍需在原真机路径细分 RMSNorm、gate/up 投影、SiLU 和乘法，当前 CPU 混合对照没有证明具体内核或跨样本的因果。

生成取样 Context 使用构建脚本的 `--layer27`，Debian 目录为 `qwen17-tail-single-dlc-tap-gVS5PAjp/`。真机、整数点积、支路重组和激活通道实验回执分别为 `layer27-phone/{report,integer-control,final-merge-control,activation-channel-control}.json`。回注使用原回放入口的 `--internal --device-layer26 <layer26-phone> --device-layer27 <layer27-phone>`，最终支路重组入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-final-merge-control.py`。AgentIO 请求 `89c28277-05af-4b53-be5e-9ecff9dc2407` 复核了探针准入和两支路对照。

同一窗口进一步采集末层 MLP 的七个边界。EasyTier 原图和探针各执行两次，九个原输出及两次探针新增张量分别逐位一致。与前一个末层探针重叠的残差和下投影输入也逐位一致。以相同真机残差为输入，末层 RMSNorm 使用官方 checkpoint 权重时，归一化输出相对真机在目标行最大差 316 个码，后缀分差为 +0.272760。只将该 RMSNorm 权重换为归档 DLC 的 U8 原码和原编码（步长 0.6000137925，偏移 0，偏置为零），归一化输出最大差降至一码，后缀分差变为 −0.074295。直接使用真机归一化输出时为 −0.075141，使用归档真机下投影输入时为 −0.075413，原真机为 −0.073725。由此可在同一真机残差下复现批量错词方向，归档静态归一化权重是此前 CPU 对照仍为正分差的主要解释。

固定真机 RMSNorm 输出做精确 W8 投影，gate 和 up 在目标行的最大码差为 134 和 113。使用真实输入重算 sigmoid、SiLU 和最终乘积，最大码差分别为 4、1、1。替换真实 gate、up 或激活所得分差均保持为负，所测窗口的翻转无需假设具体融合内核故障。该对照针对 AR4 与 CPU 在同输入下的差异，AR1 与 AR4 的量化权重和运行状态仍需逐项对照。构建选项 `--layer27-mlp`，Debian 产物目录 `qwen17-tail-single-dlc-tap-SbcNcWmF/`，重放入口 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-final-mlp-control.py <DLC> <probe-dir> <checkpoint-dir>`。真机和重放结果保存在 `layer27-mlp-phone/{report,mlp-control}.json`。AgentIO 请求 `c8fb806e-e0bb-4ea1-84f8-f01fe5519601` 交叉复核了边界和独立样本的验证设计。

继续对照已冻结的 256 槽 AR1 尾块 DLC。两图最后四层的八份输入及注意力后 RMSNorm 静态权重，U8 原码、步长和偏移全部相同。最后一层 MLP RMSNorm 的入口和出口 A16 编码仍不同，出口步长分别为 AR1 0.0028672733 和 AR4 0.0062099108。固定真机 AR4 残差和真实静态权重，仅换 AR1 的 RMSNorm 入口或出口编码，CPU 后缀分差分别为 −0.075223 和 −0.072658，两者同换为 −0.071992，归一化输出没有裁剪。静态权重解释 CPU 对照与真机 AR4 的差异；两图使用相同静态权重，且单独改变归一化端口未在该窗口恢复 AR1 结果。后续应采集同窗原生 AR1 的实际残差或更早状态做对拍。冻结权重与端口清单为 `layer27-mlp-phone/ar1-ar4-norm-weights.json`，端口干预回执为同目录 `ar1-norm-port-control.json`。复现给末层 MLP 重放入口加 `--ar1-norm-report <ar1-ar4-norm-weights.json>`。

在 EasyTier onyx 重新执行冻结的 `validation-00364.wav`，复现 48 个 token 与 EOS，AR1/AR4 八组 Decoder 行和四组 Head 候选与归档逐位相同。新增同槽 166 的原生 AR1 尾块快照，在执行前保存已编码并解码读取的四个当前输入、八份历史 KV，在提交 KV 之前保存九个原输出。用原始共享 Context 中的 `layer0_ar1` 独立回放，12 份输入复现全部九个端点输出。五张量单图探针重复一致，但与原图相比，hidden 有 800/2,048 值变化，最后一个 K/V 各有 211/1,024 和 705/1,024 值变化。因此保留回执，未把该图的内部取样当作原生 AR1 状态。快照与探针回执位于同级 `qwen17-cross-00364-20261201-235504/` 的 `summary.json` 和 `native-tail-phone-retry/report.json`。

在同一个原生 AR1 尾块上交叉回放当前 hidden 与可见 KV，保持原生 RoPE、mask、位置和后续评分。AR4 历史臂复制冻结的 AR4 历史，再把前一个有效行的新 KV 放入槽 165，目标槽或后续槽保持零。原生输入和历史复现全部九个端点。按 hidden/KV 来源，原生/原生、原生/批量、批量/原生、批量/批量的分差依次为 +0.259388、+0.252483、+0.370952、+0.365818，原 AR4 为 −0.073725。该窗口中的 AR4 hidden 和可见 KV 经转码送入原生尾块后，单换或同换均未带来负分差。这个对照固定的是原生执行图与原生 RoPE，不能据此将自然路径的全部误差归到某一内核。复现脚本为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-native-tail-input-kv.py`，回执为新捕获目录内的 `native-input-kv-cross/report.json`。AgentIO 请求 `bfa28e7b-7bdf-490c-950c-ddce2f8db5db` 独立复核了当前输入、前缀和 KV 有效位的控制方法。

同一快照复测只暴露 MLP 前残差的单张量探针。它与五张量探针的重叠内部残差和九个原输出逐位相同，均与原始共享 Context 存在同三处端点差异。两份独立编译探针都未通过原生残差采样准入。Debian 已用同一 DLC、同配置构建无探针单图对照，待用同快照验证，以区分单图重编译与新增输出的影响。构建入口 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-native-tail-tap.sh`，单张量与无探针产物分别在 Debian 的 `native-tail-tap-V2TEgGtY/` 和 `native-tail-tap-FedgsMg4/`，单张量回执为新捕获目录的 `native-residual-phone/report.json`。

无探针 O=2 单图在冻结快照上与先前两份 O=2 探针的九个原输出逐位相同，仍与原始共享图在同三个端点有差异。新增取样输出并非此次差异的必要条件。原始 `capacity256/bundle/block-6/htp.json` 和编译日志记录 QAIRT `2.52.1.261105124957`、v73、SoC 85、O=3 和 AR1/AR64 双图权重共享。使用同版本 Linux 生成器、归档的两份量化 DLC 及相同配置重建双图，把无探针与仅 AR1 残差探针作为两臂。两图原有输入与输出 ABI 均与原包一致；探针臂只增加一个 AR1 输出。O=2 无探针回执为新捕获目录的 `native-no-output-phone/report.json`。AgentIO 请求 `1a068568-1c60-42e9-a0a1-3368ad43afd8` 复核了编译来源和逐端点对照。

在 EasyTier onyx 上，按原配置重建的 O=3 共享图及单残差探针各重复执行两次，均逐位复现槽 166 的全部九个原生 AR1 输出。新增 MLP 前残差在两次探针执行之间也逐位相同。两份重建二进制与原包的摘要不同，运行保真证据以冻结输入上的 AR1 端点为范围。此次对照同时恢复了原生 O=3 与共享打包，尚未拆开两者的影响。使用构建入口的 `--shared-rebuild` 与 `--shared-residual` 重建，回执分别在 `shared-rebuild-phone/report.json`、`shared-residual-phone/report.json`，编译摘要为新捕获目录的同名 `*-compile.json`。

为拆开编译优化级别和共享打包，保留同一冻结的 AR1 尾块 DLC、QAIRT 版本和设备配置，将无探针单图的 O=2 改为 O=3，再加一臂 O=3 单残差输出。固定 `00364` 槽 166 的 12 份输入。O=2 单图在 hidden、最后一份 K 和 V 分别有 800、211 和 705 个读回值不同；O=3 两臂各执行两次，九个原端点均与冻结原图逐位相同。O=3 的单图和共享图残差探针连同新增残差在内的十个输出也逐位一致。本窗口可用 O=3 单图保留原生端点和残差，权重共享并非这个对照的必要条件。结果范围限该尾块和快照，AR1/AR4 的跨规格差异及误接受仍待解决。

在 Debian 将 `pocketvoice-qwen17-native-tail-tap.sh` 单图配置的 O 从 2 改为 3，分别传 `--stock-rebuild` 和 `--residual-only`。用 `pocketvoice-qwen17-native-tail-tap-device.py` 对两份产物重放同一快照。配置、构建日志、端点回执与 O=2/O=3 差异统计在 `build/m2-ar1-o3-single/`。AgentIO 请求 `c3684cac-0650-4532-b588-3cfafbaad4bc` 核对了另一组误接受夹具。后续先冻结 `00040@4` 和 `00764@14` 的窗口输入、原生 KV 与 Head 路径，再确认首层 RMSNorm 输出探针对 hidden 和八份 KV 端点透明后对拍。

真实 AR1 和 AR4 的末层 MLP 前残差相对 L2 差 4.04%。用同一残差分别重放两图的 DLC 后缀，AR1 权重和编码在 AR1 残差上为 +0.256791，与真机 +0.259388 接近；换 AR4 残差仍为 +0.401124。AR4 权重和编码在 AR1 残差上仍为 −0.191022。归档 AR1 的 gate、up、down 是有符号 W8、按输出通道量化；归档 AR4 三者为 U8、逐张量量化。固定已采集的 AR4 归一化输出、剩余算术、端口和 Head 分别替换三份 W8 权重，gate、up、down 单换为 −0.013374、−0.169056、+0.446924，三者同换为 +0.400231。该对照表明仅替换下投影权重足以翻转本窗口评分，待真机验证可用候选。复现给末层 MLP 脚本加 `--ar1-probe`、`--ar1-dlc` 与 `--ar1-norm-report`；回执保存在新捕获目录的 `shared-residual-phone/ar1-ar4-residual-cross.json`。

冻结 DLC 下只把 AR4 尾块 O=2 改为 O=3，四行 hidden 和六个新 KV 端点发生变化，目标分差仍为 −0.055037，原 O=2 为 −0.073725。优化档位单独改变没有恢复此窗。构建选项 `--o3-control`，回执为原捕获目录的 `ar4-o3-phone/{report,focus-scores}.json`。另用原始 ONNX 与相同校准样本生成 W8A16 逐输出通道版本，检查了四层 28 个全连接权重的有符号码、量化轴、零偏移和正步长。该版本将多个权重一起改变，区别于 CPU 单换末层 down 的对照。构建脚本为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-ar4-per-row.sh`，Debian 目录为 `ar4-tail-per-row-UkMb8Nev/`。

逐输出通道尾块的 28 个矩阵共 201,326,592 个 W8 原码，及轴 0 的全部步长与偏移，均与冻结 AR1 DLC 一致。此次重新量化改变了九个外部端口的编码，端口名称、维度和 U16 类型保持一致。在 EasyTier onyx 上把同一份冻结的实际 AR4 尾块输入分别送入原图与候选图，各自重复两次。每份图自己的九个输出逐位可重复，两图之间输出不同。随后用原始 AR4 Head 处理两份 hidden，目标行的 19 个候选逐项一致。按照原 CPU 重排，原图选择 12829，分差 −0.073723；逐输出通道候选选择原生 AR1 的 3093，分差 +0.439049。该证据覆盖 `validation-00364.wav` 槽 166 的冻结窗口，尚未验证候选进入连续验证后的 KV 提交、其他分歧位置与独立录音。Debian 权重对照为 `native-weights-comparison.json`，原捕获目录的真机回执为 `ar4-per-row-phone/report.json` 和 `ar4-per-row-head/report.json`，Head 对拍入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-ar4-tail-head-device.py`。

随后把逐通道尾块接入完整 AR4 连续验证。采用同一 Native runner、Nominal、Head、冻结音频与 oracle tape，原图和候选交替先后执行。六个用例最终都匹配 137/137 token 与全部终止理由，包括强制 lane 2 拒绝后的 CAPACITY 和强制 lane 1 拒绝后的 LIMIT。候选实际通过批量提交 126 个 token，原图 123 个；AR4 目标预测偏差由 6 个降至 3 个。候选修复 `00364` 的索引 6，也消除了 `00645` 的两处目标偏差及容量用例的一处目标偏差。`00364` 仍在索引 10 预测错误，并在索引 47 将 EOS 预测为 token 13；`01021` 的索引 7 仍不同。以上三处由原生纠正维持最终输出，严格逐轮一致性仍未通过。此为带 oracle 和强制拒绝的单次正确性筛查，记录的时间不作为性能验收。复现在 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-ar4-per-row-continuous.py <tail-context> <output>`，回执和逐轮日志为 `qwen17-per-row-continuous-20261202-002231/`。AgentIO 请求 `017b8aab-9da0-44a7-88f5-a88eda5c673d` 复核了逐轮、最终输出与提交三类证据。

离线使用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-ar4-commit-audit.py <suite-directory>` 从每轮接受和原生纠正重建连续输出，核对了上述 12 个实验臂的 token 顺序、下轮逻辑位置、可写容量、实际批量提交数和原生纠正数。输出为 `commit-audit.json`。此审计覆盖日志中的提交位置和序列，未读取每轮 HTP KV 缓冲的原码。

用同一量化选项构建第 20–23 层，并同时替换 AR4 最后两块。根据归档 ONNX 与原校准清单构建，28 个全连接权重均验证为有符号逐输出通道 W8。六个对照用例把 `00136` 换成独立录音 `00950`，其余保留。两臂最终都匹配 136/136 token 与六个终止理由；原图和两块替换分别有 7 和 4 个 AR4 目标偏差，批量提交分别为 121 和 124 个，12 臂均通过日志提交审计。两块替换仍在 `00364` 的 10、47 和 `01021` 的 7 分歧，也保留了两臂共同的 `00950` 索引 22 分歧。第 20–23 层替换未消除已知剩余反例。构建入口加位置参数 `20`，Debian 目录为 `ar4-tail-per-row-yzRmrkRz/`；真机回放入口加 `--earlier <block20-context>`，回执与提交审计在 `qwen17-per-row-two-tail-20261202-002624/`。

在原图与单块逐通道尾块的连续拒绝点，额外记录实际 AR4 验证行、实际原生纠正行及各自 Head 的候选。从两条录音的四臂确认，新增记录复现既有最终 token 与拒绝位置。交换两份候选集合做原始 CPU 重排后，逐通道候选在 `00364` 的索引 10 与 EOS 索引 47 都仍由 hidden 决定赢家，两个 Head 均已包含正确 token。对应 hidden 相对 L2 为 14.85% 和 17.73%。`01021` 的索引 7 则相反，批量 Head 留下 1773、缺失同 tile 的 3837；用原生候选对同一批量 hidden 重排可恢复 3837，原图和逐通道尾块均如此。该结论来自实际拒绝和原生纠正状态，保留了此前提交历史。采样首轮的脚本参数名被命令列表覆盖，修复后复用经指纹校验的设备暂存目录，并完成全部四臂。复现加 `--trace-rejects`，交叉重排入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-reject-head-cross.py`，原始逐轮日志、张量和 `head-cross.json` 位于 `qwen17-per-row-reject-trace-retry-20261202-003446/`。

保留逐通道尾块、其余六个 AR4 块和原生 AR1 纠正链，只在冻结的每 tile 单候选与双候选 Head 间切换。EasyTier 六个用例两臂均匹配 136/136 个最终 token 与 EOS/CAPACITY/LIMIT，12 臂通过提交序列和位置审计。两候选修复了 `01021` 的索引 7，整条 16 个 token 不再需要原生纠正。批量提交从 124 增至 125，目标偏差 4→3；`00364` 的 10 与 47、`00950` 的 22 保持原有分歧，六组未见新增偏差。试验一次一臂，用于正确性筛查。复现给连续回放入口加 `--top2`，回执为 `qwen17-per-row-top2-20261202-003731/{summary,commit-audit}.json`，两臂使用同一 runner 且原生块遮罩为零。AgentIO 请求 `62581796-03ec-4cb4-8495-fd32449f8f73` 复核了漏选修复与新增偏差的判据。

在原图及逐通道尾块的连续拒绝实际状态上，读取输入 embedding、七块输出和两路 Head 候选。读数重复了 `00364` 与 `00950` 的现有拒绝及最终序列，四臂通过提交审计。逐通道尾块的三个拒绝点，两路输入 embedding 都逐位一致，第一块输出相对 L2 已分别为 38.94%、35.95% 和 4.12%，最终为 14.85%、17.73% 和 5.65%。三处 Head 均已包含正确 token，交叉候选集合后仍由 hidden 决定赢家。第一块的 AR1 与 AR4 量化 DLC 实际使用相同的 28 个有符号逐输出通道 W8 矩阵，全部 201,326,592 个权重码及每通道步长、偏移逐项相同。

`00364` 两个拒绝点的第一块 AR1/AR4 hidden 输出码均未到达量化端口边界；将原生值按批量输出编码重编码也未降低相对 L2。`00950` 的通道 1793 在双方都到达各自下界，AR1 为 −11.24376、AR4 为 −10.13453。把原生值按 AR4 端口重编码后，该块相对 L2 从 4.12% 降至 1.50%。重编码只衡量端口对本窗口数值差的贡献。回执为 `qwen17-per-row-block-trace-20261202-004121/` 下的 `head-cross.json`、`block0-weights.json`、`block0-ports.json`、`block0-hidden-ports.json` 和 `commit-audit.json`。采样代码由 `pocketvoice-qwen17-continuous-head-trace-source.py` 生成，使用连续入口 `--trace-rejects` 的逐块版本。

在尾块逐通道与双候选 Head 的组合上，只把块 0 改用原生 AR1 逐行计算。每轮保存原生块受影响的 KV，逐行暂算后还原，再按接受行数提交。三条录音两臂最终都匹配 101/101 个 token 和三处 EOS，六臂通过提交日志审计。块 0 逐行版本消除了 `00364` 的索引 10 与 47，47 个后续 token 都经批量验证提交，无需纠正；`00645` 仍无偏差。`00950` 的索引 22 继续由原生纠正。因此同一个块 0 干预足以解决 `00364` 的两处已知剩余问题，未解决 `00950`，严格逐轮一致性仍缺证据。复现加 `--top2 --native-first`，回执为 `qwen17-per-row-native-first-20261202-004618/{summary,commit-audit}.json`。本次只比较了 0 与 1 两个原生块遮罩，未估计真实草稿下吞吐。

从该轮同进程日志单列首 token 后的独立 AR1 步时之和，与 oracle 连续解码总墙钟相比，`00364`、`00950`、`00645` 的比率分别为 2.00、1.91、1.93。`00950` 仍有拒绝和原生纠正。这是同轮单次解码筛查，未运行实际 Draft，也未提供请求级 P50/P95。回执为同目录 `decode-timing-screen.json`。拒绝点固定 Head 分数还显示，`00950` 的 3837−36993 分差在原批量尾块为 −0.85857、逐通道尾块为 −0.10090，而各自原生纠正为 +0.11666、+0.09694，见逐块目录的 `00950-focus-scores.json`。

对 `00950` 保持块 0 原生，并尝试逐一再换回一个块。掩码 1、65、3、5 都仍在索引 22 预测 36993，原生纠正成功，最终 31/31 token 与 EOS 一致。掩码 9 在相同索引的原生纠正也输出 36993，连续检查在 22/31 处停止。该臂完成时电池达到 42.3 °C，既有护栏阻止后续试验，系统热状态为 0。保存完整运行日志和原本未进入汇总的掩码 9 结果，并调整收集器在触发结束护栏前写入已完成臂。该臂温度超出筛查范围，未用于比较性能。回执为 `qwen17-per-row-mask-screen-20261202-005021/{summary,commit-audit,thermal-stopped-arm}.json`；AgentIO 请求 `033209c1-5c94-4971-89c9-a208375be791` 复核了单变量筛查、错误接受与提交证据的边界。

降温后补跑其余两个掩码。33（块 0 和 5 原生）仍在索引 22 预测 36993，原生纠正后 31/31 token 与 EOS 一致。17（块 0 和 4 原生）修复了该位置，31/31 token 与 EOS 一致，30 个后续 token 均经批量验证提交，没有原生纠正。两臂都通过提交日志审计。17 是此单块增量筛查唯一达到该录音零目标偏差的配置，仍须将真实错词 36993 注入草稿以检查错误接受，并在其他录音和边界上回归。复现使用连续入口 `--top2 --native-masks=17,33 validation-00950.wav`，回执为 `qwen17-per-row-mask-screen-tail-20261202-005916/{summary,commit-audit}.json`。

在 `00950` 的索引 22（从零计数）注入实际错词 36993，原生 AR1 的标准 token 是 3837。掩码 1 的校验日志为 `22,3837,36993,36993`，会接受错词，归档对照在提交错误行之前停止。掩码 17 的日志为 `22,3837,36993,3837`，正确拒绝，但基于已提交混合 KV 的原生纠正输出 36993。两臂都在 22/31 处终止为 `DIVERGED`，未达到严格 verifier 门槛。对照独立 AR1 两臂均为 31/31 和 EOS。

同轮的 `00364`、`01021` 以及归档样本 `ascend-00031-0.wav`，两臂分别匹配 48、16、18 个 token 及 EOS，均无目标偏差或纠正。`capacity-lane2` 的掩码 1 正确拒绝并纠正注入，16/16 和 CAPACITY；这一臂结束时电池 42.1 °C，护栏在落盘后中止，掩码 17 未跑。七个完整一致的运行通过提交位置日志审计。入口使用 `--top2 --native-masks=1,17 --archived-regression --inject validation-00950.wav:21:1:36993 validation-00950.wav validation-00364.wav ascend-new-01021.wav ascend-00031-0.wav capacity-lane2`。回执为 `qwen17-per-row-mask17-injected-20261202-010626/{summary,commit-audit}.json` 与各臂日志。AgentIO 请求 `5f06aeb5-f492-4d08-b64f-1af6fc54ddc6` 独立复核了注入判据和各里程碑的证据边界。

原生纠正固定在 KV 槽 181，用同一个输入 token 17340、相同 AR1 Decoder 和 Head 做分区替换。纠正前槽 181–183 的原生 KV 逐码保持与该轮暂算前一致。只把本轮刚提交的槽 180 替换为原生值，仍得 36993；仅把更早的槽 0–179 恢复为原生，保留混合的槽 180，即恢复 3837；全恢复也得 3837，还原混合状态又得 36993。块 0 与原生逐码一致，块 1–6 的较早历史各约有 16 万码不同。该点的纠正失败可用更早已提交的混合历史解释。对照版本由 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-injected-kv-source.py` 生成，经上述回放入口的 `--runner` 运行。回执见 `qwen17-injected-kv-controls-20261202-011057/`。

掩码 17 的另一个隔离版本在首次拒绝后清空混合历史，从原始音频提示重新执行原生 prefill，并逐 token 确认先前提交的前缀，再由原生 AR1 完成本请求。`00950` 确认全部 22 个前缀 token，索引 22 纠正为 3837，最终 31/31 和 EOS。容量夹具确认 3 个前缀 token，最终 16/16 和 CAPACITY。两例均通过提交游标和实际纠正、后续 token 的日志审计。达到 42.0 °C 时两例已完成并落盘，护栏结束会话。`00950` 单次重建成本为 2,445.52 ms，包含重新 prefill，未做重复性能测量。此回退处理的是已观察到拒绝且前缀仍正确的情况；严格模式仍需要发布前证明接受路径与同状态的原生 AR1 一致，尤其是原始 Head 与 Decoder 的误接受反例。AgentIO 请求 `fcaf30c8-2dec-4434-b382-3de48684c6e4` 复核了位置对齐和该回退的适用范围。

复现使用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-canonical-fallback-source.py` 生成 `oracle-ar4-17-canonical-fallback.cc`。两种隔离 runner 均以 NDK Clang `--target=aarch64-linux-android28 -std=c++20 -O3 -ffp-contract=off -DPV_KV_CAPACITY=256 -static-libstdc++` 构建，引用 QAIRT 的 QNN、HTP 头文件和本目录，链接 `-ldl`。用上述回放入口传 `--runner <新 runner> --top2 --native-masks=17 --inject validation-00950.wav:21:1:36993 validation-00950.wav capacity-lane2`，再用同目录的 `pocketvoice-qwen17-ar4-commit-audit.py` 读回执。本轮记录在 `qwen17-canonical-fallback-20261202-011319/{summary,commit-audit}.json` 及各臂日志。

另建提交前的原生对照，冻结 tape 只提供候选，实际生成的原生 token 决定是否接受及最终停止原因。每轮 AR4 暂算后恢复临时改动，原生 AR1 的七块 Decoder 和 Head 逐一步进，原生 KV 独占正式历史。日志同时保存草稿、从同一轮前缀出发的影子验证结果、原生判定、提交游标及纠正。影子验证可以使用批量 Head，或使用逐行原生 Head 隔离 Decoder 差异。此对照每步仍执行原生推理，并额外运行影子图，作为正确性参考；批量 KV 提交计数为 0。

用冻结原图、掩码 18 与批量 Top2，在 `00589` 索引 10 复现候选 48583 被影子结果接受，原生提交前检查输出 40990，最终 13/13 与 EOS 一致。后首 token 诊断耗时 1,879.36 ms，同次独立 AR1 逐步合计 1,208.96 ms，属于单例成本对照。保留原图和掩码、改用影子逐行原生 Head，在 `00040` 索引 4 观察到影子输出 498，原生检查输出 11，最后 15/15 与 EOS 一致。两例的提交日志审计通过。原始回执分别为 `qwen17-strict-admission-head-20261202-011843/` 和 `qwen17-strict-admission-controls-20261202-012026/`。第二批在完成 `00040` 后 EasyTier 中断，已保存该例和中断日志。AgentIO 请求 `f390413d-1553-4242-98d4-47392af7eb2f` 复核了四个已知误接受点、原生位置语义以及 GLM 所复用的纯判定函数边界。

重连后用同一 runner 和已核验资产补齐。四条绝对索引注入均命中，并逐一核对实际首 token、原生纠正、提交游标及 EOS。批量 Top2 的 `00589` 重现误接受；原生影子 Head 下，`00040`、`00764` 复现 Decoder 误接受，`00188` 在本轮的原生历史起点和 Nominal 档下，影子与原生检查都直接选 6638。实际原生检查四条均拒绝错词，共 66/66 token、4/4 EOS，批量提交 0 行。其后首 token 诊断耗时为同轮独立 AR1 步时和的 1.49–1.68 倍，且执行顺序固定，此结果只用来估计正确性对照的开销。末臂 42.2 °C，护栏在落盘后结束会话。补测回执为 `qwen17-strict-admission-controls-resume-20261202-012130/`。

复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-strict-admission-source.py` 生成 `oracle-ar4-17-strict-admission.cc`，沿用前述 NDK 编译参数。回放入口传 `stock <输出目录> --top2 --native-masks=18 --runner <新 runner> --archived-regression`，按用例指定 `--inject ascend-00040-0.wav:1:3:498 --inject ascend-00589-0.wav:9:1:48583 --inject ascend-00188-0.wav:13:2:101970 --inject ascend-00764-0.wav:13:1:57553`。对 `00040`、`00188`、`00764` 分别加 `--native-shadow-head <完整文件名>`，并在位置参数列出要运行的用例。可发布的加速路径仍需证明批量结果与原生 AR1 的一致性并通过实际草稿净收益门槛。

#### 两个原生 Head 误接受点的首层对照

固定掩码 18、原生 Head、原始图包和 Nominal 档，在 onyx 复现 `00040@4`（窗口起槽 50，lane 3）与 `00764@14`（起槽 100，lane 1）。批量影子分别选中注入的 498 和 57553，正式原生判定分别选 11 和 3837。两条最终逐 token 匹配 15/15、20/20，均为 EOS，批量提交 0 行。块 0 的原始 U16 输入在绑定完成后保存，九份输出在 KV 写回前保存，同时记录量化参数、原生逐行历史及两路 Head 的候选与重排分数。

在同一设备直接加载原 Context、回放这些原码。AR1 六行与 AR4 两窗各自的九个官方端点都逐码复现。用冻结 DLC 在 Debian 构建首层 `/input_layernorm/Mul_1_output_0` 单输出探针（AR1 O=3、AR4 O=2），再分别重放同宽输入。八次探针执行的 **72/72 个原端点**也逐码一致。按实际槽位对齐后，两个目标行的 embedding 相对 L2 分别为 0.0055% 和 0.0064%，首层 RMSNorm 为 0.0538% 和 0.0492%。这是误差出现的位置，尚无证据表明这处差异足以翻转 token。

离线用冻结的 FP16 权重和原重排次序交叉两份候选。第一个反例中，影子 Head 的原集合没有 11；补入两路候选合并集合后，498 仍以 1.02555 的分差领先 11，原生 hidden 上 11 则领先 0.07529。第二个反例两路 Head 都保留 3837 和 57553，保持候选集合相同后仍随 hidden 翻转，原生与影子的 3837−57553 分差为 +0.30659 和 −0.81726。两例仍需追踪 Decoder 差异，补候选不足以修复这两个回放。

在 Debian 上对同次捕获的四行 Head 输入进一步扫描全部 151,936 个 token。冻结 FP16 embedding、FP32 norm，使用 FP64 RMSNorm 和点积。两条原生输入都把正确词排第一、注入错词排第二；两条影子输入都把同一对 token 的顺序翻转，未出现排名更高的第三个词。影子赢家领先正确词分别为 1.02558 和 0.81728。即使移除候选筛选，这两处仍误收；这一对照没有区分末块自身与上游输入的贡献。复现用下文的 `audit_tail_output_grid.py` 命令加 `--full-vocab`，逐行前五名和分差见 [全词表复算](strict-window-vocabulary.json)。

固定这两行候选与冻结的 FP16 重排权重，再单独交叉末块 `hidden_out` 的量化网格。AR1 的 U16 scale/offset 为 0.0198491253/−24555，AR4 为 0.0206148606/−23272。两路保存的 hidden 回到各自网格均逐值相同，全部已记录候选的重排分数也复现到 0.00001 以内。表中是正确词减误收词的分差，正值表示正确词排在前面。

| 反例 | 原生 hidden，原网格 → AR4 网格 | 影子 hidden，原网格 → AR1 网格 | 两网格无法由同一浮点输入产生的坐标数 |
| --- | ---: | ---: | ---: |
| `00040@4`，11 对 498 | +0.07529 → +0.07716 | −1.02555 → −1.02560 | 2,039/2,048 |
| `00764@14`，3837 对 57553 | +0.30659 → +0.30642 | −0.81726 → −0.84193 | 2,036/2,048 |

坐标检查按最近舍入反推 U16 码可能对应的输入区间，饱和端向无穷延伸，两端均外扩 FP32 容差。对照中把同一个已存 hidden 分别量化到两网格，四行共 8,192 个坐标的区间全部相交。真实两路的大部分坐标区间分离，仅将影子输出改编码到原生末端网格，两处的错词仍领先。该结果将这两例的调查范围缩到末端编码之前；没有定位到具体 Decoder 算子。复现用 `audit_tail_output_grid.py <phone捕获目录> <embedding和norm目录> <AR1末块元数据> <AR4末块元数据>`。AR4 元数据从原 `ar4-slots256-block24/decoder_ar4-w8a16-v73.bin` 用 `qnn-context-binary-utility` 读取，结果在 `build/m2-strict-window-capture/tail-grid/paired.json`。

现有两份窗口保存了块 0 的全部输入输出和 Head 输入，末块的输入与 KV 尚待采集。用 `prepare_tail_window_capture.py <m2-strict-window-capture归档> <原EasyTier桥接脚本> <输出目录>` 生成 `strict-tail.cc` 和 `capture_tail_device.py`。两路只采集块 6，沿用块 0 工具的真实注错、掩码 18、逐行原生 Head 和正式 KV 提交规则。驱动从末块输出中取原生行和实际注错的批量行，按各自 U16 编码解码，要求每路 2,048 个 FP32 值与同次 Head 输入逐字节相同才写入带 `block: 6` 的清单。设备回放时沿用上述两条绝对注错命令，通过 `--runner` 指定 `strict-tail`，结果放入新的 run 目录。

用 NDK r29 Android 28、C++20、O3、`-ffp-contract=off -DPV_KV_CAPACITY=256 -static-libstdc++`、QAIRT 头文件和 `-ldl` 编译。必须优先包含原版 `41485cb:research/qwen3-ar1/quant_io_256.hpp` 才能逐字节复现已测的块 0 对照二进制；当前共享写回头会改变 `updateCache` 的生成代码。两次编译仅切换抓取源文件，末块版本已构建为 AArch64。用已有两行 Head 向量构造的配对控制均通过，分别改动两路一个字节的四个负对照均被拒绝。随后在同一 onyx 上用该末块版本完成两条独立注错窗口采集。

末块真机复测中，00040 和 00764 仍分别发生一次批量误接受，逐行原生裁决挡住两次，最后 35/35 token、2/2 EOS 对齐。对应目标行在块 6 入口的 hidden 相对 L2 为 4.85% / 4.24%，出口为 14.62% / 10.72%；四个出口向量按各自网格解码后与同次 Head 输入逐字节相同。两窗各自起点的八个 past KV 端口，从原生 U16 网格转到批量网格均逐码匹配。该比较覆盖预存历史，窗内新产生的 KV 另计。[逐行与 KV 对照](strict-tail-window-comparison.json)

固定原 AR4 末块和全部非 hidden 输入，用 U16 replayer 在同机重放。两例原输入的各九个输出均逐码匹配。将从窗首至误接受行的 hidden 全部替换为同槽原生行并转到 AR4 输入网格，保留后续行。对目标行作固定双词 FP64 重排，正确词减错词的分差在 00040 从 −1.02558 变为 −0.95874，在 00764 从 −0.81728 变为 −0.70503。上游 hidden 替换不足以纠正这两例。仍需区分末块内部运算、KV 的图内转换和窗内注意力的影响。采集、bindings、重放原码位于 `build/m2-strict-window-capture/tail-grid/phone-20261202-evening/`。用 `compare_tail_window.py <窗口清单...>` 重算对照，`prepare_tail_hidden_swap.py <新输出目录> <窗口清单...>` 生成替换实验输入。[同机干预分差](strict-tail-hidden-swap.json)

末块配对已有可解包复算的归档 `build/m2-strict-window-capture/tail-grid/phone-20261202-evening/PocketVoice-M2-tail-replay.zip`。归档含窗口捕获、探针日志、重放输入与输出、冻结图包清单及复算工具。解包后用 `python tools/audit_tail_hidden_swap.py . <冻结bundle> tools/baseline-manifest.json` 复算分差；模型的 embedding 和 norm 由调用方提供，按冻结清单核对指纹。已验证两个样本的重放输入逐字节重建、原生对照各九个输出逐码匹配以及两组分差复现。改动一个原始输出字节的反向测试被拒绝。

在同一原 AR4 末块上，把目标行改绑为 lane 0，并用原生 AR1 在目标槽 53/101 的 hidden、RoPE、mask 和八份 past KV。三条后续 lane 仍在物理四行图中，lane 0 的遮挡保留对它们的屏蔽；同窗的前序行已经换成原生历史。所有覆盖输入在 AR4 网格重编码时均未裁剪。同次两条原 AR4 对照各复现九个端点。将正确词减错词的分差与原始窗比较，`00040@4` 由 −1.02558 变为 −0.95156，`00764@14` 由 −0.81728 变为 −0.69666，错词仍领先。对这两例，移除窗内前序行并换用原生历史不足以纠正排序；仍保留 AR4 本身的输入网格和宽图内部运算，未识别到单个算子。输入和重放日志位于 `phone-20261202-evening/native-history/`，用 `prepare_tail_single_row.py <新目录> <窗口清单...>` 生成输入，`audit_tail_hidden_swap.py` 加 `--single-row` 复算。[对照端点、裁剪计数和分差](strict-tail-native-history.json)

反向对照在同一原生 AR1 末块上执行。保持两处目标槽的原生单行布局，将全部 12 个输入逐端口先转到 AR4 网格，再转回原生 AR1 网格。两例分别有 45/48 个 U16 码变化，均无饱和裁剪；未改输入的原生对照各 9 个输出逐码一致。两例正确词减错词的分差分别从 +0.07528 到 +0.08408、从 +0.30657 到 +0.30822，排序都维持原生。结合 lane 0 的宽图对照，单靠入口网格往返所引入的精度变化未能解释错误选择。图内部的量化、融合与宽度相关内核仍需区分。两支工具均传 `--input-grid-roundtrip` 重算，设备回放图名为 `layer0_ar1`，同一 Context 的 companion 为 `decoder_ar64`。[逐端口改码统计和分差](strict-tail-input-grid-roundtrip.json)

复现材料在 `build/m2-strict-window-capture/`。依次使用 `pocketvoice-qwen17-strict-window-source.py`、`pocketvoice-qwen17-strict-window-device.py`、`pocketvoice-qwen17-block0-rmsnorm-probe.sh`、`pocketvoice-qwen17-block0-u16-device.py` 和 `pocketvoice-qwen17-first-rmsnorm-compare.py`。保留两份 `phone/*.window.json` 及原码、`replay/report.json` 和 `replay/comparison.json`。AgentIO 请求 `b5b0736a-2377-4494-9d0d-fc65d28c7638` 复核了同窗槽位与 KV 保存顺序。

在相同两窗追加首层 Q/K/V 的 FC 输出。AR1 O=3 与 AR4 O=2 探针各自逐码复现六条原生行、两个批量窗的全部 72 个原端点。两条目标行 Q/K/V 的跨宽相对 L2 分别为 0.04545% / 0.03069% / 0.06320% 和 0.04094% / 0.02602% / 0.05993%。从冻结 DLC 读取相同的逐输出通道 W8 权重和真实 RMSNorm U16 输入，用 CPU 做整数乘加，再按各自的输出编码重编码。36 组投影的全部坐标最多相差两个码，只有 7 个坐标超过一码。该实验覆盖首层投影，不证明后续注意力或其他层的执行相同。

`00764` 的前一可见行（索引 13、槽 100）有一处值得单独对照。首层 K 通道 928 从原生 2.60928 变为批量 2.43431，后者正好是 AR4 上界码 65535。只把原生 K 按 AR4 网格重编码，可在该通道复现原码，整行 K 相对 L2 从 1.40321% 降至 0.02540%。这确认了该投影离群差异的来源，尚未验证其对下一行误接受的影响。另按窗口起槽比较块 0 的八个历史 K/V。两窗共 1,228,800 个可见码均匹配预期转码和裁剪，分别有 5 和 6 个值越界，未见复制偏差。各图被掩蔽的剩余槽均为量化零值。

复现用 `pocketvoice-qwen17-block0-qkv-probe.sh`、`pocketvoice-qwen17-block0-qkv-device.py` 和同目录下的离线对照脚本。逐码重放、整数参考、K 上界和历史 KV 结果在 `build/m2-strict-window-capture/qkv/replay/`。AgentIO 请求 `80b2b8e6-f34f-4aee-a723-f5fe4fd51853` 独立复核了两窗端点与槽 100 的裁剪位置。

继续用同一原码重放首层 Q RoPE、K norm 和加权注意力。AR1 的第三个输出是 `/MatMul_1_output_0`，AR4 读同一步之后的 `/o_proj/MatMul_pre_reshape`，按各自布局还原为 16 个头。初次给 AR1 请求 AR4 的端口名时只注册了两个探针，修正后八次重放的 72 个原端点全部逐码匹配。两个目标行的真机加权注意力跨宽相对 L2 为 1.5694% 和 1.4065%。

对 `00764` 只恢复索引 13 的投影 K 通道 928。按实际 DLC 权重重算 KV 头 7 的 128 维 K norm 和 split-half RoPE，其他 K、Q、V、历史和 mask 均不变。从索引 14 读取的浮点注意力只改变共享该 KV 头的 Q 头 14、15。连续值和按端口重编码后的干预分别使加权输出改变 0.1447% 和 0.08285%。按 DLC 中逐算子的 U16 编码再计算，缩放后 QK 分数仍移动，但两头在 mask 相加后落入相同的码，Softmax 与加权输出完全相同。该端口的量化步长为 0.1531101。浮点和逐算子重编码的 CPU 参考分别与真机存在约 1% 和 1–2% 的偏差，结果未证明原 HTP 融合实现会舍弃同一扰动，也未接入后续 Decoder 和 Head 验证是否改回 3837。

复现及回执见 `build/m2-strict-window-capture/attn/` 下的构建脚本、`replay/report.json`、`replay/preceding-key-effect.json` 和 `replay/preceding-key-effect-quantized.json`。AgentIO 请求 `ce924293-d348-41bf-b928-165b186dcd6c` 复核了 GQA 映射、RoPE 配对与窗口列位。

在原 AR4 Context 上做了槽位干预。只把四层的 lane0 K/V 重编码到空历史槽 100，仅在目标 lane1 的 mask 交换列 100 和 256。原图对照复现冻结输出，但移位本身使目标 hidden 的 2,002/2,048 个码改变（相对 L2 1.1498%），第一层加权注意力也改变 0.5851%。因此移位没有通过原位置的等价性检查。在移位后的配置内，恢复裁剪值改变了 KV 头 7 的 90 个历史码，原九个输出、post-mask logits、Softmax 和加权输出都逐码不变。将实测列映射回同一位置后，原图与移位臂的有效 logits 只有两码不同，位于头 0 和 4、每处一码。Softmax 有 149 个有效码不同。该对照不能排除裁剪在原位置的影响。

另用同一冻结 AR4 DLC 暴露 `/Add_2_output_0` 与 `/Softmax_output_0`。两个窗的 18 个原端点都逐码匹配，新增端口使用原 DLC 编码，所有被屏蔽列的 Softmax 输出均为零。从冻结 Q/K 到 post-mask 的 CPU 参考分别有 173/864 与 326/1,632 个可见码不同，每处最多一码。直接从真机 post-mask logits 重算 Softmax，相对 L2 残差分别为 0.0453% 与 0.0661%。用真机 Softmax 重算加权输出，两窗残差约 0.0501%。此前 CPU 参考的主要偏差已在加 mask 的边界出现。原生位置上的精确单坐标干预和严格 verifier 仍未验证。

真机与离线回执在 `build/m2-strict-window-capture/attn/{slot-remap,slot-remap-mask,mask-probe/replay}/`，同级保留两个 replay 入口、列对齐审计及 CPU 边界检查。AgentIO 请求 `f6e1f676-2313-45fd-aae3-3daab997d3da` 复核了槽位干预、输出探针和 QAIRT 输入绑定的范围。

在槽位对照中进一步从冻结 DLC 读取四层八路 K/V 的合流和对称 MatMul 编码。对每个历史端口枚举 U16 原码并反求目标码，分别按完整转换链与直接按 MatMul 格点匹配。两种模型下八路共 8,192 个目标码均可表示，但真机目标 hidden 仍有 1,998 和 1,990 个码不同（相对 L2 为 1.1292% 和 1.0589%）。对齐物理列后，两臂的有效 post-mask logits 仍分别差 2 和 3 个码，Softmax 各差 149 个码。关闭槽位搬移作为原位置的严等价对照。回执为 `attn/slot-remap-lattice/{summary,column-aligned}.json`。AgentIO 请求 `ac5a9f85-a220-46dd-9443-5adda12c0f27` 复核了合流编码和准入条件。

同一冻结 DLC 的 AR1 O=3 也可暴露 post-mask 与 Softmax，独立重放六行时全部 54 个原端点逐码相同。按可见逻辑槽对齐原生 AR1 和批量 AR4 的真机结果。两处反例的 post-mask 相对 L2 为 0.8846% 和 0.9609%，Softmax 为 1.9372% 和 2.8171%。将原生 logits 重编码到 AR4 网格后差异几乎不变。用采集的概率和 V 重算加权输出，各档相对真机残差约 0.05%。仅交换 Softmax 概率，加权输出相对 L2 改变 1.5686% 和 1.4036%；仅交换 V 则为 0.0561% 和 0.0508%。这解释了两个冻结窗的首层加权注意力差异主要由概率传入，并未证明是哪一个 QK 算子先产生该差异，也未验证 token 修复。复现和端点回执见 `attn/mask-probe-ar1/`，交叉对照见 `attn/cross-width-mask.json`。

随后直接修改冻结 1.7B AR4/256 块 0 DLC 的 `/Add_2_output_0` U16 编码。步长从 0.1531101 缩到 0.00168229，仍覆盖 `/Mul_6` 的完整可见分数范围 −13.28 至 30.25，屏蔽值在输出端裁到约 −80。重读 DLC 证实只变这一处编码，图连接、张量形状、dtype 和 201,361,428 个静态元素与原件一致。只重序列化的对照保持原编码，真机两窗的 18 个原端点和两项探针也逐码复现。窄网格下两窗所有被遮挡列的概率仍为零，Softmax 对 AR1 的相对 L2 从 1.937% 降至 1.782%、从 2.817% 降至 2.098%。

再编译无探针候选，核实原 12 个输入和 9 个输出的维度、dtype 及编码均未变。将其接入完整掩码 18 的真机验证链，冻结音频、注入位置、原生 Head 和正式原生 KV 均与基准一致。两处注入成功抵达，影子仍误收 498 和 57553，原生判定纠正为 11 和 3837，最终 15/15、20/20 token 均匹配且 EOS，批量提交为零。因为两个直接反例均保留，关闭这张首层窄网格图作为严格 verifier 修复，继续保留原生 AR1 默认。

编译工具、编码审计、真机冻窗与完整链回执在 `build/m2-strict-window-capture/attn/postmask-encoding/`（`encoding-audit.json`、`replay/comparison.json`、`canonical/summary.json`）。AgentIO 请求 `6f432a53-2cfa-4138-9204-80f7b287abd7` 独立复核了 DLC 修改范围、掩蔽与验收边界。

在 1.7B AR4/256 严格原生判定中，将后续窗口的 token 暂存到发布前，先验证影子执行已恢复原生历史，再在原生验证阶段施加中断。容量夹具先提交 13 个 token，定向线程信号在下一条暂算后中断该窗，检测到 57,307 个历史码改动；恢复后从原游标发起独立回放，16/16 token 和容量停因一致。`00950` 先提交 5 个 token，第二条暂算前设置 1 ms 的时钟预算，在 86.69 ms 的同步原生行返回后回滚，检测到 114,601 个码改动。从该游标用原生 AR1 续跑得到 31/31 token 和 EOS。两臂均逐码核对 14,680,064 个历史值，发布游标在中断时保持原值。取消臂的后缀记录属于测试恢复回放。复现先运行 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-strict-interrupt-source.py` 再运行 `pocketvoice-qwen17-strict-publish-source.py`，回放用 `--strict-interruption cancel` 或 `--strict-interruption deadline`。回执在 `build/qwen17-strict-interrupt/publish-{cancel,deadline}-20261202-040951/`。

另用与冻结资产摘要一致的 QAIRT 2.52.1 HTP provider 查出同步 `graphExecute` 支持 signal，异步版本未提供相同能力。在一份冻结 GLM AR4 首块输入上，1,000 µs 的 SDK 超时返回 `QNN_GRAPH_ERROR_TIMED_OUT`，用时 5.72 ms。由辅助线程约 1 ms 后触发 SDK abort，返回 `QNN_GRAPH_ERROR_ABORTED`，用时 4.69 ms。两次 signal 均成功释放，随后对同一个图无 signal 重跑，24,576 个 U16 输出码逐项恢复，解码输出也与归档一致。回执为 `build/qwen17-strict-interrupt/htp-signal-capabilities.log` 和 `htp-signal-graph-20261202-041455/raw.log`。

把 SDK signal 传入严格多块探针的第二条暂算行、第 4 个原生 Decoder 块。在两条录音上各跑取消和超时，确认该行只有前 3 块写入过 KV。取消由辅助线程在目标同步调用开始后触发，图耗时 5.72–8.79 ms，返回 6031。设置 1,000 µs 的超时后，图在 5.65–5.86 ms 返回 6033。这里记录的是被中断图本身的耗时。同步执行及触发线程均结束后才释放 signal。每臂逐码恢复 14,680,064 个历史值，关闭该窗口时发布游标仍为 5 或 13。四臂共回放 58 个后缀 token，与已发布前缀合并后 **94/94 token 和 4/4 停因**精确匹配。取消后的回放用于检验恢复，未进入取消臂的发布记录。复现入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-strict-sdk-signal-source.py`，设备脚本传 `--strict-sdk-signal` 与对应的 `--strict-interruption`。回执位于 `build/qwen17-strict-interrupt/sdk-{cancel,deadline}-20261202-041802/`。APK 尚待接入验证。

归档复核可直接运行 `python -B research/qwen3-ar1/audit_strict_verifier.py <原始日志> <独立 AR1 tape>`。注入臂加 `--inject <绝对 token 索引> <错误候选>`，SDK 中断臂加 `--expect-interruption cancel` 或 `deadline`。默认出口码 0 表示原生发布、回滚和诊断回放符合冻结对照。加 `--reject-on-shadow-drift` 后，影子结果有任何分歧就返回 2。八臂汇总位于 `build/strict-verifier-log-audit/summary.json`。四次错词注入均纠正，`00040@4`、`00589@10`、`00764@14` 复现影子误接受，`00188@15` 此轮影子也拒绝候选。错误注入参数的反向测试返回 1。AgentIO 请求 `75126d34-4f30-4e8d-b4f9-004d3b0fe33f` 对照了原始日志、历史反例和容量停因。

连续提交用 Nominal 在同一 11.2 秒录音、另一条既有反例和 240 槽容量夹具对照完整 AR4 与只替换最后一块的变体。两臂最后都分别复现 48/22/16 个原生 token 及 EOS/EOS/CAPACITY。11.2 秒录音的 AR4 校验目标在索引 6、10 偏离，替换尾块后修正索引 6，保留索引 10 的偏差，并在索引 47 将 EOS 预测为 13，最终由原生纠正路径恢复 EOS。另一录音和容量夹具的目标差异分别从 2、1 减为 0，范围限这两条。因此最后一块可改变目标反例，单独替换仍不满足严格 verifier 门槛。复现入口 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-last-native-continuous.py`，双臂原始日志与结果在 `followup-20261201-123202/qwen17-last-native-continuous-20261201-225552/`。

0.6B 的 256 槽独立基线导出使用 18 条真实 BF16 trace，留出含 3 条 prompt 超过 128 槽的录音。AR1 和 AR64 的起始层 0–20 默认 ORT 均通过；起始层 24 默认设置超差，关闭图优化后通过原有容差。14 张图均生成 v73 Context。隔离 CLI 将 WAV 读入上限设为 18 秒，记录真实 prompt 槽数。四条留出分别为 82、151、160、161 槽，真机均以 EOS 正常结束，四条与对应 BF16 的完整 token 都有差异。另用 17.3 秒的拼接音频实测 240 槽输入加 16 个生成 token 达到 256 槽。0.6B 的 256 槽原生基线与 128 槽 ASCEND 分开保存。转换证据在 `$DEBIAN_BUILDS/htp-20261201/qwen06-capacity256/`，真机证据在 `followup-20261201-123202/qwen06-256-native-retry/baseline.json`。该规格的 AR2/4/8 七块都已另行生成 v73 Context，起始层 24 均使用关闭 ORT 图优化的严格通过记录。

0.6B / 256 槽四条留出的原生 AR1 对照覆盖 125 个可比较位置。下表各档独立运行七块和配套 Head，并用同一位置的真机 AR1 KV 建立每个窗口。

| 宽度 | 逐位置 token 匹配 | 首拒绝前累计匹配 | 真实容量夹具 | 固定 oracle 耗时占 AR1 单步总耗时 |
| --- | ---: | ---: | ---: | ---: |
| AR2 | 122/125 | 122/125 | 15/15 | 68.8% |
| AR4 | 121/125 | 120/125 | 15/15 | 36.9% |
| AR8 | 121/125 | 108/125 | 15/15 | 20.6% |

所有 AR1 控制请求匹配冻结的 256 槽 token 和终止原因。固定 oracle 耗时包含 KV 快照、Decoder、Head 和重排。真实 Draft、纠正执行及事务提交需要另计。逐层图和计时结果保存在 `followup-20261201-123202/qwen06-256-oracle-matrix-summary.json`。

**动态选宽的事后上限。** 离线复核六段 0.6B/256 录音的 AR2/4/8 日志，三档的 AR1 token、prompt 长度和停因均一致。只使用原日志里同起点、同候选长度、全窗与 AR1 匹配的计时；排除包含错词的 10 个窗。沿这些已实测的窗和原生 AR1 单步，求首 token 之后总耗时最低的走法。AR1 单步采用三档对照的逐 token 中位数。每次只允许一种批量图时也用相同办法求解。

| 录音组 | AR1 | AR2 或 AR1 | AR4 或 AR1 | AR8 或 AR1 | 三档动态或 AR1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 四段同组归档 | 9616.9 ms | 6782.6 ms | 4085.1 ms | 3522.9 ms | 2780.2 ms |
| 两段补测短录音 | 1368.6 ms | 936.9 ms | 409.2 ms | 240.0 ms | 240.0 ms |

四段归档中，动态方案比最好的固定规格方案少 21.1% 的计时，主要来自可以绕开个别不匹配窗。两段短录音里，固定 AR8 已达同样的事后最小值。这个上限假设事先知道哪些窗完全正确，并直接重用从原生 KV 起跑的计时。同一请求实际混合宽度后的 KV 误差、草稿成本、严格裁决及切图开销均未计入。它给出了继续研究调度的空间，无法支持上线或启动 DSpark/MTP 训练。复算用 `python audit_width_oracle_ceiling.py <AR2日志目录> <AR4日志目录> <AR8日志目录>`；短录音目录需加 `--glob "*.wav.log"`。[逐录音结果](width-oracle-ceiling.json)

**固定规则的留出重放。** 只用四段归档的满窗拟合 AR2/4/8 的耗时比。每次计入验证耗时；整窗存在不一致时再计入全窗 AR1 重跑。所得比值依次为 0.737、0.448、0.398，之后冻结。留出重放在当前游标的已记录满窗中选择比值最低的规格，直到选择完成才读取该窗的匹配结果和耗时。缺少满窗时走 AR1。两段留出中共尝试四个批量窗，其中一个 AR2 窗需要重跑。动态规则共 656.43 ms，同口径固定 AR2/4/8 分别为 1028.46、703.69、848.29 ms，AR1 为 1368.56 ms。动态规则比最佳固定规则少 6.7% 的计时，且两条录音中各有一条快于、慢于固定 AR4。

留出规则不读取正确答案来选宽，但仍假设能免费判定一个候选窗是否完全正确，也直接重用原生 KV 上的计时。该筛查只覆盖两条录音，满窗限制也与上一轮允许填充尾窗的事后上限不同。没有足够证据改变严格 AR1 默认。复算用 `python evaluate_heldout_width_policy.py --train <AR2> <AR4> <AR8> --heldout <AR2> <AR4> <AR8>`，三档目录对应上一轮两组归档。[留出结果](heldout-width-policy.json)

在发生差异的两条录音上，交换 AR1 和 AR4 Head 的输入 hidden。对同一份 native AR1 hidden，两个 Head 最终选择 61/61 一致；对同一份 AR4 hidden，两者也 61/61 一致。四处候选差异都随着 AR4 Decoder/KV 路径输出复现，hidden 相对 L2 为 5.16–7.74%。记录在同级 `qwen06-256-head-cross/summary.json`。

### 0.6B / 256 槽混合 Decoder 对照

逐块对照从同一窗口开始，用独立 AR1 每块的真实 hidden 输入跑 AR4，后者读取窗口起始的冻结 KV。两条出现错字的音频共有 427 组逐块记录，四处错字的首块相对 L2 为 21.03–26.32%。只替换首块的输出仍剩三处错字。将首块 AR4 输出按 AR1 网格重新量化，四处均仍存在。将七块输出都按 AR1 网格量化后仍剩三处。

Debian 将 AR4 首块校准集从 92 个窗口扩到 200 个，加入 AR1 校准策略中的 prompt 采样点。留出集仍为 33 个窗口。首块 `hidden_out` 的量化步长从 0.0002072 变为 0.0907375，接近原 AR1 的 0.0907373。替换这一张图后，冻结 AR1 对照仍全通过，AR4 在普通集的 125 个位置出现 5 处差异，原图为 4 处。两图在同一真实容量夹具上都是 15/15。回执见 `followup-20261201-123202/qwen06-256-prefill-calibration/`。

三个首块 DLC 的同名记录中，44 个 W8 编码均相同。252 个可比 A16 编码中，原 AR4 有 17 个步长与 AR1 相差至少 2 倍，增加 prompt 校准后为 0；两种 AR4 都只有 24 个编码完全相同。该对照说明范围接近仍不足以保证验证一致。记录在同级 `dlc-activation-comparison.json`。

固定原始 AR4 首块 W8A16 DLC，只将 HTP Context 编译级别从 O=2 改为 O=1。21 个端口的维度和量化编码完全一致，真机普通集却有 110/125 个 token 不同，容量夹具有 12/15 个不同。其余六块及 Head 沿用旧图。结果确认编译级别本身可改变输出；O=1 在本规格直接排除。记录在 `followup-20261201-123202/qwen06-256-o1/`。

在同一批 200 个校准窗口和同一份 ONNX 上关闭两组的转换器化简，仅实验组覆盖 16 个 RMSNorm 激活的 AR1 编码。DLC 显示 16 个覆盖均生效，两组可见算子的名字、类型和顺序相同。普通窗由 120/125 改善到 122/125，容量由 15/15 退化为 14/15，仍无法作为严格 verifier。实验组同时有五个新 KV 输出端口的量化步长微调，其中一个端口的 offset 变动 1。回执见 `qwen06-256-norm-control/`、`qwen06-256-norm-pinned/` 与 `qwen06-256-prefill-calibration/normalization-pin-audit.json`。

混合试验使用前五块 AR1、后两块 AR4 和批量 Head。同一请求从独立 prefill 起步，轮间保留提交的 KV。四条录音和一条 240+16 容量夹具共 145/145 token、4/4 EOS、1/1 capacity limit 与独立 AR1 一致。预先知道正确候选时，解码用时为同轮 AR1 对照的 73.9–79.3%。改为前六块 AR1 的结果同样一致，用时为 85.8–87.2%。该时间包含候选图、重排和 KV 提交，排除真实 Draft 与 prefill。

分别在第 0、1、3 行注入一次错误候选，以 AR1 纠正后续跑。三条检测均保持全 token 和停机结果相同，解码用时为 AR1 的 85.5–92.1%。另在一条录音的每轮首位注错，30 次拒绝全部纠正，用时为 AR1 的 3.98 倍。这些用例以已知正确 tape 提供其余候选，统计仅适用于该测试负载，未验证真实草稿净收益。脚本位于 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-hybrid-{chain,reject}-{source,run}.py`；逐 token 记录和汇总在 `followup-20261201-123202/qwen06-256-hybrid-{chain,reject}/`。

扩展到 ASCEND 的 18 条分层样本（中文、英文、混说各 6 条）后，前五块 AR1 的连续对照只有 16/18 条完全匹配。英文 `ascend-00514-0.wav` 的位置 7 将标点 token 13 改为 11。中文 `ascend-00656-0.wav` 的位置 8 将 EOS 151645 改为 151643。把尾块重新锚定在真实 AR1 窗口起始 KV，仍可复现这两处，说明它们无需跨轮累计才会出现。前六块 AR1 保留了中文样本的 EOS，英文仍有同一偏差。记录在 `qwen06-256-hybrid-ascend/` 与 `qwen06-256-hybrid-divergence/`。

尾部 KV 对照保留目标 token 的真实 AR1 hidden、位置和可见范围。先用原 AR4 同批新 KV 重现错误，再把前置行移到历史槽，在同一布局下分别喂 AR4 和 AR1 的真实前置 KV。英文 13→11 和中文 EOS 151645→151643 都保持。英文样本把目标移到 AR4 的第 0 行，只执行一个有效行并读取真实 AR1 历史，仍输出 11。这个结果把问题进一步缩小到目标行自身的跨图算子或量化路径。回执见 `qwen06-256-tail-kv-lane/`。

另保留原生 AR1 尾块，仅在输入、输出或两侧模拟 AR4 的 hidden 网格。两条样本的输入网格替换后与原生 hidden 逐元素相同，输出网格替换的相对 L2 为 0.0114% 和 0.0166%。英文样本各组仍选 13，原 AR4 尾块选 11。这个实验只覆盖 hidden 端口；结合前置 KV 对照，当前差异优先定位到跨宽图的内部实现。记录见 `qwen06-256-tail-port-grid/`。

为尾块定位归档了两处失败窗口的 AR1 与 AR4 原始 U16 输入和输出，并附张量维度、步长与偏移。每组在原 Context 中独立执行两次，合计 184,320 个标准输出码全部一致。对照可直接重放，无需重新识别音频。夹具在 `followup-20261201-123202/qwen06-256-tail-tensors/`。

继续在尾块第一层的注意力输出投影 `o_proj` 单独添加探针。CPU 同宽对照未改变标准输出，AR1/AR4 分别覆盖 166/33 个留出窗口。真机在各自原始输入上复跑两轮，带探针和原图的全部标准输出码分别 18,432/18,432 与 73,728/73,728 一致。在 `ascend-00514-0.wav` 的位置 7，AR1 与 AR4 的该投影输出相对 L2 已达 3.32%。两路没有饱和码，单纯由探针输出网格舍入所能解释的上界约 0.052%。此处已出现内部偏差。记录见 `qwen06-256-tail-oprobe/position-7-comparison.json`。

对同一位置分别验证 Q 投影、Softmax 概率和 `o_proj` 输入的三个单输出探针。每一对探针在真机都保持原图 21 个标准张量端口编码，以及 AR1 的 18,432 个、AR4 的 73,728 个标准输出码。Q 投影跨宽相对 L2 为 0.060%，Softmax 概率为 1.89%，注意力聚合输出已达 3.35%。用捕获的 Q/K/V 在 CPU 重算，跨宽概率和聚合的相对 L2 分别只有 0.075% 和 0.147%。改用各自捕获的真机概率与 V 计算时，两路复现真机聚合的相对误差都小于 0.08%，被遮挡槽的真机概率均为零。这个窗口的主要偏差在进入 V 聚合前已形成。记录见 `qwen06-256-tail-qprobe/fp64-attention-from-ported-tensors.json` 及同级 `qwen06-256-tail-{qprobe,pprobe,vprobe}/`。

对齐 67 个可见键后，真机掩码前的 QK 分数跨宽相对 L2 为 0.0331%，而真机 Softmax 概率为 1.887%。直接对各自捕获的分数做 FP64 Softmax，仍与对应真机概率相差 1.722%（AR1）和 1.553%（AR4）。分数探针也通过了各自同宽逐码对照。该窗口将主要差异定位到掩码前分数与 Softmax 输出之间，仍需区分掩码相加后的内部量化与 Softmax 实现。

同宽透明的掩码后分数探针发现，16 个头的 1,072 个可见码中有 30 个跨宽相差一级。解码后的分数相对 L2 为 0.475%，最大差 0.157。用这些真机分数在 CPU 重算 Softmax，两档的真机概率与重算结果只差 0.072% 和 0.070%。这条录音中，主要差异可定位到掩码相加后的实际量化分数。分数和概率探针均保持原图标准输出逐码一致。回执见 `qwen06-256-tail-mprobe/` 及 `qwen06-256-tail-qprobe/fp64-attention-from-ported-tensors.json`。

在同一 FP32 图、原校准清单和关闭转换器化简的条件下，只把尾块第一层掩码相加输出的 U16 编码覆盖为 AR1 的步长 0.152985334396、偏移 −65,366，匹配 DLC 已核实。控制与覆盖两图均通过 v73 端口校验，英文反例在原 AR4 批内、换前置 KV 和单有效行对照中仍是 13→11。将捕获的 AR1 概率与 AR4 的 V 在 CPU 上相乘，可把聚合相对 AR1 的偏差从 3.35% 降至 0.090%。这条录音中概率路径有足够解释力，单独合并编码仍未恢复 token。真机对照见 `qwen06-256-tail-scoregrid-{control,pinned}/`。

另在隔离图中把第一层 Softmax 的输入换为外部输入。CPU 的 33 个窗口能逐值复现标准输出。首次转换中，量化器剔除了死分支的 `past_key_0`，显式删掉该端口后才完成转换。未固定输出编码时，七个标准输出端口的编码改变。固定全部标准输出编码后，真机原样送回 AR4 分数仍改变 50,450/73,728 个输出码，赢家仍是 11，因此未执行 AR1 单行替换。另在原图结构下同时对齐掩码相加前后的两组编码，DLC 均已验证生效，英文反例仍是 13→11。记录见 `qwen06-256-tail-score-input{,-pinned}/` 与 `qwen06-256-tail-scoregrid-paired/`。

局部对照仅把尾块第一层在 `Add` 前使用的遮挡值下限从 −10,000 改为 −80。CPU 的 33 个留出窗口标准输出逐值相同，v73 图通过端口检查。真机英文反例仍由 13 变成 11，整条验证链上的中文 EOS 反例也保留。此结果关闭当前单层掩码范围修正。证据见 `qwen06-256-tail-maskrange/summary.json`。

固定原 Context，再只把被遮挡位的输入 U16 从 0 改为 65,011（约 −79.96），保留有效位，在 AR1/AR4 分别按原始、替代、恢复各跑两次。两档全部标准输出与概率码维持一致。另查 DLC，原图第一层 Softmax 的输入步长约 0.153，掩码范围缩小后的图约 0.00165。用原图 DLC 网格在 CPU 上模拟舍入仍未复现真机概率，不能把差异单独归因给该编码。固定图回执见 `qwen06-256-tail-mask-fixed-context/summary.json`。

固定 AR4 Context，在英文反例第 2 行仅把可见键 0 的掩码输入由 65,535 改为 65,534。16 个头都只有该键的掩码后分数下降一级，其他行不变。真机概率变动 678 个码，使用捕获分数计算的 FP64 Softmax 预测 686 个码变动，概率变化的码值差最大 6、RMS 0.37。两张探针在基线、干预及恢复状态的标准输出均逐字节互相一致，两次运行也一致。干预后相对原始图有 23,394/73,728 个标准输出码变化，恢复原掩码后全部复原。这个实验用同一图验证了分数量化的微小变化会沿 Softmax 向下传播。掩码在各头和层共用，单键改动未模拟 AR1 各头的具体差值。复现脚本 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen06-visible-mask-device.py`，原始分数、概率和回执在 `qwen06-256-tail-visible-mask-code/`。

在这 18 条音频上回放已生成的真实 SenseVoice 候选。仅在首个文本标记后、具备四个候选时验证一次。17 条触发，累计接受 20 个候选，两条接受全四个。18/18 完整 token 和终止结果与独立 AR1 一致。即使省去草稿识别和分词开销，解码总时间仍为 AR1 的 1.122 倍。已验证的混合图继续仅用于实验，当前 S1 候选按该策略停止推进。记录在 `qwen06-256-hybrid-draft/`。

固定三 token 的 S0 使用 0.6B / 128 槽和原始 AR64 前缀路径，另做 14 条录音的交叉配对，两组各按相反顺序执行。原 AR1 两轮 28/28 与冻结基准一致。S0 两轮各 12/14 一致，两个差异均出现在三 token 前缀已接受之后。中文 `ascend-00809-0.wav` 改变 EOS ID，混说 `ascend-00228-0.wav` 改变后续文本 token。含差异请求的热整句 P50 从 860.05 ms 降到 745.76 ms，P95 从 1,414.63 ms 降到 1,307.05 ms。这一结果保留为数值变化实验。配对日志见 `followup-20261201-123202/qwen06-s0-warm-paired/`。

0.6B AR4 的逐行展开图在 CPU 上复现了四个 AR1 单元，24 行逐位相同。onyx 上的新图在 6 个窗口、21 个有效行的首块对照中显著偏离原生 AR1。单看首行，hidden 相对 L2 为 215–248%，中位数 223%；后续新旧 KV 编码差无法解释第一行偏差。这个量化图保留为失败实验。结果位于基线档案下的 `followup-20261201-123202/row-outer/device-comparison.json`。

使用两条混合 trace 所转换的 1.7B AR8/128 七块与批量 Head 在 onyx 实测两条冻结请求。补录轨迹的留出样本匹配 11/12 个可比较位置，首个满批窗口第一个候选不一致；独立额外样本匹配 21/21。按每窗口首拒绝截断，累计接受前缀 25/33 个位置。独立 AR1 两条均匹配冻结 token 和 EOS。窄样本转换通过后仍有真机偏差，严格 verifier 门槛尚未通过。证据在 `followup-20261201-123202/qwen17-ar8-oracle/summary.json`。

独立 1.7B AR8 Head 在相同的 8 行真机输入上匹配 AR1 最终重排 token 8/8，152 个 tile 候选匹配 149 个。结果位于同一目录的 `qwen17-ar8-head/comparison.json`。

### M2 / M3 推进条件

E01 先核对同一 KV 状态下的 AR1/AR2/AR4/AR8 输出和 EOS，再用总耗时除以实际提交 token 数，计入候选、复核、纠错和回退。只有实测净收益为正才扩展规格或推进训练。AR16 取决于前几档的收益。

可配置 S0 固定前缀在 0.6B 和 1.7B 上各验证命中、最后一个候选错误、EOS 输入拒绝及生成额度不足。八个场景的最终 token 和终止原因均与各自的禁用对照一致。两模型各测一条录音，向上游保留原默认行为。回执在 `build/pocketvoice-m2/s0-prefix/device-20261201-123454/evidence.json`。

S1 单轮的乐观预算在同一 1,410 段上累加可由成功前缀替代的 AR1 token 时间，再扣除实测 PC SenseVoice 和重分词耗时。假设串行 Draft、忽略 verifier 与回退成本，0.6B 的 AR2/4/8 平均每段剩余预算为 −7.3/11.4/20.6 ms，1.7B 为 22.8/54.7/71.9 ms。预算只用于筛查，不能作为端到端提速结果。证据为 `ctc-draft-full/optimistic-ar1-budget.json`，复现入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-ctc-oracle-budget.py`。

Android CPU 上用 SenseVoice INT8 和原生 Qwen tokenizer 跑 20 条按语种和时长分层的 ASCEND 分段。草稿端到端 P50/P95 为 112.35/207.30 ms，重分词 P50 为 0.11 ms。原生 tokenizer 对这 20 条草稿与 Hugging Face 输出一致，六个额外探针中内嵌多空格和 Unicode 组合用例不同。Android 与归档 PC 的 CTC 文本 13/20 相同。在两模型真实 AR1 前缀上分别接受 28/167 和 19/167 个候选 token。用相同样本的原始 AR1 单步耗时计算零 verifier 成本的串行预算，0.6B 的 AR2/4/8 每段均值为 −86.3/−68.2/−51.1 ms，1.7B 为 −83.1/−63.2/−47.7 ms。结果保存在上述基线目录的 `followup-20261201-123202/s1/{analysis,native-optimistic-budget}.json`。该轮测的是独立 CPU 草稿，未测与 HTP 音频编码重叠的成本。

**CTC 触发条件的离线留出。** 用 1,410 段 PC SenseVoice 草稿和 Redmi 冻结 AR1 单步计时，按原录音分出 811 段训练和 599 段留出（559 条原录音）。只用可事先获得的音频时长决定是否起草，用已返回的草稿长度决定是否验证。每个场景仅在训练集选择 AR2/4/8 和两个门槛，留出只算结果。启动过的草稿全额计费，包括因草稿过短而放弃验证的请求；零匹配的验证仍按该场景的固定成本收费。每个匹配前缀最多抵扣对应的原生 AR1 时间。这是 PC 草稿串行成本和假设验证费用的敏感性分析。

| 模型 / 假设验证费 | 留出规则 | 发起验证 / 零匹配 | 平均每段节省 | P50 / P95，相对 AR1 |
| --- | --- | ---: | ---: | ---: |
| 0.6B / 0 ms | AR8，草稿至少 1 token | 597 / 210 | 14.64 ms | −29.63 / −43.07 ms |
| 0.6B / 50 ms | 关闭 | 0 / 0 | 0 ms | 0 / 0 ms |
| 1.7B / 50 ms | AR8，录音至少 1 秒，草稿至少 1 token | 429 / 141 | 18.34 ms | −55.03 / +25.94 ms |
| 1.7B / 100 ms | AR8，录音至少 1.5 秒，草稿至少 4 token | 321 / 109 | −12.21 ms | −48.27 / +75.94 ms |
| 1.7B / 200 ms | 关闭 | 0 / 0 | 0 ms | 0 / 0 ms |

1.7B 在低验证费假设下的中位耗时改善伴随尾延迟上升；验证费变为 100 ms 后平均也无收益。真实 Android 草稿、并行重叠、回退及严格正确性仍需独立测量，保留 AR1 默认。复算用 `python evaluate_ctc_trigger_budget.py <ctc-draft-full/segments.jsonl> <baseline-timings-06.jsonl> <baseline-timings-17.jsonl>`。[各费用场景和固定规格对照](ctc-trigger-budget.json)

再用此前 Android SenseVoice 的已测草稿替换 PC 草稿输入和成本，原规则保持冻结。20 段中仅取 7 段原录音未进入 PC 拟合的记录。即使验证费为零，0.6B 和 1.7B 每段仍分别增加 73.96 和 94.79 ms；1.7B 按每次验证 50 ms 的冻结规则时，五次尝试中三次零匹配，平均每段增加 128.94 ms。这一对照把已有的两套设备阶段计时按录音对齐，仍按串行核算。复算追加 `--android-drafts <s1/native.jsonl>`。

并行诊断在 1.7B HTP 音频前处理开始前启动同一 SenseVoice CPU 草稿，按先后与反序各做一轮 20 条配对。80 次控制与并行请求全部匹配冻结 token、EOS 和实际 PCM。40 次并行请求中有 38 次在首个 ASR 文本标记前备好草稿；最长实际匹配前缀中位数为 0。控制和并行组的 AR1 完成 P95 为 1,967/1,867 ms，两组始终走 AR1 发布路径。该差值包含前处理并行及设备运行状态，推测加速仍须另测。在 `followup-20261201-123202/s1-overlap/paired-analysis.json` 保留逐项时间和候选对照。

用上述 40 次实际 Android CTC 候选，离线固定只在首个文本标记到达且候选足够时发起一次验证。AR2/4/8 各触发 35/27/21 次，其中 23/15/11 次没有一个正确前缀 token。用独立 AR1 的原始时间戳计算，三档每次验证可容纳的平均总开销上限分别为 39.1/78.9/101.4 ms。即便验证、回退和提交都免费，三档热整句 P50 的乐观估计也只从 1,233.3 ms 降至 1,197.1 ms（2.94%）。此结果属于 1.7B / 128 槽的一次验证策略和这批样本，保留真实批量验证成本缺项。逐条数据见 `s1-overlap/single-round-ready-budget.json`。

0.6B / 256 槽另做了 18 条真实 CTC 候选回放，候选来自 Android 6 条、PC 12 条。17 条触发批量验证，共接受 20 个 token，18/18 最终 token 和终止原因与 AR1 一致。汇总解码时间由 20.21 秒增至 22.67 秒，增加 12.2%，另有候选生成成本。原始回执见 `qwen06-256-hybrid-draft/summary.json`。

DFlash 的 1.7B 公开权重依赖 Decoder 第 2、8、14、20、26 层的中间状态。移植前需要验证这些输出的带宽与 RPC 成本，以及目标 embedding、Head、mask token、RoPE 和提示模板。CTC 路径先采用严格 greedy 校验。若另做允许改写输出的模式，单独记录准确率。

已核对 DFlash 公开修订 `95c28c51e4b4a2ce69028fc32ce2ba82b491f732`
与本地 Qwen3-ASR-1.7B 目标修订
`bcd2b5b7f32b480ab5790554cfa8347f246a14f3`。草稿使用 16 槽
（1 个 anchor、15 个候选）及目标模型的 embedding/Head。mask ID
为 151705；目标 tokenizer 最大 ID 为 151704（`<asr_text>`），
151669 是音频起始标记。在 onyx 的 1.7B/256 包中直接读取这三行，
各 2048 个 FP16 值均与官方 BF16 权重逐值转 FP16 的结果一致。

五个目标特征的零基层号为 1/7/13/19/25，均取该层输出。现有七个
四层块中，第 8、20 层已有块末输出，第 2、14、26 层需要块内取样。
以 U16 原码导出时，五行有效载荷合计每 token 20 KiB，其中三个
块内输出为 12 KiB；这只是端口字节数。新增端口能否保持原图逐码结果、
实际 RPC 开销和这份草稿在 HTP 目标上的接受率均未实测。核查期间
只读了公开配置与模型契约、目标权重头和对应 embedding 行。
[固定版本的模型契约](https://huggingface.co/jburtoft/Qwen3-ASR-1.7B-DFlash/blob/95c28c51e4b4a2ce69028fc32ce2ba82b491f732/CONTRACT.md)

**DFlash 真实草稿的 BF16 离线回放。** Debian 使用上述固定版本的目标模型与公开训练权重。捕获第 1/7/13/19/25 层（零基）的层后 BF16 特征，三句挂钩前后 greedy 共 40 个 token 和 3 次 EOS 全部一致。两条 ASCEND 录音也逐条匹配全量 BF16 归档。每轮仅提供 anchor 之前的目标特征，使用目标 embedding、当前 anchor 和 15 个 mask，经草稿前向和目标 Head 产生 15 个候选。在首个不匹配的位置截断，由冻结目标 tape 提供纠正或 bonus，按实际提交数移动 anchor。

| 录音 | 目标 token（含 EOS） | 草稿调用 | 各轮连续接受数 |
| --- | ---: | ---: | --- |
| 项目中文 `zh-short-alt` | 19 | 8 | 3、1、4、0、1、0、0、2 |
| ASCEND 英文 `00002` | 12 | 2 | 3、7 |
| ASCEND 混说 `00004` | 9 | 3 | 2、3、1 |

三句各由目标产生首个 token；其余 37 个位置中 27 个来自匹配的草稿前缀，10 个由目标纠正。13 次调用平均接受 2.08 个候选。三句为诊断样本，英文和混说分别取 manifest 中该语种的首条单段录音。HTP verifier 和端到端计时仍待验证。逐轮候选、anchor、目标序列与版本见 [回执](dflash-bf16-replay.json)。

复现先运行 `capture_dflash_target.py <1.7B-hf目录> <16k单声道PCM16 WAV> <特征.safetensors>`，再将上游参考代码根目录加入 `PYTHONPATH` 并运行 `replay_dflash_draft.py <公开草稿目录> <目标model.safetensors> <特征.safetensors>`。第二步调用上游严格加载器，在 CPU 上执行 BF16 前向。[固定版本的参考实现](https://github.com/jimburtoft/qwen3-asr-dflash/tree/e201a295bb34401ff53c7ec52fffbc037c91ab01)

**固定宽度和实际目标模型验证。** 给回放工具传 `--verifier-width 2/4/8`（每次取一个值），每轮仍运行完整 16 槽 DFlash，只将前 W 个提案交给模拟验证器。全部接受时提交 W 行，没有额外 bonus；首错提交已接受前缀和一个纠正。每个宽度从首个 token 重新调度。三句合计提交 37 个后续 token 时，宽度 2/4/8 分别需要 22/15/13 个窗口，各接受 27 个草稿 token。此处使用冻结的 BF16 序列做判定。

另用 `verify_dflash_bf16.py <目标目录> <草稿目录> <新输出目录> <一个或多个WAV> --width 4` 在 Debian 执行实时 BF16 验证。真实目标模型完成多模态 prefill，每轮输入 anchor 和最多三个候选，按目标 logits 判定；同时只保留已消费输入行对应的 KV 和五层特征。独立 greedy 序列仅用于生成后的比较。中文/英文/混说各经过 9/3/3 轮，完整生成 19/12/9 个 token，三句均与独立目标逐 token 匹配且 EOS。15 轮中有 10 轮裁短 KV，共丢弃 23 个暂算行，最终接受 27 个草稿候选。逐轮实际 target argmax、纠正和游标可由[配对记录](dflash-bf16-ar4.json)复核。该组是 CPU 正确性对照，尚未测量 HTP 端到端时延或功耗。

**CPU 配对计时与草稿 Head 裁行。** Debian Xeon E5-2686 v4，PyTorch 2.6.0+cpu，3 线程，BF16 eager。每句先让两条路径各预热一次，再按 greedy、DFlash、DFlash、greedy 顺序运行。每次新建 KV，从同一份 processor 输出计到生成 token 返回，包含音频 Encoder、prefill、草稿、验证和回滚。模型加载、读 WAV、processor 与网络均在计时外。每个配置都是三句六对。

| AR4 验证时的草稿词表投影 | greedy / DFlash P50（秒） | greedy / DFlash P95（秒） | 同句配对耗时变化中位数 |
| --- | ---: | ---: | ---: |
| 完整 15 行 | 12.58 / 13.76 | 21.25 / 28.78 | +18.82% |
| 只投影所需 4 行 | 11.78 / 12.61 | 21.00 / 26.76 | +11.93% |

DFlash 仍执行完整 16 槽双向 attention。只在草稿最终 norm 之后截取所需行，再乘完整目标词表矩阵。固定三句对应的 15 个窗口，逐窗口同一 hidden 上交错测量两种投影。60 行共 9,116,160 个 BF16 logits 全部相同，包括存在并列最高分的行。含 argmax 的投影 P50 从 280.79 ms 降至 79.85 ms。实际生成时的所有窗口候选、目标判定、KV 裁剪、最终 token 与 EOS 也逐项相同。两个整句配置的 24 次计时输出均匹配独立 greedy；四行版本六对均慢于同组 greedy。CPU 的局部节省尚未转化为整句收益，维持实验选项。P95 为六次观测的线性插值，样本集中于三条录音。

复现整句计时用上述命令加 `--paired`，四行版本另加 `--narrow-head`，分别写入不同目录。复现投影用 `profile_dflash_head.py <草稿目录> <目标model.safetensors> --case <特征.safetensors> <对应的宽度回放.json>`，可重复传入 `--case`。同一[配对记录](dflash-bf16-ar4.json)内保留逐次毫秒数与逐窗投影回执。

**已提交上下文的草稿 KV 复用。** 五层草稿只对新增的目标特征运行融合投影及各层 K/V 投影，用绝对位置做 K norm 后的 RoPE。每请求从空缓存开始，16 槽草稿块的临时 KV 单独参与注意力；发生纠正时，下一轮只追加目标已消费的输入行。中文/英文/混说分别将上下文投影行数从 826/168/109 降至 98/60/40。逻辑驻留 KV 每行 20 KiB；本批最大的末轮缓存为 1.91 MiB。注意力仍访问全部历史。

对 15 个冻结 anchor，五层缓存与全量重投影逐值比较 11,294,720 个 BF16 K/V 元素，全部一致，60 个候选也全部相同。现场 BF16 生成的草稿候选、目标判定、回滚和终止行均复现完整重算；三句仍为 40/40 token、3/3 EOS。在同一台三线程 CPU 上，用四行词表投影直接做完整重算/缓存 AB/BA：六对均改善，配对整句耗时变化中位数 −2.36%。中文两对 −5.21% / −6.74%，英文 −2.21% / −2.03%，混说 −2.52% / −1.59%。另与同轮 greedy 做六对，缓存版整句仍慢 10.82%（配对中位数）。该优化保留为研究开关，未改变默认后端。

复现缓存/greedy 对照用 `verify_dflash_bf16.py` 加 `--paired --narrow-head --cache-context`，直接缓存/重算对照把 `--paired` 换为 `--pair-caches`。冻结 anchor 的逐层比较用 `audit_dflash_context_cache.py <草稿目录> <目标model.safetensors> --case <特征.safetensors> <宽度4回放.json>`。[逐窗数值与配对耗时](dflash-bf16-context-cache.json)

**九条独立留出。** 在运行本轮模型前，从 ASCEND 官方 test 的单段录音中排除前次的 `00002/00004`，按中文、英文、混说以及 <2 秒、2 至不足 4 秒、≥4 秒交叉分为九组。每组选 `SHA256("dflash-ar4-holdout-v1/"+五位录音ID)` 最小的一条。项目中文样例不属于该划分。使用独立 greedy 和实时 BF16 AR4（草稿 KV 缓存、四行 Head）对同一输入各生成一次。九句共 102 个 token、9 次 EOS，每句均与同机 greedy 完全一致。首 token 之后的 93 个位置中草稿命中 75 个，目标纠正 18 个；34 轮共裁去 43 个暂算 KV 行。逐轮数和连续接受数（中文/英文/混说）分别为 11/10/13 轮、25/26/24 个 token。

同机 greedy 与之前冻结的 BF16 基线有 7/9 句一致。`00466` 在索引 3 的两候选于本次 BF16 均为 44.5，当前选 785，旧参照为 17949；`00317` 在索引 8 的当前 token 99901 为 43.75，旧参照 99190 为 43.5，排名第二。分数通过同机独立 greedy 的实际输出重新取得。与冻结 HTP AR1 比较，有 6/9 句逐 token 相同；额外一处为 `00995`。这些差异均已保留，未将不同后端的参考序列混作同机正确性结论。

另以原本生成 18 个 token 的 `00702`，将共同生成预算设为 6，实际用窄尾窗完成，greedy 和 DFlash 均逐 token 匹配完整对照的前六项，停因为 LIMIT。可用 `verify_dflash_bf16.py` 加 `--cache-context --narrow-head` 复算；预算控制另传 `--max-new 6`。本组只测正确性，三个语言层各三条不构成全量精度或耗时评估。[选择规则、逐句输出、窗口与预算回执](dflash-bf16-heldout.json)



**HTP v73 的五层特征端口。** 在 1.7B/256 槽冻结图中，第 2、14、26 层（按一基计数）对应起始层 0、12、24 三个块各自的第二层残差和。用 QAIRT DLC reader 在 AR1、AR64 两个图上逐项核对：`/Add_9` 的输入来自 attention 残差和 MLP down-projection，它的输出 `/input_layernorm_2/Cast_output_0` 是下一层 RMSNorm 的输入。保留原配对 DLC、SoC 85、v73、共享权重、O=3 的配置，在原 `qnn-context-binary-generator` 命令增加：

```text
--set_output_tensors 'layer0_ar1:/input_layernorm_2/Cast_output_0;decoder_ar64:/input_layernorm_2/Cast_output_0'
```

三份共享 Context 已在 Debian 编译并回传。每个图的 12 个原输入和 9 个原输出按名核对类型、维度、布局和量化编码；新增的 `_input_layernorm_2_Cast_output_0` 为 U16，AR1 为 [1,1,2048]，AR64 为 [1,64,2048]。六个新口的 scale 和 offset 均逐值复现原 DLC 的内部张量编码。第 8、20 层复用已有块末 `hidden_out`。图包位于 `build/dflash-htp-ports/block-{0,12,24}/tapped.bin`，各自仍需在真机核对原端点数值、连续 KV 以及图调用耗时。

另在 Debian 将上述五层的真实端口编码施加于三句 BF16 目标特征，再用公开 DFlash 权重按宽度 4 重放。prompt 索引 1 至末行取 AR64 网格，后续输入行取 AR1 网格。原生 runner 对位置 0 使用预置 KV，未生成那一行 hidden，此对照保留位置 0 的 BF16 特征。共 2,058,240 个标量经 U16 编码与 BF16 解码，4 项裁剪、186,359 项的 BF16 值发生变化。15 个窗口的 60 个候选全部保持一致，仍接受 27 个 token。此实验只隔离输出端口量化；实际 HTP 层运算误差和新增输出对图融合的影响尚未测得。复现用 `replay_dflash_feature_grids.py <BF16特征> <草稿目录> <目标model.safetensors> dflash-htp-ports.json <原宽度4回放.json>`。[图包身份、逐端口编码和逐句回执](dflash-htp-ports.json)

**草稿权重量化。** Debian 将 DFlash 的二维权重按输出通道打包为对称 INT8，每通道一个 FP32 步长，其余参数保持 BF16。草稿文件从 545,317,384 字节降至 273,108,848 字节（减少 49.9%），不含共享的目标 embedding / Head。重新读取打包文件，在 BF16 下运算以单独测量权重舍入的影响。沿用三段诊断音频的 15 个固定 AR4 窗口，60 个候选中 59 个保持一致。排除 EOS 之后的位置，BF16 和 W8 的前缀接受数分别为 27/53 和 28/53。复现命令为 `python quantize_dflash_weights.py <草稿目录> <目标model.safetensors> <新W8文件> --case <特征> <原AR4回执>`，每条录音传一组 `--case`。这里的文件大小和 CPU 回放不能推断 HTP 内存或速度。[固定窗口候选与接受数](dflash-w8-fixed-anchors.json)

同一 W8 文件也在此前固定的 9 条分层留出语音上做了完整生成。每条重新运行同机目标 greedy，再用 W8 草稿提案、目标验证和 KV 回滚。两路 102 个 token 逐个相同，9 条均到 EOS；W8 与原 BF16 草稿各用 34 轮，均接受 75 个候选。复现时给 `verify_dflash_bf16.py` 传入相同 checkpoint、草稿目录和留出 WAV，加 `--w8-weights <打包文件> --narrow-head --cache-context`。[逐句输出和 W8 验证窗口](dflash-w8-heldout.json)

**实际 CPU 动态 INT8 运算。** 同一个 W8 文件加载至 PyTorch 2.6.0 的 x86 动态量化 Linear，逐通道权重进内核打包前验证整数码不变。目标 1.7B、共享词表 Head 和草稿的非线性运算沿用原路径。运行 `verify_dflash_bf16.py`，在 W8 参数基础上加 `--cpu-int8 --paired --cache-context --narrow-head`。三段诊断音频、每段两组反序配对，40 个 token 与 3 个 EOS 全部保持；12 次计时输出均对齐。三段的验证轮数分别为 10、6、16，接受数分别为 2、3、3。六对热整句（处理器输入已就绪至返回 token）的耗时均高于同轮 greedy，配对增幅中位数为 30.82%。三句规模仅用于配置筛选。[实际候选、回滚与配对耗时](dflash-int8-cpu-paired.json)

用 `diagnose_dflash_int8.py` 在英文 00002 首窗口逐层复用 W8/BF16 对照的相同输入。五层特征拼接后的第一处 fc 投影已产生 31.90% 相对 L2 误差，第三个草稿块的 MLP down 投影为 33.03%。首窗口四个候选均变化。另将 fc 和全部五个 down 投影恢复为 W8 解码后的 BF16 运算，在原三句 15 个固定窗口只接受 15/53 个位置（原 BF16 草稿 27/53）。当前动态 INT8 配置未达到速度门槛。该回执适用于 x86 CPU，手机 HTP 特征和实机成本待测。[同输入逐层误差及混合精度对照](dflash-int8-first-anchor.json)

评测 HTP 目标时，给 `import_dflash_htp_capture.py` 传入 `--native-log <原始未加探针的1.7B/256单请求日志>`。对照与采集应使用相同图包、WAV、提示和解码配置。工具用 BF16 文件提供提示 token 和起始 seed，以独立 HTP AR1 的 token 和 EOS 构造后续输入，并核对采集端的逐 token 记录、行位置和文件摘要。因此 HTP 与 BF16 在输出长度或用词上分歧时也能进入比较。省略该参数仍逐 token 对拍 BF16。Debian 协议夹具将 19 个参考 token 改为 18 个目标 token，五层各 99 行完全对齐，真实 DFlash CPU 回放采用了改变后的目标。该夹具只验证数据通路；手机接受率需要真实 HTP 特征。回放 JSON 标注目标日志及其 token 是否匹配 BF16。

**真机目标特征的 AR4 草稿接受率。** onyx / 1.7B / 256 槽 / Nominal，逐句先用原图独立生成，再用增加输出的三个 Context 和特征捕获 runner 生成。三句 40/40 token、3/3 EOS 一致。对齐确认层 1、7、13、19、25（零基）的有效 U16 行、网格、顺序、payload 摘要和目标 token 历史；位置 0 采用下述 BF16 seed，其余位置来自实际 HTP。Debian 用公开 BF16 DFlash、目标 embedding / Head 及上述特征提议候选。宽度 4、无额外 bonus 行，按轮在首错处截断。分母是窗口在目标 EOS 以内的候选位置；其中包含首错之后未提交的位置。

| 音频 | 提示行 | 原生输出 token（含 EOS） | 草稿轮数 | 接受 / 有效位置 |
| --- | ---: | ---: | ---: | ---: |
| ascend-00002-0（英文） | 52 | 12 | 3 | 11/11 |
| ascend-00004-0（混说） | 33 | 9 | 2 | 8/8 |
| zh-short-alt（中文为主） | 82 | 19 | 9 | 11/33 |

合计 30/52（57.69%）。同三句原 BF16 目标特征的宽度 4 对照为 27/53，轮数和验证窗口随候选变化。带捕获的单次热耗时包含写盘，未测手机草稿推理或整句端到端收益。相同输出 token 也不能证明增加输出的 Context 对原图全部端点逐码无影响。原生及探针运行日志、五层原码、逐轮草稿归档在 `build/dflash-htp-capture/phone-20261202-224400/PocketVoice-DFlash-HTP-3clips.zip`。[每轮候选、接受数和原始摘要](dflash-htp-ar4-replay.json)

**特征数据量与图调用。** 每个位置的五层 U16 特征共 `5 × 2048 × 2 = 20,480 B`。层 1、13、25 需要新增 Context 输出，层 7、19 复用原有 block 输出。每批 AR64 的三个新增输出合计 786,432 B 容量，每步 AR1 为 12,288 B。位置 0 由 BF16 seed 补齐，不计入手机采集。按 `*-tapped.log` 中 `dflash_rows,layer,pos,valid,width,...` 的 `valid × 4096` 求和得到落盘量，与三个 `.raw` 文件大小完全相符。按 `width × 4096` 求和得到该请求各次执行涉及的输出张量容量，其中包含 AR64 填充行。

| 录音 | AR64 批 / AR1 步 / Head 次数 | 五层有效数据 B | 五层张量容量 B | 三个新增输出容量 B | 原版 / 探针热墙钟 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| `ascend-00002-0` | 1 / 11 / 12 | 1,269,760 | 1,536,000 | 921,600 | 1207.35 / 1273.38 |
| `ascend-00004-0` | 1 / 8 / 9 | 819,200 | 1,474,560 | 884,736 | 987.471 / 973.781 |
| `zh-short-alt` | 2 / 18 / 19 | 2,027,520 | 2,990,080 | 1,794,048 | 2102.51 / 1999.86 |

源码中每批 AR64、每步 AR1 各执行七个 Decoder block，每个生成位置执行一次 Head。三句原版与探针的 Decoder 加 Head 图调用数分别都是 96、72、159。采集在已有 block 调用返回后读取输出，新增图执行调用为零。`profile` 五列依次累计 prefill 图执行、decode 图执行、block 内 host 操作、Head 图执行和 Head 内 host 操作。采集端的文件写入、日志输出和最终关闭文件均在这些计时区间外，包含在热墙钟内。持有张量容量和落盘量仍无法给出实际 DSP/DDR 传输字节、带宽或 FastRPC 控制调用数。每句只有一对热墙钟，且增加输出与落盘同时发生，无法由差值单独估计采集开销。

用同一次未加探针 AR1 的逐 token 计时估算上述真实候选的成本门槛。首 token 由目标生成；其后分别用 3/2/9 轮提交 11/8/18 个 token，包含纠正及 EOS。固定其余开销，将首 token 之后的原生 token 耗时之和除以轮数，英文、混说、中文录音的平均每轮盈亏平衡预算分别为 344.61、414.93、202.29 ms。逐句热墙钟若要下降 10%，对应预算为 304.36、365.55、178.93 ms。预算涵盖额外的特征暴露、草稿、验证、重排及回滚。作为量级参照，同机 1.7B/256 的既有 CTC mask94 实验在相同英文 WAV 上有一次正式 AR4 验证用时 285.58 ms；草稿来源、窗口与运行批次不同，不能据此推算 DFlash 实际延迟。复算命令为 `price_dflash_windows.py dflash-htp-ar4-replay.json <native日志目录>`。[逐窗提交数与耗时预算](dflash-htp-window-budgets.json)

**真实候选的手机验证成本。** 将上面回放产生的 AR4 候选按 anchor 写入文件，替代 strict-window 探针的 oracle 候选；独立原生基线仍使用真机 tape。Redmi 上用 mask 18、逐行原生 Head、Nominal 和原有 256 槽图回放。英/混/中三句的 14 轮均按实际提交位置读取下一窗。全部 37 个首 token 后的原生判定与冻结目标一致，三句均 EOS；共接受 30 个候选，另纠正 7 个。这三句被检查的批量判定恰好与原生相同，已知误接受反例仍然成立。

| 录音 | 每轮严格验证平均耗时 | 扣掉逐 token 原生裁决后的其余开销 | 同样提交数的 AR1 预算 |
| --- | ---: | ---: | ---: |
| 英文 00002 | 526.09 ms | 197.48 ms | 344.61 ms |
| 混说 00004 | 570.11 ms | 213.16 ms | 414.93 ms |
| 中文为主 | 365.25 ms | 186.46 ms | 202.29 ms |

首 token 后计时覆盖候选文件读取、批量影子验证及逐 token 原生裁决，草稿生成在计时前已完成。即使草稿成本取零，当前严格路径在三句上仍超过盈亏平衡预算。扣减列只用于定位开销，直接移除原生裁决会丢失已有的正确性保障。调研阶段维持 AR1，MTP 训练的净收益前提未满足。原日志、候选和探针源码在 `build/dflash-htp-capture/verifier-replay/`。源文件可用 `prepare_dflash_verifier_replay.py <strict-window.cc> <输出.cc>` 生成；新环境变量 `PV_DFLASH_PROPOSALS` 的每行是零基 anchor 加四个候选 ID。[逐窗耗时与实际裁决](dflash-htp-verifier-cost.json)

按录音和 anchor 配对两份逐窗回执，当前实现的原生裁决单项平均每窗花费 328.61、356.96、178.79 ms。以热整句下降 10% 为目标，英文的预算在这一项已超出 24.25 ms，混说和普通话各只剩 8.60 和 0.14 ms，尚需计入草稿、特征采集、批量执行和提交。对这套实现，继续降低草稿成本不足以达到门槛。重启 DFlash 移植或 MTP/EAGLE-3 训练前，先用独立 AR1 对拍验证更便宜的严格裁决，覆盖完整 token、停因和错误回退。[各录音预算](dflash-htp-window-budgets.json)

从原始日志按 WAV 和 anchor 比较每个完整验证窗与对应 AR1 token 段。
三句共 14 窗，严格路径每窗额外耗时 **125.04–196.38 ms**，草稿生成
尚未计入。即使事后为这 14 窗挑选耗时较短的路径，也全部选回 AR1，
因此当前严格实现的固定 AR4 录制窗无法靠择窗获得净收益。复算用
`price_dflash_windows.py <候选回执> <原生AR1日志目录> --strict-logs <严格验证日志目录>`。

**真机特征上的草稿量化对照。** 对上述三句固定相同的 14 个 anchor 和 52 个有效候选位置，在 Debian 以四行词表 Head 重算原 BF16、W8 权重解码至 BF16、W8 配 x86 动态 INT8 Linear 三种草稿。原 BF16 四行 Head 逐轮复现归档的完整 Head 前四个候选。W8 权重模式只改动 56 个原始候选中的 1 个，逐轮接受长度仍全部相同，合计 30/52。动态 INT8 全量重算接受 24/52；仅向缓存追加新上下文后降至 22/52，其中中文样本 11/33 降到 9/33。两种 BF16 算术模式在开启缓存后候选均完全一致。动态 INT8 的激活量化随调用输入而变，相同 anchor 和目标 token 下，全量与增量路径的输出仍可不同。本项对照针对固定窗口的草稿候选，未测量手机端草稿速度。复现用 `compare_dflash_htp_weights.py <草稿目录> <W8权重文件> <目标model.safetensors> <已导入的HTP特征与回放目录>`。[逐窗候选与缓存对照](dflash-htp-weights.json)

**补全固定起始行。** 冻结 HTP runner 预装位置 0 的 28 层 KV，从位置 1 运行 AR1 或 AR64；DFlash 需要从位置 0 开始的目标特征。用同一 1.7B checkpoint 对 prompt 首个文本 token 151644 单独做一次 BF16 eager 前向，取五层输出保存为独立 seed。三条诊断录音的完整多模态 prefill 逐层对照均完全一致（每句 10,240 个 BF16 标量）。用此 seed 的 AR1 端口网格代替原先保留的第 0 行，保持其余行及生成逻辑相同。固定五层共 68 项裁剪、1,011 项 BF16 值变化；对照此前第 0 行未量化的同一回放，三句 15 个窗口的 60 个候选及各轮接受长度全部相同。

该 seed 只提供草稿需要的 hidden。另以同一 token 的原生 HF cache 与 bundle 中 56 个 FP32 KV 资产独立对拍；BF16 / FP32 单 token 结果按实际 AR1 历史输入编码后，各有 29,128 / 28,305 个码与归档不同（各 57,344 个）。因此保持现有目标 KV，独立保存五层特征，不从这个新前向初始化目标 KV。复现先运行 `capture_dflash_seed.py <目标目录> <seed.safetensors> <一份或多份BF16特征>`，再给上述网格回放传 `--seed <seed.safetensors>`。KV 对照使用 `compare_dflash_seed_kv.py <目标目录> <冻结bundle> <seed.safetensors> --dtype bf16`，FP32 用 `--dtype fp32`。当前 seed 在 Debian 同批目录及本地 `build/dflash-seed/`；还需在真实 HTP 后续行上验证组合效果。[首行与 KV 对照](dflash-seed-row.json)

**从独立 runner 导出真实 HTP 特征的入口。** 用 `prepare_dflash_htp_capture.py <冻结candidate17.cc> <capture.cc>` 生成单句诊断程序，源和头文件均取自 `41485cb`。在该目录按 `build-windows.ps1` 的 256 槽参数及参数顺序编译，控制源逐字节复现冻结 runner `85d89714…b26`。同样编译采集源得到 Android ARM64 程序 `build/dflash-htp-capture/frozen-capture`。采集程序读取各图完成后的 U16 输出，文件只含有效行。AR64 从位置 1 开始，每次至多写 64 行；AR1 写已消费的生成 token 对应的行，被预测的 EOS 没有输入行。

运行时沿用现有 256 槽 Nominal、共享 I/O、seed mode 1 配置。`PV_QWEN_CONTEXTS` 指向隔离的七块 Context 目录，shared-0、3、6.bin 用上述对应 tapped.bin，其余使用冻结图；模型资产和预存 KV 仍来自原 bundle。`PV_DFLASH_CAPTURE` 设为新 U16 文件路径，一次传一个与 BF16 参照同名的 WAV。先取得同输入的冻结运行结果，再比较新增端点的影响。收集时保存 stdout，原命令之后在同一设备 shell 追加退出状态和传输指纹：

```sh
rc=$?
printf 'runner_exit_code,%s\n' "$rc"
[ "$rc" -eq 0 ] || exit "$rc"
digest=$(sha256sum "$PV_DFLASH_CAPTURE") || exit 1
printf 'dflash_sha256,%s\n' "${digest%% *}"
```

将原码与日志回传后运行 `import_dflash_htp_capture.py <log> <raw> <BF16参照.safetensors> <seed.safetensors> dflash-htp-ports.json <输出.safetensors>`，随后可直接送入 `replay_dflash_draft.py`。导入要求完整 token、prompt 行数、EOS、原码摘要及每块的层序、编码、宽度、位置和文件偏移全部匹配。Debian 用中文样本构造传输控制：82 行 prompt、100 行总上下文，20 个调用窗口，五层均逐值匹配预期，六种错误回执被拒绝。此控制验证文件协议；实际真机端点、实际候选和传输开销仍待采集。








在 onyx 上用 1.7B / 256 槽另测四条冻结录音。A 为原生 AR1，B 并行运行 SenseVoice INT8 CPU、重分词，在首个文本标记就绪时最多用一次混合 AR4。混合配置采用掩码 94 和逐行原生 Head。每条先运行两次预热，再做 AB/BA 配对。独立原生 AR1 轨迹仅用于发现不一致后中止和核对最终结果。24/24 次（含预热）逐 token 与 EOS 一致。8 次正式 B 中有 4 次及时就绪并实际验证，共提交 11/16 个候选、纠正 2 次。验证中位用时 263.81 ms，CTC 与重分词完成时间中位数为 331.15 ms。端到端 P50/P95 从 1,135.90/2,219.15 ms 变为 1,237.81/2,159.78 ms，首 token P50 从 175.06 升至 212.45 ms。四条诊断录音的 P50 慢 9.0%。本轮结束此配置的 S1 筛选，保留原生 AR1，DFlash、DSpark 训练及 MTP/EAGLE-3 仍无推进依据。可用 `$EXPERIMENT_SCRIPTS/pocketvoice-qwen17-live-ctc94-device.py` 复跑。逐臂数据与版本记录见 `followup-20261201-123202/qwen17-live-ctc94-20261201-210251/summary.json`。

### GLM 与 APK 验收证据

- GLM-ASR-Nano-2512 的本地 Transformers 实现可导入 `GlmAsrForConditionalGeneration` 和 `GlmAsrProcessor`。输入为 16 kHz 音频。实现分开暴露 `audio_tower`、`multi_modal_projector` 和 `language_model`，便于逐段参考对拍。BF16 使用官方 ModelScope revision `d17ac1a44329454bbb989fe0c1a4ef88eb028689` 的实际权重，三条分别生成 23、9、8 个 token，均以 EOS 结束。音频卷积与 projector 的留出张量相对 L2 中位数分别为 13.44% 和 0.57%（各 3 条）。Decoder 第 0 层的 128 槽浮点导出与 Transformers DynamicCache 对齐，5 条音频的 hidden 最大绝对差 0.000046。真机 W8A16 在留出集的 18 个位置中，hidden/new K/new V 的相对 L2 中位数分别为 2.69% / 1.24% / 9.21%。模型资料见 [官方模型卡](https://huggingface.co/zai-org/GLM-ASR-Nano-2512)。
- Android 集成已有隔离 Debug 和 unsigned Release 构建记录。四组真机回执覆盖 0.6B 128 槽、1.7B 128/256 槽及模型自动发现，共 12 次文本匹配研究 runner，12 次均有 RPC 轮询归零回执。下一轮 APK 验收需覆盖热状态触发 Nominal、失败回退、取消和长时服务释放。

- 30/60 分钟验收已准备独立脚本 `pocketvoice-apk-ar1-lifecycle.py`。它只面向 `com.stt.mobile.ar1validation`，逐请求采集系统热状态、功耗投票和轮询释放回执，并记录 STOP 前后 `dumpsys meminfo`、监听端口和原生线程退出。预检已验证隔离 APK 的包名及 EasyTier 设备身份，设备当前尚未安装该隔离包。长时资源释放和自然中度热状态下的 Nominal 回退仍待实测。

- 异网 ADB 版长测连续完成 17 次识别，最后一条在第 1,021 秒落盘，17 次均确认 RPC 轮询归零。EasyTier 随后掉线，未达到连续 30 分钟与正常 STOP 的验收条件。
- 为隔离传输因素，改用手机本地 loopback 探针。原包的两次重启均未进入就绪状态。重装隔离包后恢复冷启动，第一条返回文本并完成轮询归零。第二条在收到音频并发出 Turbo 投票后，30 秒内未返回结果，日志也缺少该请求的轮询归零。APK 的启动与推理停顿仍需分别定位。同机独立 AR1 runner 能正常识别并以 EOS 结束。本轮已移除临时隔离包。

- 隔离 APK 使用同一模型做三档短对照。Turbo 时钟且关闭轮询完成 138 秒内 3 次请求和正常 STOP。Nominal 和 Turbo 长轮询各有一次未就绪且均早于首条请求投票。关闭轮询的长测完成 11 次请求，最近一次成功在第 625 秒。第 12 次以 loopback 客户端状态 5 终止，表示连接或发送失败。末尾的首个 Head 回执属于已成功返回的第 11 次请求。所有已采样热状态为 0，热降档与 30 分钟验收仍未完成。 后续在两个隔离冷启动上获取 native 栈。首个栈中引擎线程位于 Qwen tokenizer merge 解析；换掉该解析后仍未就绪，并实测该应用 cgroup 的 freeze=1 且线程等待点为 do_freezer_trap。调试附加后该次日志推进到 QNN deviceCreate。已撤回 tokenizer 对照改动，继续核对启动与冻结策略。

- 解锁后，在可见 Activity 下从私有 bundle 启动隔离服务。EasyTier ADB 转发成功返回 8 次相同文本，最后一条在第 224 秒，热状态为 0。Windows 转发随后消失，重连确认同一 APK PID 仍监听。后续手机本地探针连接超时。Android 事件记录随后显示原 PID 被 `UserDefined:MiResMonitor:wakelock` 终止，进程被 Activity 重新拉起。已移除当轮隔离包并确认转发清空。证据在 `$EVIDENCE/pocketvoice-apk-policy/forward-20261201-092910/`。隔离分支把 wakelock 限制在启动的 15 秒内，隔离 Debug 已构建成功。

- 改为 15 秒唤醒锁后，系统电源日志显示超时自动释放。下一轮返回 20 次一致文本。手机自动锁屏后，同一 PID 的 cgroup 进入冻结，转发出现多次超时并最终返回空响应。原始请求、进程资源、转发异常和冻结采样位于 `$EVIDENCE/pocketvoice-apk-policy/forward-20261201-094441/`。继续测试正常可见 Activity，并保留锁屏条件下的失败记录。

- 隔离 Activity 可见且保持亮屏时，EasyTier 端到端长测持续 1,802.7 秒，68 次返回相同文本，0 次转发恢复，最终正常 STOP 并释放监听端口。请求 P50/P95 为 1,031/1,635 ms；单进程 358 次采样，峰值 PSS/RSS 为 178,679/300,428 KiB，系统热状态最高 0，电池 92%→88%。整机能耗单轮估算包含亮屏、应用界面和请求间空闲，不能用于比较推理功耗档。证据在 `$EVIDENCE/pocketvoice-apk-policy/forward-20261201-100026/measurements.json`。锁屏下连续服务仍未通过。

- 最终边界短测通过 0.6B 正常识别、空音频和 25 秒超长帧拒绝及同连接恢复。隔离构建在申请真实 HTP 投票后注入一次图错误，日志确认轮询归零、请求失败和下一条恢复。另一次请求进入推理后 41 ms 内由手机端触发 STOP，记录轮询归零和取消，连接未返回该请求文本。随后在同一 APK 进程切到 1.7B，两次 STOP 均确认原生线程退出、服务停止和监听关闭。回执在 `$EVIDENCE/pocketvoice-apk-policy/boundary-20261201-110641/receipts.json`。此轮结束后移除隔离包和转发。 带安装文件摘要的边界复跑已安装并验证同一个隔离 Debug APK。启动 Activity 时锁屏覆盖了验证界面，未获得保持亮屏的窗口，脚本在任何边界请求前停止并卸载。原来通过的短测仍以 `boundary-20261201-110641` 的历史回执为准。复跑证据见 `$EVIDENCE/pocketvoice-apk-policy/boundary-20261201-174702/`。 第二次复跑确认 Activity 起初保持亮屏，两个模型包都已复制，随后 Activity 失去可见状态，进入边界脚本后在首条请求前退出。测试包已卸载。见 `$EVIDENCE/pocketvoice-apk-policy/boundary-20261201-180152/receipts.json`。

- 带 APK 指纹的边界验收随后通过。脚本在启动验证界面前暂存 0.6B 和 1.7B，用同一已安装的隔离 Debug APK 完成正常识别、空音频、25 秒超长、RPC 错误复位和恢复、在途取消、同 PID 模型切换，以及两次 STOP 释放。手机安装文件和本地产物的 SHA-256 相同。完整回执和产物绑定在 `$EVIDENCE/pocketvoice-apk-policy/boundary-20261201-180557/{receipts,artifact}.json`。此前 30 分钟运行的产物指纹仍缺失。

- 在隔离 APK 接入已有 TCP CANCEL 帧。取消按连接和协议段号匹配未认领的请求，解码退出后回收队列；结果发布绑定原连接。Debian 本地连接回归连续通过五轮，覆盖同段号重用、旧连接替换、半关闭期间等待多条 FINAL、显式 ID 0 与无 ID 的兼容性，以及 STOP 唤醒等候的读线程。复现命令为 `bash scripts/test_mobile_network_server.sh`，Windows 的原队列与 codec 测试也通过。新版 APK 使用单 worker、768 MiB Gradle JVM 构建，从段 341 的音频回调到 AR1 取消日志相隔 133 ms。测试在看到该请求进入推理后发出 wire CANCEL，该段未返回文本。同一连接的段 342 正常返回 67 字节。旧版边界用例在新版同轮通过，STOP 后卸载隔离包并关闭监听。通过的 APK 归档于 `$EVIDENCE/pocketvoice-apk-policy/wire-cancel-build/final-debug/`，真机回执与版本指纹见 `boundary-20261201-192538/`。

- 追加核对 Debug 与 unsigned Release 中五个 QAIRT 运行时文件。HTP、System、Prepare、v73 Stub 和 Skel 在两包内字节一致，也都匹配冻结 CLI 与本机 QAIRT 2.52.1。绑定指纹的 Debug 边界日志两次确认从 APK 的 native 目录加载包内 Skel。onyx 原厂 Skel 的入口为 `qnn_skel_handle_invoke`，包内为 `qnn_2_52_1_skel_handle_invoke`。异网真机单样本控制使用 SDK 配套组合，得到冻结的 7 个 token 和 EOS。只改为原厂 Skel 路径时，FastRPC 确认打开原厂文件，但初始化失败 `QNN device create: 14001`，DSP 日志记录 ELF 段加载错误。改用原厂 ARM 库，检测到 core 2.22 / system 1.2，低于当前 runner 要求的 2.41 / 1.16，启动即拒绝。仓库对 sherpa-onnx SenseVoice/Paraformer 的原厂 Skel 约定按原流程核验。当前隔离 AR1 的验收只覆盖包内 SDK 组合。两个原厂尝试都未进入 Context 加载，原厂组合的图包兼容性仍缺证据。归档在 `$EVIDENCE/pocketvoice-apk-policy/artifact-inventory/vendor-abi-20261201-185242/qualification.json`。

- 配对试验使用同一新版隔离 APK、0.6B AR1/128 图包与 5.1 秒固定音频，以 Turbo 下启用或关闭 RPC 延迟与轮询组合做 AB/BA。每臂 66 秒、12 次手机本地协议回环请求；48/48 逐字节文本一致，四臂均正常 STOP 并释放监听。全程放电，亮度 1,541、系统热档 0，电池温度 41.1–41.7 °C，电量 55%→54%。启用轮询时热整句 P50/P95 由 970/1,000 ms 降至 800/810 ms，首 token P50/P95 由 194.5/205 ms 降至 158.5/162 ms，RTF 中位数约由 0.190 降至 0.157。四次服务就绪为 4.54–4.59 秒，采样最高 PSS/RSS 为 187,898/324,400 KiB。关闭和开启轮询的整机能耗均值为 3.432、3.651 J/音频秒，两组分别增加 0.400、0.037 J/音频秒。能耗包含亮屏和请求间隙，结果覆盖这一段音频和所测放电窗口。脚本校验每条文本、实际投票、轮询复位和 STOP。数据与版本指纹见 `$EVIDENCE/pocketvoice-apk-policy/paired-20261201-193401/summary.json`，复现入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-run-apk-paired.py --run`。

  从两组原始电流和电压日志重算。同一测试窗口分别按前样本保持、线性插值、后样本保持积分。开轮询减关轮询的整机能耗增量在 AB 为 +0.396 至 +0.407 J/音频秒，在 BA 为 +0.027 至 +0.045 J/音频秒，方向对三种积分约定一致，但两组幅度相差明显。两组内开轮询的热请求中位数分别快 170 和 155 ms，窗口两端的进程 CPU 时间差分别多 11.51 和 6.99 秒。电流/电压约每 1.04–1.12 秒采集，不能由这些读数推断硬件电量计误差或单次推理能耗。此对照支持将轮询保留为有延迟收益、需承担整机能耗的实验设置；自然热降档仍缺同版本实测。原始日志、审计脚本与预期结果在 `build/h05-power-evidence/PocketVoice-H05-release-power-pairs.zip`，可从解包目录调用 `python tools/audit_h05_power_interpolation.py . tools/pocketvoice-report-apk-paired.py`。[两组及三种积分口径](h05-power-interpolation.json)


- 宿主机用当前隔离分支的原始投票代码和 QAIRT 头文件检查 10 种热档与错误路径。模拟正常、轻度、中度、读取错误、温度恢复与热服务不可用，以及强制 Nominal、Turbo/RPC 配置失败和轮询复位重试。调用顺序、投票 ID 和析构清理全部符合预期。此处模拟的是 Android 热档返回值与 QNN 回执，自然升温降档仍须实机观测。生成入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-apk-thermal-policy-test.py`，构建命令与结果见 `$EVIDENCE/pocketvoice-apk-policy/thermal-host-20261201/`。

- 给隔离包补做锁屏恢复探针时，手机安装文件与本地 Debug APK 的 SHA-256 一致，锁屏前本机回环逐字节匹配固定文本。90 秒内未同时捕获锁屏和熄屏状态，因而没有执行锁屏期间及解锁首条识别。隔离包已卸载，监听已关闭。证据见 `$EVIDENCE/pocketvoice-apk-policy/lock-20261201-174145/`。

- 新锁屏入口将 APK、fixture、预期原始响应和设备模型包绑定到已通过的放电配对。锁定请求前后均检查熄屏及锁屏状态，单独保留锁屏请求结果。恢复通过需要同 PID、解锁后首条完整文本、STOP 及监听释放，脚本在收集失败时仍清理隔离包。已通过 `pocketvoice-run-apk-lock-recovery.py --check-assets` 和手机端脚本的 shell 语法检查，实机需配合手动锁屏及解锁。

- 用户配合的同版锁屏复测完成。基线与解锁后首条在同一 PID 20299 均匹配预期的 67 字节文本。锁定样本在 DOZE/熄屏间进入 cgroup 冻结，12 秒回环请求超时；解锁时同 PID 恢复运行，首个请求在约 2 秒内返回。STOP 后释放监听并卸载隔离包。结论覆盖解锁恢复，锁屏持续识别仍失败。设备状态、请求、原始响应和版本指纹在 `$EVIDENCE/pocketvoice-apk-policy/lock-20261201-210955/`。

- 同版 Debug 的 30 分钟复测绑定了安装 APK、原始音频帧和 0.6B/128 图包。第 1,298.484 秒收到第 49 条精确匹配响应，49/49 相同，P50/P95 为 1,125/1,346.6 ms。测试 Activity 约第 12 分钟离开前台，系统之后以 `MiResMonitor:wakelock` 终止 PID 13804，同轮没有产生正常 STOP。MiResMonitor 消息中的隔离包 UID 10499 与实际被终止进程 UID 10524 不同，因此不能据此认定本版本持有了 600 秒唤醒锁。采样峰值 PSS/RSS 为 184,525/316,888 KiB，热档始终 0，电池最高 42.2 °C，采样窗口电量 34%→29%。测试包和转发已清理。原始数据见 `$EVIDENCE/pocketvoice-apk-policy/forward-20261201-211354/`。复测入口 `pocketvoice-run-apk-forward-probe.py --bound --visible-service --keep-screen --seconds 1800 --interval 25` 已增加同 PID 启动时刻、Activity 前台、屏幕状态及当轮 STOP 回执检查，新检查未再次实机长跑。

- 复测入口继续收紧证据。1800 秒后发送最后一条请求，并要求响应的协议段 ID、文本和元数据布局正确。正常 STOP 同时要求当轮原生日志、端口关闭以及隔离前台服务从系统服务记录中消失。单独记录 STOP 请求与确认的时间，并检查设备 boot ID。宿主内存流已验证正确段、错误段、无段 ID、缺元数据和 Error 帧五种场景。改进后的脚本尚待下一次用户允许的实机长测。

- 隔离 APK 分支修正了发布脚本中已过时的 PC 段 ID、VAD 配置和 Android 连接关闭断言，分别检查现有 wire codec 调用、配置字段读取和持锁关闭顺序。隔离分支 `verify_release.bat --static-only` 及 wire codec 专项通过。该次发布检查只覆盖静态项和原生单测。

- 记录了当前 `app-debug.apk` 和 `app-release-unsigned.apk` 的摘要、包名、版本和签名检查。隔离 Debug 包 `com.stt.mobile.ar1validation` 签名有效。Release 包 `com.stt.mobile` 尚无签名。本轮产物记录与早先设备长测独立，历史回执中缺少当时 APK 的摘要。清单见 `$EVIDENCE/pocketvoice-apk-policy/artifact-inventory/inventory.json`。
- 用户决定本晚暂缓同版 30 分钟前台复测。保留上次中断回执，30 分钟和正常 STOP 尚待在同一轮验收。


- APK 诊断分支的 Android Release 构建通过，关闭诊断探针生成的 unsigned 包包含 arm64 `libstt_native.so`、QNN HTP 和 v73 stub/skel。单独运行的音频队列、共享 wire codec、QNN C API、Android 压力脚本和发布脚本单测均通过。现有全量静态入口在 `pc_wav_suite.test.js:93` 的 PC segment ID 字符串断言失败，主工作树同样失败。另跑的移动端集成静态脚本对 `NetworkServer::stop` 的旧源码形式断言失败，其断言与 `network.cpp` 均未被本轮改动。实际手机报告仍以 Debug 隔离包为范围，未签名发布包未安装到手机。

- 加入 TCP CANCEL 的隔离工作树已重建 Release，Ninja 单 worker、Gradle JVM 768 MiB、QNN 开启、图故障探针关闭。ARM64 Release 中的 HTP、System、Prepare、v73 Stub 和 Skel 与真机通过的新版 Debug 逐字节一致，Release 的原生库不含故障注入文件标记。包名为 `com.stt.mobile`，签名检查确认尚未签名。产物与核对结果在 `$EVIDENCE/pocketvoice-apk-policy/wire-cancel-release-20261201-194834/`。
- 12 月 2 日用 APK 诊断工作树当前版本重跑 `scripts\verify_release.bat --static-only`。全部静态检查和音频缓冲原生测试通过，包括此前失败的 PC segment ID 与 Android STOP 检查。音频任务队列及共享 wire codec 的宿主测试也通过。另在 Debian 复制当前网络测试及其依赖后运行 `scripts/test_mobile_network_server.sh`，覆盖同段取消后重用、半关闭后多条响应、换连接隔离、旧段 ID 与显式零 ID、STOP 收尾，结果通过。参数与源文件指纹在 `$EVIDENCE/pocketvoice-apk-policy/offline-network-20261202-005706/`。本次为当前源树的离线验证，未验证签名 Release 和同版长测。

下一轮同版前台验收可用 APK 分支 `6d3e619` 的 `scripts/verify_ar1_release_soak.py`。传入 `--apk <隔离 Release APK>`、`--short-receipt <签名短测回执目录>`、`--fixture-receipt <原配对音频回执目录>`、`--packet <冻结 FINAL 音频帧>` 和 `--stager <隔离模型暂存器>`。先加 `--preflight` 在宿主核对，实跑时改传 `--device <EasyTier ADB 端点> --output <新证据目录> --seconds 1800`。该入口绑定已通过签名短测的 APK，文本和模型则绑定先前配对夹具，记录各自来源。它要求最后一条正确响应在连续 1,800 秒后发起，核验同 PID 前台、设备未重启、正常 STOP、服务和监听退出，并记录 STOP 前后的内存快照。已用归档真实 APK 和夹具通过离线检查，模拟设备验证了协议拒绝、完整流程及清理。真机前台长测仍待执行。

### 验收、分工与发布

- 精度按 ASCEND 覆盖率、全量和语言分层 CER/WER/MER 核查。0.6B 冻结原版的全量 MER 增量为 +0.517 个百分点，覆盖版 Head 为 +0.362。无损路径仍以固定 HTP AR1 的逐条 token 与 EOS 为准。
- 性能按同设备、同图包和同功耗档配对，初筛目标为热整句 P50 下降至少 10%、P95 持平或改善。分别记录冷启动、首 token 和 RTF。M2 的 oracle 耗时只覆盖已知正确候选的实验条件。
- 资源验收记录峰值 PSS/RSS、可取得的 DSP 分配、CPU 时间、温度、电量和每秒音频整机能耗。健壮性覆盖空音频、超长、EOS、容量耗尽、服务启停、切换、取消与 RPC 错误。
- 原路线将基准、Host/KV、验证图、Draft、GLM 和 APK 分为六路。并行工作使用独立分支，交付时附提交、复现命令、数据和失败项。
- 发布次序仍按原路线推进。应用侧验收 QAIRT 打包和稳定性，研究侧先交付可复现的 Qwen3 runner，再验证推测解码。第二个模型和通用 verifier 跑通后再决定是否拆出独立仓库。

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

设置 `PV_AR1_PROFILE_BLOCKS=1` 可额外输出每条音频的逐图执行时间。格式为 `block_profile,阶段,图序号,累计毫秒`，其中 `prefill` 和 `decode` 分别按各自的图执行顺序编号。合并图占用一个序号。

### 基线复跑

`baseline-manifest.json` 按 runtime、runner、模型输入和 Context 记录冻结资产，文件名相对调用方传入的目录。128/256 槽单独保存。先按照本节的图包布局在目标设备私有测试目录准备资产和语音，再运行 `replay_frozen.py`，传入 `--serial`、`--model`、`--runtime`、`--runner-dir`、`--bundle`、`--contexts`、`--wavs`、`--tape` 和 `--output`。用 `--mode turbo` 复跑快档。

tape 为 JSONL，单条至少包含 `wav`、`tokens`、`stop`，也接受 ASCEND 逐条带 `segments` 的记录。复跑检查设备版本和资产指纹，逐条输出实际 token、终止原因、阶段耗时、命令与一致性。用 `evaluate_draft.py <ASCEND-AR1-JSONL> <summary.json>` 可在 PC 复跑固定前缀和 N-gram 离线重叠统计。 用 `score_ascend.py <manifest.json> <HTP.jsonl> <BF16.jsonl> <summary.json>` 重算分层精度、总体 MER、EOS 和覆盖率。已用两档各 1,315 条记录验证重算。
