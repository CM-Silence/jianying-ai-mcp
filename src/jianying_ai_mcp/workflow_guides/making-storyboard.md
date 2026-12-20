# 分镜制作指引

收到明确的口播制作委托，优先调 `produce_talking_head(sources=[实拍目录], episode_title=用户原题)`。要成片加 `delivery="mp4"`，只试编译用 `delivery="trial"`。指定实拍目录、以实拍为主或只有实拍可提供时，省略 `source_scope` 和 `include_jianying`，继承本机目录许可。未登记默认只用自有素材。明确限制整片只能用自有素材、禁联网时才传 `provided_only`。单次授权剪映库可传 `workflow`。授权后由工具按原话动作搜剪映。按 `source_report` 和 `library_selections` 的 `used` 说明实际补镜、配乐、动作声和降级。用 `music_check` 核对成片配乐。遇到 `music_review_required` 保留成片并复听。按 `review_path` 和 `listen` 复核成片。生产 Agent 不改许可，不写脚本，不设计镜头。已出片就不要重复建稿或导出。

若需先审原话再建稿，用完整服务的 `analyze_media_batch(sources=[实拍目录], episode_title=用户原题, transcription="local")`，取材范围沿用上面的规则。不要把剪辑指令写入转写词表。先看返回的 `episode`。以下为分步操作。

**有本批候选时，先核对再按编号装配。** 对照 `candidate_facts` 和 `cue_sheet_path` 复核原话和时码。选择题看两边条件，编号教程看步骤顺序、总数和结果。确认无误后原样用 `candidate_form` 作 form。CLI 将 `episode.trial_args_path` 文件直接交给 `call assemble_series_episode --args-file`，通过后改用 `episode.draft_args_path` 文件建稿。工具按本批编号还原完整事实与子题，无需重抄、合并 topic 或拆分后一组问答。异文只提示复听，原字成立时直接保留。

需要成片时，将建稿回执的 `export_args` 原样交给 `export_jianying_mp4`。CLI 用 `--args-file` 依次传 `export_args_path` 给导出、`review_args_path` 给 `review_export`、`dialogue_args_paths` 中的每个文件给 `verify_audio_dialogue`。沿用同一配置。参数来自本次草稿回读，免抄对白和时码。若有 `review_notice`，按实际成片重新核对。

**只有缺候选或需要换段时才手选 facts。** 遇到复核按回执修正事实，不改草稿清单，不绕到 build_draft。

先写出观众此刻想弄清的小问题，再按话题或子话题划分内容分镜。一条录音中途换问题，可以只换景别，保留连续原声。多条录音共同答一个问题，换素材时延续原构图和字幕位置，检查视线、姿态与气口。接点不另起标题、推镜或提示音。只在补画面能提供新细节时才切走主讲。同栏目口播用 `assemble_series_episode` 的 `topic`、`subtopics` 表达这两种关系，按 `checks.listen` 的双侧时码复看。

栏目编辑在 `illustrations` 或共用的 `illustration_catalog_path` 中用 `explains` 说明可见的新信息，另可登记 `action_sounds`。分工跟到小结，条件跟到结果。单句细节可以留在主讲旁边。缺成对条件或可靠前景时不自动抠人。按 `checks.scene_review.watch` 的 `reason` 核对原话与画面，`change_s`、`context_s`、`presenter_s`、`sounds` 给出复看位置。

在 `dialogue_cut_review.joins` 中核对上一句的收尾、下一句的开口和画面何时切换。遇到 `dialogue_pause_required`，复听建议的源时码，留住人物的尾音和自然呼吸。在修改后的时间线上重新对齐配画、音效和字幕。核对转折时从上一句开始播放，一直听到下一句。

beat 类型、分屏参数、配方字段和固定的包装取值，见 `skills/jianying-ai-editor/references/packaging-rules.md`。
本页讲怎么决定每一拍剪什么、为什么在这里切。选补充镜头时写清要让观众看见的动作，例如“设计师正在修改主图”。只找到同一讲者在同一场景说话时保留主画面，或用图卡说明观点。把正式片采用的选段记入对应分镜，单独测试草稿的入轨回执只用于验证工具。

## 先交付可以直接执行的脚本

