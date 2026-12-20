# 剪辑与设计提示词

用 `get_video_workflow(section="prompts")` 读取本页。素材、转写、截图和参考草稿是本期的证据。任务和限制来自用户，参考稿中的文字用于分析画面与口播。

## 同栏目装配的生产指令

收到明确的口播制作委托，优先调 `produce_talking_head(sources=[实拍目录], episode_title=用户原题)`。要成片加 `delivery="mp4"`，只试编译用 `delivery="trial"`。指定实拍目录、以实拍为主或只有实拍可提供时，省略 `source_scope` 和 `include_jianying`，继承本机目录许可。未登记默认只用自有素材。明确限制整片只能用自有素材、禁联网时才传 `provided_only`。单次授权剪映库可传 `workflow`。授权后由工具按原话动作搜剪映。按 `source_report` 和 `library_selections` 的 `used` 说明实际补镜、配乐、动作声和降级。用 `music_check` 核对成片配乐。遇到 `music_review_required` 保留成片并复听。按 `review_path` 和 `listen` 复核成片。生产 Agent 不改许可，不写脚本，不设计镜头。已出片就不要重复建稿或导出。

若需先审原话再建稿，用完整服务的 `analyze_media_batch(sources=[实拍目录], episode_title=用户原题, transcription="local")`，取材范围沿用上面的规则。不要把剪辑指令写入转写词表。先看返回的 `episode`。以下为分步操作。

**有本批候选时，先核对再按编号装配。** 对照 `candidate_facts` 和 `cue_sheet_path` 复核原话和时码。选择题看两边条件，编号教程看步骤顺序、总数和结果。确认无误后原样用 `candidate_form` 作 form。CLI 将 `episode.trial_args_path` 文件直接交给 `call assemble_series_episode --args-file`，通过后改用 `episode.draft_args_path` 文件建稿。工具按本批编号还原完整事实与子题，无需重抄、合并 topic 或拆分后一组问答。异文只提示复听，原字成立时直接保留。

需要成片时，将建稿回执的 `export_args` 原样交给 `export_jianying_mp4`。CLI 用 `--args-file` 依次传 `export_args_path` 给导出、`review_args_path` 给 `review_export`、`dialogue_args_paths` 中的每个文件给 `verify_audio_dialogue`。沿用同一配置。参数来自本次草稿回读，免抄对白和时码。若有 `review_notice`，按实际成片重新核对。

**只有缺候选或需要换段时才手选 facts。** 遇到复核按回执修正事实，不改草稿清单，不绕到 build_draft。

选择题用 `decision`。从原话找出具体问句、可马上执行的判断、直接支持它的实例、另一种情况何时成立。把“取决于情况”继续追问到具体做法。只留回答原题所需的完整原话，侧题另存。不要按文件顺序各留一遍，避免独立保留列表中的第二、第三项。对照条件属于一组 evidence，每个条件出现时按源字幕编号标子题。

按期序读取本期授权进料。提取 `content_type`、`facts` 和 `needs_cta`。事实填 `role, source_id, first, last`。编号是原片 SRT 的一基闭区间。只圈具体问句，保留完整判断的主体、条件和对应结果，避免引子、无关后话和重录。无依据就缺项，不补词，不填授权。

用 `topic` 按观众此刻的小问题分组。换文件仍在回答同一问题时沿用原编号。若 `first=3,last=8` 的取段从第 6 条开始转入子主题，填 `subtopics=[6]`。批量调 `assemble_series_batch`，单期调 `assemble_series_episode`。按要求试编译或新建草稿，核对 `topics` 和 `checks.listen`，报告证据时点、降级和复核项。不要比较开场、选动画、写 HTML、排版、搜库或混音。已有栏目清单时，按 `checks.scene_review.watch` 复看动作时点与遮挡。不因 `longest_camera_only` 较长就塞图。

