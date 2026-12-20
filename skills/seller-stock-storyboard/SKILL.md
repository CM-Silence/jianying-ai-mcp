---
skillId: seller-stock-storyboard
name: 卖家口播的库存分镜剪辑
description: 为卖家案例口播匹配剪映库存实拍，在举证或讲流程时安排全屏或人物分屏。适用于客户故事、前后对照与复盘清单，保留口播原声，并复用参考片的字幕和动画设计。
metadata:
  category: workflow
  allowed-tools: MaterialRecall DraftEditing
---

# 卖家口播的库存分镜剪辑

收到明确的口播制作委托，优先调 `produce_talking_head(sources=[实拍目录], episode_title=用户原题)`。要成片加 `delivery="mp4"`，只试编译用 `delivery="trial"`。指定实拍目录、以实拍为主或只有实拍可提供时，省略 `source_scope` 和 `include_jianying`，继承本机目录许可。未登记默认只用自有素材。明确限制整片只能用自有素材、禁联网时才传 `provided_only`。单次授权剪映库可传 `workflow`。按 `source_report` 说明实际补镜、配乐、动作声和降级。按 `review_path` 和 `listen` 复核成片。生产 Agent 不改许可，不写脚本，不设计镜头。已出片就不要重复建稿或导出。

若需先审原话再建稿，用完整服务的 `analyze_media_batch(sources=[实拍目录], episode_title=用户原题, transcription="local")`，取材范围沿用上面的规则。不要把剪辑指令写入转写词表。先看返回的 `episode`。以下为分步操作。

**有本批候选时，先核对再按编号装配。** 对照 `candidate_facts` 和 `cue_sheet_path` 复核原话、两边条件和时码。确认无误后原样用 `candidate_form` 作 form。CLI 将 `episode.trial_args_path` 文件直接交给 `call assemble_series_episode --args-file`，通过后改用 `episode.draft_args_path` 文件建稿。工具按本批编号还原完整事实与子题，无需重抄、合并 topic 或拆分后一组问答。异文只提示复听，原字成立时直接保留。

需要成片时，将建稿回执的 `export_args` 原样交给 `export_jianying_mp4`。CLI 用 `--args-file` 依次传 `export_args_path` 给导出、`review_args_path` 给 `review_export`、`dialogue_args_paths` 中的每个文件给 `verify_audio_dialogue`。沿用同一配置。参数来自本次草稿回读，免抄对白和时码。若有 `review_notice`，按实际成片重新核对。

**只有缺候选或需要换段时才手选 facts。** 遇到复核按回执修正事实，不改草稿清单，不绕到 build_draft。

同栏目按配方装配时走 `assemble_series_episode` 或 `assemble_series_batch`。证据和关键操作须绑定源句。默认保留完整主讲，不自动抠人。编辑在 `illustrations` 或 `illustration_catalog_path` 中用 `explains` 标明新增信息，示意不能替代举证。按 `checks.scene_review.watch` 复看。缺少补镜就留主讲，缺关键演示就交复核。以下库存工作只用于明确需要自由选镜的任务。

输入为本期主讲、对应台词和目标剪辑草稿。交付一份可继续编辑的时间线，以及实际采用的素材、轨道、源选段和成片起止时间。

这是口播第四步的配画工作。用户明确要求自由剪辑时先用 `plan_video_script(rough_cut_only=true)` 理气口、删废弃录次和无用内容。锁定原声，完成主讲美颜和 BGM 后，按成片时码进入下面的库存分镜流程。已有定剪稿直接按其对白选镜。

先按成片时码写出视听脚本，每镜记录台词、画面目的、实拍或库存来源和构图。正文用 `point_overlay` 将透明 HTML 论点叠在全屏实拍上，整组避开人脸并按原话逐项淡入。全屏 HTML 只用于片尾总结。普通陈述保留单句。长句有自然分句、递进或列举时，每项整句淡入。预排最终字号和位置，横排留约半字宽，放不下改为纵排。

1. 通读本期选段的带时码台词，标出问题、举证、结果和其中的并列或排比。紧凑排比可随原声出多字幕；逐项解释且要对照前文时可长留透明卡。相邻的论点组优先换种呈现。读 [三稿设计笔记](references/style.md)，选与本期内容吻合的组织方式。新片的客户聊天、前后样张和实际结果须来自本期提供的凭证。
2. 场景先查本期上传视频。缺合适片段时按主体和动作搜剪映库存，例如“手持胶带机沿纸箱接缝封口”。使用 MCP 时在 `plan_video_script` 填 `stock.query`。需要登录就主动打开一次性授权页，用户登录并关窗后继续。使用剪映助手时可用 MaterialRecall。选镜时核对实际画面、源时长和出处。
3. 不按片长安排分屏。需要同时看到讲者和讲解对象时，上方放场景，按素材画面比例决定栏高，下方保留讲者和原声。查阅截图、运单或样张需显示关键字和边缘。需要看清动作细节时可改全屏实景。
4. 用 DraftEditing 将选段作为静音补充视频放在目标成片区间，保留主轨原声。以完整意思为一镜，常规构图留 5–8 秒，批量时默认检查 4 秒下限，也检查插镜前后的短回切。源片太短时延续讲者，或采用覆盖完整动作的其他候选。
5. 回读实际时间线。对照补充视频的素材身份、轨道、源片入点、成片起止、画面位置和音量；在入点、中点、出点检查人物脸部、字幕和素材中的关键信息。记录每个已放置镜头的结果。若只有候选、账户积分不足或获取失败，报告停在哪一步及已完成的部分。

按需检查场景视频、贴纸、GIF 动图、音效和 BGM。授权后按内容选材并写入正式草稿。定点提示、转场和配乐按各自用途选取。试听后核对音量，回读实际用到的素材、轨道和时码。现成凭证放在说到它的画面上，确保能读到具体信息。

## 能力模块

### seller-story

- 分类: `structure`
- 目标: 按原话组织客户故事、前后对照或方法清单。
- 详细规则: `references/style.md`

### stock-composition

- 分类: `editing`
- 目标: 将选中的实拍与主讲构成可读的全屏或分屏时间线。
- 详细规则: `references/placement.md`
