# 视频制作与剪辑

按任务需要查阅相关章节。叙事、镜头、节奏和包装由用户要求与素材决定。

<!-- section: plan -->
## 1. 交付与素材规划

拼接已生成的 AI 视频时，直接调用 `produce_ai_video`，`clips` 按用户顺序传本地视频绝对路径。默认直切、保留原声，不转写或配音。只为明确的接缝加 `transitions`，如 `[{"after":1,"name":"叠化"}]`。要成片加 `delivery="mp4"`。草稿继续编辑要保留原片和 `transition_dir`。

只有用户要求另一版时，才用原参数再次建稿。独立口播自动轮换同组选段的兼容分镜、转场和题签。试编译不占轮次。需要照原版复刻时，保留 `lock_path` 并用完整服务的 `replay_series_episode`。

收到明确的口播制作委托，优先调 `produce_talking_head(sources=[实拍目录], episode_title=用户原题)`。要成片加 `delivery="mp4"`，只试编译用 `delivery="trial"`。指定实拍目录、以实拍为主或只有实拍可提供时，省略 `source_scope` 和 `include_jianying`，继承本机目录许可。未登记默认只用自有素材。明确限制整片只能用自有素材、禁联网时才传 `provided_only`。单次授权剪映库可传 `workflow`。授权后由工具按原话动作搜剪映。按 `source_report` 和 `library_selections` 的 `used` 说明实际补镜、配乐、动作声和降级。用 `music_check` 核对成片配乐。遇到 `music_review_required` 保留成片并复听。按 `review_path` 和 `listen` 复核成片。生产 Agent 不改许可，不写脚本，不设计镜头。已出片就不要重复建稿或导出。

若需先审原话再建稿，用完整服务的 `analyze_media_batch(sources=[实拍目录], episode_title=用户原题, transcription="local")`，取材范围沿用上面的规则。不要把剪辑指令写入转写词表。先看返回的 `episode`。以下为分步操作。

**有本批候选时，先核对再按编号装配。** 对照 `candidate_facts` 和 `cue_sheet_path` 复核原话和时码。选择题看两边条件，编号教程看步骤顺序、总数和结果。确认无误后原样用 `candidate_form` 作 form。CLI 将 `episode.trial_args_path` 文件直接交给 `call assemble_series_episode --args-file`，通过后改用 `episode.draft_args_path` 文件建稿。工具按本批编号还原完整事实与子题，无需重抄、合并 topic 或拆分后一组问答。异文只提示复听，原字成立时直接保留。

需要成片时，将建稿回执的 `export_args` 原样交给 `export_jianying_mp4`。CLI 用 `--args-file` 依次传 `export_args_path` 给导出、`review_args_path` 给 `review_export`、`dialogue_args_paths` 中的每个文件给 `verify_audio_dialogue`。沿用同一配置。参数来自本次草稿回读，免抄对白和时码。若有 `review_notice`，按实际成片重新核对。

**只有缺候选或需要换段时才手选 facts。** 遇到复核按回执修正事实，不改草稿清单，不绕到 build_draft。

选择题用 `decision`。从原话找出具体问句、可马上执行的判断、直接支持它的实例、另一种情况何时成立。把“取决于情况”继续追问到具体做法。只留回答原题所需的完整原话，侧题另存。不要按文件顺序各留一遍，避免独立保留列表中的第二、第三项。对照条件属于一组 evidence，每个条件出现时按源字幕编号标子题。

**同栏目口播**先按期序用 `assemble_series_batch`，单期用 `assemble_series_episode`。Agent 只从进料里选完整事实与源字幕编号。同一小问题跨录次沿用同一 `topic`，取段内转入子题用 `subtopics` 标明首条源字幕号。缺关键证据、演示或使用许可交复核。不要选特效、搜库、写 HTML 或每期制作两版开场。默认试编译，`dry_run=false` 新建草稿。保留 `lock_path`，按 `checks.listen` 复听同题接话，沿用原有审片与正式导出。

编辑在 `illustrations` 或 `illustration_catalog_path` 中用 `explains` 登记新信息，`action_sounds` 登记动作声。生产表单无需额外字段。分工跟到小结，条件跟到结果。缺成对条件或可靠前景时不自动抠人。按 `checks.scene_review.watch` 复看背景交接、手势、字幕和动作声。`longest_camera_only` 只供回看。下文的选型和编排适用于自由剪辑。

