"""Join already-generated local videos in the supplied order."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .config import Settings, workspace_settings
from .desktop_export import export_or_handoff
from .draft_ops import _child, build_manifest
from .media_info import parse_media_info
from .media_prepare import _visual_filter, run_ffmpeg
from .production_graphics import absolute_file, create_output_folder


class ClipTransition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    after: int = Field(ge=1, description="在第几段之后转场，从 1 开始，不能选最后一段。")
    name: Literal["叠化", "闪黑"]
    duration_s: float = Field(default=0.4, ge=0.1, le=1, description="秒数，不能超过相邻较短片段。")


def _transition_clip(settings: Settings, folder: Path, canvas: dict, segments: list, join: ClipTransition) -> dict:
    # The headless renderer accepts native transition metadata but silently cuts.
    # Hold only the missing handles, keeping both live halves aligned to the original audio.
    left, right = segments[join.after - 1:join.after + 1]
    fps = canvas["fps"]
    span = round(join.duration_s * 1_000_000)
    frames = max(3, (span * fps + 999_999) // 1_000_000)
    first = (left["duration"] - span // 2) / 1_000_000
    fit = _visual_filter(canvas["width"], canvas["height"], "contain", fps, video=True)
    base = f"{fit},setsar=1,format=gbrp,settb=1/{fps},setpts=PTS-STARTPTS"
    # FFmpeg's fadeblack holds black before the cut. Centre the dip on the actual splice.
    effect = "fade" if join.name == "叠化" else "custom:expr='A*max(2*P-1,0)+B*max(1-2*P,0)'"
    graph = (f"[0:V:0]{base},tpad=stop_mode=clone:stop={frames}[outgoing];"
             f"[1:V:0]{base},tpad=start_mode=clone:start={frames // 2}:stop_mode=clone:stop={frames}[incoming];"
             f"[outgoing][incoming]xfade=transition={effect}:duration={(frames-1)/fps:.6f}:offset=0[video]")
    output = folder / f"join-{join.after}.mp4"
    run_ffmpeg(settings, [
        "-protocol_whitelist", "file", "-ss", f"{first:.6f}", "-i", left["source"],
        "-protocol_whitelist", "file", "-i", right["source"],
        "-filter_complex", graph, "-map", "[video]", "-an", "-frames:v", str(frames),
        "-c:v", "libx264", "-preset", "fast", "-crf", "14", "-pix_fmt", "yuv420p", str(output),
    ])
    return {"source": str(output), "start": right["start"] - span // 2, "duration": span, "volume": 0.0}


def produce_ai_video(
    settings: Settings, clips: list[str], *, name: str | None = None, workspace: str | None = None,
    transitions: list[ClipTransition | dict] | None = None, delivery: Literal["draft", "mp4"] = "draft",
) -> dict:
    if not isinstance(clips, list) or not clips:
        raise ValueError("clips 需要按播放顺序填写本地视频文件列表")
    if delivery not in ("draft", "mp4"):
        raise ValueError("delivery 只接受 draft 或 mp4")
    if transitions is not None and not isinstance(transitions, list):
        raise ValueError("transitions 需要转场列表")
    joins = {}
    for item in transitions or []:
        join = ClipTransition.model_validate(item)
        if join.after >= len(clips) or join.after in joins:
            raise ValueError(f"第 {join.after} 段后没有下一段或已指定转场")
        joins[join.after] = join

    settings = workspace_settings(settings, workspace)
    paths = [absolute_file(source, f"第 {i} 段") for i, source in enumerate(clips, 1)]
    draft_name = name if name is not None else f"AI视频-{uuid4().hex[:8]}"
    # Avoid rendering orphaned transition clips for an already occupied name.
    target = _child(settings.draft_root, draft_name)
    if target.exists():
        raise FileExistsError(f"草稿已存在，请换一个名称或省略 name：{target}")
    segments, timeline, metadata = [], [], {}
    cursor = 0
    for index, path in enumerate(paths, 1):
        if path not in metadata:
            metadata[path] = parse_media_info(settings, str(path))["media_info"]
        info = metadata[path]
        seconds = info["video_duration"] if info["video_duration"] is not None else info["duration"]
        width, height = info["display_width"], info["display_height"]
        if info["type"] != "video" or not width or not height or not seconds or seconds <= 0:
            raise ValueError(f"第 {index} 段缺少有效画面或视频时长：{path}")
        if index == 1:
            rate = round(info["frame_rate"] or 30)
            fps = rate if rate in (24, 25, 30, 50, 60, 120) else 30
            canvas = {"width": width + width % 2, "height": height + height % 2, "fps": fps}
        duration = round(seconds * 1_000_000)
        if duration < round(1_000_000 / fps):
            raise ValueError(f"第 {index} 段不足一帧：{path}")
        join = joins.get(index - 1)
        if join and join.duration_s > min(duration, segments[-1]["duration"]) / 1_000_000:
            raise ValueError(f"第 {join.after} 段后的转场时长不能超过相邻较短片段")
        segments.append({"source": str(path), "start": cursor, "duration": duration, "volume": 1.0})
        timeline.append({"source": str(path), "start_s": cursor / 1_000_000,
                         "duration_s": duration / 1_000_000, "has_audio": info["has_audio"]})
        cursor += duration

    tracks = [{"name": "主画面", "type": "video", "segments": segments}]
    if joins:
        folder = create_output_folder(settings, "ai-video")
        overlays = [_transition_clip(settings, folder, canvas, segments, joins[i]) for i in sorted(joins)]
        tracks.append({"name": "转场", "type": "video", "segments": overlays})
    draft = build_manifest(settings, {
        "draft": {"name": draft_name, **canvas},
        "tracks": tracks,
    })
    result = {**draft, "status": "draft", "canvas": canvas, "duration_s": cursor / 1_000_000,
              "clips": timeline, "transitions": [joins[i].model_dump() for i in sorted(joins)]}
    if joins:
        result["transition_dir"] = str(folder)
    if delivery == "draft":
        return result
    exported = export_or_handoff(settings, draft["draft_name"], headless_only=True,
                                 resolution="original", framerate=fps)
    if not exported["success"]:
        return {**result, **exported}
    result.update(status="exported", mp4_path=exported["output_path"], media_info=exported["media_info"])
    if any(clip["has_audio"] for clip in timeline) and not exported["media_info"]["has_audio"]:
        result.update(success=False, status="audio_review_required", error="原片有声，但导出的 MP4 缺少音轨，请检查草稿。")
    return result
