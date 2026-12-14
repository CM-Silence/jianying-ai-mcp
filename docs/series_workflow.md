# 同栏目口播装配 · 1.0

目标是尽快拿到一份可以按时间码审的首稿。主编先定栏目承诺、可用素材范围和权限。生产 Agent 核对原话，工具确定剪序和模块。每期只编译选中的版本。开场对照、视觉实验及规则更新留在开发期。

[编辑依据](series_research.md) · [验收记录](series_validation.md) · [事实表](../examples/series/form.json) · [进料示例](../examples/series/intake.json)

## Agent 每期只交这些

```json
{
  "content_type": "decision",
  "facts": [
    {"role": "question", "source_id": "S1", "first": 2, "last": 3},
    {"role": "claim", "source_id": "S2", "first": 1},
    {"role": "evidence", "source_id": "S3", "first": 5, "last": 6},
    {"role": "condition", "source_id": "S3", "first": 8}
  ],
  "needs_cta": false
}
```

- `first`、`last` 取源 SRT 中的**条目顺序**，第一条为 1，包含末条。单条可省略 `last`。`get_media_batch_context` 的 `dialogue_evidence[].cue_number` 是过滤前的原始编号。已校对的 SRT 要以该文件为准，不能把原 ASR 的编号直接移过去。工具回查源毫秒和实际原声，按 30 fps 写入帧区间。手填引文 `quote` 可省略，填写时必须与所选各条原文直接拼接完全一致。
- 只圈具体问题和完整判断。把主语、否定、数量单位和适用条件放在同一条事实里。不要把口令、通用引子、后一段新话题顺带选入。`claim` 恰好一段。`evidence` 给理由或可见事实，`condition` 定边界，`result` 给可核对的结果。`step` 按真实执行顺序提交，涉及关键画面改用 `operation`。`myth` 是要澄清的原话。仅在确实需要行动引导且有原声时设 `needs_cta=true` 并交一段 `cta`，其余情况下省略这两项。
- 缺项就留缺。不要代填授权、伪造话术或把舞美指令写进事实。`extra=forbid` 拒绝自由文案、HTML、样式、音轨和权限参数。工具从源字幕读取正文；校对文本仍可能误听，自动匹配无法证明口播陈述客观正确。
- 未兑现 `required_terms` 时，`recheck` 最多返回两段经授权原片的命中位置。用 `source_id`、`cue_numbers` 和源时间去复核上下文，不将命中字直接当作完整选段。命中可能横跨多条字幕，禁止跨重录口令拼接。没有合适的原话就停在复核。
- 单期调用 `assemble_series_episode`，传入本机绝对路径 `intake_path` 和上面的对象 `form`。连续期次用 `assemble_series_batch`，传 `jobs` 数组，每项只放 `intake_path` 和 `form`，`dry_run` 在数组外统一指定。没有两版开场步骤。已明确要可编辑草稿可直接用 `dry_run=false`。默认 `true` 会试编译、写本地规划与记录，可能生成缓存或图卡，不写草稿或历史。

## 进料由栏目方维护

最简可复用进料见 [intake.json](../examples/series/intake.json)。示例使用虚构库存题材、占位批次号和未确认许可，不能直接当成已获授权的任务。所有路径均为本地绝对路径。栏目名 `series` 跨期固定，`episode` 在同栏目内区分期次。`title` 也是默认封面文字，`subject` 应为标题和实拍中均有的具体对象。`required_terms` 可按角色约定本期必须兑现的词，一段原话必须同时包含该角色全部约定词。要回答“什么时候”时，把相应条件列为必需，避免只说利弊就结束。事实约束的来源是本期已知承诺或经核对的原话。

原片有两种互斥的填写方式。

1. 整批获得同等使用许可时，使用已有 `analyze_media_batch` 的 `batch_id`，由授权方确认 `batch_rights=cleared`。工具在本次工作目录重新导出该批次的源字幕，不改原目录下的校对文件。
2. 已有校对 SRT 或逐片授权时，去掉 `batch_id` 和 `batch_rights`。用 `export_media_batch_transcript` 返回的 `source_subtitles` 列表，换成对应校对文件并逐条确认 `rights`。条目结构为 `{"source_id":"S1","source":"F:/素材/片段.mp4","transcript_srt_path":"F:/校对/片段.srt","rights":"cleared"}`。不要把成片 SRT 当成源字幕。批次旁证存在时校验原片配对。无旁证的校对文件由提供方确认。

`cleared` 表示本次用途得到许可。默认 `unknown`，另有 `denied`。本地预览许可不自动构成对外发布许可。进料是受信任的编辑配置，和 Agent 表单分开存放。字段校验不能代替文件权限隔离。

## 首批配方