- 自由剪辑的口播先跑 `plan_video_script(rough_cut_only=true)` 粗剪气口和无用内容，复听重说、空等、句尾和问答。按定剪选段美颜，再给对白配 BGM，最后才把补画面、动效和字幕排到定剪时码。按镜头目的决定哪些停顿保留。
- 根据目标、受众、画幅、语言和已有素材安排内容。交付可包括可编辑草稿、MP4 和 SRT。实拍、录屏、照片、图卡、对白、音效和配乐都可放进时间线。
- 明确要求自由剪辑时先用 `plan_video_script` 生成带时码的口播与画面对照表。工具主动查本地剪映索引，带 `stock.query` 的分镜本地缺镜时自动查剪映网页。先核对候选，再用 `execute_video_script` 按同一脚本取材入轨。已有定剪选段可用 `plan_video_edit` 固定素材与字幕。
- 写简报、分镜、取材、设计或审片指令时，可用 `get_video_workflow(section="prompts")` 取相应模板。说明任务范围、依据和验收证据，再按用户要求的阶段交付。

<!-- section: sources -->
## 2. 素材分析与选段

用 `list_jianying_stock_videos` 列出剪映库存视频，从画面确认可用动作后用 `index_broll_shots` 保存时间码、描述和原素材标题。规划工具会按目标时长筛选并标记 `timing_fit`。直接检索给 6 秒场景找镜头时，也可按 `min_duration_ms=4800` 纳入可适度放慢的候选。三份参考草稿只用于学习分镜、字体和动画。

自动入轨时搜索 `availability="timeline_ready"`。能在本地解码的镜头也可用 OpenFilm 预览。仅能在剪映播放的缓存，先核对画面和时长，以 `editor_verified_ms` 入库。用 `bind_jianying_stock_selection(selection, shot_ids)` 绑定专用官方素材采集时间线中指向同一缓存的原生记录。绑定成功后状态为 `native_draft`，用剪映预览与导出。未取得可读取的记录时保留 `editor_only`。

- `analyze_media_batch` 盘点素材，提供带原片时间码的对白和少量画面。根据需求在 `asr_context` 写本期主题和易混词，例如“咖啡冲泡，涉及「研磨度」、「闷蒸」、「冷萃」”。单条转写和脚本的 `spec.asr_context` 沿用同一份语境。保留说话人实际讲出的词，疑难处结合前后句回听，经核对的字幕保留源时码。`get_media_batch_context` 按词或时间范围取证。
- `analyze_video_source` 可补取局部画面和字幕，`parse_media_info` 查媒体参数，`prepare_media_assets` 生成适合剪辑的本地副本。`save_video_observations` 可保存已经查阅的画面证据。
- 把 `analyze_media_batch` 返回的 `batch_id` 传给 `list_episode_takes` 或 `select_episode_take`，即可限定在本项目内按原话选段。后者返回源路径和入出点，可用 `avoid` 避开刚用过的素材。

<!-- section: edit -->
## 3. 时间线与草稿

卖家口播优先使用 `style_preset="seller_reference"`。先从本期上传素材选场景，缺镜再查剪映库存。需要登录时主动打开一次性授权页，用户登录并关窗后继续取材。`{"shot_id":"检索返回的 ID","at":23,"duration":6}` 在第 23–29 秒放补充镜头。加 `"layout":{"kind":"stacked","main":"bottom"}` 让素材占上栏并按画面比例自动定栏高，讲者保留下栏和原声。

- 通用定剪用 `plan_video_edit` 传片名与有序 `clips`。每镜提供 `source`，视频可填源时间 `start/end`，照片用 `hold_seconds`。需要正文透明分点时用 `plan_video_script`。

- `compile_video_timeline` 按帧安排镜头、叠层、声音和字幕。`shots[].transcript_srt_path` 会随源区间裁切及变速映射。工具返回清单路径，也可额外生成 OpenFilm 项目。
- 访谈可在 `shots[].layout.kind` 逐镜选 `full`（默认）、`stacked`（上下分屏）、`interview_box`（下方采访框）或 `rounded_face_box`（圆角人脸框）。分屏的 `top.source` 指定副画面，主镜头保留 `source` 和原声。圆角人脸框固定在下栏，需再给 `background_image` 静态底图。副画面默认 `fit="cover"` 裁切铺满，可用 `contain` 完整显示。
- `list_video_editing_modules(category="layout")` 可查构图模块。传入所选 `module_id` 可查看参数和示例。