新口播先用 `plan_video_script(rough_cut_only=true)` 检查气口、重录与无用铺垫。定剪后确定主讲美颜并配 BGM，再按这条对白时间线设计补画面和动效。

口播先通读本期完整转写，再编排各组。需要跟着语气读的并列短句可用多字幕。讲者会花十几秒逐项解释、观众需要回看前项时，可在同一镜内保留整组透明卡。用每项的 `at` 对准第一次提及的原声，默认留到镜尾，`point_overlay.until` 可指定话题转折的镜内秒数。相邻论点组优先换一种表现。普通长句换行不占一次分点编排。脚本中的 `point_editing` 是给剪辑者的建议，实际采用看上下文。

只有编辑明确指定 `portrait_focus` 才做白边人物。查看 `portrait_temporal_review` 中的 `worst_program_s` 和 `edge_watch`。`loss.program_s` 标局部退缩，`reversal.since_s` 至 `program_s` 标快速反向变化。以上都是成片时间，已经处理变速。播放整段看发际线、衣袖和手指。峰值也可能来自真实手势，长期缺边可能没有峰值。看见闪动时保留完整原画。

按口播所讲的实例，选择能覆盖整拍的用户实拍或剪映库存场景。白边人物、普通上下分屏、独立场景画窗、方框和圆角人脸框都算同类构图，两次之间至少隔两段其他构图，例如全屏口播和有独立内容的全屏实拍。编译按实际显现的分镜检查，连续同种构图按一个间隔计数，换录次或切分字幕仍视作同一段全屏口播。用 `composition_review.runs` 对照成片区间。脚本和草稿回执的 `portrait_review` 会标出白边人物镜号。逐拍写 `portrait_focus` 可手选，写 `false` 可保留普通构图。

口播片中的独立无对白素材可以作为叙事留白，但不计入两处分屏的间隔。回执的 `excluded_runs` 给出镜号和成片时段。需要展示样品、操作或数据时，从原片字幕选对应的一句话，用 `broll` 的 `at`、`duration` 和 `layout.kind="full"` 把画面铺在原有 `talk` 上。回读该区间内的字幕并核对成片原声。

上栏场景动画、下栏静态底图和圆角人脸框用 `rounded_face_box`。镜头的 `source` 是主讲视频并保留原声，`layout.with.media.source` 是上方场景动画视频，`layout.background_image` 是静态底图。也可在 `layout.with.graphic` 填动画配方和数据。字幕放在上下画面之间的留白处。回执中的 `speaker_box` 和 `face_framing` 分别给出框位置与取景方式，可用 `layout.focus` 手动对齐人脸。

《不用操心10》的三个镜头预设通过主讲拍的 `scene_preset` 选择。`story_push` 从 1.04 倍缓推到 1.20 倍，`pivot_circle` 在镜头开头短暂圈选主体。展示真实消息可用 `message_window`，提供 `layout.with.media` 或 `stock.query`。默认画窗放在下部，保留完整主讲，自动字幕避让画窗。手动指定字幕位置时要检查遮挡。圈选可用 `circle_mask.center` 对准主体。

主讲拍默认挂剪映原生「磨皮」，沿用参考稿强度 0.20。全片或单拍可写 `beauty: false` 或 0–1 强度。发布时查看 `beauty_review` 中的轨道和强度。若为 `resource_missing`，在剪映美颜中使用一次磨皮以缓存官方资源，再重新生成。

- **独立画窗**　用 `"scene_preset":"message_window","layout":{"with":{"media":{"source":"D:/素材/工作室.mp4","start":2}}}`。手设 `layout.rect` 时四项依次为左、上、宽、高占画布的比例。
- **上下分屏**　用 `"layout":{"kind":"stacked","main":"bottom","with":{"media":{"source":"D:/素材/工作室.mp4"}}}`。上栏展示动作，下栏保留原实拍。

只有缺少能说明问题的场景时才检索，例如 `"scene_preset":"message_window","stock":{"query":"设计师在工位比对两张打样图"}`。检查预览能否看清两张图的差别，只看到有人办公就跳过。

**手动白边参数**　明确要求时才填写 `"portrait_focus":{"x":0.34,"height":0.60,"y":1.015}`。