表中箭头表示信息顺序。实际只使用已核实的角色，缺必需项则此配方不可用。最后一个存在的角色承担收尾，确有原话的 CTA 可追加在最后。备选最多返回两条，单期不会把候选都做成草稿。

| 题材和配方 | 必需角色 | 开场 → 正文 → 证据和收尾 |
| --- | --- | --- |
| 二选一 `choice_first` | question, claim, evidence | 具体两难 → 给判断 → 讲依据 → 适用条件 |
| 二选一 `rule_first` | claim, evidence | 先给可执行判断 → 补问题 → 限制条件 → 具体依据 |
| 二选一 `boundary_first` | question, claim, condition, evidence | 具体两难 → 判断 → 先展开边界 → 另一侧的依据 |
| 二选一 `test_first` | question, condition, claim, evidence | 直接问答接不稳时，问题 → 判断条件 → 分工 → 理由 |
| 步骤教程 `goal_first` | claim, step, result | 目标 → 任务 → 操作和证据 → 结果核验与限制 |
| 步骤教程 `task_first` | question, step, result, claim | 任务 → 按序操作和证据 → 结果 → 方法与限制 |
| 案例复盘 `outcome_first` | result, evidence, claim | 后果 → 问题 → 回查证据 → 经验与边界 |
| 案例复盘 `trace_first` | evidence, result, claim | 现场证据 → 问题和结果 → 限制 → 可复用判断 |
| 误区纠正 `fix_first` | claim, myth, evidence | 正确做法 → 点出误区 → 反证 → 适用条件 |
| 误区纠正 `myth_first` | myth, claim, evidence | 明确标为误区或疑问 → 立即纠正 → 条件 → 反证 |
| 产品演示 `show_first` | result, operation, claim | 结果 → 使用问题 → 完整操作与证据 → 判断与限制 |
| 产品演示 `use_first` | operation, result, claim | 场景或操作 → 证据 → 结果和限制 → 谁适合用 |

教程的 `operation` 可代替 `step` 或与其穿插，不会重新排列步骤。同一角色多段按表单顺序保留。没有合适位置的额外角色会导致复核。误区开场必须含明确误区提示或问号。题材只是入口，证据、接话和禁配共同决定可用剪序。

## 模块搭配和禁配

| 模块 | 自动行为与必需品 | 降级或复核 |
| --- | --- | --- |
| 原声 | 仅本地授权且含音轨的实拍。引用源字幕，保留自然头尾。现有粗剪检查复核重录、重复选段、跨句和接话 | 源时码异常、断句、字幕标低置信度、口令、权限缺失或承诺未兑现时保留原因。仅在原片余量内补气口并重跑粗剪检查，绝不补静音 |
| 字幕 `focus / plain` | 默认 `seller_reference` 单页原话，字号 11.5。`focus` 最多取两个核实的短关键词着色，沿用原生短渐显。`plain` 关闭强调。按意群静态换行，同页不伪造逐词时间 | 操作使用 `plain`。避让操作区、顶部 8% 和底部 14%。原生回读逐条对文字和起止帧，允许一帧取整。数量不符、重叠、换行风险或无安全空间必须复核 |
| 画面 `camera / proof / operation` | 默认主讲。`proof` 只在绑定的证据、结果或步骤源句覆盖全屏。`operation` 完整覆盖该拍，保留原声，必须有画布保护区 | 无新增信息、同一镜头重复、时长不足、无授权、未对准原话的可选补镜撤下。缺关键操作、保护区或操作许可就停，不用库存替代 |
| 图卡 `none / compare` | 仅两条独立证据或结果源句，选项不同，指标、单位、时间、总体相同，数字和各字段能逐一核对。已有独立判断或条件收尾才替换其画面，原声继续 | 无同口径数字、近似值、预测值、混入另一方或差额、多值歧义、读时不足、操作中、末拍有补镜或 CTA 时留原话与案例，不编数据 |
| 动效 `still / pair_reveal` | 默认不加图卡动画。只有 `compare` 搭配内置分栏揭示。最后一项约 1.36 秒后出现，预留约每秒 5 字的稳定阅读时间，卡片总长至多 30 秒 | 读时为栏目筛查假设。禁止单独加揭示动效或在关键操作上叠大字卡，不让 Agent 写 HTML |
| 声音 `voice / ducked` | 默认只留原声，无字幕提示音。可选本地已许可的音频 `music`，循环铺底，常态 0.16，对白时 0.08 | 演示、不可读、未授权时回到原声。实际音量和尾音仍须复听，参数无法保证听清 |

