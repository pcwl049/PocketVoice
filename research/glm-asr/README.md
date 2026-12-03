# GLM-ASR-Nano-2512 HTP 研究 runner

下文用 `$EVIDENCE` 指报告归档根目录，用 `$EXPERIMENT_SCRIPTS` 指本地实验脚本目录。仓库内的复现工具见本目录。

`glm_ar1.cc` 复用 Qwen3 AR1 研究 runner 的 QAIRT Context、共享 I/O 和 U16 重编码。GLM 的音频输入、Llama KV、词表和 EOS 独立处理。当前版本是 128 槽的 AR1 真机验证入口。

GLM AR1 与 Qwen 128/256 槽 runner 共用 `kv_writeback.hpp` 的按 head KV 前缀写回。调用方继续按各模型验证张量形状和容量，并选择原有标量或 NEON 重编码。Debian 可运行 `g++ -std=c++20 -Wall -Wextra -Werror -O2 tests/mobile/kv_writeback_test.cpp -o <测试程序>` 后执行该程序，核对 GLM 最后一槽、Qwen AR64 有效前缀、近容量部分提交和整窗拒绝。Android NDK 构建 GLM、Qwen 0.6B/128、1.7B/128 和 1.7B/256 均通过。onyx 顺序对照冻结夹具，GLM `00092` 为 8/8、Qwen 1.7B/256 `00002` 为 12/12，两个 EOS 一致。原始日志在 `build/kv-writeback-check/`。本轮由原生 AR1 runner 读写，不涵盖 GLM 批量提交的同进程重置。

参考权重来自官方 ModelScope 镜像 revision `d17ac1a44329454bbb989fe0c1a4ef88eb028689`。CPU BF16 中文、英文和混合语音各一条，分别生成 23、9、8 个 token，均以 EOS 结束。

使用 Android NDK 29.0.14206865 和 QAIRT 2.52.1.261105 在 Windows 构建。

    $clang = Join-Path $env:ANDROID_NDK_ROOT 'toolchains/llvm/prebuilt/windows-x86_64/bin/aarch64-linux-android28-clang++.cmd'
    & $clang -std=c++20 -O3 -ffp-contract=off -static-libstdc++ "-I$env:QAIRT_SDK_ROOT/include/QNN" glm_ar1.cc -o glm-ar1 -ldl

手机上设置 `LD_LIBRARY_PATH`、`ADSP_LIBRARY_PATH` 指向运行时目录，`QWEN_HTP_SHARED_IO=1`。命令参数依次是运行时目录、图包目录、音频输入目录、prompt token 数和最大生成 token 数。

    ./glm-ar1 "$RUNTIME" "$BUNDLE" "$FIXTURE" "$PROMPT_TOKENS" 32

图包内有以下输入。

- `glm_encoder_frontend` 是 128×3000 的 log-mel 输入。32 层音频塔按两个相邻层分图，从 `glm_encoder_00_01` 到 `glm_encoder_30_31`，末块带最终 LayerNorm。
- `glm_projector` 将每四个音频帧合并投影到 Llama 隐藏宽度。官方处理器生成的 59260 占位符决定实际保留的音频行数。
- `glm_decoder_00_128` 至 `glm_decoder_06_128` 每块四层，有独立的新旧 K/V 编码。每步在有效位置写入本步的 KV，再推进位置。
- `glm_head_ar1` 计算完整的 59,264-token logits，使用首个最大值并按模型定义识别三个 EOS ID。
- 每张图在对应目录下使用 `layer0_w8a16.bin`。模型根目录包含 `embedding.fp16`、`norm.f32` 和 `rope.f32`。
- 音频输入目录包含官方处理器从 16 kHz 单声道 PCM 得到的 `input_features.f32` 和 `prompt.i32`。终端逐条输出 token ID 和终止原因，文本使用同一模型的 tokenizer 在主机侧解码。

`prepare_glm_ar1.py --checkpoint <checkpoint> --output <fixtures> --bf16 <wav> [wav ...]` 可生成官方前处理输入和 BF16 参考。加 `--bundle <dir>` 写出 embedding、norm 和 RoPE。

`freeze_glm_bundle.py <bundle> <manifest.json> --decoder-dir <bundle>/prompt-calibration --checkpoint <checkpoint> --verifier-receipts <receipts>` 生成相对路径的资产清单。最后一个参数指向含 `ar2/contexts.json`、`ar4/contexts.json` 和 `ar8/contexts.json` 的真机转换回执目录。已核对 26 张原生图、3 个运行张量的摘要与此前冻结清单一致，并补录 tokenizer、prompt 共 5 个资产及三个宽度各 8 张验证图。图包和清单记录见 `$EVIDENCE/pocketvoice-glm-batch-oracle-20261201/bundle-manifest-20261201.json`。

生成清单时加 `--qairt-sdk <SDK>` 可与 Qwen 冻结基线逐个对照并记录 5 个 Android/HTP 运行库。加 `--shared-matrix <目录>` 绑定 AR1/AR4 的 8 份共享 Context，逐份验证文件大小、摘要、两张图的名字和转换回执端口数。加 `--decoder-calibration-audit <报告>` 记录 7 个原生 Decoder 块的校准与留出来源。扩展清单成功复算了原清单的全部字段，另有 24 张独立验证图和 5 个参考前处理文件的已有资产记录。

启动前可执行 `python -B research/glm-asr/verify_glm_bundle.py <清单> <回执> --device <EasyTier 端点> --runtime <设备运行库目录> --bundle <设备图包目录>`。使用共享包时加 `--shared <设备共享 Context 目录>`。本轮原生包在 onyx 上验证了 5 个运行库和 29 个模型文件，共享 Context 在宿主机和转换回执逐份核对。扩展清单与原生部署回执在 `build/glm-ascend-stratified/model-bundle/`。

离线校验在 Debian 逐文件比对了 **71 项**冻结资产，包括 5 个 QAIRT 库、29 个原生图包文件、8 个共享 Context、5 个参考 tokenizer/模板配置文件和 AR2/4/8 每档各 8 个验证图。三档验证图从转换回执定位原始二进制，再读取内容复算摘要，清单和实际文件必须同时匹配。复现命令为 `python -B research/glm-asr/verify_glm_bundle.py <清单> <回执> --local --runtime <QAIRT SDK根目录> --bundle <原生图包目录> --shared <共享矩阵目录> --checkpoint <参考文件目录> --verifier-receipts <三档转换回执目录>`。离线回执证明图包文件身份，实际设备加载和模型输出仍由对应运行回执证明。[冻结清单](model-bundle-manifest.json) · [离线回执](evidence/local-bundle-integrity.json)

进一步用 QAIRT 2.52.1 在 Debian 解析原生、独立 AR2/4/8 及共享 AR1/AR4 的 **40 个 Context、48 张 Decoder/Head 图**。每张图的公开 U16 端口名称、读写方向、布局和形状通过校验。七个共享 Decoder 与共享 Head 的公开端口形状和编码与独立图逐项一致。四档 Head 的词表维度都是 59,264，logits 的 scale/offset 相同。

| GLM 图规格 | AR1 历史传入该图时需转码的 KV 端口 | 该图新 KV 写回本档历史时需转码的端口 |
| --- | ---: | ---: |
| AR1 | 0/56 | 56/56 |
| AR2 | 2/56 | 56/56 |
| AR4 | 3/56 | 56/56 |
| AR8 | 5/56 | 56/56 |

按公开 affine 编码比较，新 KV 写回 AR1 历史在四档也均需转码。相同编码只说明对应的量化码能直接解释；数值一致性和写入边界仍以独立 AR1 对拍及 KV 事务回执为准。复算用 `audit_glm_decoder_abi.py`，传入冻结清单、原生图包、共享矩阵、三档转换回执及 QAIRT 的 `qnn-context-binary-utility`。[逐端口差异](evidence/decoder-abi.json)

