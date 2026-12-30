# 剪映 AI 编辑 MCP + Skill · v1.0.0

在 Windows x64 上，让 Agent 从本机素材生成可编辑的剪映草稿。支持 AI 视频片段拼接、离线转写、批量口播、软件教程、恐怖游戏介绍、分镜、字幕、混音和 MP4 导出。

**拼接已生成的 AI 视频**　调用 [`produce_ai_video`](#拼接已生成的-ai-视频)，按播放顺序传 `clips` 即可。默认直切、保留原声。只在需要的接缝加叠化或闪黑。

**现有录屏直接开工**　先读[录屏工作流](docs/screen_workflow.md)。软件用 `software`，恐怖游戏用 `horror`。调用 `inspect_screen_recording`，有定稿就传本期的 `script_lines`，先看逐句候选与原片。再用事实表调用 `produce_screen_video`，先 `plan` 后 `preview`。两个工具传同一个 `workspace`，例如 `E:/剪辑/本期`。已有真人口播继续用 `produce_talking_head`，保留原声。

**旁白规则**　源片已有讲解直接保留。需要配音时，没提音色就用剪映「解说小帅」，不用每次提问。点名其他音色时填 `brief.voice_name`。只有用户想挑选又没点名时，调 `get_jianying_capabilities(choose_voice=true, membership="free")`，Pro 用户把 `free` 换成 `pro`，权益未知时省略。按返回的名字和特点给用户选。详见[音色表和实音接回](docs/screen_workflow.md#剪映朗读和音色选择)。

## 一句话交给 Agent

适用于 WorkBuddy、Claude Code、VS Code、OpenCode、Codex 和其他支持本地 MCP 的客户端。把下面这段发给能运行本机 PowerShell 的 Agent。

> 请按 https://github.com/CM-Silence/jianying-ai-mcp/blob/codex/cold-start-editing/README.md 的「给 AI 的安装指令」安装剪映 AI MCP v1.0.0，使用当前分支的口播配方 1.14。识别当前客户端，只为它接入 MCP，保留已有设置。启用完整人物模型和离线录屏文字复核，支持 Skill 时安装 jianying-ai-editor。实际调用 get_jianying_capabilities，报告本机服务、客户端加载、离线转写、人物模型和后台导出状态，并核对 talking_head.recipe_version 与 motion_library。不要读取我的素材或更改素材库许可。

**已有仓库** 在根目录运行通用安装命令，然后按[客户端配置表](#其他客户端)接入。所有客户端可共用同一套运行时。

```powershell
.\install.ps1 -WholePresenter -ScreenOCR
```

[全新安装](#给-ai-的安装指令) · [客户端配置表](#其他客户端) · [验证与排错](#验证与排错) · [第一条口播](#安装与第一次交付) · [批量制作](docs/series_workflow.md)

## 给 AI 的安装指令

使用 Windows x64、PowerShell 和 Git，选择可长期保留的可写目录。首次安装需联网。脚本自动准备 uv、Python 3.12、依赖、浏览器、字体和模型。客户端配置使用绝对路径，安装后保留仓库。安装验收无需登录剪映、访问原片或创建草稿。

### 1. 定位仓库

**首次安装** 先记下用户当前的项目目录和客户端，再从任意目录执行下面整段命令。项目级配置应写入用户原项目。用户指定其他分支或提交时优先使用指定版本。

```powershell
$repo = Join-Path $HOME 'jianying-ai-mcp'
if (Test-Path -LiteralPath $repo) { throw '目录已存在，请按下文检查已有安装' }
git clone --branch codex/cold-start-editing --depth 1 https://github.com/CM-Silence/jianying-ai-mcp.git $repo
if ($LASTEXITCODE -ne 0) { throw '克隆失败，请检查网络、仓库权限和目标目录' }
Set-Location -LiteralPath $repo -ErrorAction Stop
.\install.ps1 -WholePresenter -ScreenOCR
if ($LASTEXITCODE -ne 0) { throw '安装失败，请查看上方日志' }
```

成功后继续接入当前客户端。通用命令生成配置文件，不自动注册服务。安装后检查 `talking_head.recipe_version` 为 `1.14`，`talking_head.motion_library` 中 `design`、`transition`、`accent` 各 40 项。记录 `git rev-parse HEAD` 方便复现。

产品版本仍为 v1.0.0。上面的命令跟随当前开发分支。要复刻最初发布的版本，把克隆参数改成 `--branch v1.0.0`，该标签不含 1.14 配方。

**已有仓库** 先在原目录检查 `git remote -v`、`git status -sb` 和 `git rev-parse HEAD`。分支和版本相符时复用。在当前开发分支且工作区干净时可用 `git pull --ff-only` 更新，再运行安装命令。若本地版本不同，保留现有分支和修改，可将上面的目标改为新的空目录 `jianying-ai-mcp-v1.0.0`。切换安装位置后重新生成配置，核对客户端实际使用的路径。

`-WholePresenter` 从[上游发行页](https://github.com/PeterL1n/RobustVideoMatting/releases/tag/v1.0.0)下载约 15 MB 的人物模型并校验摘要，见[第三方说明](THIRD_PARTY_NOTICES.md)。无需人物分层时可省略。缺少模型时保留主讲原画。

`-ScreenOCR` 可选，下载并核验约 15 MB 的 [RapidOCR 模型包](https://pypi.org/project/rapidocr-onnxruntime/1.4.4/)，仅保留两份 ONNX 权重。检查 `installation.screen_ocr.ready`。未安装时仍使用 Windows 本机 OCR。制作时不下载模型或上传录屏。

### 2. 接入当前客户端

先选一个服务。默认使用完整服务 `mcp-stdio.json`。只做口播、录屏或 AI 片段拼接可用 `mcp-production.json`，它保留 10 个工具，包括制作、补事实、导出和复核。两者使用同一个服务名 `jianying-ai`，只注册一次。

在安装仓库根目录执行下面的命令，读取本机生成的配置。自定义了 `JIANYING_RUNTIME_HOME` 时沿用该路径。

```powershell
$runtime = if ($env:JIANYING_RUNTIME_HOME) { $env:JIANYING_RUNTIME_HOME } else { Join-Path $PWD 'runtime/installed' }
$jyConfigName = 'mcp-stdio.json'  # 仅口播时改为 mcp-production.json
$mcpConfig = Join-Path $runtime $jyConfigName
$entry = (Get-Content -LiteralPath $mcpConfig -Raw -Encoding UTF8 | ConvertFrom-Json).mcpServers.'jianying-ai'
if (-not $entry.command -or -not $entry.env) { throw '缺少本机配置，请检查安装结果' }
$entry | ConvertTo-Json -Depth 10
```

<a id="其他客户端"></a>

| 当前客户端 | 只合并该客户端所需的配置 | Skill |
| --- | --- | --- |
| [WorkBuddy](https://www.codebuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/MCP-Guide) | 将 `$entry` 写入 `~/.workbuddy/mcp.json` 的 `mcpServers.jianying-ai`。仅项目使用时改为原项目的 `.workbuddy/mcp.json` | 通过客户端的技能管理入口导入完整目录 |
| [Claude Code](https://code.claude.com/docs/en/mcp) | 在原项目用 `claude mcp add-json jianying-ai <单个服务的JSON>` 注册，只传 `$entry` 的 JSON。用户要求项目共享时合并到原项目 `.mcp.json` 的 `mcpServers.jianying-ai` | [原项目 .claude/skills/](https://code.claude.com/docs/en/skills) |
| [VS Code](https://code.visualstudio.com/docs/agents/reference/mcp-configuration) | 将 `vscode-mcp.json` 的 `servers.jianying-ai` 合并到项目 `.vscode/mcp.json` 或当前配置档的用户 `mcp.json` | 按 [Agent Skills](https://code.visualstudio.com/docs/agent-customization/agent-skills) 选择当前宿主发现目录 |
| [OpenCode](https://opencode.ai/docs/mcp-servers/) | 先运行 `opencode --version`。1.x 使用 `opencode.json` 的 `mcp.jianying-ai`，2.x 使用 `opencode-v2.json` 的 `mcp.servers.jianying-ai` | 项目 [.opencode/skills/](https://opencode.ai/docs/skills/) |
| Codex | 完成通用安装后执行 `.\install.ps1 -Codex -ConfigureOnly` 自动注册完整服务，详见下文 | 自动安装 |
| 其他本地 stdio 客户端 | 导入所选 JSON 的 `mcpServers.jianying-ai`，保留绝对路径、参数和环境变量 | 仅在宿主支持 Skill 时安装 |

**合并规则**　先读取目标配置，只有目标服务缺失时才新增。配置相同直接复用，冲突时保留自定义值并报告差异。保留其他服务、注释及设置。默认使用绝对路径，完整传递 `command`、`args` 和 `env`。不要把含本机路径的配置提交到共享仓库。支持 Skill 时复制整个 [jianying-ai-editor](skills/jianying-ai-editor/) 目录，包括 `agents/` 和 `references/`。没有 Skill 支持也能直接调用 MCP。

**WorkBuddy 首次接入**　如果目标文件不存在，可用所选 `$mcpConfig` 的完整 JSON 新建。已有文件只合并服务条目。保存后检查连接状态。需要精简口播服务时，确认返回 `profile=production` 和 `talking_head.tool=produce_talking_head`。

**其他配置格式**　表内 VS Code、OpenCode 和 Codex 专用文件默认启动完整服务。要切换到口播服务，按宿主原格式替换启动参数和环境变量，保留宿主专用字段。只支持终端的 Agent 可直接使用[本机 CLI](#安装与第一次交付)，交付时说明实际使用的入口。

**Codex 专用选项**　首次安装可将前两步合并为 `.\install.ps1 -Codex -WholePresenter -ScreenOCR`。其他客户端跳过本段。

- 安装器用 `runtime/installed/codex-mcp.toml` 配置 `$CODEX_HOME/config.toml`，未设置 `CODEX_HOME` 时使用 `~/.codex/config.toml`。仅管理 `jianying-ai` 条目，保留其他服务器、注释、环境变量和超时。
- 完整复制 [jianying-ai-editor](skills/jianying-ai-editor/) 到 `~/.agents/skills/jianying-ai-editor/`。重复运行会跳过相同内容。更新已管理的内容时，输出 `backups` 列出旧版本。发现同名自定义配置或手改 Skill 时停止并保留本地版本。
- 若用户只授权项目级配置，运行不带 `-Codex` 的 `.\install.ps1`。在受信任的目标项目合并 `codex-mcp.toml` 到 `.codex/config.toml`，将完整 Skill 复制到 `.agents/skills/`。参见 [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) 和 [Codex Skills](https://learn.chatgpt.com/docs/build-skills)。

### 验证与排错

1. **本机服务**。在安装仓库根目录沿用上一步选定的 `$mcpConfig`。自定义了 `UV_PROJECT_ENVIRONMENT` 时使用实际安装目录。

```powershell
$jy = '.\runtime\python\Scripts\jianying-ai-mcp.exe'
$result = & $jy call get_jianying_capabilities --config $mcpConfig --timeout 60
if ($LASTEXITCODE -ne 0) { throw '本机 MCP 能力查询失败' }
$cap = $result | ConvertFrom-Json
if ($cap.package_version -ne '1.0.0') { throw '请检查仓库版本以及 MCP 实际启动路径' }
$cap | Select-Object package_version, talking_head, paths, installation, headless_export | ConvertTo-Json -Depth 6
```

产品版本看 `package_version`，口播配方单独看 `talking_head.recipe_version`。精简服务直接返回 `headless_export.ready`，完整服务另调 `probe_jianying_desktop` 查询。后台导出需要[另行配置剪映引擎](#剪映桌面导出)。未就绪时仍可制作草稿。

2. **客户端加载**。检查当前客户端的服务列表。重载宿主或开启新会话，从宿主工具列表实际调用 `get_jianying_capabilities`，支持 Skill 时确认列表可找到 `jianying-ai-editor`。如需用户批准启动或重开会话，将这一步明确标为待验证。
3. **交付结果**。返回仓库位置、配置和 Skill 路径、本机查询与宿主验证结果，以及 `paths.draft_root`、`installation.local_asr.ready`、`installation.whole_presenter.ready`。可选模型下载失败时基础安装仍能完成，按能力查询单独报告。网页会话无法操作本机时，说明需要本机终端。

| 现象 | 处理 |
| --- | --- |
| PowerShell 阻止脚本 | 核对脚本来源后，按本机策略在获准的 PowerShell 环境运行，保留系统执行策略 |
| 下载失败、运行时缺失或仓库已移动 | 检查网络、可写目录和安装日志，重跑完整安装命令 |
| 同名配置冲突 | 对照生成文件和本地修改，仅合并目标条目。保留用户自定义值，不整体替换配置 |
| CLI 成功但客户端找不到工具 | 核对当前配置档、用户与项目作用域、宿主信任状态，再重载客户端 |

## 项目能力

Jianying AI MCP 让 Codex、VS Code、OpenCode 等 MCP 客户端根据本地素材制作剪映专业版草稿。你可以用自然语言描述剪辑需求，让 Agent 盘点素材、按原片时码选段、编排字幕和音画，再把结果交给剪映继续编辑或导出。

- **看素材、选镜头。** 批量读取媒体参数、对白和代表帧，查找重复口播，检索已索引的剪映库存镜头。
- **编排画面和声音。** 生成带时码的视听脚本或可迁移的剪辑配方，支持分屏、字幕、动效图卡、旁白和混音。
- **制作可编辑草稿。** 支持从零建稿、从参考草稿换料换字，以及用同一模板批量出稿。
- **导出和验收。** Windows 配好后台引擎后，直接从草稿导出 MP4，可以同时使用其他窗口。未配置时沿用剪映桌面导出。失败时交付工具返回草稿名、路径和手动导出提示。

[安装与第一次交付](#安装与第一次交付) · [MCP 工具](#mcp-工具) · [制作与剪辑工作流](#制作与剪辑工作流) · [参考项目](#参考项目) · [许可证](#许可证)

[制作流程与维护入口](docs/editing_workflow.md)记录各项行为对应的参数、实现和回归方法。[剪辑与设计提示词](src/jianying_ai_mcp/workflow_guides/prompts.md)含可直接复用的分镜、取材、设计和审片模板。

### 拼接已生成的 AI 视频

两个服务都支持 `produce_ai_video`。只需 `{"clips":["E:/镜头/01.mp4","E:/镜头/02.mp4"]}` 就能新建剪映草稿。按列表顺序保留每段完整画面和原声，可以重复使用同一个文件。画布跟随第一段。无需转写、生成旁白或选择口播配方。

比如第一段接第二段直切，第二段接第三段叠化，指定输出到 E 盘并导出 MP4。

```json
{
  "clips": ["E:/镜头/01.mp4", "E:/镜头/02.mp4", "E:/镜头/03.mp4"],
  "transitions": [{"after": 2, "name": "叠化", "duration_s": 0.4}],
  "workspace": "E:/剪辑/本期",
  "delivery": "mp4"
}
```

- `after` 从 1 开始。一个接缝只能指定一次。可用 `叠化` 或 `闪黑`，默认 0.4 秒，范围 0.1 到 1 秒，且不能超过相邻两段中较短的一段。
- 不传 `workspace` 使用已配置的草稿库。传入本机绝对路径时，草稿放在 `drafts`，导出和转场素材放在 `work`。默认自动起名，也可以传 `name`。同名稿不会被覆盖。
- 交付时查看 `draft_path` 和 `mp4_path`。后台导出不可用时，按 `manual_export_required` 从草稿手动导出。转场在独立的无声视频轨上，移除后恢复直切。继续编辑需要保留原片和返回的 `transition_dir`。改变接缝或替换原片时要重新生成相应的转场。

## 安装与第一次交付

**只有原片和题目时**，可以直接把下面这条发给全新会话，替换目录和题目即可。

> 用 produce_talking_head 把 D:\拍摄\本期 的实拍剪成《通勤买车还是租车》。沿用本机目录的素材许可，不看旧项目。交付可编辑的剪映草稿、MP4、实际采用的分镜和待复核时码。

给 `produce_talking_head` 的完整请求可短到下面这样。默认新建草稿，`trial` 只试编译，`mp4` 连同本地复核一起做。

```json
{"sources":["D:/拍摄/本期"],"episode_title":"通勤买车还是租车","delivery":"mp4"}
```

**想看另一版**，在同一工作区用原参数再建一稿。工具会在适合当前讲述的分镜、转场和题签中轮换，优先避开同组选段最近三版的搭配。试编译不占轮次。**想照原版复刻**，保留 `lock_path`，用完整服务的 `replay_series_episode`。[轮换与复刻规则](docs/series_motion.md#保持多样性与复刻)

如果客户端只支持终端或内置工具超时较短，可在仓库根目录执行等价命令。二者只运行一次。

```powershell
.\runtime\python\Scripts\jianying-ai-mcp.exe produce 'D:/拍摄/本期' '通勤买车还是租车' --delivery mp4
```

| 用户说法 | 素材范围 |
| --- | --- |
| “拍的只有口播”“用这个目录的实拍”“以主讲为主” | 省略 `source_scope`，继承本机目录许可。没有匹配的许可就只用自有素材 |
| “整片只许用我给的素材”“禁联网” | 显式传 `source_scope="provided_only"`，同时关闭库内音乐和动作声 |
| “这次可以按需使用剪映库” | 可传 `source_scope="workflow"`，已固定的素材包仍只读本机 |

**让各客户端按同一套规则制作。** 栏目负责人要启用自动选材，只需在本机为实拍目录登记一次许可。下行使用示例目录，改成自己的实际路径。生产 Agent 沿用许可。

```powershell
.\runtime\python\Scripts\jianying-ai-mcp.exe episode-sources allow 'D:/拍摄/栏目'
```

装配时，工具按口播中的具体动作检索剪映官方库。讲研磨就查磨豆动作，讲打包就查封箱或包装。先验权限、回执和实际画幅，再决定能否入镜。成对镜头缺一侧就保留主讲。即使没有补镜，适用的短题签和获准的配乐也能独立使用。制作过程中只向剪映发送通用检索词，团队原片、字幕、标题和抽帧留在本机。

按 `source_report.library_selections` 的 `used` 看实际用到的素材，按 `music_check` 和 `action_check` 核对成片中的配乐与动作声。打开 `review_player_path` 指向的离线审片页，点击时码可播放、慢放或循环。查看 `review_summary.completed`，无需对同一文件重跑已完成的检查。复听用 `listen_ms`，缺失时看该句起止。按 `candidate_facts`、`review_path` 和 `listen` 检查原话、分镜与接话。缺关键事实时停在本批 `intake_path`，核对 `cue_sheet_path` 后用 `assemble_series_episode` 补交[事实表](docs/series_workflow.md#agent-每期只交这些)。需在建稿前先审原话，用 `analyze_media_batch` 分步操作。只盘点时省略原题和素材范围。

本地制作权限仅限这批素材。独立口播跳过往期配方记录。剪映库只收到预置通用检索词，文件指纹或适用范围不符就弃用。发布前仍需确认使用权。见[从实拍开始](docs/series_workflow.md#从实拍开始)和[如何独立验收](docs/series_workflow.md#独立验收)。

**同栏目批量口播**先读[装配指南](docs/series_workflow.md)，按[最小表单](examples/series/form.json)交原片编号和源字幕起止序号。按期序调用 `assemble_series_batch`，单期用 `assemble_series_episode`。要求出草稿时传 `dry_run=false`，工具会新建可编辑草稿。命令行指定了 `--config` 时，装配和导出沿用同一份配置。

**按内容分镜。** 参考[两条录音的表单](examples/series/topic_form.json)。一条录音中途换问题，用 `subtopics` 标新问题的第一条源字幕。两条录音接着讲同一件事，共用 `topic`。先对照 `topics` 看内容顺序，再按 `checks.listen` 复听接话。研发记录包含[编辑依据](docs/series_research.md)、[开场对照](docs/series_validation.md)和[口播构图与接话实测](docs/series_speaker.md)。

**有哪些动效？** 配方 1.14 可选 40 个分镜、40 个转场和 40 个题签特效。全片保持一套视觉风格，按原话、素材、强度与读时筛选。改变录制文件不会自动换页。没有补镜时仍可使用合适的原话题签和话题转场。生产 Agent 不选动作、不写 HTML。按 `source_report.motion` 查看实际采用项。见[分组、禁配与离线动效图鉴](docs/series_motion.md)。

**这段话讲完了吗？** 配方 1.14 把分工两侧留到小结，把条件与结果留在同一组画面。只有一句细节时用主讲旁的小窗或沿用原画。两种条件切换后景时，主讲、手势和原声连续。独立人物层默认加 24 像素平滑白边，按 1080 像素画布宽度换算。编号完整的教程可按原声出现步骤序号。没有合适示意画面时，可在结果字幕上方短暂保留原话中的条件。动作声只跟已核准的动作，取消动作也会撤下对应音效。

栏目编辑可把[细节与变化](examples/series/illustrations.json)或[分工、条件、配色和动作声](examples/series/continuity.json)登记到 `illustration_catalog_path` 指定的本地清单。没有合适素材也能装配。生产 Agent 仍填同一份事实表，按 `checks.scene_review.watch` 复看新增信息、字幕和声音落点。详见[搭配规则与实测](docs/series_scenes.md)。

以下脚本设计和开场对照用于自由剪辑。

长分镜可以存成 JSON，用 `plan_video_script(brief=..., spec_path=...)` 规划。规划和直接编译均返回可逐镜核对的 `script_table_path`。执行发布脚本后，`caption_overlap_review.windows` 列出正式草稿中至少两条独立字幕同时出现的成片区间，起止时间以微秒计，可用于定位 MP4 审片。

口播发布前，Agent 会核对源片切点、字幕逐行入点和可见构图。规划回执的 `dialogue_cut_review` 列出首尾 cue、片外漏句和换录次的位置，`composition_review` 把连续同种构图合为一段。逐字稿和入轨原声有差异时先复听再导出，长字幕缺入点时按源时码补齐。

Whisper 默认权重存放在工具的 `runtime/installed/models/` 下。MCP 启动后直接从该目录读模型，转写可全程离线。`get_jianying_capabilities` 返回的 `installation.local_asr` 包含 `ready` 和 `model_path`，可核对模型是否就绪及其位置。

自由剪辑时，用 `plan_video_script` 写带时码的视听脚本。对照带时码原话选择开场，发布版在 `spec.publication` 填标题、封面文案与证据镜号。实拍可直接收尾，栏目需要双页结尾时设 `require_summary=true`。按表达需要安排实景上下分屏，优先选用户上传的场景。上传素材缺镜时写 `stock.query`，依次查本地剪映索引和网页库存。需要登录就主动打开一次性授权页。选定镜头后用 `execute_video_script` 入轨。[脚本编写与样例](src/jianying_ai_mcp/workflow_guides/making-storyboard.md)

发布版口播可以直接说「给接商业委托的设计师剪一条竖屏短片，给我成片、封面和标题」。Agent 盘点带时码原话及重录口令，比较两个开场，选定第一拍和第一个解释观点的镜头。脚本中的 `publication` 例如 `{"title":"设计稿总返工？接单前先问客户这三句","cover_text":"接单前先问这三句","evidence_scene":1}`，有合适的实拍静帧时可加 `image_path`。调用 `execute_video_script(script_path=..., export_mp4=true)` 一并取得草稿、`mp4_path` 和 `publication.cover_path`。遇到 `caption_phrasing_required`，按提示修订分句后继续。已生成草稿时用 `update_existing=true`，随后按标记时刻抽查原生 MP4。

已有定剪选段或配方时，按下面三步交付。

1. **选素材。** 已经指定镜头时直接编排。需要挑选时，用 `analyze_media_batch` 查看原话和代表帧。在 `asr_context` 写本期主题，用「」标出易混术语。`asr_term_review` 返回疑似同音词的原句与原片时码，供 Agent 校对。返回的 `transcript_path` 是整批逐条对白文本，保留素材编号和原片时码。已有批次用 `export_media_batch_transcript(batch_id)` 即可生成。
2. **定剪。** 调用 `plan_video_edit`，传片名和有序镜头。视频给源入出点，图片可给停留时长。未填字幕的有声镜头会读取现有字幕或本地转写。返回的 `recipe_path` 已锁定帧数、字幕、风格、素材 SHA-256 和相对目录。
3. **交付。** `deliver_video_edit(recipe_path=...)` 在剪映草稿库新建可编辑草稿并尝试原生导出。成功后读取 `mp4_path` 和 `review_path`。返回 `manual_export_required` 时，向用户报告 `draft_name`、`draft_path` 和失败原因，提示打开该草稿手动导出。复刻时可传搬移后的 `media_root`，有上一版原生成片报告时可传 `reference_review_path` 对比解码画面、音频和 SRT。

例如，把 `media_root` 设为本仓库 `test_assets` 的绝对路径，其余 `plan_video_edit` 参数可直接使用下面的 JSON。第一镜取原片第 0.2–1.4 秒，第二镜停留 1.2 秒。

```json
{
  "name": "选段与交付", "style_preset": "clean", "music": "warm",
  "width": 1280, "height": 720, "fps": 25,
  "clips": [
    {"source": "compat_test_video.mp4", "start": 0.2, "end": 1.4, "caption": "先确定镜头"},
    {"source": "compat_test_image.png", "hold_seconds": 1.2, "chapter": "交付", "caption": "核对字幕和声音"}
  ]
}
```

需要场景分屏或正文透明分点时，用 `plan_video_script` 规划。带旋转标记的手机视频和需要转换的素材会在交付时自动生成本地剪辑副本。[竖屏分镜模板](examples/episodes/packaged-talk-template.json)

`delivery_dir` 保存配方、可选 SRT 和交付记录。剪映成功导出的 MP4 通过帧数、画幅、声音和绿帧核查后成为 `video.mp4`。有疑似绿帧时按镜头对照工程静帧。质检失败的文件作为 `unverified_mp4_path` 留供排查，草稿名随手动导出提示返回。

### 按口播检索剪映素材并排入时间轴

《不用操心10》《大单8》《复盘11》只作分镜、字体和动画参考。新一期从本期实拍取口播，从剪映库存视频选补充画面。卖家口播使用 `style_preset="seller_reference"`。[三稿的设计记录](src/jianying_ai_mcp/workflow_guides/reference.md)

Windows 上的规划、搜索和获取工具默认在首次需要登录或会话过期时打开剪映官方专用窗口。收到 `login_window_opened` 后请用户登录并关窗，再按 `retry_arguments` 重试。收到 `authorization_required` 时主动调用 `authorize_jianying_web_stock`。用户明确要求全程无弹窗时传 `open_login_if_needed=false`。授权有效期间，搜索和获取在后台用同一专用会话。[剪映网页编辑器](https://www.jianying.com/editor)

`search_jianying_web_stock` 按 `asset_type` 搜场景视频、贴纸、GIF 动图、音效或 BGM。视频关键词使用已授权会话取得的官方记录和预览，选中 `official_download` 候选后可用 `get_jianying_web_stock` 取官方提供的下载。场景分屏使用不同的相关实景。贴纸和 GIF 的单素材导出优先尝试 MOV，检查实际 Alpha。黑底亮效只有明确 `blend="screen"` 并通过背景检查后才会以剪映滤色合成。音效和配乐可用导出音频或独立采集稿。单素材导出可能保存临时云项目。

成功获取的素材自动积累到工作区的素材索引。调用 `get_jianying_web_stock` 时可填 `description="包裹经过扫码枪"` 和 `use_case="仓库出货流程"`。没有实见描述时使用剪映目录提供的文字，并记录原搜索词。通过 `search_jianying_web_stock(query="仓库出货", collection="indexed", asset_type="video")` 查之前积累的素材，留空 `query` 可浏览最近入库记录。

索引保存剪映资源编号或封面标识及原搜索入口。本地副本删掉后，结果会显示 `local_available=false`。把索引结果的 `candidate_id` 交给 `get_jianying_web_stock`，工具会用保留的云端定位信息重新获取。收到 `cloud_lookup` 时按返回的搜索参数重搜，并核对原资源标识。云端可用性按剪映当前素材状态和账号权限判断。

在线 BGM 添加失败时，用 `search_jianying_web_stock(asset_type="music", collection="downloaded")` 查剪映桌面版已经下载的官方配乐。用 `get_jianying_web_stock` 取音频，试听后将 `source` 填到 `bgm.source`。该列表从剪映桌面版的下载索引读取素材编号。

用 `search_jianying_web_stock` 传本期关键词，BGM 选 `asset_type="music"`，音效选 `asset_type="sound"`。脚本的 `library_queries.music` 和 `library_queries.sound` 会检索同一套剪映在线目录。对 `acquisition="official_audio_cdn"` 的候选按 ID 调用 `get_jianying_web_stock`，工具重新从剪映官网取得所选免费素材的音源，下载并核对目录时长。下载回执保留官方 `resource_key`。将本地 WAV 填到 `bgm.source` 或 `sound_cues[].source`，用草稿回读确认入轨。

短动效可以在保留口播画面的同时强调关键词。用 `search_jianying_web_stock(query="箭头",asset_type="sticker")` 搜官方贴纸。脚本里用 `accents` 规划镜内入点和局部画框，选中并入库后按编号入轨。实际草稿以“素材动效”轨独立存放静音片段。[短动效脚本参数](src/jianying_ai_mcp/workflow_guides/making-storyboard.md)

短音效用 `sound_cues` 排镜内入点，支持内置音效、本地音频和已有剪映草稿中选取的原生音效。[音效脚本参数](src/jianying_ai_mcp/workflow_guides/making-storyboard.md)

1. 用 `list_jianying_stock_videos` 查看剪映共享在线素材缓存中的可读视频。若视频已从剪映素材库另外保存，在 MCP 环境变量 `JIANYING_STOCK_ROOT` 填这个专用下载目录。结果的 `origin` 标明来源是共享缓存还是指定目录。只在该目录存放已确认出自剪映素材库的视频。
2. 用 `analyze_video_source` 抽帧，对照画面记录动作、可用区间和素材面板显示的标题或 ID。用 `index_broll_shots` 填 `source,start_ms,end_ms,description`，可加 `asset_title,asset_id,tags,use_case`。也可用 `analysis_id` 导入已保存的观察。入库和检索默认使用剪映库；明确要求复用自摄库存时，两步均指定 `source_pool="personal"`。
3. 例如口播说「包裹经过扫码」，调用 `search_broll_shots(query="包裹经过扫描器",min_duration_ms=6000,availability="timeline_ready")`，预览后取 `shot_id`。在例子里，成片第 12–18 秒保留原口播。全屏展示用 `{"shot_id":"检索所得ID","at":12,"duration":6}`，上下分屏按场景画面自动定栏高，再加 `"layout":{"kind":"stacked","main":"bottom"}`。无合适镜头时延续讲者画面。
4. 以一个完整动作或意思为一镜，通常留 5–8 秒，需要读字或观察细节时可以更久。卖家风格默认检查 4 秒下限，包括插镜前后的短暂回切。字幕和步骤可在同一构图内依次出现。按项目约定可设 `min_scene_seconds`。

剪映专业版的部分官方视频只能在编辑器预览。`list_jianying_stock_videos` 将本地探测失败的缓存列在 `needs_editor_preview`。在官方面板核对视频画面和可用时长后，给选段填写 `editor_verified_ms`（毫秒）。对于 `editor_only` 镜头，可用 `bind_jianying_stock_selection(selection, shot_ids)` 绑定原生记录。`selection` 是专用官方素材采集稿或其可读取的时间线文件的绝对路径。采集稿内只放从官方面板添加的原始镜头，素材路径须指向剪映的共享缓存。工具按原文件和资源 ID 核对，一次绑定可跨草稿使用，全屏与分屏都保留原生素材身份。若当前版本的采集稿无法读取，镜头维持 `editor_only`。参考稿仅用于分析设计。

检索 `timeline_ready` 可选出 `native_draft` 和 `local_video` 两种镜头。需要后台抽帧预览时筛选 `local_video`。剪映按素材可用状态预览原生镜头，整片 MP4 由剪映导出。

**后台调用顺序**为 `search_broll_shots` → `get_broll_shot` → `place_broll_shots`。第二步返回本地文件或已绑定的原生引用，以及源选段（毫秒）。第三步读取本期的分镜，在草稿目录创建新片。以下是第三步的参数，目标成片时间以秒计。成功回执里的 `readback` 来自生成的草稿文件，可核对轨道、实际时码（微秒）和音量。分屏转码后，轨道媒体的入点可与原片入点不同。

```json
{
  "spec_path": "F:/本期/分镜.json",
  "placements": [{"shot_id": "检索所得ID", "at": 12, "duration": 6, "layout": {"kind": "stacked", "main": "bottom"}}],
  "dry_run": false
}
```

外部 MCP 搜索本机已索引素材。剪映 11.8 助手的在线官方素材召回依赖宿主会话和账户可用额度。供剪映内置助手复用的[分镜技能包源文件](skills/seller-stock-storyboard/SKILL.md)包含三稿的例子、选镜和回读步骤。外部 Agent 可以直接调用 `get_video_workflow(profile="reference",detail="profile")` 获取带时码的设计说明。

[24 秒卖家分镜样例](examples/episodes/seller-shooting-script.json)包含实拍开场、透明论点、场景上下分屏和局部贴纸。先检查本期上传素材，有合适镜头就填 `layout.with.media`，缺镜就按样例的 `stock.query` 搜库。

### 宿主尚未加载 MCP 连接器时

安装后的命令行可以直接发现工具、读取参数或发起调用。下面的命令均在仓库根目录运行，`plan.json` 是传给 `plan_video_edit` 的参数对象。

```powershell
$jy = '.\runtime\python\Scripts\jianying-ai-mcp.exe'
& $jy tools
& $jy tools plan_video_edit
& $jy call plan_video_edit --args-file .\plan.json
```

命令行默认使用安装配置启动 stdio 会话。需要持续 HTTP 连接时，在一个终端运行 `& $jy serve-http --port 8000`，另一个终端使用 `& $jy tools --url http://127.0.0.1:8000/mcp` 或给 `call` 加相同的 `--url`。支持 URL 的宿主可导入 `runtime/installed/mcp-http.json`。

`runtime/python/Scripts/jianying-ai-mcp.exe self-test runtime/installed/mcp-stdio.json` 在两个独立 stdio 会话间搬移素材，核对选段、素材内容、字幕、时间线和隔离草稿。配置后台引擎后，两轮均导出并验收 MP4，结果记录在 `native_mp4_verified`。桌面模式在隔离自检中核对手动交接。见[工作流审查](docs/workflow_review.md)。

草稿生成的历史验证组合为剪映专业版 `10.0.5.13816`、pyJianYingDraft `0.3.0`、MCP Python SDK `1.29.0`。当前依赖 pyJianYingDraft `0.3.1`，以生成新版剪映需要的蒙版结构。原生导出的版本与窗口要求见下文「剪映桌面导出」。

## 目录

- `src/jianying_ai_mcp/`：批处理 MCP 服务
- `skills/jianying-ai-editor/`：可复用 Skill
- [剪映录屏点击变焦 Skill](skills/jianying-click-zoom/SKILL.md) 用于在录屏教程和操作演示里生成可编辑的变焦关键帧。
- `docs/capability_matrix.md`：完整测试结论
- `configs/`：客户端配置样例
- `tests/`：从零生成、参考复用、批量换料及安全边界测试

## MCP 工具

安装后用 `jianying-ai-mcp tools` 列出当前版本的工具，用 `jianying-ai-mcp tools <工具名>` 查看参数。桌面、语音和浏览器等后端的可用状态可用 `get_jianying_capabilities` 查询。

### 工作流与交付

| 工具 | 作用 |
| --- | --- |
| `get_video_workflow` | 按剪辑场景或环节读取操作指南。 |
| `get_jianying_capabilities` | 查看已配置的后端和当前可用能力。 |
| `produce_talking_head` | 实拍目录和原题直接装配口播，可选试编译、建稿或导出并复核。 |
| `produce_ai_video` | 依次拼接已经生成的本地视频，可指定接缝叠化或闪黑，默认保留原声并新建草稿。 |
| `assemble_series_episode` | 根据本地进料与事实表选配单期口播，默认试编译。 |
| `assemble_series_batch` | 按期序批量装配，缺关键证据的期次单独交复核。 |
| `replay_series_episode` | 校验锁定脚本和素材，按原剪序复刻独立草稿。 |
| `plan_video_script` | 保存带成片时码的视听脚本和可执行分镜，为指定场景匹配已索引的库存候选。 |
| `execute_video_script` | 按脚本和确认的镜头选项编排并回读剪映草稿。 |
| `plan_video_edit` | 锁定镜头顺序、源入出点、字幕、风格及素材校验值，生成可迁移配方。 |
| `deliver_video_edit` | 根据配方建立剪映草稿，尝试桌面原生导出并验收 MP4，必要时返回手动导出所需信息。 |

### 素材分析与口播选段

| 工具 | 作用 |
| --- | --- |
| `parse_media_info` | 读取本地媒体的时长、尺寸、编码和音轨信息。 |
| `analyze_video_source` | 从视频或音频获取带时码的文本，按需从视频抽取代表帧。 |
| `get_video_analysis_context` | 按时段和页码读取缓存中的字幕和画面观察。 |
| `save_video_observations` | 保存 Agent 看过代表帧后整理的结构化观察。 |
| `analyze_media_batch` | 批量盘点视频、音频和图片，生成媒体清单、对白索引和预览。 |
| `get_media_batch_context` | 按素材、关键词和时间范围查阅批次内容。 |
| `export_media_batch_transcript` | 从已有批次导出带素材编号和原片时码的完整对白文本。 |
| `prepare_media_assets` | 生成已处理旋转、画幅或帧率的剪辑副本，也可单独提取 WAV。 |
| `find_repeated_takes` | 在批次转写中定位重复口播候选及其原片区间。 |
| `list_episode_takes` | 列出已有转写的素材、时长和对白条数，可限定批次。 |
| `select_episode_take` | 按给定台词匹配候选素材并返回起止时间。 |

### 库存镜头与补充画面

| 工具 | 作用 |
| --- | --- |
| `list_jianying_stock_videos` | 查看剪映共享缓存和指定本地目录中的库存视频，标出需在编辑器预览的素材。 |
| `authorize_jianying_web_stock` | 复用有效会话，或打开官方授权窗口供用户登录。 |
| `search_jianying_web_stock` | 按关键词搜索剪映网页素材，返回候选项。 |
| `get_jianying_web_stock` | 获取选定候选。通过网页版导出时可能创建临时云草稿。 |
| `index_broll_shots` | 把视频选段、来源和画面描述加入库存索引。 |
| `bind_jianying_stock_selection` | 将已索引镜头绑定到剪映采集稿中的原生素材引用。 |
| `search_broll_shots` | 按画面描述、时长和可用状态查询剪映库存或自摄素材。 |
| `get_broll_shot` | 获取指定镜头的源选段、可用状态和本地文件或原生引用。 |
| `place_broll_shots` | 按成片时码在分镜中安排全屏或分屏补充画面，并回读草稿轨道。 |

### 剪映草稿与模板

| 工具 | 作用 |
| --- | --- |
| `list_jianying_presets` | 按类别、关键词和 VIP 标记查找预设，返回可写入清单的名称。 |
| `list_jianying_audio_assets` | 从草稿中列出可引用的音乐、音效、素材 ID 和本地可用状态。 |
| `analyze_reference_draft` | 从明文草稿或本机可读取的加密草稿中提取剪辑蓝图。 |
| `build_draft` | 按内联清单或清单文件从零生成剪映草稿。 |
| `build_from_reference` | 复用参考蓝图，按轨道或片段替换素材和文字。 |
| `batch_from_template` | 用同一模板批量生成多份草稿。 |
| `repair_caption_references` | 校验待修复的字幕引用并输出修复后的 JSON 副本。 |
| `diagnose_jianying_draft` | 只读检查草稿的时间线、素材和引用。 |

`build_draft`、`build_from_reference` 和 `batch_from_template` 默认 `dry_run=true`，在暂存区生成并校验。传 `dry_run=false` 可发布新草稿。

### 时间线、图卡与声音

| 工具 | 作用 |
| --- | --- |
| `list_video_style_presets` | 查看时间线、图卡和浏览器动画可用的包装风格。 |
| `list_video_editing_modules` | 查询构图、字幕和文字标注模块的参数和示例。 |
| `compile_video_timeline` | 编译帧级时间线、剪映清单、SRT，以及按需生成的混音和 OpenFilm 项目。 |
| `compile_episode` | 把整期分镜中的口播、补充画面和动效编译成时间线、剪映清单和字幕。 |
| `create_video_graphic` | 生成带标题、图片和配色的静态图卡。 |
| `create_video_animation` | 用内置样式或自定义 HTML 创建 OpenFilm 动画项目。 |
| `create_media_contact_sheet` | 将本地代表帧、图卡或截图拼成带标签的预览图。 |
| `list_motion_recipes` | 查看开场、章节、流程等 HTML 动效配方的数据字段和默认时长。 |
| `create_motion_clip` | 用动效配方生成 HTML 项目，并可渲染为可入轨的 MP4。 |
| `list_sound_cues` | 列出本地合成音效和适用场景。 |
| `list_narration_voices` | 默认按 `membership` 列出剪映朗读的音色名、性别、特点和权益标记。 |
| `synthesize_narration` | 默认准备「解说小帅」的本地朗读稿和 SRT。点名用 `voice`，要求挑选用 `choose_voice`。`awaiting_jianying_audio` 仍缺剪映实音。 |
| `create_music_bed` | 本地合成指定时长和风格的配乐 WAV。 |

### 渲染、桌面导出与验收

| 工具 | 作用 |
| --- | --- |
| `setup_openfilm_runtime` | 检查 OpenFilm 运行时，按需安装缺少的组件。 |
| `look_openfilm` | 预览本地 OpenFilm 项目的指定时间点或区间，返回截图和检查信息。 |
| `render_openfilm` | 将独立 OpenFilm 工程或指定区间渲染为入轨素材 MP4。 |
| `export_openfilm_draft` | 把 OpenFilm 时间线转换为可编辑剪映草稿，支持暂存和发布。 |
| `probe_jianying_desktop` | 查看剪映安装版本、草稿目录和桌面导出后端状态。 |
| `export_jianying_mp4` | 使用已配置的剪映后台引擎或桌面端导出指定草稿，并校验输出文件。 |
| `review_export` | 复查实际 MP4 的隔帧跳动、黑场、绿屏、综合响度和真峰值。 |
| `verify_audio_dialogue` | 重新转写实际成片或混音，核对指定时段里的关键句。 |
| `master_video_audio` | 对成片做双遍响度处理，保留视频流并复测输出音频。 |

## 制作与剪辑工作流

Agent 根据任务设计画面、叙事和声音，MCP 提供素材信息与编辑工具。`analyze_media_batch` 提供带源时间码的对白和画面预览，配乐和音效可来自本地文件或参考草稿。字体、字幕与转场可逐项选择，预设也可作为起点。开场、流程、对照和片尾可从 `list_motion_recipes` 选择，再用 `create_motion_clip` 填入本期内容。

`get_video_workflow()` 默认返回简述。`section="sources"` 可查素材工具，`section="edit"` 可查时间线编排，`section="finish"` 可查声音、画面和字幕，`section="prompts"` 返回剪辑与设计的分阶段提示词。`profile="animation", detail="profile"` 可查图卡和 HTML 动画接口。工具也可独立调用。

### 按需查找剪辑模块

`list_video_editing_modules()` 返回简短的模块目录。可传 `category="layout"` 查构图、`category="caption"` 查字幕或 `category="callout"` 查文字标注。例如，调用 `list_video_editing_modules(category="layout", module_id="interview_box")` 可读取下方访谈框的参数和示例片段。把选中的片段合并到 `compile_video_timeline` 的参数中，补上时间线名称、素材路径和镜头帧数。用 `get_jianying_capabilities` 检查本机后端状态。

### 带标题、字幕和转场的时间线

`list_video_style_presets` 提供可选风格。`chapter` 记录小节位置并参与转场编排，画面省去小节角标。`list_jianying_presets` 可查询单项资源，`srt_mode="native"` 可生成原生字幕轨。

| `style_preset` | 适合场景 | 剪映字体 | 剪映章节转场 |
|---|---|---|---|
| `editorial` | 知识口播、访谈 | 仓耳舒圆体 W02 | 闪黑 |
| `documentary` | 人物故事、纪实 | 烟波宋 | 叠化 |
| `broadcast` | 资讯、数据盘点 | 优设标题黑 | 向右擦除 |
| `clean` | 教程、产品演示 | 仓耳舒圆体 W02 | 向左擦除 |

需要细调时，在上一镜的 `transition` 填剪映资源名称与时长，在同一镜的 `portable_transition` 填 MP4 对应的 `kind`、偶数帧 `frames` 和可选 `color`。MP4 使用 `dip`、`wipe_left` 或 `wipe_right`。`caption_decoration` 可指定字体、底板、描边、气泡、花字和字幕动画，原生草稿保留对应资源引用。MP4 支持底板、描边与显式指定的 `portable_caption_animation`。需要检查章节衔接时，以 `design.chapter_starts_s` 定位并在切点前后抽帧。

成片需要调整响度时，将已导出的 MP4 交给 `master_video_audio` 并读取回测结果。`verify_audio_dialogue` 归一化标点和繁简，发现相近读音时返回复听线索。

### 访谈构图与文字标注

`compile_video_timeline` 的 `shots[].layout` 可按镜头选择构图。

| `kind` | 画面布局 |
|---|---|
| `full` | 全屏访谈或场景镜头。需要让不同宽高比的原片铺满画面时，可先用 `prepare_media_assets(fit="cover")` 适配目标画幅。 |
| `stacked` | 上方补充画面，下方采访画面。 |
| `interview_box` | 上方画面铺满上区，受访者位于下方居中的描边框内。 |

后两种布局的 `top.source` 指向本地照片或视频。上方素材静音，下方使用镜头 `source` 和原声。上方视频可指定 `source_start_frame` 和 `source_frames`。`top.focus` 与 `bottom_focus` 可分别调整裁切重心，`top_fraction` 可设为 `0.30`–`0.65`，`background` 可用 `#RRGGBB`。工具生成匹配窗格的裁切素材，剪映草稿保留独立的上下画面轨，也可生成 OpenFilm 项目。

`caption_theme="interview"` 使用白字和黑描边，亦可通过 `caption_decoration` 改用黑阴影。`captions[].highlights` 接收原文中的词语，匹配内容显示为暖黄色，也可独立使用。`shots[].overlays[].role` 可选 `person`、`emphasis` 或 `section`，分别用于人物、重点和章节标注。标注是可编辑文字，有默认排版和进出场。可用 `style`、`clip`、剪映 `animations` 或 OpenFilm 的 `portable_animation`、`portable_exit_animation` 覆盖。OpenFilm 退场可选 `fade`、`sink`、`slide_left`、`wipe_out`。

```json
{
  "name": "访谈片段",
  "fps": 25,
  "shots": [{
    "source": "D:/素材/采访.mp4",
    "frames": 100,
    "layout": {"kind": "interview_box", "top": {"source": "D:/素材/产品细节.jpg"}},
    "overlays": [{"role": "person", "text": "受访者 · 产品负责人", "frames": 54}]
  }],
  "caption_theme": "interview",
  "captions": [{"start_frame": 6, "end_frame": 52, "text": "先写清交付标准", "highlights": ["交付标准"]}]
}
```

### 复用剪映曲库和音效

把想用的音乐或音效在剪映中加入参考草稿并保存，然后对此草稿调用 `list_jianying_audio_assets(draft_path=...)`。在 `compile_video_timeline` 的 `bgm` 或 `audio` 传返回的 `draft_path` 和相应条目的 `material_id`。配乐支持循环、音量和对白压低，音效可用 `start_frame` 排到转场或动作所在帧。以下 ID 使用列表返回值。

```json
{
  "bgm": {
    "jianying_audio": {"draft_path": "D:/草稿/音乐参考", "material_id": "曲库素材的 material_id"},
    "volume": 0.24, "duck_volume": 0.1, "loop": true
  },
  "audio": [
    {"jianying_audio": {"draft_path": "D:/草稿/音乐参考", "material_id": "音效素材的 material_id"}, "start_frame": 75}
  ]
}
```

剪映草稿选用的素材保留原生资源标识。`availability="local_file"` 的素材可用于离线混音和 OpenFilm。`availability="editor_reference"` 的素材由剪映在打开草稿时解析，实际可用性取决于客户端、账号和资源状态。读取加密参考草稿需要配置本机读取器。

### 分镜编译：一期片子一份节拍表

口播 + 图形包装的短片（观点口播、访谈、知识类）用 `compile_episode`。Agent 只写编辑意图，渲染、排帧、字幕、音效和配乐由工具完成。beat 有三种：

- 口播：`{"kind":"talk","source":"<绝对路径>","start":0.0,"end":6.5,"text":"台词"}`
- 其他画面：`{"kind":"media","source":"<B-roll、录屏或生成视频>","start":0,"end":4}`，默认静音
- 片尾总结卡 `{"kind":"graphic","role":"summary","recipe":"quote","data":{...},"seconds":2.6}`

上下分屏在上栏呈现场景，在下栏保留主讲。

```json
{"kind": "talk", "source": "D:/素材/口播.mp4", "start": 12.0, "end": 21.6, "text": "……",
 "layout": {"kind": "stacked", "main": "bottom",
            "with": {"media": {"source": "D:/素材/装箱.mp4", "start": 4.0}}}}
```

正文 `point_overlay={items:[{title,at},...]}` 在全屏口播上逐项淡入透明论点。卡片成功入轨时该拍只显示卡片，放不下时沿用字幕设置。`chapter` 标记剪点。全屏 HTML 用于片尾总结，片尾第一拍标 `"role": "summary"`。

总结段可以只放卡片、用主讲原声：graphic beat 加 `"voice": {"source": ..., "start": ..., "end": ..., "text": ...}`，工具裁出这段人声放到旁白轨，字幕跟着这段话走。

```json
{"kind": "graphic", "recipe": "compare", "role": "summary",
 "voice": {"source": "D:/素材/口播.mp4", "start": 142.0, "end": 154.0, "text": "……"},
 "data": {"title": "最好的结构", "left": {...}, "right": {...}}}
```

```json
{
  "name": "美工是外包还是自己养",
  "fps": 30, "width": 1080, "height": 1920,
  "style_preset": "editorial",
  "caption_theme": "interview",
  "caption_punctuation": "spaced",
  "caption_keywords": ["外包", "自养", "需求表"],
  "transitions": "auto",
  "music": {"preset": "warm", "volume": 0.16, "duck_volume": 0.07},
  "beats": [...]
}
```

`compile_episode(spec)` 返回 `manifest_path`、`srt_path`、`mix_path`、每拍起止时间 `episode.beats` 和 `warnings`，需要发布到剪映首页时调用 `build_draft(manifest_path=..., dry_run=false)`。同一套分镜换掉 `text` 和 `data`，就能批量产出同一包装风格的不同期。音效按 beat 自动落位，`sfx` 可覆盖默认映射，`false` 关闭该拍音效。

字幕按分句断行，不会出现行首标点。默认去掉逗号、句号等停顿标点，保留问号、叹号和引号（`caption_punctuation` 可选 `spaced`、`keep`、`strip`）。字幕跟随包装预设，未指定包装时用仓耳舒圆体 W02。带 90° 旋转标记的竖拍素材，全屏使用时只转码用到的区间，生成竖正副本。

分镜字幕默认字号 11.5。`caption_zone="auto"` 按源时间窗寻找遮挡较少的区域，也可按拍指定 `caption.zone` 或 `y`。

- 默认按语义选择呈现方式，普通陈述用单句。
- 用 `caption.mode="stack"` 将有自然停顿的长句或递进分点放入预留的上下行，依次整句淡入。`"blocks"` 按字宽排，放不下时转为上下排列。
- 用 `caption.mode="words"` 强调短句，有词级时码时逐词累加。只有句级时码时保留原句入点。标注 `highlights` 后可在重点入点使用轻提示音。`caption_sfx` 接受 `false` 或来自剪映草稿的 `{draft_path, material_id}`。

`caption_keywords` 和拍上的 `highlights` 出现在字幕里时标黄。`transitions: "auto"` 在画面类型变化处自动加短转场，同机位口播保持硬切。可设 `all`、`none`，或用 `transition: false` 关掉单拍。

`list_motion_recipes` 列出可用配方、角色及参数，`create_motion_clip` 单独渲染一条用于预览。渲染结果按生成页面内容寻址缓存：改动配方实现后旧缓存自动失效。

### 新增或修改剪辑模块

[editing_modules](src/jianying_ai_mcp/editing_modules/) 的 `layouts`、`captions` 和 `callouts` 子包分别维护构图、字幕和文字标注。新增模块时，在对应子包创建文件，把执行逻辑、短说明、参数和可用示例放在一起，再到同一子包注册。修改现有模块时，在对应文件更新实现和说明，保持已在时间线中使用的模块 ID 与旧参数兼容。验证模块能被查询，并用示例编译一次时间线，检查对应画面轨或文字轨。

## 安装入口和兼容环境

Windows 使用文首的[安装指令](#给-ai-的安装指令)。已有 uv 的环境也可从仓库执行 `uv run --locked --python 3.12 jianying-ai-mcp setup`。命令返回生成的客户端配置路径。运行 `doctor` 或调用 `get_jianying_capabilities` 可查看本机媒体工具、语音模型、字体和浏览器状态。首次安装或补装都使用同一入口。

Python 的主环境和桌面 CLI 分别使用自己的 uv 锁。Node 来自 Python wheel，OpenFilm 与 Playwright 使用包内 npm 锁。安装阶段下载对应的 Chromium、固定提交的 Whisper large-v3-turbo 权重及 Noto Sans/Serif SC 字体，校验字体 SHA-256，并实际启动浏览器、加载语音模型。生成的绝对路径配置可用于从其他工作目录启动的客户端。

Skill 位于 `skills/jianying-ai-editor`。未安装 Skill 的客户端可通过 `get_video_workflow` 读取同一工作方式。下载 URL 素材需要能访问源站。剪映首页发布、桌面导出及在线素材依赖本机应用和对应账号权限。

**旧版调用迁移**　通用旁白工具省略 `backend` 时改用剪映本地交接。只有用户明确要求使用其他语音服务时才选择它。沿用旧的 Windows 本地 WAV 流程请显式传 `backend="sapi"`。指定 `backend="edge"` 会向在线服务提交文案。两者均不可冒充剪映音色。

## OpenFilm 集成

1. `look_openfilm(project_path, start=2.5)` 预览指定时刻。也可传 `start` 和 `end` 检查一段，或省略时间查看整片。
2. 工程中的独立图卡可用 `render_openfilm(project_path, fps=30)` 制成素材，按实际帧率入轨。成片交给剪映原生导出。
3. `export_openfilm_draft(project_path)` 将整个时间线导出到 MCP 工作区。确认后传 `publish=true`，直接写入 `JIANYING_DRAFT_ROOT` 中的新目录。默认 `media="copy"` 复制素材，选择 `link` 时需保留原文件。工程导出固定使用 OpenFilm `0.4.1` 适配，复杂网页镜头与目标编辑器不支持的效果会成为渲染素材。

`project_path` 是含有 `film.html` 的本地绝对目录。OpenFilm 会执行自己的网页镜头并写入项目缓存，所以使用你信任的项目。安装入口已准备工作流使用的浏览器和运行时。

`review_export` 也可以独立检查剪映导出的 MP4。`start`、`end` 以秒为单位，单次最长检查 10 分钟，可通过 `max_frames` 控制抽样帧数。黑场和响度为自动检测指标，画面排版与字幕正确性可以通过返回的预览帧抽检。若 `alternating_segments` 非空，暂停播放与交付，先按时码和 `regions` 检查固定轴位置与往返跳动。`max_frames=0` 可只做数值检查，不返回预览图。

## 剪映桌面导出

### Windows 后台导出

`export_jianying_mp4` 和 `deliver_video_edit` 优先使用已配置的后台引擎。同一台机器可以日常使用剪映 11.8，单独准备 11.6.0.14552 的运行库供导出。将匹配发行包的 `jy-draftc.exe` 放在 `JIANYING_RUNTIME_HOME/headless-export/`，将剪映 11.6.0.14552 版本目录内的文件和资源放在其 `engine/` 子目录（应有 `engine/videoeditor.dll`）。也可用 `JIANYING_HEADLESS_HOME` 指定包含这两项的目录。项目随附的草稿解密工具仅供读取草稿。[jy-draftc 发行包](https://github.com/wenshui330/jy-draftc/releases/tag/v11.6.0.14552-26101320) · [剪映安装包与校验值](https://github.com/microsoft/winget-pkgs/blob/master/manifests/b/ByteDance/JianyingPro/11.6.0.14552/ByteDance.JianyingPro.installer.yaml)

调用 `probe_jianying_desktop` 查看 `headless_export.ready`。仓库环境也会从 `runtime/installed/headless-export/` 发现引擎。用 `export_jianying_mp4(draft_name="草稿目录名", resolution="original", framerate=30)` 按原画布宽高导出，此选项需要后台引擎。后台任务复制草稿到独立目录，按素材原路径渲染，核对成片画幅、时长和帧率。成功结果含 `adapter="windows_headless"` 和 `output_path`。后台配置或草稿不兼容时返回 `manual_export_required`，由用户决定是否打开桌面。11.6 引擎支持的草稿结构版本上限为 189.0.0，依赖在线音乐、独立子时间线及较新编辑器功能的工程需要另行核对。

后台导出在临时副本里绑定三款工作流字幕字体的剪映缓存文件。缺少相应字库时，回执会列出待下载的字体。

### 桌面窗口导出

安装入口在 Windows 和 macOS 为 `jianying-tool 0.5.0` 建立独立环境，并把 CLI 路径写入生成的配置。使用自定义草稿库或非默认安装时，可指定 `JIANYING_DRAFT_ROOT` 和 `JIANYING_EXE`。macOS 桌面导出需要系统辅助功能权限。

1. 调用 `probe_jianying_desktop`，查看 CLI 版本、草稿目录和 `desktop_export_ready`。Windows 的上游基线是 `11.4.2.14459`，截图模板使用 100% 显示缩放。macOS 基线是 `5.5.0`。探测结果基于安装信息，实际窗口和导出参数在执行时校验。
2. 调用 `diagnose_jianying_draft(draft_path=...)` 检查本地绝对草稿路径。调用成功时看 `ok`、`errors` 和 `warnings` 判断工程状态。它也可以检查仍在工作区的明文草稿。
3. 把草稿发布到剪映目录，保持剪映窗口可交互，并停在首页或打开目标草稿。确认后调用 `export_jianying_mp4(draft_name=..., resolution="1080P", framerate=30)`。工具会预检草稿，使用唯一文件名等待导出完成，再用 ffprobe 检查 MP4、视频时长、分辨率短边和帧率。特殊画幅如果短边与所选档位不符，工具会明确报告校验失败，并保留导出文件以便检查。
4. 把返回的 `output_path` 交给 `review_export` 检查实际画面和响度。

同一用户的多个本地 MCP 进程共享桌面导出锁。桌面导出会占用剪映窗口。超时中止 CLI 后，剪映里的渲染可能继续，请检查窗口和本次输出目录后再重试。

Windows 6.x 及以下走 UI Automation，7.x 至 11.x 按窗口与导出控件尝试匹配，macOS 5.x 走辅助功能。已发表的现代 Windows 和 macOS 实测基线分别是 11.4.2.14459 和 5.5.0。发起导出时需要可交互界面，随后工具等待文件完成。无法驱动时返回 `manual_export_required`，向用户转达草稿名、路径和原因。

## 模块规范

`server.py` 注册工具并启动传输。`mcp_tools/` 按能力状态、草稿、媒体、OpenFilm、剪映桌面分组。MCP 入口统一通过 `common.run_tool` 加载配置并返回 `success`，失败时返回 `error_type` 和 `error`。耗时的本地检查与渲染作业在线程中执行。

草稿、原生字幕、素材预设、媒体探测、成片检查和 OpenFilm 均有各自的业务模块。业务代码接收 `Settings`，可以直接测试，无需启动 MCP。OpenFilm 渲染和草稿导出复用同一个运行时和进程入口。新增工具在对应分组声明 `TOOLS`，底层模块保持对 MCP 的独立性。

## 环境变量

- `JIANYING_DRAFT_ROOT`：剪映草稿根目录
- `JIANYING_MCP_WORK_ROOT`：暂存和参考蓝图目录
- `JIANYING_EXE`：剪映程序路径，用于检测版本
- `JIANYING_DRAFT_CRYPTO`：可选的 `jy-draftc.exe` 兼容读取器；启用加密草稿学习/复制
- `JIANYING_MCP_TRANSPORT`：默认 `stdio`，也可使用 `sse` 或 `streamable-http`
- `JIANYING_FFMPEG` / `JIANYING_FFPROBE`：视频观察器使用的可执行文件
- `JIANYING_OPENFILM_CLI` / `JIANYING_OPENFILM_EXE`：可选的 OpenFilm npm CLI 路径及 Node.js 可执行文件
- `JIANYING_OPENFILM_BROWSER_CHANNEL`：OpenFilm 预览和渲染使用的可选浏览器通道
- `JIANYING_TOOL_EXE`：可选的独立环境 `jianying` CLI 路径，可从 `PATH` 发现
- `JIANYING_YT_DLP`：可选，仅 URL 输入需要
- `JIANYING_WHISPER_MODEL` / `JIANYING_WHISPER_LANGUAGE`：本地模型目录或模型名及可选语言提示
- `JIANYING_WHISPER_ALLOW_DOWNLOAD`：设为 `1` 才允许本地后端首次下载模型权重
- `GROQ_API_KEY` / `OPENAI_API_KEY` 用于云端转写。视频观察的 `transcription="auto"` 优先使用配置好的本地模型，缺少本地模型时可按已设置的密钥选择云端。剪辑配方默认使用本地 Whisper。

ffmpeg/ffprobe 优先使用显式配置，其次使用安装包中的二进制，再查找系统 PATH。云端转写会发送从素材中提取的压缩音频。需要在本地完成转写时，指定 `transcription="local"`。

## 加密草稿读取

剪映保存后的 `draft_content.json` 可能是加密文本。0.3 通过已审计的 MIT 开源 `jy-draftc` 接口调用本机剪映目录中的 `videoeditor.dll`，支持分析、参考复制和批量换料。读取时会先复制到一次性工作目录，解密结果用完即删，绝不原地改写参考草稿。

Windows x64 安装包包括由[仓库源码](native/jy_draft_crypto.cpp)构建的读取器和 MIT 许可。它使用本机剪映同版本的 DLL；已有独立读取器也可通过 `JIANYING_DRAFT_CRYPTO` 指定。先调用 `get_jianying_capabilities`，确认 `encrypted_draft_reader.available=true` 再读取加密草稿。

## 视频理解

优先使用原话找主题。只需对白时用 `analyze_video_source(detail="transcript", transcription="local")`，批量盘点也可用 `max_preview_frames=0`。本地批量转写会按可用 CPU 核心数单路或双路处理音轨，复用原片与模型配置相同的转写。回执通过 `transcript_cache_hits` 显示命中数。需要看画面时，先看拼图，再用 `start/end`、`max_frames` 和 `resolution` 局部复查。Agent 实际读取过的代表帧可通过 `save_video_observations` 保存结论。

当前为语句级字幕时间戳，不是逐字强制对齐；代表帧也不是完整逐帧视频流。快动作、口型级同步、音乐节拍仍需专用分析器。

配置格式见 [OpenCode 配置](configs/opencode.example.json) 和 [通用 stdio 配置](configs/mcp-stdio.example.json)。

## 验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试前可使用 [测试与反馈清单](docs/testing_guide.md)。

## 当前边界

旁白、原创配乐和 Whisper 转写通过独立后端生成本地媒体，可导入剪映轨道。剪映已选曲库和音效素材可从参考草稿复用，在线目录和节拍卡点由剪映管理。桌面成片导出需要配置可选后端并通过版本检查。参考草稿支持明文 JSON，配置本地读取器后也可处理有权访问的剪映加密草稿。

蒙版、底层视频轨的纯色或模糊背景，以及视频和音频片段的音量关键帧可通过 `build_draft(..., allow_experimental_effects=true)` 试用。当前已覆盖草稿结构测试，剪映显示和播放效果需在目标版本抽检。字段见[编辑清单](skills/jianying-ai-editor/references/manifest-schema.md#实验性效果)。

`build_draft` 的 SRT 导入可通过 `srt_imports[].mode="native"` 生成独立的原生字幕轨，默认 `mode="text"` 保持普通文本轨行为。原生字幕已验证草稿结构，打开和统一编辑效果需在目标剪映版本确认。

实际可用性以工具结果和草稿回读为准。`doctor` 保留历史验证基线，`probe_jianying_desktop` 用于排查原生导出后端。

## 参考项目

### 上游与主要依赖

| 项目 | 本仓库用法 | 仓库和发布包 |
| --- | --- | --- |
| Jianying AI MCP（Xanthus-Sanslab） | 本仓库的直接上游，提供原有 MCP、视频观察和草稿工作流。 | [GitHub](https://github.com/Xanthus-Sanslab/jianying-ai-mcp) |
| OpenFilm `0.4.1`（MIT） | 通过 npm 安装的 HTML 视频预览、渲染和草稿导出后端。剪映原生字幕结构也参考了该版本的导出实现。 | [GitHub](https://github.com/openfilm/openfilm) · [npm](https://www.npmjs.com/package/openfilm/v/0.4.1) · [许可证](https://github.com/openfilm/openfilm/blob/v0.4.1/LICENSE) |
| pyJianYingDraft `0.3.1`（Apache-2.0） | Python 草稿库，提供时间线、轨道、媒体片段和预设定义。 | [GitHub](https://github.com/GuanYixuan/pyJianYingDraft) · [PyPI](https://pypi.org/project/pyjianyingdraft/0.3.1/) · [许可证](https://github.com/GuanYixuan/pyJianYingDraft/blob/0.3.1/LICENSE) |
| jianying-tool `0.5.0`（Apache-2.0） | 独立安装的剪映桌面 CLI，用于版本探测和原生导出。 | [PyPI](https://pypi.org/project/jianying-tool/0.5.0/) |
| jy-draftc（MIT） | 本地加密草稿读取器的原生接口来源。 | [GitHub](https://github.com/wenshui330/jy-draftc) · [随附许可证](native/LICENSE.jy-draftc) |
| claude-video（MIT） | 视频观察与转写流程的参考。第三方声明保留了 Bradley Bonanno 的署名。 | [GitHub](https://github.com/bradautomates/claude-video) · [许可证](https://github.com/bradautomates/claude-video/blob/main/LICENSE) |
| MCP Python SDK（MIT） | 通过 FastMCP 注册工具并提供服务端传输。 | [GitHub](https://github.com/modelcontextprotocol/python-sdk) · [PyPI](https://pypi.org/project/mcp/) |

### 工作流参考

- 草稿的创建、编辑和保存流程参考 [VectCutAPI](https://github.com/sun-guannan/VectCutAPI/blob/main/mcp_server.py)。
- 可重开的声明式时间线参考 [FableCut](https://github.com/jcpsimmons/fablecut)。
- 本地媒体盘点、渲染与成片检查流程参考 [video-mcp](https://github.com/MHughesDev/video-mcp)。

## 许可证

本分支中由 CM-Silence 有权授权的原创贡献采用 **MIT**。使用、修改或再分发时应保留版权与许可声明。适用范围和完整条款见 [LICENSE](LICENSE)。

直接上游的公开主分支目前只找到部分代码的许可声明。继承代码的再分发仍须依据上游的适用许可或权利人的授权。公开发布包含这些代码的版本前，请向上游权利人确认其余继承代码的授权。[上游第三方声明](https://github.com/Xanthus-Sanslab/jianying-ai-mcp/blob/main/THIRD_PARTY_NOTICES.md)

`pyJianYingDraft` 和 `jianying-tool` 的 Apache-2.0 条款继续适用于各自的依赖。随发行物再分发第三方代码、二进制或字体时，按各自的许可保留声明和许可文本。再分发 Apache-2.0 组件及其修改时，按第 4 条保留适用的署名和 `NOTICE`，并标明修改过的文件。现有归属记录和相关条款见文末链接。[第三方声明](THIRD_PARTY_NOTICES.md) · [Apache-2.0 条款](https://www.apache.org/licenses/LICENSE-2.0)