### 分镜节拍编译

`compile_episode` 接收编辑级分镜，不是帧级时间线。工具负责渲染动效、按 fps 排帧、生成字幕、铺音效和配乐，返回剪映清单路径和节拍表。beat 有三种：

- `talk`：口播实拍，含 `source`、`start`、`end`，保留原声。
- `media`：其他画面，如 B-roll、录屏、产品图或 AI 生成视频。含 `source`，视频给 `start`/`end`（或 `seconds`），图片给 `seconds`。默认静音。
- `graphic` 是片尾总结的全屏 HTML，含 `recipe`、`data` 和 `seconds`。

**分镜构图。** `talk` 和 `media` 可加 `layout` 分屏：本拍画面占一栏，`layout.with` 占另一栏。

```json
{"kind": "talk", "source": "D:/素材/口播.mp4", "start": 12.0, "end": 21.6, "text": "……",
 "layout": {"kind": "stacked", "main": "bottom",
            "with": {"media": {"source": "D:/素材/装箱.mp4", "start": 4.0}}}}
```

- `kind` 可选 `stacked`（上下分屏）或 `interview_box`（下方描边框）。`main` 设主镜头在 `bottom`（默认）还是 `top`。`split` 是固定上栏占比（0.30–0.65）。上下分屏可省略或填 `"auto"` 来按场景宽高比分栏。
- `with.media` 放用户上传的场景，可设 `start`、`focus`，以及 `fit`（`cover` 裁切铺满、`contain` 完整显示）。缺合适镜头时用 `stock.query` 和 `stock.layout`。
- 白边人物、普通上下分屏和方框类构图之间至少隔两个其他分镜。`rounded_face_box` 上栏放动态场景，下栏用 `background_image` 静态底图和圆角人脸框。用 `portrait_review` 核对白边人物，用 `beauty_review` 核对剪映原生磨皮。[分镜示例](making-storyboard.md)

**结构规则（编译时检查）。**