第 0 个 Decoder Context 的 AR1/AR2 编码先通过了 AArch64 指令级对照。随后从冻结图中提取所有七块、四档宽度的 672 个转码关系，覆盖 AR1 历史传入目标宽度、新 KV 写回 AR1 和新 KV 写回同宽度三个方向。数值去重后为 272 对。每对遍历全部 65,536 个 U16 码，比较实际 NEON 路径与标量，也检查了非整向量尾部。用四头、128 槽布局，分别以 1、2、4、8 行为来源测试容量边界写回，确认只更新接受的行。

用 NDK 29 以 `--target=aarch64-linux-android28 -std=c++20 -O2 -ffp-contract=off -static -static-libstdc++ -I<QAIRT>/include/QNN` 编译 `tests/mobile/glm_kv_requantization_test.cpp`。在 Debian 上以 `qemu-aarch64-static <测试程序> <编码表> 272` 运行，首块原夹具用 `24`。编码表可由 ABI 审计加 `--kv-encoding-pairs <新编码表.tsv>` 生成。QEMU 对照确认 CPU 转码和写入边界，HTP 生成的真实 KV 与运行速度仍以设备事务回执为准。[全量编码表](evidence/kv-requantization-all-pairs.tsv)


首版整链三条均只输出 EOS。Head 单独接官方 BF16 的 18 个留出 hidden 向量时，argmax 18/18 一致。混合语音把 HTP 全音频路径替换为 BF16 的 projected audio，仍输出 EOS。第一组四层 Decoder 在最后一个 prefill 位置已出现约 102% 的 hidden 相对 L2 差异。

完整 prompt 校准将首块递推 hidden 的相对 L2 中位数从 85.48% 降至 2.94%。代入 BF16 KV 后为 2.67%。用同一策略重编七块后，onyx 上的原生 HTP 整链与三条 BF16 参考逐 token 和 EOS 一致，分别为 23、9、8 个输出 token。证据在 `$EVIDENCE/pocketvoice-glm-asr/full-prompt-ar1/parity.json`。

独立样本继续使用相同校准图。

| 语音 | 逐 token 与终止原因均一致 | 终止原因 | 来源 |
| --- | ---: | ---: | --- |
| 英文真实耳语 | 3/4 | 4/4 EOS | Expresso 四位说话者，测试 fixtures 来自固定修订 `f39f747149951c55d401c25b1a68819f93295912` |
| 数字衰减 | 3/6 | 6/6 EOS | ASCEND 中文、英文及混合语音各取一条，分别衰减 18 dB 和 30 dB |
| 粤语 | 3/6 | 5/6 EOS，1/6 两端同达 128 槽容量上限 | FLEURS `yue_hant_hk` 测试划分，固定修订 `b4971260d3bde4000939827aa02801896b37d430`，IEEE 浮点 WAV 转为 16 kHz 单声道 PCM16 |

与数据集人工文本比较，英文耳语 WER 为 HTP 1/34、BF16 0/34，计算时保留词内撇号。粤语 CER 为 HTP 9/133、BF16 12/133，包含容量受限那条，使用 Unicode NFKC、大小写折叠和汉字分割。数字衰减按语言及增益分别计分，英语两档均 0/6，中文 −18/−30 dB 的 HTP 为 3/32、3/32，BF16 为 3/32、2/32。混合语音的 HTP 为 5/6、6/6，BF16 两档为 3/6。同一语种仅一条 ASCEND 原音，数字减幅结果用于整链筛查。

用 `compare_glm_tokens.py` 复核 `real-whisper`、`attenuated-three-levels` 与 `cantonese-htp` 的 `results.json` 和对应 BF16 fixture `manifest.json`。使用 `--require-complete --tokenizer <checkpoint>` 检查覆盖率并解码输出。三个目录均位于 `$EVIDENCE/pocketvoice-glm-asr/`，内有 `parity.json` 和 `score.json`。计分命令为 `python $EXPERIMENT_SCRIPTS/pocketvoice-score-glm-heldout.py`。按语种的大样本精度、资源占用和其他槽数仍待验收。

Debian 用冻结 tokenizer 重新解码和计分，累计核对 **37 次观测、31 条不同原录音**。包含 18 条分层 ASCEND、4 条来自不同说话者的英语真实耳语、6 条粤语，以及 3 条 ASCEND 原音的干净对照与两档衰减。三个干净对照与 18 条分层样本无交集；干净对照的 HTP/BF16 prompt 和音频特征逐字节相同。数字衰减只增加观测次数，每种语言仍只代表一条原录音。

干净普通话对照是 HTP/BF16 各 2/32 个编辑，衰减 18 dB 后均为 3/32。混说干净对照两端各 3/6，衰减后 HTP 为 5/6 和 6/6，BF16 均为 3/6。粤语按上述全量计分仍为 9/133 对 12/133；单列五条两端均 EOS 的录音后为 6/108 对 9/108。容量终止样本解释了两端各 3 个编辑，未解释两端的差距。复算时先运行 `score_glm_ascend.py --bf16`，再给 `audit_glm_scenario_coverage.py` 传入场景归档、BF16 夹具、ASCEND 来源清单和计分结果、冻结 tokenizer。[分组与逐录音数据](evidence/scenario-coverage.json)

粤语录音 `10006915745726529860.wav` 占用 105 个 prompt 槽，其中 90 个是音频占位。128 槽时原 BF16 和 HTP 都生成同样的 23 个 token，以容量终止，人工计分均为 3/25。Debian 用同一官方 checkpoint 和逐字节核对过的归档 prompt、Mel，以 256 槽预算重跑 BF16 greedy。前 23 个 token 完全相同，第 28 个 token 为 EOS，人工计分为 0/25。这条参考轨迹需要 105 + 28 = 133 个逻辑槽，含 EOS 的生成预算。扩大 HTP 容量的精度和性能仍需匹配的图包及真机测量。

复跑用 `prepare_glm_ar1.py --checkpoint <冻结 checkpoint> --output <新目录> --bf16 --slots 256 --max-new-tokens 32 --frozen-fixtures <粤语夹具目录> <原 WAV>`。夹具模式核对原 prompt 后复用归档 Mel，掩码仍由同一个 WAV 生成。Debian 成功回执使用 Torch 2.6.0+cpu 和 Transformers 5.20.2，归档在 `build/glm-ascend-stratified/scenario-audit/capacity-reference/bf16-256-frozen-520/`。另外用真实 WAV 核对默认与显式 128 槽的 manifest、prompt 和 Mel 文件完全一致。[逐 token、计分及输入指纹](evidence/cantonese-capacity-replay.json)

容量候选 runner 沿用本页 NDK 构建命令，编译时加
`-DPV_GLM_CONTEXT_SLOTS=256`。它按容量选择七张
`glm_decoder_00_256` 至 `glm_decoder_06_256` 图，校验 KV 槽数，
加载对应的 262,144 字节 RoPE 表。默认构建继续选用冻结的 128 槽
图名及 131,072 字节 RoPE 表。Debian 用冻结 Llama 配置生成 256 行
RoPE，前 128 行与原表逐字节一致。两档均通过 Android NDK 编译。
AArch64 QEMU 离线验证了 127/128 与 255/256 的 prompt 入口边界、
两档 RoPE 交叉使用时的拒绝，以及 256 档第 128 和 255 槽的 KV
写回。候选 runner 的 HTP 图加载、输出和速度仍待验证。