`framing` 默认 `upper_body`。工具按人脸估计头顶至腰部的范围，侧身未检出人脸时按轮廓取上段，镜内保持同一构图。原片只拍到胸口时就沿用这段可见范围。`height` 控制上半身的目标高度占比（默认 0.64），`x` 控制脸部的水平中心（默认 0.50），`y` 控制裁切下沿（默认 1.0，贴底）。例如 `y=1.02` 让腰线落在画布下方。独立画窗可将讲者缩小靠左，上下分屏可稍放大居中。需要保留完整轮廓时写 `"framing":"full"`。

白边 `outline` 默认取画布短边的 1.8%，在 1080 像素宽的竖屏上约 19 像素。白边外缘保留窄幅抗锯齿；`blur` 只控制底图虚化，默认 0.035。抽看伸手或转身的帧，核对发顶、手指、画窗要点和字幕。草稿里的「白边人物」轨可以单独移动和缩放。

栏目指定 `require_scene_split=true` 时，55 秒及以上的口播至少规划一处相关场景的上下分屏，上栏放场景，下栏保留主讲和原声，连续约 5–8 秒。先查看本期上传视频及画面描述，合适就写 `layout.with.media={source,start}`，用 `stock_split_review` 查看是否已选场景。上传素材缺镜再写 `stock.query`，按可见主体和动作搜索剪映素材库。用户明确限定整片只用上传素材、且上传素材中也缺场景时，说明缺口并保留实拍。

