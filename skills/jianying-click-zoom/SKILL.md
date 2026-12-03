---
name: jianying-click-zoom
description: 将录屏中的关键点击转为剪映专业版中可编辑的缩放和位置关键帧。用于软件教程、后台操作演示，或在口播中突出录屏里的按钮和菜单。支持已有录屏和点击记录，也可在 Windows 上录制主屏并生成配套记录。
---

# 剪映录屏点击变焦

1. 使用已有录屏和对应的点击 JSON。如果只有视频，先查看画面，再把需要强调的时刻和位置写入 JSON。时间以原录屏开头为零点，坐标以画面左上角为原点。用像素位置除以画面宽高，转换成 0 到 1 的坐标。
2. 用户需要现场录制时，在可交互的 Windows 终端运行 `scripts/record_clicks.py`，由用户在倒计时后操作，按 Ctrl+C 停止并保存。录制主屏画面和鼠标左右键按下的位置。需要原声时，先用用户的常用录制工具录好声音，再从视频标记关键点击。
3. 按教程重点挑选点击。用 `"selected": false` 跳过双击、重复确认和与讲解无关的点击，也可直接删掉这些记录。默认放大 1.5 倍，在点击时到达，再停留和恢复。边缘点击会限制平移，避免露出画布。
4. 运行 `scripts/make_manifest.py`，将生成的绝对路径传给 `build_draft(manifest_path=..., dry_run=true)` 校验结构。交付剪映草稿时，用新草稿名调用 `dry_run=false`，再用 `analyze_reference_draft(include_edit_details=true)` 回读视频片段的缩放、X 和 Y 三组关键帧。在剪映按片头、点击和恢复三个位置预览。只有结构检查时，把画面效果标记为待目检。

点击记录示例

```json
{"clicks":[{"time_s":2.4,"x":0.82,"y":0.21},{"time_s":5.1,"x":0.57,"y":0.73,"selected":false}]}
```

在本期项目目录运行以下命令。将 `$skillScripts` 设为本 Skill 的 `scripts` 绝对路径。若 FFmpeg 或 ffprobe 不在 PATH，分别传 `--ffmpeg` 或 `--ffprobe`。

```powershell
python "$skillScripts/record_clicks.py" "./后台操作.mp4"
python "$skillScripts/make_manifest.py" "./后台操作.mp4" "./后台操作.clicks.json" "./变焦清单.json" --name "后台操作变焦"
```

默认保留来源画幅与视频自带的音频。若要剪取录屏的一段，传 `--start` 和 `--end`（原片秒数），点击记录仍使用原片时码。用 `--scale`、`--hold`、`--ramp` 和 `--min-gap` 调整观看节奏。竖屏混剪时，将清单作为录屏段的编辑依据，按目标构图重新确认焦点。

录制终端可以最小化，传 `--seconds 60` 可自动停止。采集的是主屏实际显示的画面，演示窗口需保持可见，桌面需保持解锁。生成关键帧及写入草稿可以在后台完成。