Debian 已将第 0 块的四层 Decoder 编译为 SM8735/v73 的 256 槽
W8A16 Context。校准使用 `zh-intro.wav`、0.25 秒静音和
`zh-finance.wav` 拼接出的 152 槽 prompt，从中采 15 个位置，
包括 127、128、135、143 和 151。冻结粤语录音只用于留出验证，
复现 28 个 BF16 token 和 EOS。浮点对照覆盖它的 132 个实际前向位置，
ONNX Runtime 独立重放位置 0、104、127、128、131，九个输出张量的
最大绝对误差为 1.72e−5。生成的 Context 为 194,707,456 字节，
12 个输入与 9 个输出的 U16 端口形状、方向及量化编码通过离线核对。
这一轮只覆盖第 0 块。

本地复现入口在 `build/glm-256-runner/`。在 Debian 用相同
Torch/Transformers 环境运行 `export-block0.py --slots 256 --blocks 1`，
随后执行 `bash build/glm-256-runner/convert-block0.sh`。保留了原始
验证日志、校准清单和 Context。浮点 ONNX 和 DLC 中间文件移至
`H:/AgentIO/tmp/pocketvoice-glm-256-block0-intermediates/`。
[首块回执](evidence/decoder-256-block0.json)

其余六块已在 Debian 串行完成。同一次 BF16 复跑为全部七块采集了
152 个校准位置和 132 个独立粤语留出位置，第 0 块的两份输入与
试点逐值相同。七块各用 15 个校准位置，最深到位置 151。各块
在位置 0、104、127、128、131 的 ORT 输出均通过原
`assert_allclose` 容差，七块的 147 个 HTP 端口均通过离线核验。
七个 Decoder Context 合计 1,362,944,000 字节。

整包位于 `build/glm-256-runner/complete/deploy/`，复用原包的
音频图、Head、embedding 和 norm，另用 256 行 RoPE 与七张新
Decoder 图。离线核对了 29 件运行资产、5 件 QAIRT 库和 5 件参考
配置的身份。用 `freeze_glm_bundle.py --slots 256 <图包> <清单>
--decoder-dir <图包>` 可重建原生规格清单，再用 `verify_glm_bundle.py --local`
离线验证。原 128 槽清单回归重建的图包和运行库指纹全部相同。
256 槽图包适用于同容量 runner 的设备候选测试，当前证据覆盖独立
粤语留出到位置 131。深位置和设备端的精度、资源及耗时仍待验证。
[256 槽清单](model-bundle-256-manifest.json) · [七块及整包回执](evidence/decoder-256-full-bundle.json)

### 256 槽上限夹具

用 `prepare_glm_boundary_wav.py <ASCEND 分段 WAV> <M0 证据包> <输出目录>`
重组两条完整录音 `00420` 和 `01055`，中间插入 3,997 帧静音。
共 307,200 帧、19.2 秒。合成夹具仅用于容量测试。从未用于 256 槽
图校准，也不纳入 CER 汇总。原始分段和拼接后的文件均已冻结。

用 `prepare_glm_ar1.py --bf16 --slots 256 --max-new-tokens 4` 和
官方 checkpoint 生成参考。官方处理器给出 255 个 prompt token，
其中 240 个为音频占位。Debian BF16 只生成 token 4264（“然后”）
并以 `capacity` 停止。128 槽准备入口明确拒绝这份 prompt。

设备运行同一份夹具时，先请求 4 个新 token，再请求 1 个。对于
非 EOS 输出，应分别记录 `capacity` 和 `limit`，并对照两次
首 token。EOS 优先于两类预算终止。启用 `PV_GLM_PROFILE=1`
后，runner 另报 Decoder 实际步数和最后成功执行的位置。
这份夹具的预期为 255 步、最后位置 254。两个容量规格的诊断
runner 均通过 NDK 编译，设备结果尚待采集。
[夹具来源、原版输出和 runner 指纹](evidence/decoder-256-upper-boundary.json)

### 128 / 256 槽设备对照

`run_glm_capacity_pair.py` 用同一套 QAIRT 库和 Nominal 档运行五条用例。
粤语夹具在两个容量下均使用 105 个 prompt token，并请求 32 个新 token。
上限夹具使用 255 个 prompt token，分别请求 4 个和 1 个新 token。
128 槽 runner 还须在推理前明确拒绝该上限夹具。
上限单 token 用例的 `limit` 预期由请求预算推导。

下面的设备路径是示例。先将运行库、两套图包、两个 profile runner 和
两个夹具放入隔离目录。128 槽图包须保留 `prompt-calibration` 子目录。
粤语夹具来自 `build/glm-hpt/fleurs-cantonese-fixtures/00/`，上限夹具和
两个 profile runner 来自 `build/glm-256-runner/test-upper-boundary/`。

```text
python -B research/glm-asr/run_glm_capacity_pair.py --runtime /data/local/tmp/pv-glm-pair/runtime --bundle-128 /data/local/tmp/pv-glm-pair/bundle-128 --bundle-256 /data/local/tmp/pv-glm-pair/bundle-256 --runner-128 /data/local/tmp/pv-glm-pair/glm-ar1-profile-128 --runner-256 /data/local/tmp/pv-glm-pair/glm-ar1-profile-256 --cantonese /data/local/tmp/pv-glm-pair/cantonese --upper /data/local/tmp/pv-glm-pair/upper --output <新建的本地结果目录>
```

默认只写 `plan.json`。在研究工作树的根目录加 `--host-build build`
和 `--qairt-sdk <QAIRT SDK根目录>`，可离线逐件核对本机文件并生成
`staging.json`。该清单给出本机源、设备目标、字节数，以及需要执行权限
的两个 runner。冻结版本共 69 个设备路径，完整逐件复制的文件内容共
5,078,533,216 字节（约 4.73 GiB）。暂存时另计文件系统开销。

用新的输出目录并追加 `--run` 后，脚本通过
EasyTier 验证设备、逐项校验预置资产并执行五条用例。原始日志与
`results.json` 记录 token、停止原因、Decoder 步数、耗时和温度，
以及和冻结参考的逐条比对结果。每条结果随运行保存。整轮出现不匹配
或运行错误时返回非零状态。

也可以在 `--run` 时保留 `--host-build` 和 `--qairt-sdk`，并加
`--stage-root /data/local/tmp/pv-glm-pair`，让脚本暂存、运行并清理。
所有设备路径必须放在该目录内，可给目录加小写字母、数字或连字符
组成的后缀。目录已存在时直接退出。相同内容在此目录内用硬链接复用，
完整上传时传输 48 个文件，共约 3.69 GiB。`staging-status.json` 记录
上传数、链接数以及本次创建的目录是否已清理。
已有冻结设备资产时，可传入 `--reuse-runtime <设备运行库目录>` 和
`--reuse-bundle-128 <设备 128 槽图包目录>`。脚本先逐项验证旧目录，再
将匹配文件复制到新目录。复制数单独记录，旧目录保持原位。
本次 HyperOS 拒绝硬链接，脚本改用设备内复制，完整暂存了 69 条路径，
其中仅 14 个文件经 EasyTier 上传。首次中断和实际运行的目录均已清理。

12 月 3 日在 onyx 上完成五条用例，四条匹配各自的冻结预期。
128 槽的粤语复现 23 个 token 与 `capacity`，并在推理前拒绝 255 槽
prompt。256 槽的上限用例两次均输出 `4264`，分别以 `capacity` 与
`limit` 停止。两次都是 255 步，末位置 254。

256 槽粤语在 26 个 token 后以 EOS 结束，BF16 是 28 个 token。
冻结 tokenizer 解码后的两处差异为 `週` → `周`、`德國` → `德国`。
字符计分分别为 128 槽 HTP 3/25、256 槽 HTP 2/25、256 槽 BF16 0/25。
这条满足续写和终止边界，未通过逐 token 门槛。256 槽保留为研究候选，
GLM 的默认参考仍为 128 槽 AR1。原始证据在
`build/glm-256-runner/PocketVoice-GLM-capacity-20261203.zip`。
[真机逐条结果](evidence/glm-capacity-device-20261203.json)