正文列论点时保持全屏实拍。一两项由多字幕承载，三到四项也可用 `point_overlay`。片内交替使用卡片和多字幕分点，同一种卡片动画只用一次。并列项用无序号卡，步骤有先后关系才编号。卡片出现时保留普通对白字幕。`items` 每项写镜内秒数 `at`、短标题 `title` 和可选 `detail`。`tone="auto"` 按本镜抽帧选亮卡或暗卡。各卡入场后保持位置。 [分点卡选型表](making-motion.md#实拍分点卡)

栏目要求两页片尾 HTML 时，使用 `require_summary=true`。第一页用 `ending.recap={recipe:"list",data:{title:"全片回顾",items:[...]}}`，从全片提炼 2–4 条简短要点。也可按内容用 `compare`、`steps` 或 `checklist`。第二页用 `ending={recap,recipe:"end",data:{brand,slogan,cta},voice:"last_talk"}`，结论和行动号召沿用已确认内容。末镜原声和字幕只在收束页出现。回顾页可随 BGM 播放，也可用独立 `voice` 选段。手写时两页均用 `kind="graphic"` 和 `role="summary"`。无片尾卡时可直接实拍收尾。交付前核对 `summary_review.status="placed"` 及两页实际在轨顺序、停留时间和字幕留白。分屏回全屏默认加短转场，重复选段需换其他原片区间。

上下分屏默认使用约占画布高度 `5%` 的重叠带，带内两幅实拍渐变融合。需要微调时在 `layout` 或 `stock.layout` 填 `feather`。例如 `0.03` 让过渡更窄，`0` 使用硬边。

可解码的剪映库存场景在入轨前检查源选段，裁掉稳定成对的内嵌黑边。上下分屏省略 `split` 或填写 `"auto"` 时，按有效画面比例定场景栏高度，同时给讲者留出空间。场景铺满自己的栏位，比例差异较大时按裁切重心取景。需要固定构图时可写数字 `split`，并预览实际裁切。原生缓存按已登记的尺寸分栏，由剪映预览复核边缘与构图。

按动作选择源入出点。镜头偏长时，先用 `source_start` 和成片 `duration` 在原速下截取所需动作。若想完整展示较长动作，可加 `speed` 适度加快。镜头略短时，可用 `suggested_speed` 放慢查看。默认自动放慢的下限是 0.8 倍。5 秒素材配 6 秒分镜约为 0.83 倍。短得更多时，按能看清的动作缩短分屏或换镜。`stock.speed`、`broll[].speed` 和 `layout.with.media.speed` 均用于补充画面，主讲原声保持成片原时码。入轨后回读源时长、成片时长和倍速，预览动作连贯性。

按脚本需要用 `library_review` 检查场景、贴纸、GIF 动图、音效和 BGM。可以在 `library_queries` 给贴纸、动图、音效和配乐分别写本期关键词。确认用途、预览和许可后再入轨。用户明确要求整片素材都来自给定目录时设 `auxiliary_sources="provided_only"`。

规划工具按场景时长和画面意图查剪映素材索引，再查剪映网页。从索引命中但本地文件已清理的素材可用 `get_jianying_web_stock` 按保存的云端定位重新获取。需要登录时打开一次性专用页，请用户登录、关窗，按 `retry_arguments` 重试。逐一核对标题、预览和 `acquisition`，从 `official_download` 或能在编辑器导出的真实场景中选材。收藏和推荐供另行浏览。核对后仍缺场景时标出缺口，保留主讲或另选上传视频。每条库存实景只放一处分屏，涂鸦和模板背景属于装饰素材。

获取视频、贴纸、GIF、音效或配乐时，用 `use_case` 记录选用的场景。已看过预览或试听时，用 `description` 写实际内容，比如「快递箱从扫码枪下滑过」或「单次清脆确认音」。只有目录文字时由工具记录该文字和来源。用 `collection="indexed"` 按场景复查历史素材。重新获取时收到 `cloud_lookup` 就搜索官方目录并核对资源编号或封面标识。

口播已讲清故事时，也可加短警示或确认类局部动效。读 `motion_suggestion` 或用 `search_jianying_web_stock(query="箭头",asset_type="sticker")` 搜索。获取时优先选择 MOV，按解码后的 Alpha 判断是否能直接叠加。经预览适合滤色的黑底亮效，可明确设置 `blend="screen"`。彩底或需要保留深色细节的图案选择真实透明素材。叠加时保持原镜头和原声，在人脸、手势和字幕之外留出位置。

在口播镜头上填 `"accents":[{"query":"手绘箭头","asset_type":"gif","at":2,"duration":1.5,"rect":[0.66,0.08,0.26,0.20]}]`。`asset_type` 可用 `sticker` 或 `gif`。`blend` 默认 `alpha`，GIF 还要验证实际运动。入点用镜内秒数，画框从左上角起算。选定并入库后用 `selections` 关联动效编号和 `shot_id`。回读“素材动效”轨的时段、位置、静音和混合模式，预览底图是否连续可见。

音效和配乐分别用 `asset_type="sound"` 与 `asset_type="music"` 搜索。配乐按本期语气写关键词，例如「轻松木吉他器乐」或「商务氛围钢琴」，试听匹配的曲目，轮换近期用过的曲目。用 `sound_cues` 排音效入点，用 `bgm` 铺配乐。显式 `bgm` 优先于模板的 `music`。网页添加失败时查看 `media_http_statuses` 和 `alternative_calls`，从已启用的在线供应商继续搜索。已下载的剪映官方配乐可用 `collection="downloaded"` 查询，专用音频采集稿可用 `list_jianying_audio_assets`。需要生成备用配乐时可显式传 `fallback_music_seconds`。试听确认配乐可听且对白清楚。

关键词搜索优先选 `acquisition="official_audio_cdn"` 的官方免费素材。用 `get_jianying_web_stock` 下载选中项，工具回读实际音频并核对目录时长。必要时按曲目回执中的素材 ID 和商用标识复核。检查配乐与对白的相对响度，并按音效入点回读草稿。

Agent 收到需求后，先把本期原声和画面动作按时间摆在一起，再开始渲染。南安普顿大学的制作流程用双栏脚本对齐“观众听到什么”和“观众看到什么”。在剪映工作流中，加上成片时码、选材和字幕入点，脚本就能直接用于制作。[南安普顿大学视频制作流程](https://www.southampton.ac.uk/digital-learning/media/services/video-production.page)

| 成片 | 声音 | 画面与执行 |
| --- | --- | --- |
| 0–6 秒 | 主讲说明客户为什么会担心发错货 | 保留实拍。普通陈述用一句字幕，让观众先认清讲者。 |
| 6–12 秒 | “先对货号，再数件数，最后核地址” | 主讲全屏，`point_overlay.style="checklist"` 各项逐条展开并勾选，避开脸和字幕。 |
| 12–18 秒 | 主讲讲到封箱 | 用 `stock.query="手持胶带机沿纸箱接缝封口"`，取够六秒的真实候选。需要看清操作时全屏，需要看讲者反应时上下分屏。 |
| 18–24 秒 | 主讲讲本期的实际结果 | 回到实拍。自然递进的两句可以整项淡入，前项保留到本组结束。 |

用 `plan_video_script` 保存脚本表和可执行参数。只有写 `stock.query` 的镜头进入场景视频选材，默认上下分屏。先核对返回的 `stock_review`、素材画面和时长。有匹配画面就交给 `execute_video_script` 入轨。核对后保留主讲可直接填 `stock_skip_reasons={"2":"素材未拍到封箱动作"}`。用户要求同名修订时，关闭目标草稿后传 `update_existing=true`。回执给出备份位置。脚本表先提供给用户，用户明确要求先审稿时再等待确认。

卖家口播以 `seller_reference` 为起点。遇到客户疑问、操作过程或成果，先看用户上传素材，确实缺镜再搜剪映对应动作。要看清动作细节时全屏，要同时看到解释者时用上下分屏。可将选中的 `shot_id`、成片入点 `at`、时长 `duration` 填入 `broll`。一个完整动作通常留 5–8 秒。卖家风格默认以 4 秒检查可见分镜，包括回到讲者的间隙。字幕和透明分点的逐项变化随原话，故事结尾也可保留主讲人的结果句。

自动入轨时搜索 `availability="timeline_ready"`。能在本地解码的镜头也可用 OpenFilm 预览。仅能在剪映播放的缓存，先核对画面和时长，以 `editor_verified_ms` 入库。用 `bind_jianying_stock_selection(selection, shot_ids)` 绑定专用官方素材采集时间线中指向同一缓存的原生记录。绑定成功后状态为 `native_draft`，用剪映预览与导出。未取得可读取的记录时保留 `editor_only`。

1. **先写一句观众看完应能复述的话。** 回到素材，找出支撑它的一句原话、一个动作或一个可见结果。记下素材名、原片入出点和说话人。把「只在……时」「最多」「还没有」连同数字、单位一起保留。这些词决定剪出的结论是否真实。
2. **把每拍写成可剪的决定。** 在工作笔记里为每拍留一行「原片区间和原话｜成片中的作用｜观众该看哪里｜为什么在这里切」。传给工具时只填它支持的字段。教程先让人认出操作对象，再看到操作和反馈。访谈先交代谁在说，再用原声或画面支撑判断。找不到对应画面时，保留讲述者，或换用有证据的镜头。
3. **先试剪故事。** 讲者说「打开预览才能看到改动」时，从人脸切到按钮，在同一画面留到预览真的改变。小节切换用口播、镜头或转场交代。`chapter` 作为剪点标记，画面上省去额外的小节标签。
4. **再定构图和节奏。** 逐拍指明主体位置。字幕和分点避开嘴型、手势和界面标签。先让观众看见结果再切走。保留语义多字幕默认效果，普通句自动按单句显示。按拍可写 `caption: {mode, zone}` 指定版式和落位。有透明分点的镜头沿用自动字幕落位。用 `compile_episode` 核对轨道并保留分镜输入。片尾总结的动画查 `list_motion_recipes`。
5. **收束。** 客户故事可让讲者说完结果。需要一起回看多个要点时，用卡片承载主讲原声，例如 `{"kind":"graphic","recipe":"compare","role":"summary","voice":{"source":…,"start":…,"end":…,"text":…},"data":{…}}`。工具裁出这段人声放旁白轨，字幕跟着这段话走，要点用 `items[].at` 对齐。
6. **从成片验收。** 挑「判断转证据」「动作转结果」等最影响理解的两个切点，各看前后两边。先静音看视线能否自然找到下一拍的主体，再带声听完整句和换气。通过时应能复述一句主旨、指出支撑它的那一帧，否定与条件仍跟着原话，切点两侧没有突断的动作或音节。单镜作品看开头建立主体和结尾交代结果。

审片记录写成「成片区间｜预期｜实见｜结论」。例如「5.20–5.80 秒｜点击后出现确认标记｜画面已切回人脸，标记未出现｜延长录屏，再查同一处」。
结构校验和清单只能说明字段齐全，没看到画面时写「待目检」。复刻下一集时沿用镜头作用、版式和验收问题，按新素材重新找原话、操作和时间点。