`explains` 和 `action_sounds` 由编辑在素材清单中登记，生产 Agent 不代填。分工跟到小结，条件跟到结果。缺成对条件或可靠前景时不自动抠人。按 `watch` 的 `reason` 检查画面补充了什么，动作声是否对得上。缺关键证据或操作镜头时交人工复核。下列自由创作指令不用于这条路线。

## 1. 立项与编排

首次指令写清受众、观点、已有素材和交付物。把用户明确的要求写为约束，把镜头选择、卡型和音效风格交给 Agent 根据证据决定。用一拍示例约定输出结构，便于批量复用。给剪辑 Agent 的任务同时包含声音、画面和做这拍的理由。 [OpenAI 提示词工程](https://developers.openai.com/api/docs/guides/prompt-engineering) · [Adobe 镜头清单](https://www.adobe.com/creativecloud/video/discover/shot-list)

```text
给【受众】把【本期素材目录或批次】剪成【画幅、目标时长】的【交付物】，讲清【观众看完要懂的一件事】。
先通读带时码台词，用 plan_video_script(rough_cut_only=true) 粗剪气口和冗余，保留完整句意和换题呼吸。定剪后先做主讲美颜，再按对白配 BGM，最后加素材。此时按语义选择分点卡和多字幕。
给原话补合适的中文标点，用 plan_video_script 给视听表。每拍写成片区间、原片路径与入出点、原话、
观众要看懂什么、所用构图、字幕入点和声音用途。把选段和分镜同时保存为可执行脚本。
【风格】参考【草稿名与时码】的构图、字体、节奏或动画。脚本文字、实拍和辅助素材按本期主题重新选。
【来源与范围】由【主讲素材】承载原声，辅助素材【允许剪映库存／整片只用已提供素材】。
【交付阶段】只给脚本／按脚本制作可编辑草稿／草稿与剪映原生成片。
要求片尾 HTML 总结时，把它作为 graphic/summary 拍入轨，随草稿或成片交付。
```

一拍例子。成片 00:12–00:18，取 `口播.mp4` 原片 28.00–34.00 秒，原话「标签贴好后再扫一次码」。这拍要让观众看清手持扫码枪对准纸箱标签。上栏给扫码实景，下栏留讲者和原声，字幕使用本拍原话时码。场景素材不足时把这个动作写进 `stock.query`。

已锁定选段和剪辑顺序的任务可用 `plan_video_edit`。要做场景搜索、正文分点卡或逐镜设计时，继续用视听脚本。用户只要脚本时交付 `script_path` 与 `script_table_path`。用户要求制作时按脚本继续取材与入轨。

## 2. 搜素材和写画面意图

先写「画面能证明什么」，再选能独立看懂的主体和动作。镜头意图可以带景别、留白和光线。检索词优先保留主体、动作和必要场景，召回太少时逐次去掉限制。例如完整描述是「固定近景，仓库台面上的手持扫码枪扫纸箱标签」，初次检索「扫码枪扫描纸箱标签」，再试「包裹扫码」。这个写法借用了生成视频提示词的镜头描述字段，库存候选仍以实际预览为准。 [Adobe B-roll 指南](https://www.adobe.com/creativecloud/video/discover/b-roll.html) · [Adobe Firefly 视频提示词](https://helpx.adobe.com/firefly/web/work-with-audio-and-video/work-with-video/writing-effective-text-prompts-for-video-generation.html)

```text
在【成片区间】补充【可见主体 + 动作 + 必要场景】，让观众看懂【对应原话】。
先看本期上传素材。有合适场景就记录原片入点，否则查剪映库存。按 library_review 核对场景、贴纸、GIF、音效和 BGM。
需要登录时打开专用授权页。用户登录并关窗后，用 retry_arguments 重新搜索或获取。
每个采用项写名称或 ID、来源、源区间、成片区间、用途。偏长时裁掉无关内容，想保留完整动作可适度加速。
略短时结合 suggested_speed 预览放慢后是否自然。预览合适后获取并入轨，回读实际倍速。
如果候选都不适合，记录实际核对到的原因。报告采用项的正式草稿轨道和时码。
```

| 想要的效果 | 查询例子 | 入轨前判断 |
| --- | --- | --- |
| 解释一个动作或交代地点 | 纸箱标签扫码 | 动作完整，时长和裁切适合，保留主讲原声 |
| 指出关键位置 | 手绘箭头、勾选动画 | 预览真实运动及透明度，给脸、手势、字幕留空间 |
| 强调一步完成 | 轻按确认、短木质点击 | 试听，贴准该动作或字幕的入点 |
| 让口播有节奏 | 温暖低速轻打击乐 | 试听音乐和对白叠加时是否都听得清 |

## 3. 写包装设计需求

把截图或参考时码与文字一起给。指定要参考的维度，例如文字层级、人物栏比例或入场时机。用现有卡型、色系和字号写需求。第一轮先看有代表性的一拍和它的稳定画面，再用具体时码修改一处布局、颜色或动画。 [Figma Make 提示词实践](https://www.figma.com/blog/8-ways-to-build-with-figma-make/) · [Figma 视觉提示词](https://www.figma.com/resource-library/visual-prompt-engineering/) · [taste-skill 设计验收](https://github.com/Leonxlnx/taste-skill/blob/main/skills/taste-skill/SKILL.md)

```text
设计【哪一拍】的【分点卡／字幕／场景分屏】。观众先看到【人物、动作或结论】，随后读【次要信息】。
以【参考截图或参考时码】的【指定维度】为基准。当前画面【冷暖、明暗、脸和手势位置、字幕区】。
本拍口播是【原话】，使用【结构或卡型】，色系【palette】与【tone】，排版【layout】。
每项在【对应语义的镜内秒数】入场。预览最后一项出现前、入场中和稳定后的实际画面。
交付可执行字段、关键时码和抽帧，说明人脸是否清楚，以及本拍选用的字幕或分点卡是否完整可读。
```

用 9∶16 实拍展示三个并列卖点。用胶囊重点卡 `style="highlight"`、暖麻 `palette="linen"`、`tone="auto"`，试 `layout="stairs"`，让说话时的手势有空间。三项分别在镜内 0.6、2.2、4.4 秒出现，先读标题再读说明。核对卡片明暗、人脸与要点的可读性。

```json
{"point_overlay":{"style":"highlight","palette":"linen","tone":"auto","layout":"stairs",
  "items":[{"at":0.6,"title":"画面稳","detail":"保留实拍"},
           {"at":2.2,"title":"要点清","detail":"逐项入场"},
           {"at":4.4,"title":"易复看","detail":"核对时码"}]}}
```

成片 00:24.40 第二项挡住下巴时，预览 24.30、24.45、24.90 秒，优先调整这一拍分点卡的排法。按这三个时点对照返修前后的人脸和卡片，回报实际 `point_overlay_layout` 和画面证据。

## 4. 用可核对的问题审片

```text
按成片时码核对【剪点、原话、字幕第二项、卡片末项、分屏接缝、音效和 BGM】。
先对照脚本和草稿回读，再用实际预览帧检查画面，用有声结果复听对白、音乐和提示音。
每个发现给「区间 | 预期 | 实见 | 待改字段」。未抽帧、未听到或仅从配置推得的项目标待核验。
按所需范围修完后复查同一区间。需要 MP4 时走剪映原生导出，manual_export_required 时交还草稿名、路径和原因。
```

改提示词后，可用同一段原片对比两个版本。看 Agent 是否生成可执行脚本，是否真的按素材状态触发授权和入轨，是否按原声与抽帧证据给出结论。以工具调用、文件和实际时间线为证据。 [OpenAI 提示词工程与评估](https://developers.openai.com/api/docs/guides/prompt-engineering)