### GLM 批量解码与候选生成

首块 AR2/4/8 使用实际官方权重，在 CPU 上与同权重逐行 AR1 对比 9 组。AR2 hidden/KV 最大绝对差 3.05e−5/2.86e−6，AR4/8 为 1.07e−4/1.10e−5。受遮挡的未来候选和无效历史槽被污染时，首行仍保持一致。进一步在 Debian 将 AR2 首块按完整 prompt 位置打包校准。46 个校准窗口和 6 个留出窗口通过浮点对照，QAIRT 生成 194,609,152 B 的 W8A16 v73 Context。

onyx 上先用三组真实状态完成 AR2 与两次顺序 AR1 的首块对照。第一行使用相同逻辑 past，第二次 AR1 显式提交第一行的 AR1 K/V 后继续。首行 hidden 最大绝对差分别为 0.02297、0.06573、0.04570，第二行为 0.01861、0.02140、0.02444，全部 8 个新 K/V 张量也逐项记录。图包和对照位于 `build/glm-hpt/glm-ar2-linux/` 下各 `validation-*/device-comparison.json`。

Debian 同样产出了首块 AR4 与 AR8 的 W8A16 v73 Context，分别为 194,637,824 B 和 194,686,976 B。Torch 的 AR4/8 留出对照分别覆盖 6/3 窗口，ORT 留出最大绝对差均为 1.91e−5。AR8 留出只有 6 行有效候选。随后在 onyx 对拍首块。AR4 覆盖 6 个窗口的 24 行，AR8 覆盖 3 个窗口的 18 行。每个窗口用同一 logical past 初始化宽图和 AR1，并在顺序 AR1 行间提交真实的新 KV。与顺序 AR1 相比，AR4 的逐行 hidden 最大绝对差范围为 0.01926–0.06990，新 KV 最大绝对差为 0.18681。AR8 对应范围为 0.02005–0.06898，新 KV 最大绝对差为 0.28401。AR8 每窗口只有 6 行有效候选。回执逐窗口保存在 `$EVIDENCE/pocketvoice-htp-m0-rerun-20261130/followup-20261201-123202/glm-ar{4,8}/`。

Debian 上其余六块的 AR2、AR4、AR8 共 18 张图通过 Torch 顺序参照、ONNX Runtime 留出对照和 v73 Context I/O 验证。使用同一批完整 prompt 校准数据，每个 AR 宽度保留独立回执。批量 LM Head 的 CPU 对照直接使用 GLM 官方输出权重和 30 行真实归一化 hidden，AR2/4/8 输出与单行参考的最大绝对差为 7.63e−6，argmax 一致。三档 Head 均已生成 W8A16 v73 Context 并通过 I/O ABI 校验。

在 onyx 用完整七块和各自批量 Head 跑三条冻结 AR1 请求，分别覆盖普通话、英语及中英混合。每个窗口起始复制独立 AR1 的真实历史，再按各图编码转换。AR2、AR4、AR8 每档都匹配 40/40 个 token 以及 3/3 个 EOS，覆盖满批及填充尾批。测试沿冻结 tape 推进，由 AR1 管理已提交 KV。证据为 `$EVIDENCE/pocketvoice-htp-m0-rerun-20261130/followup-20261201-123202/glm-full-widths-retry/`。本轮覆盖这三条录音。

在同三条录音上另跑跨轮 AR4。请求从相同 prompt 独立初始化，通过共用 `verifyGreedy` 计算匹配前缀，并将批量新 KV 转码写入相应历史槽。三条正常回放合计 40/40 token 和 3/3 EOS。每条再注入一次首位候选错误，批量缓存只提交接受的行，纠正行用 AR1 重算，合计 40/40 token 和 3/3 EOS，三次拒绝均纠正。仅计解码，已知正确候选时为 AR1 用时的 20–37%，含一次纠正时为 36–58%。该样本未覆盖容量停止、录音实时输入和真实 Draft 开销。脚本在 `$EXPERIMENT_SCRIPTS/pocketvoice-glm-chain-{source,device}.py`，日志在 `followup-20261201-123202/glm-chained-ar4/`。

使用同一事务实现跑 AR2 和 AR8，两档在同三条录音各匹配 40/40 token、3/3 EOS。AR4 另将总生成上限设为 3，故意在最后一个候选位置拒绝，验证后仍由 `limit` 终止且 3/3 token 匹配。测试记录位于 `followup-20261201-123202/glm-chained-ar{2,8}/` 与同级 `glm-chained-boundary/`。

容量夹具使用同一音频特征，将音频占位符延长到使 prompt 占 124 槽。独立 AR1 生成 4 个 token 后以 `capacity` 停止。AR4 在最后一个候选位置注错，保留已接受行，并用 AR1 纠正最后一行。结果 4/4 token 且 `capacity` 一致。原 prompt 内补换行的对照提前生成 EOS，保留在原始记录。该夹具用于验证缓存边界。日志在 `followup-20261201-123202/glm-chained-capacity-audio/`。

AR4 连续写入另用六条留出录音逐条对照原生 HTP AR1，真实耳语、粤语和数字衰减语音各两条。101/101 token 一致，五条 EOS 和一条容量停止全部一致，无自然拒绝或错误。给定正确候选时，六条批量解码总耗时 3.74 秒，独立 AR1 为 15.12 秒，约为 AR1 的 24.7%。该轮以冻结的 AR1 候选作为输入。证据见 `$EVIDENCE/pocketvoice-htp-m0-rerun-20261130/followup-20261201-123202/glm-chained-ar4-heldout/summary.json` 及同目录逐条日志。

另对六条冻结语音按绝对 token 位置故意替换 11 处候选。AR2 和 AR8 各覆盖一条核心样本，AR4 覆盖真实耳语、粤语容量边界和数字衰减的四条留出。用例包含首行拒绝、AR2/4/8 的末行拒绝、错误提前 EOS、真实 EOS 的纠正和同请求三次拒绝。11/11 都由原生 AR1 纠正，完整输出 101/101 token 一致，五次 EOS 和一次容量停止一致。构建生成器为 `pocketvoice-glm-chain-absolute-reject.py`，运行器为 `pocketvoice-glm-chain-reject-at-device.py`。计划、冻结 tape、原始日志和摘要在 `$EVIDENCE/pocketvoice-glm-batch-oracle-20261201/reject-at-20261201-201433/`。

三次拒绝的数字衰减样本另加逐码核查。分别在批量可接受前缀写入后、原生 AR1 纠正槽写入后检查所有其余历史槽。三组比较覆盖各七块、全部 K/V 端口与各 head，每次排除本阶段确实允许提交的槽后比对 3,555,328–3,670,016 个码，全部一致。三次纠正位置为 0、5、21，完整输出仍为 22/22 和 EOS。两个脚本均传 `--kv-audit` 可复现，证据在 `$EVIDENCE/pocketvoice-glm-batch-oracle-20261201/reject-at-20261201-201952/summary.json`。

已验证共用 greedy 决策、纠正和提交机制在上述 GLM 请求中正常工作。真实 GLM Draft 的候选接受率、端到端收益和更大分层样本上的一致性仍待实测。

用已冻结的 19 条 GLM AR1 轨迹（303 token）筛查仅使用当前请求已确认 token 的 1–3 gram 草稿。宽度 2、4、8 下，1-gram 分别提出 28、48、64 个候选，最长匹配前缀累计均只接受 6 个。2-gram 各宽度只接受 1 个，3-gram 均为 0。本样本上的历史重复不足以支持扩大该策略。筛查采用 GLM 自己的 EOS ID，保留原 Qwen 评估默认值。脚本为 `$EXPERIMENT_SCRIPTS/pocketvoice-glm-ngram-screen.py`，明细在 `$EVIDENCE/pocketvoice-glm-batch-oracle-20261201/reject-at-20261201-201433/ngram-summary.json`。

