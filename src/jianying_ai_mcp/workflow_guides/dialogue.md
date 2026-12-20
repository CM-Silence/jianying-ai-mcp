# 口播与访谈

收到明确的口播制作委托，优先调 `produce_talking_head(sources=[实拍目录], episode_title=用户原题)`。要成片加 `delivery="mp4"`，只试编译用 `delivery="trial"`。指定实拍目录、以实拍为主或只有实拍可提供时，省略 `source_scope` 和 `include_jianying`，继承本机目录许可。未登记默认只用自有素材。明确限制整片只能用自有素材、禁联网时才传 `provided_only`。单次授权剪映库可传 `workflow`。授权后由工具按原话动作搜剪映。按 `source_report` 和 `library_selections` 的 `used` 说明实际补镜、配乐、动作声和降级。用 `music_check` 核对成片配乐。遇到 `music_review_required` 保留成片并复听。按 `review_path` 和 `listen` 复核成片。生产 Agent 不改许可，不写脚本，不设计镜头。已出片就不要重复建稿或导出。

若需先审原话再建稿，用完整服务的 `analyze_media_batch(sources=[实拍目录], episode_title=用户原题, transcription="local")`，取材范围沿用上面的规则。不要把剪辑指令写入转写词表。先看返回的 `episode`。以下为分步操作。

**有本批候选时，先核对再按编号装配。** 对照 `candidate_facts` 和 `cue_sheet_path` 复核原话和时码。选择题看两边条件，编号教程看步骤顺序、总数和结果。确认无误后原样用 `candidate_form` 作 form。CLI 将 `episode.trial_args_path` 文件直接交给 `call assemble_series_episode --args-file`，通过后改用 `episode.draft_args_path` 文件建稿。工具按本批编号还原完整事实与子题，无需重抄、合并 topic 或拆分后一组问答。异文只提示复听，原字成立时直接保留。

需要成片时，将建稿回执的 `export_args` 原样交给 `export_jianying_mp4`。CLI 用 `--args-file` 依次传 `export_args_path` 给导出、`review_args_path` 给 `review_export`、`dialogue_args_paths` 中的每个文件给 `verify_audio_dialogue`。沿用同一配置。参数来自本次草稿回读，免抄对白和时码。若有 `review_notice`，按实际成片重新核对。

**只有缺候选或需要换段时才手选 facts。** 遇到复核按回执修正事实，不改草稿清单，不绕到 build_draft。

同栏目口播用 `assemble_series_episode` 或 `assemble_series_batch`。保留问题主体、结论限定和证据的原声范围，用首尾源字幕编号填表，缺项交复核。开发期才比较两版开场。生产期只装配选中的一个版本，核对 `checks`、原生草稿与复听结果。

每个 `topic` 对应正在回答的一个小问题。讲到第 7 条源字幕才换子题时，在包含该条的取段填 `subtopics=[7]`。多次录音互补时，按接话顺序沿用同一个 `topic`。先看 `topics` 的分镜，再按 `checks.listen` 连播同题切点，注意尾音、视线和手势。`aligned` 只表明构图接近。

按 `checks.scene_review.watch` 复看前后两句。分工跟到小结，条件跟到结果，单句细节尽量保留主讲。缺成对条件或可靠前景时不自动抠人。`explains` 和 `action_sounds` 由编辑登记。检查独立人物轨能否保住手势，动作撤下时声音也应消失。示意素材不具备举证作用。`longest_camera_only` 只作复看提示。

自由剪辑口播按四步制作。

1. 粗剪气口。先用 `plan_video_script(rough_cut_only=true)` 看每镜的原声字幕和源时码。复听重录、孤立犹豫词和长停顿，把无关内容的起止从选段中移出。一拍中间删句时拆成前后两段原片，连播确认句意、尾音和换题呼吸。
2. 给定剪保留的主讲画面做美颜。默认磨皮 0.20，可按镜头调整。
3. 配 BGM。用定剪对白试听，调整 `volume` 和 `duck_volume`，配乐跟随整条成片时长。
4. 加素材。按台词把实景、分屏、示意图和动作音效放在需要的位置。字幕用原片词句的实际入点。复核补画面期间仍能听清主讲。

已有 SRT 时，`analyze_video_source` 可用 `subtitle_path`、`detail="transcript"` 和 `transcription="none"` 查原话与时间。选段时可用原话的上下文核对说话人和条件，`verify_audio_dialogue` 可辅助核对混音内的关键句。

原声、反应镜头、补充画面和图卡可按叙事需要组合。只想用补充镜头的画面时可设 `volume=0`。`compile_video_timeline` 可将源字幕随裁切和变速映射到成片时间。

卖家案例口播可用 `get_video_workflow(profile="reference", detail="profile")` 查看聊天举证、前后对照、复盘三问的剪点、文字层和声音提示。