- 用口播或画面转场衔接小节。小节标记只用于编排。
- 正文保持全屏实拍。1–2 项由多字幕承载，3–4 项可用 `point_overlay`，同片交替用多字幕分点。卡片期间保留普通对白字幕。用 `style` 匹配语义，默认无序号，明确有先后顺序才用 `steps`。可用 `marker="none"` 隐藏标记。每项写 `title`、镜内秒数 `at` 和可选 `detail`。`tone="auto"` 按抽帧选亮卡或暗卡。 [分点卡选型表](making-motion.md#实拍分点卡)
- 片尾全屏 HTML 总结作为 `kind="graphic"`、`role="summary"` 入轨，随草稿和成片交付。用户明确要求源文件时再交付独立 HTML。

**总结段配音卡。** 末镜已有收尾口播时，把收尾选段保留在 `beats` 的最后，再在 `spec` 添加 `ending`。工具把该镜画面替换成卡片，按原片时码排旁白和字幕。

```json
{"ending": {"recipe": "end", "data": {"brand": "小满", "slogan": "在家冲好一杯咖啡", "cta": "你喜欢哪种冲法？"},
            "voice": "last_talk"}}
```

自选其他原声片段时，可以直接写一拍 `kind="graphic"` 和 `role="summary"`。

```json
{"kind": "graphic", "recipe": "compare", "role": "summary",
 "voice": {"source": "D:/素材/口播.mp4", "start": 142.0, "end": 154.0, "text": "……"},
 "data": {"title": "最好的结构", "left": {...}, "right": {...}}}
```

工具从原素材裁出这段人声放到旁白轨，字幕按原声选段落字。卡片按旁白、分镜最短停留和末项动画预留展示时间。要点照常用 `items[].at` 对齐。正式发布后查 `summary_review` 的主画面段和旁白段，再抽帧核对结论、行动号召和字幕。

**转场。** `transitions` 默认 `auto`：画面类型变化（实拍 ↔ 卡片）和小节切换处自动加短转场，同机位口播之间保持硬切。可设 `all`（每个切点都过渡）或 `none`，单拍用 `transition: false` 关掉。剪映清单写入原生转场，OpenFilm 预览用同位置的可移植转场。

从上下分屏回到全屏时默认加约 0.3 秒的整画面回切转场，含同一口播内库存分屏结束的情形。回读 `split_return_transitions` 核对成片时点，音频保持连续。

编排先核对 `repeated_take_review`。同一原片的高度重叠区间需重选，通过 `repeat_reason` 标明经过确认的刻意回放。检查源入出点，连续使用同一文件的不同区间可照常剪辑。

**字幕。** 竖屏字号默认 11.5（`caption_size` 可调），白字黑描边粗体。按原声词句时码映射到剪后时间。先补 `caption_sync_calls`，对 `caption_sync_review` 标出的片段回听。按分句断行，保留完整词组，避免标点出现在行首。默认 `caption_punctuation="spaced"`，逗号、句号等停顿标点改为空格或去掉，保留问号、叹号、引号和书名号。`keep` 保留原标点，`strip` 连问号叹号一起去掉。`caption_max_chars` 设每条字数上限，竖屏默认 14。

- **字幕落位。** 依据成片和实际裁切后的人物栏位抽帧检查人脸。同一分镜的普通字幕共用落点，多字幕按组微调。有对白字幕的全屏片尾自动预留独立字幕区。在 `caption_safety.review` 指出的时段复看脸、嘴型、演示区和片尾总结文字。实拍显式指定 `caption.zone` 或 `y` 时由编排者核对该位置。
- **呈现方式。** 默认按原话语义决定。普通陈述自动单句，递进停顿或列举的各项依次淡入，前句保持固定。需要指定排法可选 `stack` 或 `blocks`。仅在用户明确禁用多字幕时填 `multi_captions=false`。
- **重点标黄。** `caption_keywords` 和拍上的 `highlights` 在字幕里标成暖黄。剪映草稿逐字着色，OpenFilm 预览同样显示。
- 返回结果里 `episode.beats[].caption_zone` 记录每拍的实际落位，发布前可快速核对。

**素材。** 带 90° 旋转标记的手机或摄影机素材（剪映会按横屏登记），全屏使用时自动只转码用到的区间，生成竖正副本（`source_proxy="auto"`，可设 `off`）。分屏栏位本身会烘焙旋转。

**声音。** 先按本期需要搜剪映的配乐和音效。网页获取成功的配乐写 `bgm.source`，音效写 `sound_cues[].source`。也可用 `audio_library:{draft_path,bgm_keyword}` 从独立音频采集稿选择。提示和转场使用各自的声音并轮换候选。默认配乐音量 32%，对白期约 23%。按实际响度回听，再调节 `volume`、`duck_volume`。

- `list_motion_recipes` 返回配方、角色（开场/转场/复述/强调/片尾）和字段，配色跟随 `style_preset`。
- `highlights` 标出的重点可在字幕入点轻响一次。`caption_sfx` 接受 `false` 或剪映音效的 `{draft_path,material_id}`。`list_sound_cues` 可查随附音效。
- 包装默认值见 `skills/jianying-ai-editor/references/packaging-rules.md`。`examples/episodes/packaged-talk-template.json` 是可直接改文案的骨架，场景栏高随素材调整。
- 返回结果中的 `warnings` 会提示副画面被大幅裁切、繁体规范字体导致标点偏高等问题，发布前处理。
- `select_episode_take` 按一句台词在转写缓存中挑出最匹配的素材和区间，可直接写进 beat。`avoid` 可避开刚用过的素材，制造景别变化。
- 已有分镜 JSON 可传 `compile_episode(spec_path=..., media_root=..., include_manifest=true)`，把 `manifest` 交给 `build_draft(dry_run=false)` 发布，然后用 `export_jianying_mp4` 原生导出。`openfilm_project=true` 可生成工程供定点预览。
- `build_draft` 可读清单路径，`dry_run=true` 校验结构。清单媒体源为绝对路径，时间为微秒整数或带单位字符串。带 `_ms` 的证据是毫秒，OpenFilm 和成片抽检工具的 `start`、`end` 用秒。
- 用 `list_video_style_presets` 的 `caption_font` 核对字幕用字。卖家经验口播选 `seller_reference`（烟波宋），未指定包装时用仓耳舒圆体 W02。`list_jianying_presets(category="font")` 提供静态资源标识，实际字形以剪映导出画面为准。`shots[].chapter` 仅记录剪点。

<!-- section: finish -->
## 4. 声音、画面与字幕

- `create_video_graphic` 可做图卡或透明人物条。`create_video_animation` 可做本机浏览器动效。草稿文字轨及字幕可继续编辑。
- `caption_theme="interview"` 可套用白字和黑描边。黑描边和黑阴影择一。`captions[].highlights` 可指定原文中的词语，只将匹配的词标为暖黄。
- 如需标注身份或当句重点，使用 `shots[].overlays[].role` 的 `person` 或 `emphasis`，用 `offset_frame` 和 `frames` 排期。
- `list_video_editing_modules` 可按 `category="caption"` 或 `category="callout"` 查字幕或文字标注模块。传入所选 `module_id` 可查看参数和示例。
- 直接用 `build_draft` 导入 SRT 时，`srt_imports[].highlights` 可传 `[{"cue": 1, "ranges": [[0, 2]]}]` 对第一条字幕的前两个字符着色。区间以清理后的字幕文本计数，从 0 开始，右端不含。
- 真人已有讲解保留原声，跳过配音。新增旁白默认剪映「解说小帅」，点名用 `voice`。用户要挑选才用 `list_narration_voices` 传 `membership` 展示名字及特点。普通或未知只列免费，Pro 同时列出两组。`synthesize_narration` 默认准备本地 SRT 与朗读清单。`awaiting_jianying_audio` 仍需接回实音，禁止用其他后端替代。录屏工作流已经返回朗读稿时不用再做一份。
- 配乐可用本期允许的本地文件、`create_music_bed` 或官方素材。`list_jianying_audio_assets` 列出独立音频采集草稿里的已选音乐与音效及本地可用状态，可将引用交给时间线的 `bgm`、`audio`。
- 时间线支持对白期间压低配乐和输出混音。`srt_imports` 可导入成片时间线的字幕，`mode="native"` 可写入剪映原生字幕任务。

<!-- section: review -->
## 5. 导出与验收

试编译的成功回执只确认结构可编译。逐条核对 warnings；对白差异对照本轮对应原片的 SRT，切点穿过对白时回听并调整选段后重跑。确需保留的提示记录镜号与依据。

核对末三镜 narrative_order，确认回顾、收束语和结束实拍的先后符合脚本。正式草稿 summary_review.status 应为 placed（有总结页时），逐页核对 segment_id 与 target_range_us。拿到 MP4 后用 review_export 抽首尾和中间帧，把每张卡的 review_at_s 传入 focus_times，同时覆盖最后 15 秒。必要时单独审查这 15 秒。查看图片并复听，记录 3–5 个关键切点和每张总结页。

| 成片区间 | 预期 | 实见 | 结论 |
| --- | --- | --- | --- |
| 按回顾页、收束页等实际时段逐行填写 | 写观众应看到的画面和听到的原话 | 写抽帧时码、可读文字及实听对白 | 通过、返修或待核验 |

- 剪映成片只用原生路径导出。配方可用 `deliver_video_edit`，已有草稿可用 `export_jianying_mp4`。成功后验收实际 MP4。返回 `manual_export_required` 时，直接向用户报告草稿名、绝对路径和原因，提示在剪映手动导出，然后结束导出。

- 根据工具的成功状态和草稿回读继续剪辑。`get_jianying_capabilities` 查本机配置。`build_draft` 用 `dry_run=false` 发布。`export_openfilm_draft` 用 `publish=true` 发布到剪映目录。`diagnose_jianying_draft` 可检查草稿结构和素材引用。
- 遇到导出后端兼容问题时，用 `probe_jianying_desktop` 检查 `headless_export.ready` 和 `desktop_export_ready`。
- `look_openfilm` 用于抽帧预览。独立动效和入轨素材可用 OpenFilm 渲染。
- `review_export` 可对实际 MP4 检查媒体信息、画面和响度。若 `alternating_segments` 非空，暂停播放与交付，按分区时码排查反复跳动，修正后重新导出检查。若 `audio.single_active_channel` 有值，说明只有一侧有明显信号。若 `audio.channel_review` 有值，保留两侧并复听人声位置。响度达标不能说明人声居中。`verify_audio_dialogue` 可复核关键原话。如需调整对白、配乐或音效，改时间线音量后由剪映重新导出。按实际检查说明结果与待确认项。
- 需要复刻上一版时，将第一次的 `review_path` 作为 `reference_review_path` 传给 `deliver_video_edit`。对照结果分别记录在 `same_decoded_video`、`same_decoded_audio` 和 `same_srt`。
- 考察叙事时，播一遍核对首镜是否交代主题、每个切点是否保留完整意思、要点出现时是否有对应画面。按时间码复听专名、数字和结论，再检查字幕有无遮挡。修改选段或文案后，存一份新配方作为下一版。