用同一批 19 条实际 WAV 离线运行单线程 SenseVoice INT8。直接将文本交给 GLM 官方 tokenizer，去除文本首尾空白，从 GLM 已生成的第一个 token 对齐。先逐条确认 tokenizer 能解码归档 AR1 文本，并检查 GLM 自己的 EOS 及容量边界。AR2/4/8 分别有 19/19/12 条具备足够候选，接受前缀合计 11/17/27 个 token，其中全拒绝 12/12/7 条，整批匹配 4/3/3 条。AR4 和 AR8 的三个整批命中都来自同一原音及其两个衰减版本。PC 草稿加重分词 P50 为 134.10 ms。保留离线筛选结果和原生默认，真机 Draft 净收益仍未验证。复现入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-glm-ctc-screen.py <summary.json>`，证据在 `$EVIDENCE/pocketvoice-glm-batch-oracle-20261201/ctc-screen-20261201-2112.json`。

只计 13 条独立原音时，AR2/4/8 分别提出 26/52/80 个候选，接受前缀合计 6/8/11 个，整批命中仅 2/1/1 条。全体筛查包含 6 条已有原音的衰减变体，做留出时按原音归组。

准备了现场 1-gram 的 AR4 配对入口。候选来自同一请求已经输出的 token，至少两个候选 token 才触发验证，批量缓存只提交匹配前缀，拒绝行由 AR1 重算。七条样本包含普通话、英语、混说、耳语和粤语容量停止。每条以 ABBA 或 BAAB 从同一原生 prefill 快照运行。计时覆盖 n-gram、解码、验证、提交和纠正，单独记录共享音频与 prefill 阶段。完整请求 I/O 和图包加载另测。Android NDK 构建及宿主日志解析检查通过，后者使用冻结轨迹构造的测试记录。独立双图包的启动门槛为 4,200,000 KiB，设备在此配置的观察窗口内未达到。脚本位于 `$EXPERIMENT_SCRIPTS/pocketvoice-glm-live-ngram-{source,device}.py`。

为降低原生与批量图同时加载的开销，在 Debian 用相同 W8A16 DLC、SM8735/v73 和 O=2 将首个 Decoder 块的两张图编进同一权重共享 Context。文件由 389,263,360 B 降至 196,710,400 B，42 个输入输出端口的类型、形状和量化编码一致。两档各用两组冻结输入在 onyx 对照原独立图、共享图和旧回执，36 个输出张量、61,440 个值均逐字节一致。共享的范围是图包静态权重，运行器分别保留 AR1 与 AR4 的可写 KV 和 I/O。试点使用 `$EXPERIMENT_SCRIPTS/pocketvoice-glm-shared-context-{pilot.sh,device.py}`。证据位于研究构建目录的 `glm-shared-pilot-0GdlYMZy/`。

随后串行构建七块 Decoder 和 Head 的八份共享 Context。总文件大小由 2,969,747,456 B 降为 1,499,746,304 B，减少 49.50%；两个规格的 298 个图端口逐项匹配独立 Context 元数据。音频图沿用原包。运行器每个 Context 只加载一次，再取出原生与批量图。复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-glm-shared-context-matrix.py <输出目录> --pilot <首块试点目录>`，逐图摘要在 `build/glm-shared-matrix-20261202-033812/matrix.json`。

使用整套共享包完成七条现场配对。AR1 和 1-gram 各 14 臂、230 个输出 token，合计 **460/460 token 与 28/28 停止原因**匹配冻结原生输出，其中 24 次 EOS、4 次容量停止。1-gram 在 10 个臂中触发 16 窗，提交 8/60 个候选，原生纠正 16 次。解码 P50/P95 从 1,874.78/3,648.91 ms 变为 1,836.66/4,153.77 ms。将各条共同的音频图与前缀处理计时计入，热处理路径 P50/P95 从 17,034.64/23,196.95 ms 变为 16,996.52/23,701.81 ms。现场 1-gram 配置低于 10% 的 P50 改善目标，且 P95 退化，保留原生 AR1 默认。

共享整套运行的进程峰值 RSS 为 212,548 KiB，运行期间系统可用内存最低为 2,856,980 KiB。这两个值分别描述进程 RSS 与整机可用内存，独立双图未取得相同配对的资源对照。批前和批后 Android 热状态均为 0，电池最高 36.4 °C。用 `pocketvoice-glm-live-ngram-device.py <输出目录> --shared-matrix <共享图目录>` 重放，回执见 `build/glm-live-ngram-shared-20261202-034120/{summary,performance-audit}.json`。

用 QAIRT Genie 的 standalone tokenizer 直接加载 GLM 官方 `tokenizer.json`。宿主对照覆盖 19 条归档 SenseVoice 文本和 12 条空白、数字、Unicode 等边界，31/31 token 序列与 Hugging Face 一致。空输入直接返回空序列。另从三条试验 WAV 重新生成官方音频特征和 prompt，与部署中的三个冻结夹具逐字节一致。记录在 `build/glm-standalone-tokenizer-parity-20261202.json` 与 `build/glm-live-ctc/pcm-feature-binding/parity.json`。

在共享 GLM 图包上跑 Android SenseVoice INT8 CPU 现场草稿。每个 B 臂在 GLM 音频图之前发起识别与分词，用 prefill 结束时已就绪的草稿尝试一次 AR4，候选为前四个有效 token。A/B 每臂重新执行音频图、prefill 与解码，按 ABBA 或 BAAB 排序。三条录音各来自普通语音、真实耳语和粤语容量停止，合计 **232/232 token 与 12/12 停因**匹配冻结 AR1。六次草稿均及时就绪，设备端分词 6/6 与 Hugging Face 一致。实际提交 12/24 个候选，AR1 纠正四次。三条各自的提交数为 8/8、0/8、4/8。

含音频图、prefill、并行草稿、验证和纠正的热处理路径 P50/P95 为 18,720.60/20,509.65 → 17,388.20/20,314.08 ms，P50 改善 7.12%，低于 10% 初筛目标。仅解码的 P50/P95 为 2,573.61/2,915.12 → 2,481.51/3,112.97 ms。SenseVoice P50 为 303.97 ms，分词 P50 为 1.19 ms。计时从预先计算的 GLM Mel 输入开始，模型冷加载、原始音频到 Mel 和请求 I/O 另测。样本量足以保留这版一次验证的筛选结论，原生 AR1 继续作为默认。设备样本峰值进程 RSS 472,560 KiB，最低可用内存 2,625,412 KiB，电池最高 39.3 °C。

复现先生成并构建 `$EXPERIMENT_SCRIPTS/pocketvoice-glm-live-ctc-source.py` 对应的 Android runner，再用 `pocketvoice-glm-live-ngram-device.py <输出目录> --ctc --shared-matrix <共享图目录>`。回执见 `build/glm-live-ctc-shared-20261202-035213/{summary,performance-audit}.json`。

同一组现场 CTC 数据按每条录音相邻的 AB/BA 请求重新配对。六对的热路径 B/A 变化中位数为 −1.22%，仅 1/6 对达到 −10%；配对解码变化中位数为 +7.44%。此前 −7.12% 是两臂各自取汇总 P50 后的比值。普通话、耳语、粤语分别接受 8/8、0/8、4/8 个候选，这三条录音不足以验证按语种选用 Draft。逐臂顺序、时间比值和一致性核对记录在 `build/glm-live-ctc-shared-20261202-035213/paired-order-audit.json`，复核来自 AgentIO 请求 `f20e1d24-1a6a-4ed3-936c-4ab8d3d4b3de`。保留原生 AR1 默认。

