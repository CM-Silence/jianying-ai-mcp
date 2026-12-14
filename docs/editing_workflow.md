# 剪映制作流程与维护入口

面向维护者。Agent 从 [`jianying-ai-editor`](../skills/jianying-ai-editor/SKILL.md) 进入。无技能目录的 MCP 客户端可用 `get_video_workflow()` 获取默认流程，`section="prompts"` 获取[可复用提示词](../src/jianying_ai_mcp/workflow_guides/prompts.md)。本页用于定位该改哪一层，以及改完如何复验。

## 同栏目口播

按[栏目装配指南](series_workflow.md)走 `assemble_series_batch` 或 `assemble_series_episode`。Agent 只选事实范围，栏目负责人维护进料、授权和人工覆盖。选配在 `series_recipes.py`，源段与轨道配置在 `series_assembly.py`，编排、回读检查和复刻在 `series.py`。仍经原有 `plan_script`、`execute_script` 和草稿编译器。两版开场对照只在研发期做，[验证记录](series_validation.md)列出适用范围。下表供自由剪辑及人工接手使用。

## 一次制作的交接

| 环节 | 做法与工具 | 完成证据 |
| --- | --- | --- |
| 明确任务 | 定受众、观点、画幅、目标时长、来源范围和交付阶段。参考稿按 `get_video_workflow(profile="reference", detail="profile")` 提取编排、字体和动画 | 本期简报；《不用操心10》《大单8》《复盘11》的使用范围是设计参考 |
| 1. 粗剪口播 | 读本期原话，用 `plan_video_script(rough_cut_only=true)` 复核废弃录次、无关内容、长等待及换话气口，改好原片选段 | `dialogue_cut_review.cleanup_candidates`、`boundaries`、`joins` 和定剪源时码 |
| 2. 美颜 | 只给保留的主讲设置 `beauty`，同一机位核对肤质一致 | 规划的 `speaker_beauty`、草稿的 `beauty_review` |
| 3. 配 BGM | 用定剪对白试听配乐，按讲话和留白调音量，随成片时长铺设 | `bgm` 的源、音量与对白压低，正式草稿的配乐轨 |
| 4. 加素材 | 优先查本期实拍，缺镜再查剪映。按新时码排场景、贴纸、GIF、字幕和音效，保存视听脚本 | `script_table_path`、实际预览和素材入轨时段 |
| 入轨 | 处理 `caption_sync_calls` 和素材选择，用 `execute_video_script` 生成新草稿。局部分镜可以直接用 `compile_episode` 验证 | 草稿名和路径、`episode.beats`、素材 `readback`、`caption_readback` |
| 校片 | 先读结构，再用 `look_openfilm` 核对时点与构图，回听原声及配乐。回到原拍修正后再查同一区间 | 对照过的时间点、画面或试听证据、具体修订字段 |
| 导出与交接 | 整片 MP4 用剪映原生 `export_jianying_mp4`，定剪配方可由 `deliver_video_edit` 调用原生导出。`manual_export_required` 时直接交还草稿 | `mp4_path` 和 `review_export` 结果，或草稿名、绝对路径、原因与手动导出提示 |

时间字段分三层。每拍 `start/end` 和 `caption.transcript_srt_path` 指向的字幕使用原片时码。`point_overlay.items[].at`、`caption.cues[].at`、`accents[].at`、`sound_cues[].at` 读镜内秒数。`broll[].at`、预览查询、成片质检读成片秒数。素材索引的 `start_ms/end_ms` 用原片毫秒，草稿轨道回读用微秒。例子见第 1 节 [剪辑与设计提示词](../src/jianying_ai_mcp/workflow_guides/prompts.md)。

## 行为与修改位置

可由 Agent 决定的选型先改对应提示词或制作指南。字段默认值、校验、位置计算和写轨行为在实现层修改。涉及新增字段时，编排、编译和回读要用同一约定，旧脚本省略该字段也要能重开。