`visuals` 每项由素材登记方提供 `source, source_id, cue, anchor, adds, rights`，可带 `start_ms, end_ms`。`source` 是本地视频，`source_id, cue` 指向主讲原句，`anchor` 必须出现在那一句。`adds` 写画面中确实多出的可见信息。一般补镜需覆盖对应原句。演示还填 `protect=[左,上,右,下]`，在最终画布左上角为原点的 0–1 坐标系标注，素材需覆盖整拍。若同一教学步骤同时登记普通补镜和带保护区的操作镜头，优先保证完整操作。操作不可用时交复核。短于 1.5 秒的补镜提醒复看细节，完整的快速点击仍可保留。程序校验登记、时长与冲突，无法单靠文字证明画面相关，审片仍要核对新增细节。

`measures` 每项提供 `source_id, cue, label, metric, value, unit, period, population`，`value` 是不带单位的十进制字符串。`music` 只填 `source, rights`。`overrides` 仅供编辑，可指定 `recipe, captions, picture, card, motion, sound` 中的任意字段。不兼容的强制组合明确返回复核，不会悄悄换掉。关闭可选模块用 `camera`、`none` 或 `voice`。

## 选配和复刻

1. 工具核对源内容、权限和题材要求。只在有本期问句锚词、单个问号和明确通用引子的窄场景收紧问句，原始范围与采用范围同时记入记录。填写 `quote` 可锁定原范围。
2. 用原有 `plan_script(rough_cut_only=True)` 检查每种可用顺序。主题能否在首段落地优先。直接问答衔接困难时才考虑条件先行。再比较需复听的接话数、实证画面与图卡匹配情况。仍同等合适时，按最近三期同栏目、不同期号成功装配记录的开场、证据角色及呈现方式、收尾计重复分，最近一期权重最高，依次 3、2、1，最后按目录顺序。试编译只在批内模拟历史。重做同一期和复刻不挤占历史位置。实际签收另记。
3. 仅对选中剪序执行完整 `plan_script → execute_script → publish_episode → compile_episode → build_manifest`。保留原模板的构图检查与源字幕校验。短完整问句按原话处理，不硬套库存场景的四秒下限。二选一按主题超过 4 秒、判断锚句超过 10 秒或单镜短于 1.5 秒提示复看，均不自动删片。
4. 打开 `checks.listen`，优先连播每个 `at` 前后各一秒。`at` 是成片秒数，`left` 和 `right` 分别是两侧原片编号与源秒数。跨字幕警告只能定位到一拍时，列出两端供复听。再看 `checks.anchor_cues_s`、`joins`、`fast_captions` 与 `receipt_path`，在真机看主体、字幕、示范按钮和证据。`claim_s` 是被标为判断的原话开头，关键词时点是包含该词的字幕入点，二者都不等于听完或看懂。`success` 只说明请求的技术阶段完成，`review_required` 始终保留。批次中合法表单若缺事实，只阻止该期。结构错误先由 MCP 参数校验拒绝。
5. `work_root/production/series/job-*/lock.json` 记录配方版本、表单、进料、模块、候选、排除原因、历史、成片帧与源帧、脚本和输入的 SHA-256。源帧和成片帧均左闭右开。`script_path` 与 `script_table_path` 可编辑，手改前复制。`replay_series_episode(lock_path=..., dry_run=false)` 校验原件并用新名字写稿，不重选剪序。原件、脚本或版本变化应重新装配。复刻依赖本机字体、媒体和兼容运行时，不承诺不同机器的编码字节相同。
6. 任何一步都不会替用户发布或覆盖旧稿。编辑签收后仍用现有 `export_jianying_mp4`，再用 `review_export` 核验时长、重点帧、黑绿帧和音频。不要用 MP4 成功率代替首版直发率。历史和回执含本地原话与路径，留在本机。

同栏目默认用 `source_proxy=batch` 准备正向代理。在至少 8 个逻辑处理器且所有主画面为普通口播的机器上，最多同时处理两份不同源文件。同一文件内的多段、复杂画面、单源及较小机器走原串行路径。选配、写稿和回读保持原顺序。自由剪辑仍默认 `auto`。

## 命令行

在已配置此版本的 MCP 客户端按工具名调用即可。PowerShell 也可使用仓库现有的 stdio 客户端。示例的进料与表单需指向同一批实际素材，`$jy` 是 README 中的命令路径。

```powershell
$job = @{
    intake_path = (Resolve-Path -LiteralPath '.\本期\intake.json').Path
    form = Get-Content -LiteralPath '.\本期\form.json' -Raw -Encoding utf8 | ConvertFrom-Json
}
@{ jobs = @($job); dry_run = $true } | ConvertTo-Json -Depth 10 |
    & $jy call assemble_series_batch --args-file -
```

自动化调用可将参数写成 UTF-8 JSON 再用 `--args-file`。Windows PowerShell 如默认管道编码不保留中文，请优先传文件。试编译通过也可以直接复刻该次锁定脚本，避免新历史改变剪序。要让新草稿计入当期装配历史，用 `assemble_series_episode` 或 `assemble_series_batch` 正式写稿。