#### 真实 CTC 的单窗预算与后续候选

原实验六个 A 臂的解码只占热图路径的 11.23%–15.20%。若音频与
prefill 耗时不变，要让这一样本的每条热图路径各快 10%，解码需分别
缩短 65.8%–89.1%。唯一达标的普通话 AB 配对，整条少 2396 ms，
其中解码少 642 ms，其他阶段合计少 1754 ms。六对解码耗时变化
除以各自 A 的热路径耗时，中位数为 +1.01%。这些配对没有单独采集
每窗验证、回退与宿主提交的互斥耗时。

把三份真实 CTC 转录对齐冻结 AR1 tape，复现原先首窗的 4/4、0/4、
2/4（接受/提案）。另做一条固定 AR4 的离线策略：首窗之后，只在
刚发布的 token 与草稿同位置 token 相同时，再从下一位置提案。每窗
只接受匹配前缀，第一个错词交给目标纠正，余下回原生。两次同录音的
CTC token 均一致。每条录音只计一次，普通话为 15/19（五窗），英语
耳语为 3/12（三窗），粤语为 2/4（一窗）。离线统计不包含执行成本，
也无法检验批量图在这些新窗口能否保持目标轨迹。

复查命令为 `audit_glm_ctc_windows.py <单窗现场日志目录> <输出.json>`。
报告见 `build/glm-live-ctc-shared-20261202-035213/window-reuse-audit.json`。
多窗 runner 由 `generate_glm_repeated_ctc.py <归档 live-ctc.cc> <输出.cc>`
生成，保持原来的校验、纠错、提交、计时与现场 tokenizer。

**真机多窗对照。** onyx 使用同一 AR1/AR4 共享图包、SenseVoice INT8
CPU 与设备端 tokenizer。三条录音各运行 ABBA 或 BAAB，A 为 AR1，
B 为现场多窗 CTC。两臂各 116/116 token、四个 EOS 和两个容量停止
与冻结轨迹一致。六个草稿均在 prefill 后就绪，18 个验证窗接受
40/70 个候选，纠正 12 次；所有提案、接受长度及纠正 ID 均与离线
重放一致。

| 录音（各两对） | 每次接受/提案 | 配对解码耗时变化 | 配对整句热图耗时变化 |
| --- | ---: | ---: | ---: |
| 普通话 | 15/19 | −40.81%、−45.71% | −4.20%、−6.91% |
| 英文耳语 | 3/12 | −2.75%、−4.86% | −1.53%、+4.22% |
| 粤语容量样本 | 2/4 | +9.80%、+10.39% | +5.36%、+1.09% |

六对的解码耗时变化中位数为 −3.81%，整句热图路径为 −0.22%，
0/6 对达到 10% 改善。按模式汇总六次运行，热图 P50/P95 为
16.01/20.08 → 15.12/20.50 秒。该计时包含音频、prefill、解码
与等待草稿线程返回，不含模型冷加载或 APK 传输。该样本支持在高命中
录音上复用后续候选，尚不支持默认开启或按语言自动选策略。

实测入口为 `$EXPERIMENT_SCRIPTS/pocketvoice-glm-live-ctc-repeated-device.py`
配 `--ctc --shared-matrix`，对实机日志运行
`audit_glm_ctc_windows.py <目录> <输出.json> --repeated`。原始日志、
轨迹及配对复核见 `build/glm-live-ctc/repeated-windows/phone-20261202-170849/`。

Git 中保存了三条录音的冻结 AR1 token、12 次运行的输出 token、草稿
ID、各窗接受/纠正记录和分段计时。CSV 首行 `fixture_budget` 的三个数
来自运行命令的 prompt 长度、生成上限和验证宽度。其余测量行直接
取自真机日志。两种输入复算得到相同的配对报告。复核命令：

```sh
python research/glm-asr/audit_glm_ctc_windows.py research/glm-asr/evidence/ctc-ar4-multiwindow-20261202 paired-audit.json --repeated
```


### ASCEND 分层原生 AR1 筛查

从相同修订的 ASCEND test 另选 18 条未分片录音，按普通话、英语、混说各 6 条，三个时长区间各取 2 条。排除了原 GLM ASCEND 三条及其衰减变体的原音。每条保留原始 WAV 摘要、人工转写、语种和时长；使用同一冻结官方 processor 生成 128 槽输入。选择脚本为 `pocketvoice-glm-ascend-stratify.py`。

在 onyx 核对原生图包的 29 个运行资产后，以冻结的 prompt 校准版 Decoder 和原生 AR1 逐条运行。18/18 均 EOS，实机冷进程请求墙钟为 11.11–16.10 秒，范围含冷加载和 ADB 采集。用 ASCEND 原计分器和冻结 GLM tokenizer，对人工文本的中文 CER 为 9/68（13.24%），英语 WER 为 11/45（24.44%），混说 MER 为 3/72（4.17%）。Debian 用冻结官方 checkpoint 完成 18 条 BF16 greedy 对照，最多生成 32 个新 token。两端 18 条 WAV 的覆盖一致，Mel 与 prompt 文件逐字节相同。

| 语种 | HTP 编辑数 / 计分单位 | BF16 编辑数 / 计分单位 | HTP − BF16 | 完整 token 与停因一致 |
| --- | ---: | ---: | ---: | ---: |
| 普通话 CER | 9/68 | 9/68 | 0.00 个百分点 | 6/6 |
| 英语 WER | 11/45 | 11/45 | 0.00 个百分点 | 4/6 |
| 中英混说 MER | 3/72 | 3/72 | 0.00 个百分点 | 6/6 |

两端全部 18 条均 EOS。两个英文反例分别为 `01088`（HTP 3 处、BF16 4 处编辑）和 `01224`（HTP 2 处、BF16 1 处编辑），逐条变化在汇总中抵消。范围为这 18 条分层留出录音的筛查。运行回执见 `bf16-debian-retry.log` 和 `fixtures/manifest.json`，配对结果见同目录 `paired-bf16-score.json`。

用冻结模型在 Debian 复跑首次分歧。两条 WAV、Mel、prompt 与归档匹配，
原版 BF16 输出也逐 token 匹配冻结 tape。分数取两个后端仍共用同一
已生成前缀时的首个分歧位置。FP32 对照只把该步的 BF16 隐藏状态
及同一 Head 权重转为 FP32，重新计算最后的线性投影。

| 录音 | 公共输出 token | 原版 BF16 选择 | HTP 选择在 BF16 的排名 | BF16 分差 | 同 hidden 的 FP32 Head 分差 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 01088 | 3 | 7760（最高分并列） | 43754，第 5 | 1.000 | 0.972 |
| 01224 | 4 | 3609 | 2968，第 2 | 0.625 | 0.637 |

分差均为冻结 BF16 选择减去 HTP 选择。`01088` 的 FP32 Head 改选
13499，HTP 的 43754 仍排第 5；`01224` 的 FP32 Head 仍选 3609。
仅改变参考 Head 的计算精度，两条均未产生 HTP 候选。分差和排名
不足以区分音频图、Decoder 和量化 Head 的贡献。

复现用 `profile_glm_first_divergence.py <checkpoint> <ASCEND 归档> <输出>`。
每条另保存实际填充 24/33 个音频占位的 BF16 投影行，供后续同一 HTP
图包的边界替换。归档见 `build/glm-ascend-stratified/first-divergence/`。

进一步在 onyx 用同一原生 AR1 runner 和 29 个已校验运行资产比较三个
分支。原生音频投影先写盘再回灌，两条全部匹配原来的 HTP token 和
EOS。再仅替换实际占位所用的 24/33 行为 BF16 投影，Decoder、Head、
位置、prompt 和生成参数全部相同。