| 想改什么 | 现行做法与入口字段 | 实现与复验 |
| --- | --- | --- |
| 叙事、镜头停留与参考复刻 | 原声带故事，表里每拍写画面用途。一个动作或意思通常留 5–8 秒。卖家风格的 `min_scene_seconds` 默认 4 秒，含回切。参考稿学习设计，本期重新选内容 | [`video_script.py`](../src/jianying_ai_mcp/video_script.py) 排脚本和材料， [`storyboard.py`](../src/jianying_ai_mcp/storyboard.py) 编译帧， [`production_styles.py`](../src/jianying_ai_mcp/production_styles.py) 管风格。看 [`test_seller_reference.py`](../tests/test_seller_reference.py) 和 [三稿时码](../src/jianying_ai_mcp/workflow_guides/reference.md) |
| 全屏补镜、上下分屏与羽化 | 栏目指定 `require_scene_split=true` 时，从 55 秒起检查相关实景分屏。先用 `layout.with.media`，缺镜用 `stock.query` 和 `stock.layout`。通常上景下人，保留主讲声，接缝 `feather=0.05` | [`video_script.py`](../src/jianying_ai_mcp/video_script.py) 检查分屏， [`episode_broll.py`](../src/jianying_ai_mcp/episode_broll.py) 排补镜， [`production_layouts.py`](../src/jianying_ai_mcp/production_layouts.py) 做栏位和接缝。验收首尾帧、主讲声和可读场景，见 [`test_video_script.py`](../tests/test_video_script.py) 与 [`test_episode_broll.py`](../tests/test_episode_broll.py) |
| 库存场景黑边与比例 | 入轨前裁掉稳定成对的内嵌黑边。上下分屏按有效宽高比自动决定场景栏高度，优先保留说话人的空间。固定比例时，场景按裁切重心铺满栏位 | [`stock_scene.py`](../src/jianying_ai_mcp/stock_scene.py) 检测内嵌边， [`production_layouts.py`](../src/jianying_ai_mcp/production_layouts.py) 计算栏位并输出副本。直接分屏查 `resolved_split_layouts`，索引入轨查 `readback[].resolved_split`。见 [`test_episode_broll.py`](../tests/test_episode_broll.py) |
| 场景素材时长与变速 | 素材偏长默认裁正常速度的源区间，略短时可自动放慢到不低于 0.8 倍。指定 `speed` 可保留想加速或放慢的动作。`duration` 始终是成片时长 | [`scene_timing.py`](../src/jianying_ai_mcp/scene_timing.py) 管时长适配， [`video_script.py`](../src/jianying_ai_mcp/video_script.py) 提示候选倍速， [`episode_broll.py`](../src/jianying_ai_mcp/episode_broll.py) 校验源区间。回读源时长、轨道时长和 `speed` 后试听主讲原声 |
| 素材搜索、登录、获取与入轨 | 网页查询按 `asset_type` 分类。视频、贴纸和 GIF 获取后核对预览，入索引并在 `selections` 传 `shot_id`。音频按 `sound_cues` 和 `bgm` 引用。用户明确限制整片来源时用 `provided_only` | [`stock_web.py`](../src/jianying_ai_mcp/stock_web.py) 和 [`stock_web.mjs`](../src/jianying_ai_mcp/stock_web.mjs) 管会话及获取， [`broll_library.py`](../src/jianying_ai_mcp/broll_library.py) 管索引， [`broll_placement.py`](../src/jianying_ai_mcp/broll_placement.py) 管发布回读。见 [`test_stock_web.py`](../tests/test_stock_web.py) 与 [`test_broll_library.py`](../tests/test_broll_library.py) |
| GIF、贴纸和黑底 | `accents` 指局部叠加的时间、画框和类型。检查实际运动和解码 Alpha。适合滤色的黑底亮效可明确指定 `blend="screen"` | [`overlay_media.py`](../src/jianying_ai_mcp/overlay_media.py) 判断合成， [`episode_broll.py`](../src/jianying_ai_mcp/episode_broll.py) 排入素材动效轨。抽检背景、手势、人脸和字幕。见 [`test_stock_web.py`](../tests/test_stock_web.py) 与 [`test_episode_broll.py`](../tests/test_episode_broll.py) |
| 原声与字幕同步 | `caption_sync_calls` 补转写后重新规划，`caption_sync_review` 指示须回听的地方。人工核对可给 `caption.transcript_srt_path`，映射到剪后帧 | [`video_local_asr.py`](../src/jianying_ai_mcp/video_local_asr.py) 取原声时码， [`caption_text.py`](../src/jianying_ai_mcp/caption_text.py) 断句， [`storyboard.py`](../src/jianying_ai_mcp/storyboard.py) 映射到时间线。核对源区间、剪点、实际字幕轨及导出对白。见 [`test_video_local_asr.py`](../tests/test_video_local_asr.py) 和 [`test_video_script.py`](../tests/test_video_script.py) |
| 字幕样式、位置和多字幕 | 文字与字体遵循预设，竖屏默认 11.5。深黑描边与深黑阴影择一。普通陈述用单句，有分句、递进或列举才逐项淡入。位置字号预排，横排约隔半字，放不下改纵排。用 `caption.avoid` 保留脸、手势或演示区 | [`caption_placement.py`](../src/jianying_ai_mcp/caption_placement.py)、[`caption_faces.py`](../src/jianying_ai_mcp/caption_faces.py) 落位， [`editing_modules/captions/contrast.py`](../src/jianying_ai_mcp/editing_modules/captions/contrast.py) 管对比效果， [`native_captions.py`](../src/jianying_ai_mcp/native_captions.py) 写草稿。见 [`test_native_captions.py`](../tests/test_native_captions.py) 和 [字幕制作指引](../src/jianying_ai_mcp/workflow_guides/making-captions.md) |
| 正文透明卡与片尾 HTML | 一两项用原声字幕，三到四项可用透明卡，默认按本镜抽帧选亮暗。正文保持全屏实拍。片尾 HTML 以 `graphic/summary` 入轨，随剪映草稿交付，可加 `voice` 保留原声 | [`point_overlay.py`](../src/jianying_ai_mcp/point_overlay.py) 管数量、明暗和排布， [`openfilm_av.mjs`](../src/jianying_ai_mcp/openfilm_av.mjs) 管卡型颜色和动画， [`motion_library.py`](../src/jianying_ai_mcp/motion_library.py) 管片尾配方。见 [分点卡选型表](../src/jianying_ai_mcp/workflow_guides/making-motion.md#实拍分点卡) |
| 回全屏与重复选段 | 上下分屏回全屏时给整画面约 0.3 秒转场，`split_return_transitions` 返回切点。同源挑片时检查 `repeated_take_review`，高度重叠的区间重选，有意回放注明 `repeat_reason` | [`production_layouts.py`](../src/jianying_ai_mcp/production_layouts.py) 算转场区间并生成入轨素材。 [`picture_pacing.py`](../src/jianying_ai_mcp/picture_pacing.py) 用原片路径和源区间查重复。见 [`test_video_script.py`](../tests/test_video_script.py) 与 [`test_episode_broll.py`](../tests/test_episode_broll.py) |
| 转场、音效、配乐 | 同机位保持口播连续，画面变化处才用有意义的转场。`sound_cues` 按用途分配提示音和转场音，不同事件听感有别。`bgm.volume/duck_volume` 按对白与音乐叠加后的实听调整 | [`sound_design.py`](../src/jianying_ai_mcp/sound_design.py) 选样排期， [`production.py`](../src/jianying_ai_mcp/production.py) 管配乐默认值与时间线， [`audio_production.py`](../src/jianying_ai_mcp/audio_production.py) 提供声音处理。核对音效回执和对白期间的音乐，见 [`test_audio_production.py`](../tests/test_audio_production.py) 与 [`test_native_audio.py`](../tests/test_native_audio.py) |
| 草稿读写、原生导出与验收 | 按草稿名和路径核对素材及轨道。`look_openfilm` 抽帧，`review_export` 检查已有成片，`verify_audio_dialogue` 回听关键句。原生导出失败时交还手动导出 | [`draft_ops.py`](../src/jianying_ai_mcp/draft_ops.py)、[`desktop_export.py`](../src/jianying_ai_mcp/desktop_export.py) 和 [`delivery.py`](../src/jianying_ai_mcp/delivery.py)。见 [`test_desktop_export.py`](../tests/test_desktop_export.py) 与 [`test_export_review.py`](../tests/test_export_review.py) |

## 遇到工具暂停时

| 返回结果 | 下一步 |
| --- | --- |
| `login_window_opened` / `authorization_required` | 已开专用窗就让用户登录并关窗。只返回授权要求时，调用 `authorize_jianying_web_stock` 开窗。随后按搜索或规划的 `retry_arguments` 续跑。明确要求无弹窗时保留登录阻塞 |
| `stock_split_required` | 在已有脚本安排一段适用场景，回到 `plan_video_script`。先从上传镜头选，缺镜再为该拍写库存查询 |
| `stock_selection_required` / `library_selection_required` | 看候选的实际内容、时长和可用状态，获取后入轨。核对后决定保留主画面或跳过素材时，填写相应的 `stock_skip_reasons` 或 `library_skip_reason` |
| `editor_only` / `not_timeline_ready` | 改用可解码候选，或用独立官方素材采集稿绑定可核实的原生素材。`native_draft` 用剪映验收 |
| `caption_layout_required` | 查 `caption_safety.review` 的成片时段，调整分句或排版，再回读字幕及脸部位置 |
| `manual_export_required` | 向用户交代草稿名、绝对路径、失败原因，提示在剪映内手动导出并结束导出步骤 |

## 扩展后的回归方法

1. **改提示词。** 用同一批素材对照两个版本。覆盖普通单句、语义列举、上传素材缺场景、已有授权和明确仅用提供素材。核对是否真的调用了对应工具，以及保留下来的脚本、预览和草稿轨道。
2. **改字段或样式。** 跑对应模块测试，验证省略新字段的旧脚本。用亮暗画面各预览一拍，检查前一项在后一项入场时是否保持原位、最终字号能否读清、碰到人脸是否回退到可行排法。
3. **改选材或时序。** 确认正式稿用了期望源区间、成片入点、轨道、静音或混合方式。只抽同一处的单帧时也要核对实际时间，音画同步须回听原声。
4. **改交付或运行环境。** 用隔离草稿库复验，使用已配置的后台引擎或桌面窗口导出并复查实际成片。见[测试与反馈清单](testing_guide.md)。
