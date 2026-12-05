# PocketVoice D-core 独立录音交接

适用于 R01 自采缺口，优先补自然普通话与英语混说。整体起始计划为普通话 500 句、英语 200 句、混说 300 句，覆盖至少 30 位真实说话人。保管方先对照已合格的公开语料，再决定本轮自采数量。按语言、朗读或自然口语、普通或困难条件分别计数；同一原段的切片、变速或加噪版本不能增加独立原段数。

## 可交给参与者的说明草稿

> 我们正在评估 PocketVoice 能否把日常语音转换成可直接显示的文字。你可以自愿参加一段录音，使用普通话、英语或你平常自然使用的中英混说。录音可随时暂停。请用虚构内容，避免说出真实姓名、联系方式、账号或其他私人信息。
>
> 经你明确同意后，录音和人工转写只在本地用于本轮封存评测，包括对比两套识别配置及由独立评审听取少量片段核对文字。对话中每位被录到的人都须单独同意。此同意范围只含上述评测，不授权训练、公开分享或产品分发。评测报告使用汇总结果。
>
> 本轮的负责人与联系方式为［待填］。录音形式和预计用时为［待填］。会接触录音的人员范围、保存期限、存放范围和撤回方式为［待填］。请在这些信息明确后，再决定是否同意参与。

保管方在招募前填写说明并固定版本，按实际能力写保存与撤回安排。逐人保存同意时间、说明版本、用途与撤回状态。授权登记及身份对应表留在保管端，数据清单只记录伪名和本轮登记编号。演练使用合成材料，单独归入开发。

## 采集和交接

1. 保管方先查历史开发、回归和先导组的参与者及录音来源。为参与者、对话、会话和母录音分配稳定的不透明 ID，对话各方共享同一对话组。每次现场录制记实际时间和设备，人工核对起止采样和说话人。无法核验的关联先隔离。
2. 给普通话、英语和混说分别留自然口语样本。可用安全话题，例如描述虚构地点、复述一段操作或协商游戏任务。混说以说话人自然切换为准。朗读样本单列。困难条件在听模型输出前登记。
3. 按 [采集计划](configs/data_acquisition_plan.json) 填清单。自采项设 `dataset_name = approved_capture`、`upstream_url = urn:pocketvoice:capture:<不透明批次编号>`，`upstream_revision` 填封存版本，`license_snapshot` 引用本地授权登记及版本。批次编号只用小写 ASCII 字母、数字和单个连字符。`source_split` 记批次的来源划分，例如 `sealed-confirmation`。音频及转写路径以保管端根目录为准，登记文件和原录音、切片、参考文本的 SHA-256。真实参与者填 `true_speaker_id`，多人片段填包含所有相关参与者的列表。
4. 零校准 D-core 项填 `research_role = D-core`、`split = confirmation`、`adaptation_visibility = none`、`allowed_memory_cutoff = null`。用包含历史已知语料的合并清单检查跨角色重用。现有验证器核对已知 ID 和完全一致的内容摘要。保管方另核对可能经过重编码、重切或变速的同源录音，并在封存前定下分组。
5. 首轮查看模型结果之前固定两臂 APK、PC、配置、数据成员、阈值与计分工具。保管方持有参考、录音和运行映射，只向开发侧给事先约定的聚合结果。两位独立评审分别观察匿名题面，第三位只处理分歧。

从仓库根目录运行 `python3 -B research/next/pv_next.py make-splits --manifest <合并清单.jsonl>` 检查样本字段、已知来源泄漏和规范化清单摘要。保管方须另外核验签署记录、数据范围、确切音频及参考文件回执。格式校验完成后，再按正式验收入口封存与评审。

## G02 独立计分

在预注册的 `g02.rights` 中引用授权文件回执。授权范围使用 `G02 confirmation`，登记 `custodian_id`、`authorized_at` 及所有确认集音频的 `audio_sha256`。授权须在冻结前完成。预注册的 `g02.artifacts` 按 `baseline`、`candidate` 分别记录 `pc_sha256`、`android_sha256`、`model_archive_sha256`。

两臂实测各保存独立预测文件。每臂在现有运行身份上增加 `operator_id`、`completed_at` 及实际加载的 `quality_artifacts`。保管人独立于两臂操作者，核对实际运行、冻结顺序及音频消费后再签署。预测行沿用 `utterance_id`、`audio_sha256` 与 `raw_text`。参考文本仍由清单逐条绑定字节摘要。

证据中的 `quality` 初始可以为空对象。签封声明导出只核对预注册、清单、授权、构件声明和预测文件摘要，运行该步骤时参考目录可继续封存。

```sh
python3 -B research/next/pv_next_quality.py --gates gates.json --evidence evidence.json --out g02-statement.json
ssh-keygen -Y sign -n pocketvoice-g02 -f <保管方密钥> g02-statement.json
```

把声明和签名的文件回执登记到 `quality.custody_seal.statement` 与 `quality.custody_seal.signature`。用 `pv_next.py gate --gates … --evidence … --trusted-signers …` 正式复算。受信名单由验收方独立保管。G02 验签后打开参考文本，分别报告中、英和混说的误差。G01 汇总时还要核对 G02 与 G06 候选实测的 PC 和 APK 身份。