- `01088` 的两套音频投影相对 L2 差为 7.50%。替换后仍输出
  原 HTP 的 7/7 token 和 EOS。这个替换不足以解释首处分歧。
- `01224` 的投影相对 L2 差为 5.34%。替换后第五个 token 从
  2968（think）恢复到 3609（say），完整 8/8 token 和 EOS 与参考
  BF16 匹配。音频投影边界的差异足以改变这条输出，Encoder 与
  Projector 各自的贡献仍待对照。

复现用 `$EXPERIMENT_SCRIPTS/pocketvoice-run-glm-projection-swap.py`。
三臂分别使用原生投影、`PV_GLM_TRACE` 导出的原生投影回灌和 BF16
投影回灌。回执与差异统计见同目录 `projection-swap-analysis.json`。



反向对照固定原版 BF16 Decoder 和 Head，分别送入已捕获的 BF16 与 HTP 投影有效行。保留原模型的音频占位符填充、KV 和生成流程。两条 BF16 自回灌同时复现冻结 token、EOS 和首处分差。对 `01088` 注入 HTP 的 24 行后，原版对 7760 相对 43754 的领先从 1.000 缩至 0.750，9 个输出 token 全部保持。对 `01224` 注入 33 行后，3609 相对 2968 的领先从 0.625 缩至 0.250，8 个输出 token 全部保持。结合上述手机对照，`01224` 的四个组合中只有 HTP 投影配 HTP 下游时选中 2968；`01088` 的最终选择随下游路径变化。下面进一步对两条录音做同一 hidden 的 Head 对照。复现用 `python replay_glm_projection.py <checkpoint> <ASCEND归档> <输出.json>`。[配对 token、有效行和分差](evidence/reverse-projection-swap.json)

对 `01088`，用 `PV_GLM_TRACE_TOKEN=3` 捕获同一生成位置的 RMSNorm 后 hidden 与量化 Head 的全词表输出。原生音频投影和 BF16 音频投影各跑一次，均复现 7 个 HTP token 和 EOS。Debian 对各自的同一份 hidden 用官方 BF16 权重转 FP32 做完整的 59,264 项词表投影。两次量化 Head 都选 43754，FP32 Head 都把 7760 排第一。原生投影时 7760 减 43754 的分差由 −0.31273 变为 +0.47247；BF16 投影时由 −0.07243 变为 +0.73041。说明该位置在两种输入投影下均受 Head 算术与量化路径影响。实验固定单步输入，尚未检验用 FP32 Head 自由生成的后续 token，也未区分 Head 输入口、权重或输出量化各自的影响。复算用 `audit_glm_head_divergence.py <捕获目录> <projection-swap-analysis.json> <checkpoint> --projection stock|bf16 --case 01088 --paired-score <paired-bf16-score.json>`。[全词表前五名和捕获指纹](evidence/01088-head-cross.json)

在 Redmi 对原生投影进一步做单步干预。对照与干预使用同一二进制、图包、夹具和参数；第 4 个 token 之前，Head 的完整输入和量化输出都与前轮捕获逐字节一致。对照继续选 43754，复现全 7 个 HTP token；干预仅将该次选择替换为同 hidden 的 FP32 第一名 7760，后续自由用原生量化 Head 解码，得到全 9 个 BF16 token 和 EOS。这条录音对人工文本的编辑数由 3/5 增为 4/5。单步干预能解释此例的后续轨迹差异，且该例不能用 BF16 一致性代替人工文本准确率。用 `prepare_glm_head_intervention.py glm_ar1.cc evidence/01088-head-cross.json <生成源>` 构建诊断 runner，干预臂启用 `PV_GLM_INTERVENE_HEAD=1`。原日志和干预前张量在 `build/glm-ascend-stratified/head-intervention/PocketVoice-GLM-01088-intervention.zip`。[逐 token 和人工计分](evidence/01088-head-intervention.json)

对 `01224`，在同一生成位置 4（零基）交叉比较。对原生投影生成的 HTP hidden，量化 Head 选 2968，冻结权重的 FP32 Head 改选 3609，3609 减 2968 的分差由 −0.17261 翻成 +0.12147。换为 BF16 投影生成的 HTP hidden 后，两种 Head 都选 3609，分差分别为 +0.01083 和 +0.30079。原生投影时只将这一 token 换成 3609，干预前捕获的 hidden 和 logits 与原生对照逐字节一致。其余步骤沿用原生图自由解码，完整 8 个 token 和 EOS 对齐 BF16，人工编辑数从 2/7 降为 1/7。这两条英文样本都证实了 Head 排序会改变具体输出，匹配 BF16 后的人工计分一升一降。未据此更换默认实现。原始张量、日志和复算入口归档在 `build/glm-ascend-stratified/head-divergence-01224/PocketVoice-GLM-01224-head.zip`。[交叉排序与单步干预](evidence/01224-head-cross.json)

用 QAIRT 读取原 FP32 DLC 和量化 DLC 的两个候选权重行，核对冻结
Context 的输入和输出编码，再对四份归档 hidden 复算。分差统一取
BF16 选词减原生 HTP 的另一候选。FP32 DLC 首先复现已归档的浮点
分差。A16 的舍入步骤单独重放时，四组分差均变化不到 0.001。

| 录音和投影 | FP32 | A16 输入，含裁剪 | 加实际 W8 权重并量化输出 | 实测 HTP | 被裁到上限的输入值 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 01088 原生 | +0.47247 | −0.40131 | −0.31273 | −0.31273 | 4 |
| 01088 BF16 | +0.73041 | −0.15882 | −0.07243 | −0.07243 | 4 |
| 01224 原生 | +0.12146 | −0.10260 | −0.17261 | −0.17261 | 2 |
| 01224 BF16 | +0.30079 | +0.07856 | +0.01151 | +0.01083 | 2 |

输入裁剪已足以复现三组排序翻转。加入 DLC 的 W8 权重后，四组
候选码差均与真机相差至多一码，两词各自的码值相差
至多两码。结论限于四份 hidden 和两对候选词。两次改选对人工计分
有升有降，默认 Head 按现有精度结果保留。用 QAIRT Python 环境执行
`audit_glm_head_quantization.py <ASCEND 归档> <原 AR1 Head 转换目录> <qnn-context-binary-utility>`。
[分步复算与资产指纹](evidence/head-quantization-attribution.json)

材料在 `build/glm-ascend-stratified/`。已留存 `selection.json`、`mobile-fixtures/manifest.json`、`phone/results.json`、逐请求日志和 `htp-score.json`。用 `score_glm_ascend.py <实验目录> <tokenizer.json> <结果.json>` 重算；加 `--bf16` 要求两端样本和输入全部匹配，并按语种报告 HTP 减 BF16 的误差百分点及 token 和停因均匹配的条数。评分前按该试验固定的 128 槽和最多 32 个新 token 校验两端轨迹，包括词表范围、完整长度和 EOS/容量/生成上限停因。

用新样本再独立测试 GLM 链式 verifier 的故障路径。AR2 选 `00092/00581`，AR4 选 `00358/00186`，AR8 选 `00110/01312`，覆盖三种语音。核对 24 个独立批量图的指纹；每条先提交一完整窗，再注入提前 EOS，另在真实终止位注入非 EOS。每个用例都从独立原生 AR1 再现冻结 tape。20 个窗口中批量提交 51 个 token，12 次注入全部抵达及纠正，最终 **63/63 token、6/6 EOS**。原生纠正前后分别逐码核对 43,495,424 和 43,151,360 个不可写 KV 值，均保持原样。审计从原始日志重新构造每个窗的游标、接受行和纠正位置。不可写区域相同的结果不证明已提交的混合 KV 与独立 AR1 全部逐码相同。

