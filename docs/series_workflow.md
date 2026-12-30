# 同栏目口播装配 · 1.14

目标是尽快拿到一份可以按时间码审的首稿。主编先定栏目承诺、可用素材范围和权限。生产 Agent 核对原话，工具确定剪序和模块。每期只编译选中的版本。开场对照、视觉实验及规则更新留在开发期。

**已有清单的栏目升级时**，原生产表单照用。旧条目缺 `explains` 会自动略过。编辑只给能回答具体问题的画面补登记。新片默认保留完整人物，子题切换沿用原机位。复刻旧片用原锁，沿用当时确定的镜头。

[最小事实表](../examples/series/form.json) · [按主题选段](../examples/series/topic_form.json) · [进料示例](../examples/series/intake.json) · [编辑依据](series_research.md) · [开场对照](series_validation.md) · [口播与接话实验](series_speaker.md) · [动态分镜和示意素材](series_scenes.md) · [动效分类、禁配与图鉴](series_motion.md)

## 从实拍开始

同一题材通常只交一版。用户明确想换个剪法时，再用相同参数新建草稿。同一工作区的独立口播会依据同组选段最近三版的实际落轨，轮换合适的分镜、转场和题签。试编译不占轮次。要保留原版剪法，使用原 `lock_path` [按锁复刻](series_motion.md#保持多样性与复刻)。

收到明确的口播制作委托，调用 `produce_talking_head(sources=[实拍目录], episode_title=用户原题)`。默认新建可编辑草稿。用 `delivery="trial"` 只试编译，`delivery="mp4"` 会同时建稿、用剪映后台引擎导出、本机抽检及复核对白。后台引擎不可用时交还草稿和手动导出提示。精简服务保留原有 7 个生产与复核工具，另有 2 个[录屏工具](screen_workflow.md)和 1 个 [AI 视频拼接工具](../README.md#拼接已生成的-ai-视频)，均不依赖客户端能否载入 Skill。

在仓库根目录也能直接用 PowerShell 走同一个 MCP 调用。换成本期的目录和原题，沿用该运行时的目录许可。终端入口使用本机 stdio，默认超时 7200 秒，适合内置工具超时较短的客户端。

```powershell
.\runtime\python\Scripts\jianying-ai-mcp.exe produce 'D:/拍摄/本期' '通勤买车还是租车' --delivery mp4
```

命令行用 `--source-scope` 指定本次额外的来源要求。默认优先使用安装目录下的 `mcp-production.json`，没有时沿用标准配置。要明确工作区可加 `--config 本机配置路径`。同一次委托使用一种入口即可。

- 完整候选来自本批原话。先看 `status`、`source_report`、`draft_path` 和 `mp4_path`。按 `candidate_facts`、`review_path`、`listen` 和 `additional_focus_times` 看成片与复听。保留 `review_required` 待编辑签收。遇到 `review_incomplete` 时按本次实际 MP4 补审，遇到 `motion_review_required` 暂停交付。遇到 `music_review_required` 时，先看 `source_report.music_notice` 和 `music_check`，保留已生成的草稿与成片。
- 一键成片回执中的 `review_player_path` 是本机审片页。可按对白、动效、声音和画面定位、循环或慢放。它引用当前 MP4，需保留相对位置。页面缺失时仍可用 `review_path` 审片。完整成片的 `review_summary.completed` 记录已做检查，同一文件只补缺项。看 `source_report.motion` 的实际采用和撤下数量，`scene_review.motion` 与 `omitted_motion` 有动作时间和降级原因。遇到 `picture_review_required` 定位 `review_flags` 对应画面。遇到 `action_review_required` 看 `action_check.probes` 中 `match` 为空的时点并复听。近音异文保留原字，`listen_ms` 包含原字幕和二次识别的并集与气口。
- 缺完整候选时停在 `review_required`，按 `next_action` 核对原题、原声和缺失的证据。可用该批 `cue_sheet_path` 与 `intake_path` 接着填[事实表](#agent-每期只交这些)。不重编台词，不去别的项目借稿。

### 栏目目录与剪映素材

“只有实拍可提供”描述主讲片源。生产 Agent 省略 `source_scope` 和旧参数 `include_jianying`。所有实拍解析后须匹配同一已登记目录，嵌套目录优先匹配最具体的登记。未登记、跨登记或掺入其他路径，默认只用自有素材。整片要求仅限自有或禁联网时传 `provided_only`，即使栏目已授权也会关闭剪映补镜、音乐和音效。用户允许本次使用剪映库时可传 `workflow`。范围参数相互冲突时停止。

长期许可由栏目负责人一次设置，按需选用下面的命令。生产 Agent 不代改许可。所有客户端指向同一 `JIANYING_RUNTIME_HOME` 才能共享配置，实拍目录、题目和旧项目里都不读取许可。

```powershell
$jy = '.\runtime\python\Scripts\jianying-ai-mcp.exe'
& $jy episode-sources show
# 按需从官方库匹配，已授权的首次装配会把验证通过的文件缓存到工作目录的 stock_web
& $jy episode-sources allow 'D:/拍摄/栏目'
# 撤销默认许可时单独执行下行。已有草稿依赖的素材仍保留
# & $jy episode-sources forget 'D:/拍摄/栏目'
```

1.12 的旧离线包沿用原许可。`--pin-from` 仅用于已有的旧版 `episode_shelf`，新栏目不需要固定包。已固定的目录需要改为按本期搜库时，由负责人重新执行不带 `--pin-from` 的 `allow` 再进料。既有草稿仍能读取原依赖。装配时复查编号与文件摘要，缺项或文件变化不联网补齐，显式 `workflow` 也遵守固定包。混用固定包目录和其他来源时只用自有素材，回执会说明原因。已进料后撤销目录许可或更换固定包，需要重新进料。旧批次不会自动扩大取材范围。

`source_report` 分开记录生效许可、命中组、缺项和实际使用。核对 `illustrations`、`marks`、`action_sounds` 与 `music`。用 `scene_review.watch` 看每组的用途、起止时码和动作声，`splice_listen` 提醒复听跨录次接话。无图可用时保留主讲、字幕和适用的原话标记。同一句原话里的条件与结果分两页显示、两侧条件都明确时，可在换页后短暂保留条件。字幕读不完或已有重点画面就跳过。没有匹配的动作就不放动作声。

### 先审核原话再建稿

需要分步审批时，用完整服务的 `analyze_media_batch` 建立本期进料。已有编辑进料的栏目直接使用原清单。下面的示例沿用目录许可。

```json
{
  "sources": ["D:/拍摄/本期"],
  "transcription": "local",
  "episode_title": "通勤买车还是租车",
  "max_preview_frames": 0
}
```

- 读本次结果的 `episode`。就绪时，`cue_sheet_path` 给出本批原话、源片时码和首尾编号，`intake_path` 已经可直接装配。原题无法在原声中定位或缺关键事实时，保留复核原因。不要编造原话或自动改题。只盘点素材时省略 `episode_title` 和 `source_scope`。
- 独立口播默认只用原题辅助本机识别。另有已确认的品牌或术语时，在 `asr_context` 中用「」圈出。普通文字和剪辑要求不会送进识别器。实际使用的提示可在 `episode.local_asr_context` 回查。乱码和挤在极短片尾的多字残句保留原编号，标记复听，不进候选。
- 只在后续提问紧贴上句、首字时码异常长且中间有足够气口时，工具才会用本机识别器单独核对短段。复核不带原题和上文，全句、前两个词和第二个词的时码都要对得上。通过后，`episode.question_onsets` 与本批字幕记录原起点及复核后的起点，源文件保持不变。其余情况沿用原时码和正常接话检查。
- 按原题提取最直接的判断，保留完整前提、具体例子和另一种选择适用的条件。只说“看情况”时，继续在本批原声找可执行的判断。两次重录只选一次。相同小问题可跨文件，同一文件里也可以有多个小问题。
- 若 `cues.txt` 列出同音异文，先对照它标注的两次录制复听。核准后在该条事实中传 `verified_readings` 数组，内容为表末的异文编号。工具只会在本次编译副本中更换选段内的对应字，原始转写及时间不动。改动可从装配目录中的 `readings.json` 追溯。无法核准的保留原字并报复核。
- 进料阶段不搜库，按 `episode.source_policy` 确认范围。装配时按[原话、画面和声音的搭配规则](series_scenes.md#按本期动作匹配剪映素材)检索。编译前先检查实际文件、构图和时长，缺一侧时整组不用。无可靠人物层时保留实拍。示意镜头不能代替案例证据或实机操作。
- 试编译也可能访问剪映库并生成本地缓存。需要登录时跳过，工作流不弹窗。看 `source_report.library_selections` 的 `used`、`query`、`via` 和 `reason`，可用 `lock.json` 的 `stock.assets[].attempts` 追溯具体跳过原因。再看 `checks.scene_review` 核对实际呈现。声音跟随动作，主讲原声优先。明确只用自有素材时关闭剪映库。
- 此入口只授权本批次本机制作，自动跳过往期签名。使用空工作目录和全新会话可隔离其他项目。按需传 `dry_run=false` 生成新草稿，沿用原有导出和审片流程，发布权另核。回放用锁定文件，不会重新搜库。

### 从建稿到审片

用分步入口建稿、还没导出 MP4 时，通过原生字幕回读后按下表传递参数。一键成片已包括导出和本地复核。CLI 沿用同一份配置，每次把右栏指定的文件交给 `--args-file`。

| MCP 工具 | 参数文件 |
| --- | --- |
| `export_jianying_mp4` | 建稿回执的 `export_args_path`。也可直接传 `export_args`，保留 `series_job_id` |
| `review_export` | 导出回执的 `review_args_path`，含成片路径、动作和边缘抽检时点 |
| `verify_audio_dialogue` | 导出回执的 `dialogue_args_paths`，每个文件调用一次。本机按原句核对原生字幕，仅合并同一句的分页 |

分步导出会核对已计划的配乐和动作声。生成参数不会自行触发画面和对白检查，也不会发布。另看 `additional_focus_times` 中未覆盖的抽检时点。手动修改草稿后，内容指纹不同就不再使用此前的对白表。有 `review_notice` 或没有配套参数时，沿用草稿名导出和按实际成片路径审片的流程。匹配文字仅用于定位，听感、近音字和人物遮挡仍要单独核实。

### 独立验收

要检验一个全新 Agent 能否只靠工作流交片，由验收人提前准备环境。每次生产仍只做一版。

比较不同客户端时，用同一版本、同一实拍和原题、相同本机识别模型与目录许可。实时库的排序和可下载性可能变化，重新转写也可能选到另一条录次。检查同一版能否原样复刻时，保留 `lock.json` 和原工作区，走 `replay` 复用已验证的输入，不重新搜索。可分别传目录和乱序文件清单。对照 `source_report.edit_signature` 筛查剪辑决定是否变化，再查选段、字幕读回、实际画面和音轨。该值不校验视频文件字节，也不衡量成片质量。独立 MCP 进程复测与不同模型自主选工具的验收分开记录。

1. 固定模型、推理档位、用户原题、原片清单和允许的素材来源。新会话关闭记忆与上下文继承。只提供当前版工作流、工具入口、用户简报和空目录。不要提供参考片、待选台词、剪辑时码、旧稿、研发记录或上次的错误提示。
2. 为本次 MCP 进程分别指定全新的 `JIANYING_MCP_WORK_ROOT` 和 `JIANYING_DRAFT_ROOT`。配置与引擎由验收人准备，禁止访问其他工作区。共用软件和本机识别模型时，另查本次进料的转写缓存命中数。需要强隔离时由宿主限制文件和网络访问，目录配置本身不会限制进程权限。
3. Agent 独立从原片进料，按上面的步骤交片。中途遇阻保留失败回执，验收人不提示怎么选段。改动插件后重新开空会话。工程师拿失败表单复测的结果单列。
4. 记录版本、从进料到首个原生导出的用时、每次返修和人工干预。核查本批 `lock.json` 的 `recent` 为空，核对实际导出的片子与草稿、回执是否配套。按同一问题逐段比较首稿和修订稿，听完接缝和动作声，再核对双声道、字幕和人物遮挡。
5. 编辑签收后再记首版可发耗时、人工修改分钟和直发率。未签收就留空。同题多次试制不能充当连续多期样本。留存结果需另取真实发布数据。

### 审片有问题时怎么办

| 回执提示 | 先核对什么 | 工具与编辑的处理 |
| --- | --- | --- |
| `caption_phrasing_required` | `caption_recheck` 中的原片、源句首尾和画面文字 | 有真实词时码且两侧都读得完才换页。仍放不下，优先核对另一条完整录次。缺少合适原话时交编辑。 |
| 同一 `topic` 逆序或重复出现 | 回执指向的两条原话还在回答同一个小问题吗 | 换问题就分组，同题接话保持原顺序。问适用条件和回答应留在一组，不删前提。 |
| `checks.decision_windows` | 判断落在哪一句，条件后面有没有说怎么做 | `claim_s` 只是所选判断段的起点。空泛地说“看情况”仍会提示复核。 |
| `audio.single_active_channel` 或 `audio.channel_review` | 复听左右两侧，核实是单麦还是立体声混音 | 单麦空轨在装配时单独居中。双侧有有效内容时保留两侧。响度调整不能修正声像。 |

## Agent 每期只交这些

选段时要核对同一录次的前后句。遇到“只有提前签约……”这类前提、紧随其后的“但只限……”这类例外，工具会避开拆散它们的切点。两种情形里有一句停在“只需要……”等未说完的位置，也不会自动推荐。优先寻找完整录次，找不到就保留手选表单。此检查只能识别部分措辞，复核时仍需听上下文。

**已有本批候选。** 二选一候选要求问句明确、两次以上独立录制出现相同分工，且原声给出对照情形和适用条件。编号教程候选要求单次连续口播从原题与步骤总数起讲，依次说出 2–6 个完整步骤，最后明确交代结果。缺步骤、录次混杂、涉及需避让的屏幕操作时交回事实表。工具只在满足条件时列出 `candidate_facts`。它会列明原话、来源和时间，不会代替编辑确认含义。确认后直接提交 `episode.candidate_form` 中的 `content_type` 和 `candidate_id`，不用抄写各段编号。工具会按本批次、原题、字幕文字及源时码重新核验这个编号。核准的异文也可以通过 `form.verified_readings` 指定。留空就不改字。需要换段或加行动引导时改用下面的手选表单。

在 CLI 中，若 `$episode` 为本次盘点回执的 `episode` 对象，确认候选无须修订后可依次执行下列命令。将 `$config` 指向本次独立的 stdio 配置文件。

```powershell
& .\runtime\python\Scripts\python.exe -m jianying_ai_mcp call assemble_series_episode --config $config --args-file $episode.trial_args_path
# 核对试编译的原话、条件、画面、接话和权限，确认无误再建稿
& .\runtime\python\Scripts\python.exe -m jianying_ai_mcp call assemble_series_episode --config $config --args-file $episode.draft_args_path
```

**手选事实。** 没有适合的候选时，仍用原表单。两种提交方式只用一种。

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
- 缺项就留缺。不要代填授权、伪造话术或把舞美指令写进事实。`extra=forbid` 拒绝自由文案、HTML、样式、音轨和权限参数。工具从源字幕读取正文。校对文本仍可能误听，自动匹配无法证明口播陈述客观正确。
- 二选一题材按 `checks.decision_windows` 复看问题、判断、例子与条件。`action_cue_s` 标记条件里可能开始给出做法的一页。回看完整窗口，避免把前提和结论拆开。`claim_s` 只标记该段开口，无法证明观众已经拿到答案。若 `audio.channel_review` 提示声道电平差较大，需用耳机确认人声位置。
- 未兑现 `required_terms` 时，`recheck` 最多返回两段经授权原片的命中位置。用 `source_id`、`cue_numbers` 和源时间去复核上下文，不将命中字直接当作完整选段。命中可能横跨多条字幕，禁止跨重录口令拼接。没有合适的原话就停在复核。
- 单期调用 `assemble_series_episode`，传入本机绝对路径 `intake_path` 和上面的对象 `form`。连续期次用 `assemble_series_batch`，传 `jobs` 数组，每项只放 `intake_path` 和 `form`，`dry_run` 在数组外统一指定。没有两版开场步骤。已明确要可编辑草稿可直接用 `dry_run=false`。默认 `true` 会试编译、写本地规划与记录，可能生成缓存或图卡，不写草稿或历史。

## 先分清内容，再看录次

把每个小问题写成一个 `topic`，取 1–120 的整数。编号只用来分组，观众看不到。`subtopics` 记录一条取段内部各新子主题的首条源 SRT 序号，严格递增，满足 `first < 序号 ≤ last`。同一问题中并列举例可以保留在一起。无需给每句话编一个号。

[车队示例](../examples/series/topic_form.json)使用两份虚构的源字幕 a、b。以下是选中 `choice_first` 的结果。表中取段按配方排好的顺序从 1 编号。

| 内容分镜 | 正在回答的问题 | 源字幕 | 取段 | 表单标记 |
| --- | --- | --- | --- | --- |
| 1 | 车队买还是租 | a 第 1 条 | 1 | `topic=1` |
| 2 | 短期怎么选 | a 第 2 条 | 2 | `topic=2` |
| 3 | 按月租的好处 | a 第 3 条 | 3 | `topic=3` |
| 4 | 旺季加车、淡季减车 | a 第 4 条接 b 第 1 条 | 3、4 | 第 3 段 `subtopics=[4]`，第 4 段沿用 `topic=3` |
| 5 | 什么情况下考虑购买 | b 第 2–3 条 | 5 | `topic=4` |

- `topics[].topic` 是成片分镜号，`key` 保留原分组，`takes` 指向所用取段。这里会得到 `[[1],[2],[3],[3,4],[5]]`。同一素材内部按两句之间的停顿划分画面，原声连续。跨录次同题时接到上一个子主题，原声接点单独列入复听表。
- 连续的同题取段按接话顺序提交，内容应互补。配方不能逆序或把明确指定的同题取段穿插到别处。若两条都在讲同一句，先选完整且自然的一条。再次问起另一个条件时另起一组。
- 省略 `topic` 时仅按相邻的事实角色归组。这个兼容行为无法辨认同角色的两个不同话题。需要精确分镜时，给相连的取段都标号。分镜号、原片编号和草稿轨道上的片段数量可以各不相同。
- `script_table_path` 分列内容分镜、原片取段和接话。`join=continue` 时保留正在说的内容、构图节奏和语速。同一录次的相邻句间隔不超过 800 毫秒时，保留中间的原声气口。跨录次时按 `checks.listen` 检查姿态和声音。`same_topic_splice` 即使两边都安静也要看，`check_word_edge` 还要排查截字。

## 进料由栏目方维护

可选的 [`illustration_catalog_path` 示例](../examples/series/continuity.json)包括两组连续讲解、配色小窗和 `action_sounds`。同一栏目只需按实际素材和权限登记一次。编辑使用 `explains` 说明画面新增的信息。请保留音源的原始下载文件名和回执。没有登记就保留原画和已核准的声音。

最简可复用进料见 [intake.json](../examples/series/intake.json)。示例使用虚构库存题材、占位批次号和未确认许可，不能直接当成已获授权的任务。所有路径均为本地绝对路径。栏目名 `series` 跨期固定，`episode` 在同栏目内区分期次。`title` 也是默认封面文字，`subject` 应为标题和实拍中均有的具体对象。`required_terms` 可按角色约定本期必须兑现的词，一段原话必须同时包含该角色全部约定词。要回答“什么时候”时，把相应条件列为必需，避免只说利弊就结束。事实约束的来源是本期已知承诺或经核对的原话。

原片有两种互斥的填写方式。

1. 整批获得同等使用许可时，使用已有 `analyze_media_batch` 的 `batch_id`，由授权方确认 `batch_rights=cleared`。工具在本次工作目录重新导出该批次的源字幕，不改原目录下的校对文件。
2. 已有校对 SRT 或逐片授权时，去掉 `batch_id` 和 `batch_rights`。用 `export_media_batch_transcript` 返回的 `source_subtitles` 列表，换成对应校对文件并逐条确认 `rights`。条目结构为 `{"source_id":"S1","source":"F:/素材/片段.mp4","transcript_srt_path":"F:/校对/片段.srt","rights":"cleared"}`。不要把成片 SRT 当成源字幕。批次旁证存在时校验原片配对。无旁证的校对文件由提供方确认。

逐片进料可加 `word_timing_path`，指向同一原片的本地转写词时码 JSON。校对 SRT 用于取句，词时码用于核对入口和分行。来源和逐句覆盖要分别校验。缺词时码时不虚构逐字时间。`cleared` 表示本次用途得到许可。默认 `unknown`，另有 `denied`。本地预览许可不自动构成对外发布许可。进料是受信任的编辑配置，和 Agent 表单分开存放。字段校验不能代替文件权限隔离。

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
| 字幕 `focus / plain` | `focus` 先取最多两个核实的短关键词。连续讲解中两处平行时间条件可再突出对应原词。口播模式按人脸和字数保持同主题基线稳定，长句有词时码才分时翻页。同一取段内不跨子主题，短停顿最多续显原句 8 帧。`plain` 关闭强调 | 操作使用 `plain`。避让操作区、顶部 8% 和底部 14%。原生回读逐条对文字和起止帧，允许一帧取整。数量不符、重叠、换行风险或无安全空间必须复核 |
| 画面 `camera / proof / operation` | 默认主讲。`proof` 只在绑定的证据、结果或步骤源句覆盖全屏。`operation` 完整覆盖该拍，保留原声，必须有画布保护区 | 无新增信息、同一镜头重复、时长不足、无授权、未对准原话的可选补镜撤下。缺关键操作、保护区或操作许可就停，不用库存替代 |
| 图卡 `none / compare` | 仅两条独立证据或结果源句，选项不同，指标、单位、时间、总体相同，数字和各字段能逐一核对。已有独立判断或条件收尾才替换其画面，原声继续 | 无同口径数字、近似值、预测值、混入另一方或差额、多值歧义、读时不足、操作中、末拍有补镜或 CTA 时留原话与案例，不编数据 |
| 口播 `motion=speaker` | 四个二选一配方和完整编号教程默认支持。其他题材有匹配的已授权示意素材，或同一明确标注的主题跨录次且启用自动接话时也可用。使用 `focus`、无图卡和关键操作时默认开启。先确认脸部位置和安全空间。连续原声的子题沿用机位。人物上的短标题只用已核对的选项、原句或清单序号 | 无可靠人脸时保留原构图。读时、字体或空间不足就放弃提示。人物上的额外标题每次 24–78 帧、间隔至少 15 帧、全片合计至多 1/4。商品示例中的阅读提示只在示例画面上出现 |
| 示意画面 `illustration_policy=story` | `speaker` 逐页核对编辑清单中的 `explains`。分工随小结结束，两个条件各自讲完，单句细节留在主讲旁。按 `checks.scene_review.watch` 复看实际构图、前景和声音。详见[搭配与禁配](series_scenes.md#动作与禁配) | `visuals` 证据与操作、图卡、`picture=camera` 人工覆盖、`motion=still` 优先。缺说明或与画面不符就保留主讲。`scene_motion=simple` 可关闭成对构图。旧动效仅供显式指定 `legacy` 或按原锁复刻 |
| 动效 `still / pair_reveal` | `still` 保留普通剪法。只有 `compare` 搭配内置分栏揭示。最后一项约 1.36 秒后出现，预留约每秒 5 字的稳定阅读时间，卡片总长至多 30 秒 | 读时为栏目筛查假设。禁止单独加揭示动效或在关键操作上叠大字卡，不让 Agent 写 HTML |
| 接话 `splice=auto / cut` | 默认尝试对齐人脸和景别。全屏口播同题换录次，原速、双侧安静且离发声各至少 3 帧、无字幕跨接、构图对齐、姿态变化适中才尝试两帧轻叠化 | 其余保留直切，画面变化过大、声音不明或构图无法确认时标记复核。`cut` 禁用叠化，草稿也可直接删除「同题接话」轨 |
| 语速 `pace=original / adaptive` | 全屏 `speaker` 且所选原片均显式绑定词时码时自动评估。只对有逐句依据、读时充足的慢句微调，最高 1.10 倍，条件段最高 1.075 倍。成片时钟重算，源帧保留 | 同题接话、连续原声、气口偏紧、数字密集或词时码不足的取段保持原速。操作、实证补镜和图卡禁用微调。示意镜头在语速确定后按新时钟匹配。`original` 保留全片原速 |
| 对白 `dialogue=auto / original` | 可用 FFmpeg 时检查左右声道。确认一个声道几乎无声、另一侧有明确有效信号才把有效麦克风独立居中。连续主讲换景别可共用一段原声 | 普通立体声保留双侧。无法判断时不选边，复听人声。`original` 关闭自动声道处理 |
| 声音 `voice / ducked` | 授权搜库的普通口播满 15 秒时独立匹配可覆盖全片的配乐。手工登记的 `music` 优先。配乐按本片对白测量设置增益，见[配乐与复听](series_scenes.md#配乐与复听)。可选原话短音 `accent` 与[动作声](series_scenes.md#让动作带声音)冲突时优先动作 | 操作不用配乐和短音。音源不可读、缺许可或回执不符时撤下对应声音。强制 `sound=voice` 仅用原声。实际音量和尾音仍须复听 |

`visuals` 每项由素材登记方提供 `source, source_id, cue, anchor, adds, rights`，可带 `start_ms, end_ms`。`source` 是本地视频，`source_id, cue` 指向主讲原句，`anchor` 必须出现在那一句。`adds` 写画面中确实多出的可见信息。一般补镜需覆盖对应原句。演示还填 `protect=[左,上,右,下]`，在最终画布左上角为原点的 0–1 坐标系标注，素材需覆盖整拍。若同一教学步骤同时登记普通补镜和带保护区的操作镜头，优先保证完整操作。操作不可用时交复核。短于 1.5 秒的补镜提醒复看细节，完整的快速点击仍可保留。程序校验登记、时长与冲突，无法单靠文字证明画面相关，审片仍要核对新增细节。

`measures` 每项提供 `source_id, cue, label, metric, value, unit, period, population`，`value` 是不带单位的十进制字符串。`music` 提供 `source, rights`。限定剪映素材库时同时提供 `resource_key`，使用插件下载缓存及对应候选回执。`accent` 必须提供三项，支持 0.1–2 秒的 16 位单声道或双声道 WAV。回执只核对来源，授权由栏目方另行确认。

编辑可以在进料的 `overrides` 写 `recipe, captions, picture, card, motion, scene_motion, pace, splice, sound, dialogue`。不兼容的强制组合返回复核。比较直切时仅设置 `{"overrides":{"splice":"cut"}}`，其他字段保持一致。`speaker_review.splices[].status=aligned` 只表示检测到的位置和大小接近。实际用什么过渡看 `treatment`，`soft_cut` 对应两帧无声画面，`cut` 对应直切。核对 `speaker_review.readback` 中的草稿回读数量，按 `review`、`checks.listen` 和 `checks.scene_review.watch` 看实片。`longest_camera_only` 标识最长的纯口播段，只供复看。

## 选配和复刻

1. 工具核对源内容、权限和题材要求。只在有明确依据时收紧问句的通用引子、重复的主语介绍，或在单独取用一条理由时去掉可独立分离的孤立序号。后者还需词时码和安静的切点。原始范围与采用范围保留在本机。填写 `quote` 可锁定原话。
2. 用原有 `plan_script(rough_cut_only=True)` 检查每种可用顺序。主题能否在首段落地优先。直接问答衔接困难时才考虑条件先行。再比较需复听的接话数、实证画面与图卡匹配情况。仍同等合适时，按最近三期同栏目、不同期号成功装配记录的开场、证据角色及呈现方式、收尾计重复分，最近一期权重最高，依次 3、2、1，最后按目录顺序。试编译只在批内模拟历史。重做同一期和复刻不挤占历史位置。实际签收另记。
3. 仅对选中剪序执行完整 `plan_script → execute_script → publish_episode → compile_episode → build_manifest`。保留原模板的构图检查与源字幕校验。短完整问句按原话处理，不硬套库存场景的四秒下限。二选一按主题超过 4 秒、判断锚句超过 10 秒或单镜短于 1.5 秒提示复看，均不自动删片。
4. 打开 `checks.listen`，优先连播每个 `at` 前后各一秒。`at` 是成片秒数，`left` 和 `right` 分别是两侧原片编号与源秒数。跨字幕警告只能定位到一拍时，列出两端供复听。再看 `checks.anchor_cues_s`、`joins`、`fast_captions` 与 `receipt_path`，在真机看主体、字幕、示范按钮和证据。`claim_s` 是被标为判断的原话开头，关键词时点是包含该词的字幕入点，二者都不等于听完或看懂。`success` 只说明请求的技术阶段完成，`review_required` 始终保留。批次中合法表单若缺事实，只阻止该期。结构错误先由 MCP 参数校验拒绝。
5. `work_root/production/series/job-*/lock.json` 记录配方版本、表单、进料、模块、候选、排除原因、历史、成片帧与源帧、脚本和输入的 SHA-256。源帧和成片帧均左闭右开。`script_path` 与 `script_table_path` 可编辑，手改前复制。`replay_series_episode(lock_path=..., dry_run=false)` 支持当前 1.14 和已发布的 1.0 至 1.13 锁格式，校验原件并用新名字写稿，不重选剪序。共用清单在装配时写入快照。带 `scene_state` 的锁还检查实际构图、人物区间、动作声、取色位置与降级结果。1.14 另存 `motion_direction` 的选配依据与 `motion_state` 的实际落轨。复刻不重新抽取动作。不符时返回 `scene_replay_review`。原件、脚本变化或版本不兼容时重新装配。复刻依赖本机字体、媒体和兼容运行时，不承诺不同机器的编码字节相同。
6. 任何一步都不会替用户发布或覆盖旧稿。编辑签收后仍用现有 `export_jianying_mp4`，分步导出后再用 `review_export` 核验时长、重点帧、黑绿帧和音频。若 `alternating_segments` 非空，先暂停播放和交付，按时码排查跳动。不要用 MP4 成功率代替首版直发率。历史和回执含本地原话与路径，留在本机。

同栏目默认用 `source_proxy=batch` 准备正向代理。在至少 8 个逻辑处理器且所有主画面为普通口播的机器上，最多同时处理两份不同源文件。同一文件内的多段、复杂画面、单源及较小机器走原串行路径。旧白边人物模式在至少 16 个逻辑处理器、至少 9 帧时可并行估计两帧的轮廓。完整主讲模式始终按源片顺序推理，仅对相邻帧的运动估计和边缘处理使用最多 4 个工作线程。人物缓存按原文件摘要、时段、模型和算法版本区分。自由剪辑仍默认 `auto`。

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

自动化调用可将参数写成 UTF-8 JSON 再用 `--args-file`。Windows PowerShell 如默认管道编码不保留中文，请优先传文件。试编译通过也可以直接复刻该次锁定脚本，避免新历史改变剪序。要让新草稿计入当期装配历史，用 `assemble_series_episode` 或 `assemble_series_batch` 正式写稿。若装配使用自定义 `--config`，导出仍用同一份配置。找不到草稿时先核对报错中的草稿库和装配返回的 `draft_path`。
