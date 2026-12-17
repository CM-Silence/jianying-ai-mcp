"""Place selected footage in program time while keeping the primary edit and mix intact."""
from __future__ import annotations

import math
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from PIL import Image, ImageChops, ImageOps

from .broll_library import resolve_broll_shot
from .config import Settings
from .editing_modules.layouts import InterviewLayout, read_interview_layout
from .jianying_stock import is_stock_scene, register_stock_scene, stock_origin, stock_roots, web_stock_record
from .media_info import parse_media_info
from .media_prepare import needs_upright_copy, run_ffmpeg
from .native_stock import stock_panel
from .overlay_media import alpha_decoder, overlay_compositing
from .production_graphics import ProductionError, absolute_file, write_contact_sheet
from .production_layouts import draw_layout_background, fit_scene_split, overlap_panel, prepare_layout_panel
from .scene_aperture import PRINT_RECT, REVEAL
from .scene_continuity import RECTS
from .scene_timing import fit_source_duration, read_scene_speed
from .speaker_scenes import animate, cutout_layers
from .stock_scene import stock_scene_crop


def _seconds(value: Any, label: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ProductionError(f"{label} 需要非负有限秒数")
    return float(value)


def inset_rect(raw: dict, width: int, height: int) -> tuple[int, int, int, int]:
    rect = raw.get("rect")
    if raw.keys() - {"kind", "rect", "blend"} or not isinstance(rect, list) or len(rect) != 4:
        raise ProductionError("inset 需要 rect=[左,上,宽,高]，各项为画布比例")
    if "blend" in raw and raw["blend"] not in ("alpha", "screen", "opaque"):
        raise ProductionError("inset.blend 支持 alpha、screen、opaque")
    left, top, w, h = (_seconds(value, "inset.rect") for value in rect)
    if left + w > 1.000001 or top + h > 1.000001:
        raise ProductionError("inset.rect 超出了画布")
    x, y = round(left * width), round(top * height)
    right, bottom = round((left + w) * width), round((top + h) * height)
    if not (0 <= x < right <= width and 0 <= y < bottom <= height):
        raise ProductionError("inset.rect 的宽高须为正且位于画布内")
    return x, y, right - x, bottom - y


def _layout(row: dict, width: int, height: int) -> InterviewLayout | None:
    raw = row["layout"]
    if not isinstance(raw, dict):
        raise ProductionError("broll.layout 需要包含 kind 的对象")
    if raw == {"kind": "full"}:
        return None
    if raw.keys() - {"kind", "main", "split", "focus", "broll_focus", "fit", "background", "feather", "rect"}:
        raise ProductionError("broll.layout 支持 kind、main、split、focus、broll_focus、fit、background、feather")
    layout = {k: raw[k] for k in ("kind", "main", "background", "feather", "rect") if k in raw}
    if "split" in raw:
        layout["top_fraction"] = raw["split"]
    if "focus" in raw:
        layout["bottom_focus"] = raw["focus"]
    layout["top"] = {"source": row["source"], "fit": raw.get("fit", "cover")}
    if "broll_focus" in raw:
        layout["top"]["focus"] = raw["broll_focus"]
    resolved = read_interview_layout(layout, width, height, "broll")
    automatic = raw.get("split", "auto") == "auto"
    if resolved and "scene_size" in row and (automatic or row.get("stock_scene")):
        resolved = fit_scene_split(resolved, row["scene_size"], width, height, automatic=automatic)
    return resolved


def plan_broll(
    settings: Settings, rows: list[dict] | None, *, fps: int, total_frames: int, width: int, height: int,
    seen_stock_scenes: set | None = None,
) -> list[dict[str, Any]]:
    """Resolve the indexed source and validate both the program and source windows."""
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ProductionError("broll 必须为数组")
    planned = []
    info_by_path = {}
    if seen_stock_scenes is None:
        seen_stock_scenes = set()
    roots = stock_roots(settings)
    for index, item in enumerate(rows):
        label = f"broll[{index}]"
        if not isinstance(item, dict) or item.keys() - {"shot_id", "source", "source_start", "at", "duration", "layout", "speed"}:
            raise ProductionError(f"{label} 支持 shot_id 或 source、source_start、at、duration、layout、speed")
        if ("shot_id" in item) == ("source" in item):
            raise ProductionError(f"{label} 需要 shot_id 或 source 其中之一")
        at = _seconds(item.get("at"), f"{label}.at")
        duration = _seconds(item.get("duration"), f"{label}.duration")
        first, last = round(at * fps), round((at + duration) * fps)
        if first >= last or last > total_frames:
            raise ProductionError(f"{label} 的成片区间须至少一帧且位于时间线内")
        record = None
        if "shot_id" in item:
            if not isinstance(item["shot_id"], str) or not item["shot_id"].strip():
                raise ProductionError(f"{label}.shot_id 必须为非空文字")
            record = resolve_broll_shot(settings, item["shot_id"])
            if record["availability"] == "editor_only":
                raise ProductionError(f"{label} 是已在剪映预览的官方素材，当前文件仅支持编辑器播放。"
                                      "请先绑定官方素材采集稿，或用 availability=timeline_ready 检索。")
        path = str(absolute_file(record["source"] if record else item["source"], label))
        native = record is not None and record["availability"] == "native_draft"
        stock = record.get("source_pool") == "jianying" if record else bool(stock_origin(roots, Path(path)))
        provenance = record or web_stock_record(settings, Path(path))
        if native:
            info = {"type": "video", "duration": record["duration_us"] / 1_000_000}
        else:
            if path not in info_by_path:
                info_by_path[path] = parse_media_info(settings, path)["media_info"]
            info = info_by_path[path]
        if info["type"] not in {"image", "video"}:
            raise ProductionError(f"{label} 需要含画面的视频或图片")
        source_start = _seconds(item.get("source_start", record["start_ms"] / 1000 if record else 0),
                                f"{label}.source_start")
        source_us = round(source_start * 1_000_000)
        target_us = round(last * 1_000_000 / fps) - round(first * 1_000_000 / fps)
        speed = read_scene_speed(item.get("speed"), f"{label}.speed")
        layout = item.get("layout", {"kind": "full"})
        is_inset = isinstance(layout, dict) and layout.get("kind") == "inset"
        if record and source_us < record["start_ms"] * 1000:
            raise ProductionError(f"{label} 源入点早于索引镜头")
        if info["type"] == "image":
            if source_start:
                raise ProductionError(f"{label} 静态图的 source_start 应为零")
            if speed not in (None, 1):
                raise ProductionError(f"{label} 静态图通过 duration 调整停留")
            source_duration = target_us
        else:
            end_us = round((info.get("video_duration") or info["duration"] or 0) * 1_000_000)
            if record:
                end_us = min(end_us, record["end_ms"] * 1000)
            available = max(0, end_us - source_us)
            source_duration = fit_source_duration(target_us, available, speed, allow_slowdown=not is_inset)
            if source_duration is None:
                raise ProductionError(f"{label} 源区间超出可用时长。原片剩余 {available / 1e6:.3f} 秒，"
                                      f"目标 {target_us / 1e6:.3f} 秒。请调整 speed、缩短目标区间或换镜。")
        row = {
            "source": path, "source_start": source_start, "at": first / fps, "duration": (last - first) / fps,
            "start_frame": first, "end_frame": last, "layout": layout,
            "source_duration_us": source_duration, "speed": source_duration / target_us,
            "volume": 0, **({"shot_id": item["shot_id"]} if record else {}),
        }
        if native:
            row.update(native_size=[record["width"], record["height"]], asset_id=record["asset_id"])
        if isinstance(row["layout"], dict) and row["layout"].get("kind") == "inset":
            row["inset_rect"] = inset_rect(row["layout"], width, height)
            blend = row["layout"].get("blend", "alpha" if stock else "opaque")
            if stock and blend == "opaque":
                raise ProductionError(f"{label} 的库存动效须用透明 Alpha，或经确认的黑底光效滤色")
            if blend != "opaque":
                if native:
                    raise ProductionError(f"{label} 无法在后台检测原生缓存的透明度，请用可解码的动效文件")
                actual = overlay_compositing(settings, Path(path), info, start=source_start, duration=source_duration / 1e6)
                expected = "alpha" if blend == "alpha" else "black_screen_candidate"
                if actual != expected:
                    raise ProductionError(f"{label} 无法用 {blend} 合成（检测为 {actual}）。请选真实透明素材，"
                                          "或经预览确认后对黑底亮效设置 blend=screen。")
                row["compositing"] = blend
        else:
            if info["type"] == "video" and is_stock_scene(provenance):
                row["scene_size"] = row["native_size"] if native else [info["display_width"], info["display_height"]]
                if stock:
                    row["stock_scene"] = True
                    if not native:
                        source_crop = stock_scene_crop(settings, {
                            "source": path, "source_start": round(source_start * 1_000_000),
                            "source_duration": source_duration,
                        }, info)
                        if source_crop:
                            row["scene_size"] = list(source_crop[2:])
                            row["preprocessing"] = {"source_crop": list(source_crop)}
            panel = _layout(row, width, height)
            if stock and panel:
                register_stock_scene(Path(path), provenance, seen_stock_scenes, label)
            if panel and panel.kind != "scene_window":
                row["resolved_split"] = panel.top[3] / height
        planned.append(row)
    planned.sort(key=lambda row: row["start_frame"])
    for kind in ("补充镜头", "素材动效"):
        same_track = [row for row in planned if stock_track_name(row) == kind]
        if any(a["end_frame"] > b["start_frame"] for a, b in zip(same_track, same_track[1:])):
            raise ProductionError(f"{kind}轨内的成片区间不能相互重叠")
    return planned


def stock_track_name(row: dict) -> str:
    return "素材动效" if "inset_rect" in row else "补充镜头"


def speaker_panel_windows(rows: list[dict] | None, *, fps: int, width: int, height: int) -> list[tuple]:
    """Caption geometry uses the very same rectangles and frame boundaries as the picture tracks."""
    windows = []
    for row in rows if isinstance(rows, list) else []:
        layout = row.get("layout") if isinstance(row, dict) else None
        if not isinstance(layout, dict) or layout.get("kind") not in {"stacked", "interview_box"}:
            continue
        placement = _layout({**row, "source": ""}, width, height)
        at = _seconds(row.get("at"), "broll.at")
        end = at + _seconds(row.get("duration"), "broll.duration")
        windows.append((round(at * fps), round(end * fps), placement.main_rect))
    return windows


def broll_tracks(
    settings: Settings, folder: Path, rows: list[dict], primary: list[tuple[dict, bool]], *,
    fps: int, width: int, height: int, portrait_shots=(),
) -> list[dict]:
    """Add only silent picture layers. The primary camera's source audio remains continuous."""
    mattes, speakers, footage, accents, cutouts = [], [], [], [], []
    people = []
    if any((r.get("speaker_scene") or {}).get("style") == "workroom" for r in rows):
        from .scene_presenter import foregrounds
        rows, people = foregrounds(settings, primary, rows)
    media = {}
    for index, row in enumerate(rows):
        scene = row.get("speaker_scene")
        if scene and portrait_shots:
            raise ProductionError("整镜白边人物和局部口播分镜不可同时使用")
        first, last = (round(row[k] * 1_000_000 / fps) for k in ("start_frame", "end_frame"))
        duration = last - first
        stamp = f"broll-{index + 1:03d}"
        clip = {"source": row["source"], "source_start": round(row["source_start"] * 1_000_000),
                "source_duration": row["source_duration_us"], "start": first, "duration": duration, "volume": 0}
        if rect := row.get("inset_rect"):
            if "native_size" in row:
                panel = stock_panel(row["native_size"], rect, (width, height), fit="contain")
                clip.update(panel, stock_shot_id=row["shot_id"])
            else:
                if clip["source"] not in media:
                    media[clip["source"]] = parse_media_info(settings, clip["source"])["media_info"]
                info = media[clip["source"]]
                if info["type"] == "video" and needs_upright_copy(info) and row.get("compositing") != "alpha":
                    even_rect = (rect[0], rect[1], rect[2] - rect[2] % 2, rect[3] - rect[3] % 2)
                    if min(even_rect[2:]) < 2:
                        raise ProductionError("素材动效的归一化画框至少需要 2×2 像素")
                    clip = prepare_layout_panel(settings, folder, clip, False, even_rect, (.5, .5),
                                                name=stamp, width=width, height=height, fps=fps, fit="contain")
                else:
                    size = info["display_width"], info["display_height"]
                    panel = stock_panel(size, rect, (width, height), fit="contain")
                    clip.update(clip=panel["clip"], panel_rect=panel["panel_rect"])
            if row.get("compositing") == "alpha":
                clip["_overlay_alpha"] = True
            if row.get("compositing") == "screen":
                clip["mix_mode"] = "滤色"
            accents.append(clip)
            continue
        layout = _layout(row, width, height)
        source_crop = (row.get("preprocessing") or {}).get("source_crop")
        if "native_size" in row:
            rect = overlap_panel(layout, layout.secondary_rect)[0] if layout else (0, 0, width, height)
            panel = stock_panel(row["native_size"], rect,
                                (width, height), layout.top_focus if layout else (.5, .5),
                                layout.top_fit if layout else "cover")
            footage.append({**clip, **panel, "stock_shot_id": row["shot_id"]})
            if layout is None:
                continue
        else:
            if clip["source"] not in media:
                media[clip["source"]] = parse_media_info(settings, clip["source"])["media_info"]
            info = media[clip["source"]]
            photo = info["type"] == "image"
        if layout is None:
            lead = 0
            tail = round(REVEAL*1e6/fps) if scene and scene.get("move") == "ink" else 0
            if tail:
                end = (info.get("video_duration") or info["duration"] or 0)*1e6
                if photo or clip["source_start"]+clip["source_duration"]+tail > end+1:
                    raise ProductionError("物件接续的前镜没有足够的源画面余量")
                clip["source_duration"] += tail
            if scene and scene.get("move") == "expand":
                lead = first - round((row["start_frame"]-scene["lead_frames"]) * 1_000_000 / fps)
                if photo or clip["source_start"] < lead:
                    raise ProductionError("接力展示需同一条可向前延伸的视频")
                clip.update(source_start=clip["source_start"]-lead, source_duration=clip["source_duration"]+lead)
            if source_crop or needs_upright_copy(info) or scene:
                focus = scene["focus"] if scene else (.5, .5)
                clip = prepare_layout_panel(settings, folder, clip, photo, (0, 0, width, height), focus,
                                            name=stamp, width=width, height=height, fps=fps, source_crop=source_crop)
            else:
                # Native and OpenFilm both aspect-fit the source. Enlarge to cover the canvas completely.
                ratio = (info["display_width"] / info["display_height"]) / (width / height)
                scale = max(ratio, 1 / ratio)
                clip["clip"] = {"scale_x": scale, "scale_y": scale}
            if scene:
                if lead:
                    clip.update(source_start=lead, source_duration=clip["source_duration"]-lead)
                if tail:
                    clip["source_duration"] -= tail
                animate(clip, scene["style"], fps)
            footage.append(clip)
            continue

        intersections = [(cut, base, photo) for cut, (base, photo) in enumerate(primary)
                         if base["start"] < last and first < base["start"] + base["duration"]]
        free_background = layout.kind == "scene_window" or all(cut in portrait_shots for cut, _, _ in intersections)
        cutout = scene and scene["style"] == "cutout"
        if cutout and (len(intersections) != 1 or intersections[0][2]):
            raise ProductionError("局部白边人物需要同一段连续实拍")
        if not free_background and not cutout:
            matte = folder / f"{stamp}-background.png"
            draw_layout_background(matte, layout, width, height)
            mattes.append({**clip, "source": str(matte), "source_start": 0, "source_duration": duration})
        if "native_size" not in row:
            rect, edge = overlap_panel(layout, layout.secondary_rect)
            if cutout and scene.get("move") == "print":
                rect, edge = PRINT_RECT, None
            # The full-screen detail and its final small card share the same moving pixels.
            # Retain the source resolution for the initial close-up, with unchanged placement.
            density = 2 if scene and "opening_focus" in scene else 1
            footage.append(prepare_layout_panel(
                settings, folder, clip, photo, tuple(v*density for v in rect), layout.top_focus, name=f"{stamp}-insert",
                width=width*density, height=height*density, fps=fps, fit=layout.top_fit, background=layout.background,
                source_crop=source_crop, edge=edge if free_background or cutout else None,
                corner_radius=round(width * .028) if scene and scene["style"] == "window" else 0,
            ))
            if density > 1:
                footage[-1]["panel_rect"] = list(rect)
            if scene and scene["style"] == "example":
                # The example is a full composition. Do not constrain captions to the image inset.
                if scene.get("caption_band") == "below":
                    footage[-1]["_caption_outside_panel"] = True
            elif scene and scene["style"] in RECTS:
                footage[-1]["_caption_outside_panel"] = True
            elif scene:
                animate(footage[-1], scene["style"], fps)
                if scene["style"] == "window":
                    footage[-1]["_caption_outside_panel"] = True
        if free_background:
            continue
        # One silent crop per intersecting primary clip, including cuts inside one B-roll insert.
        for cut, base, is_photo in intersections:
            a = max(first, base["start"])
            b = min(last, base["start"] + base["duration"])
            if a >= b:
                continue
            rate = base["source_duration"] / base["duration"]
            offset = round((a - base["start"]) * rate)
            end_offset = round((b - base["start"]) * rate)
            speaker = {"source": base["source"], "start": a, "duration": b - a, "volume": 0,
                       **({"beauty": base["beauty"]} if base.get("beauty") else {}),
                       "source_start": 0 if is_photo else base["source_start"] + offset,
                       "source_duration": end_offset - offset}
            if cutout:
                layers = cutout_layers(settings, speaker, scene, width, height, fps)
                if layers:
                    mattes.append(layers[0])
                    cutouts.append(layers[1])
                    continue
                if scene.get("move") == "print":
                    rect = overlap_panel(layout, layout.secondary_rect)[0]
                    footage[-1] = prepare_layout_panel(
                        settings, folder, clip, photo, rect, layout.top_focus, name=f"{stamp}-plain",
                        width=width, height=height, fps=fps, source_crop=source_crop,
                    )
            rect, edge = overlap_panel(layout, layout.main_rect)
            speakers.append(prepare_layout_panel(
                settings, folder, speaker, is_photo, rect, layout.bottom_focus, name=f"{stamp}-main-{cut}",
                width=width, height=height, fps=fps, edge=edge,
            ))
    back, front, over = [], [], []
    if any((r.get("speaker_scene") or {}).get("move") for r in rows):
        from .scene_motion import motion_layers
        back, front, over = motion_layers(settings, folder, rows, footage, speakers)
    if any((r.get("speaker_scene") or {}).get("style") in RECTS for r in rows):
        from .scene_story import layers
        base, details = layers(settings, folder, rows, footage)
        back.extend(base)
        front.extend(details)
    return [{"type": "video", "name": name, "segments": segments} for name, segments in (
        ("补充镜头底板", mattes), *back, ("补充镜头", footage), ("补充镜头人物", speakers),
        *front, ("白边人物", cutouts), *over, ("分镜主讲前景", people), ("素材动效", accents),
    ) if segments]


def broll_preview(
    settings: Settings, folder: Path, tracks: list[dict], width: int, height: int, maximum: int,
) -> tuple[Path, int]:
    """Sample the edited picture at cuts and insert boundaries, prioritising the selected B-roll."""
    visuals = [t for t in tracks if t["type"] == "video"]
    layers = [(t["name"], s) for t in visuals for s in t["segments"]]
    boundaries = sorted({p for _, s in layers for p in (s["start"], s["start"] + s["duration"])})
    samples = sorted(((a + b) // 2 for a, b in zip(boundaries, boundaries[1:])),
                     key=lambda p: not any(s["start"] <= p < s["start"] + s["duration"]
                                           for s in visuals[-1]["segments"]))
    scale = 320 / max(width, height)
    size = (round(width * scale), round(height * scale))
    frames = []
    media = {}
    with TemporaryDirectory(dir=folder) as temp:
        for i, point in enumerate(sorted(samples[:maximum])):
            canvas = Image.new("RGB", size)
            for name, clip in layers:
                if not clip["start"] <= point < clip["start"] + clip["duration"]:
                    continue
                source = Path(clip["source"])
                if source not in media:
                    media[source] = parse_media_info(settings, str(source))["media_info"]
                info = media[source]
                if info["type"] != "image":
                    offset = (point - clip["start"]) * clip["source_duration"] / clip["duration"]
                    target = Path(temp) / "frame.png"
                    seek = (clip["source_start"] + offset) / 1e6
                    # In the final source-frame interval the next PTS is already EOF.
                    for time in (seek, max(0, seek - 1 / (info["frame_rate"] or 24))):
                        run_ffmpeg(settings, [
                            "-protocol_whitelist", "file", "-ss", f"{time:.6f}",
                            *alpha_decoder(info), "-i", str(source), "-map", "0:V:0", "-frames:v", "1", "-vf",
                            "scale=320:320:force_original_aspect_ratio=decrease", "-pix_fmt", "rgba", "-threads", "1", str(target),
                        ])
                        if target.is_file():
                            break
                    else:
                        raise ProductionError(f"无法从 {source.name} 在 {seek:.3f} 秒提取预览帧")
                    source = target
                rect = clip.get("panel_rect", (0, 0, width, height))
                left, top, w, h = (round(v * scale) for v in rect)
                with Image.open(source) as raw:
                    im = ImageOps.exif_transpose(raw).convert("RGBA")
                    fit = ImageOps.fit if name != "素材动效" and (name == "补充镜头" or "panel_rect" in clip) else ImageOps.contain
                    tile = fit(im, (max(1, w), max(1, h)))
                    x, y = left + (w - tile.width) // 2, top + (h - tile.height) // 2
                    if clip.get("mix_mode") == "滤色":
                        box = (x, y, x + tile.width, y + tile.height)
                        canvas.paste(ImageChops.screen(canvas.crop(box), tile.convert("RGB")), (x, y))
                    else:
                        canvas.paste(tile, (x, y), tile)
                if source.parent == Path(temp):
                    source.unlink()
            frame = Path(temp) / f"{i}.png"
            canvas.save(frame)
            frames.append((frame, f"{point / 1e6:.2f} s"))
        output = folder / "shot-preview.jpg"
        write_contact_sheet(frames, output)
    return output, len(frames)