入口为 `pocketvoice-glm-ascend-chain-device.py <实验目录> <图包清单>`。六个计划、原日志、资产核验和 `commit-audit.json` 在 `build/glm-ascend-stratified/chain-reject/`，重算入口是 `pocketvoice-glm-ascend-chain-audit.py`。AgentIO 请求 `e039aa01-bfc4-4f24-abba-26a09bff401e` 独立复核了注入和 KV 检查范围。本轮使用独立宽度 Context 和冻结候选，范围为同设备正确性回归，未测共享包故障路径或真实 Draft 收益。

共享 AR1/AR4 Context 另跑 `00869`（普通话）、`00110`（英语）、`01312`（混说）及 `01312` 的 7-token 上限臂。设备逐件验明八份共享文件的摘要；每个 Context 只加载一次并取出两档图，七块 Decoder 检查两档可写 KV 指针均独立。独立原生 AR1 在同包上先复现各请求 tape，链式臂覆盖提前 EOS、非末位普通错词和真实末 EOS 被替换。实际 **11 次拒绝与纠正**全部命中，17 个窗口批量提交 40 个 token，最终 **51/51 token**、三次 EOS 和一次无 EOS 的 limit 均一致。纠正前后分别核对 39,911,424 和 39,596,032 个不应改写的 KV 值，逐码保持原样。各请求独立启动，数据范围为共享图包正确性，不覆盖自然草稿收益或同进程跨请求重置。

复现为 `pocketvoice-glm-shared-reject-source.py` 加 `pocketvoice-glm-ascend-shared-reject-device.py <实验目录> <原包清单> <共享矩阵目录>`。资产摘要、逐窗日志及 `commit-audit.json` 保存在 `build/glm-ascend-stratified/shared-chain-reject/`。同目录上层的 `decoder-calibration-audit.json` 另核对七块 AR1 Decoder 的校准/留出来源均与 18 条新选样无交集。AgentIO 请求 `1fa45aab-8237-4b5c-ba38-dbbb006e13d5` 独立复核了共享加载和拒绝的 KV 边界。

可用仓库内 `python -B research/glm-asr/audit_glm_chain.py <归档目录> --layout split --expect-cases 6` 复算独立图回归。共享图改用 `--layout shared --expect-cases 4`。工具从原始日志重建发布和纠正，检查每窗的实际注入及不可写 KV 覆盖，并将 tape 和注入配置与设备回执的摘要核对。两套归档重算与原 JSON 一致。

### 原生 AR1 冷进程计时

用 `python -B research/glm-asr/profile_glm_ascend.py <含 selection.json 和 phone/ 的目录> <报告.json>` 将每条原日志的 token、停因和阶段计时绑定到冻结样本，分语种和时长输出 P50/P95/P99。18 条 ASCEND 冷进程整请求墙钟为 **14.08/16.09/16.10 秒**，音频阶段为 5.48/5.53/5.56 秒，prefill 为 5.32/6.74/6.76 秒。用整请求墙钟除以源音频长度的冷请求 RTF 为 5.03/7.99/10.14。墙钟包括加载、命令传输及日志采集，音频阶段包括音频图加载。归档缺失的首 token、解码和资源计时保留为空。明细见 `build/glm-ascend-stratified/cold-timings.json`。

最新 runner 可加环境变量 `PV_GLM_PROFILE=1`，输出从原生 main 开始到首个 token 的时间、prefill 结束后的解码时间、进程累计 CPU 时间与峰值 RSS。在 `00077`、`00092`、`01312` 三种语言样本的独立冷进程上通过 **33/33 token、3/3 EOS** 对拍。首 token 为 11.13–13.90 秒，解码为 0.79–1.58 秒，峰值 RSS 为 209,688–210,176 KiB。此处的 RSS 为进程读数。报告和复算所需日志在 `build/glm-ascend-stratified/profiling/`。

原生 runner 也接受同一模型包下的多组 `FIXTURE PROMPT_TOKENS MAX_NEW_TOKENS` 参数。多请求输出 `request_begin` 和 `request_end`，图首次加载后保留七个 Decoder Context 和 Head，每次请求重置 KV。音频图继续按需逐张加载。单请求使用原有参数与 token 记录格式。`PV_GLM_TRACE` 和 `PV_GLM_AUDIO_REFERENCE` 对应单请求调试入口。

启用 `PV_GLM_PROFILE=1` 可读取 `profile_decoder_setup_ms`。onyx 同进程 `01312 → 00092 → 01312` 长短交替，第二条限制为 6 个新 token，另外独立冷进程跑一次 `01312`。合计 **51/51 token、3/3 EOS、1/1 limit**。独立冷进程的 Decoder/Head 准备耗时为 1,499.30 毫秒，同进程两次重置均低于 1 毫秒。相同长句从请求入口到首 token 为独立冷进程 13.85 秒、复用后 12.29 秒。音频图加载和 prefill 仍计在两者内。证据是单组配对，保留原始日志于 `build/glm-ascend-stratified/native-reuse/`。

三语种冷进程与复用的反序扩测各做一组 AB 和 BA，共六对。复用臂先用独立录音 `01162` 预热，再计被测录音。两臂同图包、同 Nominal 功耗档。12 次计时请求共 **132/132 token、12/12 EOS** 匹配，6 次预热另外匹配 24 个 token。计时从原生请求入口到终止决策，含音频图和 prefill，复用臂的预热耗时另记。

整请求 P50/P95 为 **13.86/15.43 → 12.30/13.97 秒**，配对耗时变化中位数为 −11.19%，AB 和 BA 分别为 −11.14% 和 −11.24%。首 token P50/P95 为 12.87/13.85 → 11.28/12.41 秒，Decoder/Head 准备的 P50 为 1,494 毫秒 → 0.37 毫秒。prefill 后解码的配对耗时变化中位数为 −0.03%，收益主要来自复用已加载的图。全程热状态为 0，电池最高 37.5 °C。样本为三条及各自反序复测。

用 `python -B research/glm-asr/benchmark_glm_reuse.py --study <分层研究目录> --runner <最新原生 runner> --output <新回执目录> --device <EasyTier ADB 端点> --runtime <设备 QAIRT 目录> --bundle <设备模型图包目录>` 复跑。原始日志和配对报告见 `build/glm-ascend-stratified/reuse-paired/device/`。

### 同进程跨请求重置

在 onyx 只加载一套八份共享 Context，同进程按 `01312 → 00092 → 01312` 顺序各跑完整 AR1 对照和 AR4 错词回放。两个输入的 prompt 分别占 64 和 37 槽。13 个验证窗共提交 30 个批量 token，8 次错词注入全部抵达并由原生行纠正。完整输出 **38/38 token、3/3 EOS**，三次请求结束时均无差异。第二、第三条开始前分别发现 2,235,746 和 1,261,124 个仍非零编码的历史值，随后逐条确认 3,670,016 个原生 KV 码全部恢复其各自的量化零。该试验使用冻结候选，不计真实 Draft 收益。

用 `python -B research/glm-asr/generate_glm_reset_probe.py <归档 shared-reject.cc> <probe.cc>` 生成入口。沿用本页的 NDK 参数，加 `-Iresearch/glm-asr -Iresearch/qwen3-ar1` 并编译 `probe.cc`。用 `python -B research/glm-asr/run_glm_reset_probe.py --study <分层研究目录> --matrix <共享图矩阵目录> --runner <编译后的探针> --output <新回执目录> --device <EasyTier ADB 端点> --runtime <设备 QAIRT 目录> --bundle <设备 GLM 图包目录>` 复跑。当前原始日志、冻结 tape、注入计划及审计结果见 `build/glm-ascend-stratified/request-reset/device/`。
