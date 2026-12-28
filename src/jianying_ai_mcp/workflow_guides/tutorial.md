# 教程与录屏演示

单条软件或恐怖游戏录屏先调 `inspect_screen_recording(source, genre, workspace)`，题材用 `software` 或 `horror`。有定稿传 `script_lines`，按 `candidate_sheets` 和游戏的 `sequence_sheets` 复核原图。依赖画面原文的关键短词填入 `on_screen`。只填事实和时码，交给 `produce_screen_video` 先看 `plan`，再出 `preview`。有真人讲解的录屏用 `use_source_speech=true`。新增配音默认为剪映解说小帅，点名填 `voice_name`，要求挑选才用 `choose_voice` 和 `membership` 返回名字与特点。需配音时，真实朗读齐全后才做 `mp4`。沿用同一工作目录。

## 其他教程

`analyze_video_source` 可在选定的时间段提高采样密度和分辨率，方便核对按钮、代码、光标和操作反馈。

用旁白、局部放大、文字标注或内置步骤卡展示操作。`look_openfilm` 和 `review_export` 可按时间抽查画面，在目标画幅确认按钮和字幕可读。
