"""Freeze the A/V script before rendering. Stock choices refer back to its numbered scenes."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from .broll_library import get_broll_shot, resolve_broll_shot, search_broll_shots, search_downloaded_stock
from .broll_placement import place_broll_shots, publish_episode
from .caption_text import compact_caption_points, point_passage
from .caption_wrap import fit_caption_rows
from .desktop_export import export_draft_at_canvas
from .production_styles import get_production_style
from .episode_broll import inset_rect
from .file_io import atomic_text_writer
from .jianying_stock import is_stock_scene, stock_origin, stock_roots, stock_scene_keys, web_stock_record
from .asset_batch import VIDEO_EXTENSIONS
from .editing_modules.layouts.rounded_face_box import ID as ROUNDED_FACE_BOX
from .picture_pacing import (PORTRAIT_SCENE_LAYOUTS, PortraitPacing, PortraitShot,
                             check_layout_spacing, review_repeated_takes)
from .portrait_beauty import speaker_beauty
from .point_overlay import has_point_overlay, read_point_overlay, vary_point_overlays
from .production_graphics import absolute_file, create_output_folder, create_video_graphic
from .scene_timing import MIN_AUTO_SCENE_SPEED, fit_source_duration, read_scene_speed
from .sound_design import audio_library_plan, list_sfx, read_sound_cues
from .stock_web import open_stock_login, search_web_stock
from .storyboard import (CAPTION_CLOCK_LABELS, MAX_BEATS, EndingError, caption_mode_for, caption_presentation, caption_transcripts,
                         check_script_graphics, check_summary_cover, ending_review, estimate_seconds, graphic_timing, group_reviewed_cues,
                         dialogue_preflight, prepare_ending, read_episode_file, repeated_take_issue, resolve_episode_media, review_dialogue_cuts,
                         source_caption_cues, timed_dialogue_lines,
                         pace_spoken_rows, speaker_frames, spoken_caption_rows, text_cues, timed_caption_cues)

DEFAULT_STOCK_LAYOUT = {"kind": "stacked", "main": "bottom"}


def _publication(spec, scenes):
    if "publication" not in spec:
        return None
    options = spec["publication"]
    if not isinstance(options, dict) or options.keys() - {"title", "cover_text", "image_path", "evidence_scene"}:
        raise ValueError("publication 支持 title、cover_text、image_path 和 evidence_scene")
    title = options.get("title", spec["name"])
    cover = options.get("cover_text", title)
    if not all(isinstance(s, str) and 0 < len(s.strip()) <= 120 for s in (title, cover)):
        raise ValueError("发布标题与封面文字需要 1–120 个字符")
    number = options.get("evidence_scene", 1)
    if type(number) is not int or not 1 <= number <= len(scenes):
        raise ValueError("evidence_scene 需要有效的镜号")
    image = options.get("image_path")
    cues = scenes[0].get("caption_cues") or []
    opening = cues[0]["text"] if cues else scenes[0]["audio"]
    return {"title": title.strip(), "cover_text": cover.strip(), "opening": opening,
            "evidence_scene": number, "evidence_intent": scenes[number - 1]["intent"],
            **({"image_path": str(absolute_file(image, "封面图片"))} if image is not None else {})}


def _caption_plan(beat, spec, spoken, frames, fps, source, source_start, transcripts, *, voice_end=None, point_cards=False):
    opts = beat.get("caption") or {}
    mode, authored_mode = caption_mode_for(opts, spec)
    if point_cards:
        mode, authored_mode = "single", True
    if beat.get("captions") is False:
        return "关闭", [], "", None, []
    vertical = spec.get("height", 1920) >= spec.get("width", 1080)
    max_chars = spec.get("caption_max_chars", 14 if vertical else 20)
    punctuation = spec.get("caption_punctuation", "spaced")
    sync = None
    if source and (beat.get("kind", "talk") == "talk" or beat.get("voice")):
        original = round((beat["end"] - source_start) * fps) if "speaker_frames" in beat else frames
        if speaker_frames(beat, original) != frames:
            raise ValueError("口播目标帧数与装配记录不符")
        rows, sync = spoken_caption_rows(source_caption_cues(transcripts, source, opts.get("transcript_srt_path")),
                                         spoken, opts.get("cues"),
                                         source_start=source_start, source_end=voice_end if voice_end is not None else source_start + original / fps,
                                         offset=0, fps=fps, max_chars=max_chars, punctuation=punctuation,
                                         highlights=None, duck=False, mode=mode,
                                         semantic=not authored_mode,
                                         reviewed_transcript=bool(opts.get("transcript_srt_path")),
                                         group_source_cues=not point_cards and group_reviewed_cues(opts, spec))
        pace_spoken_rows(rows, 0, original, frames, beat.get("speaker_captions"))
        timing = CAPTION_CLOCK_LABELS[sync["method"]]
        if sync["method"] == "source_transcript" and mode == "words" and not any(r.get("word_reveals") for r in rows):
            mode = "single"
    elif "cues" in opts:
        rows = timed_caption_cues(opts["cues"], 0, frames, fps, mode, punctuation, None, False,
                                  semantic=not authored_mode, max_chars=max_chars)
        timing = "指定入点"
    elif spoken:
        rows = text_cues(spoken, offset=0, seconds=frames/fps, fps=fps, max_chars=max_chars,
                         punctuation=punctuation, mode=mode)
        timing = "按文长估时，回听校准"
    else:
        return "据原声分句", [], "依原片时码", None, []
    profile = get_production_style(spec.get("style_preset"))
    size = opts.get("size", spec.get("caption_size", profile.caption_style["size"] if profile and profile.reference_dialogue else 11.5))
    rows, wrap = fit_caption_rows(rows, width=spec.get("width", 1080), height=spec.get("height", 1920),
                                  size=size, serif=bool(profile and profile.serif), multi=mode in ("stack", "blocks"),
                                  terms=[*(opts.get("keywords", spec.get("caption_keywords")) or []), *(beat.get("highlights") or [])])
    groups = {}
    for row in rows:
        if row.get("caption_group") is not None:
            groups.setdefault(row["caption_group"], []).append(row["text"])
    layout = {"staggered": "短项错位轻倾", "checklist": "镜内按行排列",
              "fan": "短项扇形", "stairs": "短项阶梯", "contrast": "左右对照",
              "pyramid": "主从三角", "zigzag": "左右交错", "wings": "双翼倾排", "diagonal": "斜向呼应",
              "auto": "短分点自动轻转缩放", "slant_stack": "斜向竖排",
              "rise_stack": "从下往上逐条滑入"}.get(caption_presentation(opts, spec))
    if groups:
        labels = []
        if any(not compact_caption_points(texts) for texts in groups.values()):
            labels.append("长句分行淡入")
        if any(compact_caption_points(texts) for texts in groups.values()):
            labels.append(layout if caption_presentation(opts, spec) == "rise_stack" else
                          "逐项淡入，" + (layout or ("上下排列" if mode == "stack" else "横排过宽转上下")))
        label = " / ".join(labels)
    else:
        label = "按语义断行" if any("\n" in row["text"] for row in rows) else "单条逐词" if mode == "words" else "单句"
    return label, [{"at": r["start_frame"]/fps, "end": r["end_frame"]/fps, "text": r["text"],
                    **({"group_at": r["caption_group"]/fps} if "caption_group" in r else {}),
                    **({"word_reveals": [{"at": at/fps, "text": r["text"][:length]} for at, length in r["word_reveals"]]}
                       if r.get("word_reveals") else {})} for r in rows], timing, sync, wrap


def _accents(beat, spec, number, frames, fps):
    accents = beat.get("accents", [])
    if not isinstance(accents, list) or (accents and beat.get("kind", "talk") != "talk"):
        raise ValueError(f"第 {number} 镜的 accents 是口播镜头内的短动效数组")
    for index, mark in enumerate(accents, 1):
        label = f"{number}.{index}"
        if not isinstance(mark, dict) or mark.keys() - {"query", "at", "duration", "rect", "asset_type", "blend"}:
            raise ValueError(f"动效 {label} 支持 query、at、duration、rect、asset_type、blend")
        query = mark.get("query")
        if not isinstance(query, str) or not query.strip() or len(query.strip()) > 100:
            raise ValueError(f"动效 {label} 需要可见图形的搜索词")
        asset_type = mark.get("asset_type", "sticker")
        if asset_type not in ("sticker", "gif"):
            raise ValueError(f"动效 {label} 的 asset_type 可选 sticker 或 gif")
        at, duration = mark.get("at"), mark.get("duration", 1.5)
        if any(type(t) not in (float, int) or not math.isfinite(t) or t < 0 for t in (at, duration)):
            raise ValueError(f"动效 {label} 使用镜内秒数 at 和 duration")
        first, last = round(at * fps), round((at + duration) * fps)
        if not 0 <= first < last <= frames:
            raise ValueError(f"动效 {label} 的时段须位于该镜头内")
        blend = mark.get("blend", "alpha")
        if blend not in ("alpha", "screen"):
            raise ValueError(f"动效 {label} 只接受 alpha 或已确认适合滤色的 screen")
        layout = {"kind": "inset", "rect": mark.get("rect"), "blend": blend}
        inset_rect(layout, spec.get("width", 1080), spec.get("height", 1920))
        yield {"scene": label, "query": query.strip(), "asset_type": asset_type, "offset": first / fps,
               "duration": (last - first) / fps, "layout": layout}


def _scenes(spec, transcripts, compiled_beats=None, *, portrait_review=None, composition_review=None):
    spec = vary_point_overlays(spec)
    fps = spec.get("fps", 30)
    beats = spec.get("beats")
    if not spec.get("name") or not isinstance(beats, list) or not 1 <= len(beats) <= MAX_BEATS:
        raise ValueError("视频脚本需要片名与非空 beats 分镜数组")
    if type(fps) is not int or not 1 <= fps <= 120:
        raise ValueError("fps 需为 1–120 的整数")
    check_script_graphics(beats)
    cursor = 0
    portrait_pacing = PortraitPacing(fps, spec.get("broll"))
    shots, rows = [], []
    previous_points = None
    for number, beat in enumerate(beats, 1):
        kind = beat.get("kind", "talk")
        voice = beat.get("voice") or {}
        if compiled_beats is not None:
            duration = compiled_beats[number - 1]["frames"] / fps
        else:
            duration = (graphic_timing(beat, number - 1, spec, fps)[0] / fps if kind == "graphic" else
                        estimate_seconds({"beats": [beat], "fps": fps}))
        if kind not in ("talk", "media", "graphic") or not math.isfinite(duration) or duration <= 0:
            raise ValueError(f"第 {number} 镜需要明确类型与正时长")
        frames = max(1, round(duration * fps))
        check_summary_cover(beat, spec, number, cursor / fps, (cursor + frames) / fps)
        layout = beat.get("layout") or {}
        panel = layout.get("with") or {}
        stock = beat.get("stock")
        stock_speed = None
        if stock is not None and stock is not False:
            if not isinstance(stock, dict) or not isinstance(stock.get("query"), str) or not stock["query"].strip():
                raise ValueError(f"第 {number} 镜请填写 stock.query 的可见主体和动作")
            if kind != "talk" or panel or set(stock) - {"query", "layout", "speed"}:
                raise ValueError(f"第 {number} 镜的 stock 用在主讲拍，可指定 query、layout 和 speed")
            stock_speed = read_scene_speed(stock.get("speed"), f"第 {number} 镜 stock.speed")
        spoken = voice.get("text") if voice else beat.get("text")
        source = voice.get("source") if voice else beat.get("source")
        source_start = (voice or beat).get("start") or 0
        if kind == "talk":
            source_start = round(source_start * fps) / fps
        points, point_options = read_point_overlay(beat["point_overlay"], frames, fps) if "point_overlay" in beat else ([], {})
        caption_label, cues, timing, sync, wrap = _caption_plan(beat, spec, spoken, frames, fps, source, source_start, transcripts,
                                                         voice_end=voice.get("end"), point_cards=bool(points))
        audio_words = " / ".join(c["text"] for c in cues)
        text = audio_words if sync and sync["method"] == "source_transcript" else spoken or audio_words
        source_end = (voice or beat).get("end")
        if source_end is None:
            source_end = source_start + duration
        if not text and kind == "talk":
            text = f"使用原片 {source_start:g}–{source_end:g} 秒的同期声"
        card = beat if kind == "graphic" else {}
        picture = ("剪映库存" if stock else "HTML 动画" if kind == "graphic" else
                   "实拍＋用户提供场景" if "media" in panel else "实拍＋透明 HTML 分点" if points else "实拍")
        intent = beat.get("intent") or ""
        composition = (stock.get("layout") or DEFAULT_STOCK_LAYOUT) if stock else layout
        if composition.get("kind") == ROUNDED_FACE_BOX:
            if stock or not layout.get("background_image") or not panel or beat.get("portrait_focus"):
                raise ValueError(f"第 {number} 镜的圆角人脸框需指定静态底图和上方场景，白边人物请另拍编排。")
            picture = "场景动画＋静态底图＋圆角人脸"
        scene_source = (panel.get("media") or {}).get("source")
        has_scene = composition.get("kind") in PORTRAIT_SCENE_LAYOUTS and (
            bool(stock) or Path(str(scene_source or "")).suffix.lower() in VIDEO_EXTENSIONS)
        shots.append(PortraitShot(number, cursor, cursor + frames, has_scene, beat.get("portrait_focus"),
                                  kind == "talk" and not (points or beat.get("circle_mask") or beat.get("role") == "summary")))
        accents = list(_accents(beat, spec, number, frames, fps))
        point_note = None
        if kind == "talk":
            # Use the intact verbatim punctuation when available. Timed cue text
            # also catches parallel refrains that arrive in separate ASR cues.
            scripted = "" if sync and "script_text_differs" in sync["issues"] else str(spoken or "")
            passage = point_passage(scripted) or point_passage("，".join(c["text"] for c in cues))
            if points or passage or "_point_caption_alternate" in beat:
                grouped = any("group_at" in c for c in cues)
                if points:
                    treatment = "透明分点卡"
                elif grouped:
                    treatment = "多字幕分点"
                else:
                    treatment = "普通字幕"
                short_list = any(compact_caption_points([c["text"] for c in cues if c.get("group_at") == start])
                                 for start in {c["group_at"] for c in cues if "group_at" in c})
                suggestion = "多字幕分点" if short_list or previous_points == "透明分点卡" else "透明分点卡"
                point_note = {"relation": passage or "脚本分点", "planned": treatment,
                              "consider": suggestion if treatment == previous_points or treatment == "普通字幕" else None}
                if treatment != "普通字幕":
                    previous_points = treatment
        for accent in accents:
            accent["at"] = cursor / fps + accent["offset"]
        rows.append({"scene": number, "at": cursor / fps, "duration": frames / fps, "audio": text or "按分镜声轨",
               "picture": picture, "layout": composition.get("kind", "full"), "main": composition.get("main", "bottom"),
               "intent": intent, **({"scene_preset": beat["scene_preset"]} if beat.get("scene_preset") else {}),
               **({"caption_wrap_review": wrap} if wrap else {}),
               **({"point_editing": point_note} if point_note else {}),
               "source": source, "recipe": card.get("recipe"),
               "source_start": source_start, "source_end": source_end,
               **({"playback_rate": round((source_end-source_start)*fps/frames, 5)} if "speaker_frames" in beat else {}),
               "graphic_data": card.get("data"), "query": stock["query"].strip() if stock else None,
               **({"stock_speed": stock_speed} if stock_speed is not None else {}),
               **({"point_overlay": [{"at": p["frame"] / fps, "title": p["title"], "detail": p["detail"]} for p in points],
                   **{f"point_overlay_{key}": value for key, value in point_options.items()}} if points else {}),
               **({"point_overlay_alternate": beat["_point_caption_alternate"]} if "_point_caption_alternate" in beat else {}),
               "accents": accents,
               "sound_cues": read_sound_cues(beat.get("sound_cues", []), frames, fps),
               "caption": caption_label, "caption_cues": cues, "caption_timing": timing,
               **({"caption_sync": sync} if sync else {})})
        cursor += frames
    selected, skipped, review = portrait_pacing.select(shots, spec.get("portrait_skip_reason"))
    inserts = [{"start_frame": round(b["at"] * fps), "end_frame": round((b["at"] + b["duration"]) * fps),
                "layout": b.get("layout"), "source": b.get("source") or b.get("shot_id")}
               for b in spec.get("broll") or [] if isinstance(b, dict) and
               isinstance(b.get("at"), (int, float)) and isinstance(b.get("duration"), (int, float))]
    spacing = check_layout_spacing([{**beat, "kind": beat.get("kind", "talk"), "frames": shot.last - shot.first,
                           "layout": {"kind": row["layout"]}, "point_overlay": row.get("point_overlay")}
                          for beat, shot, row in zip(beats, shots, rows, strict=True)],
                         inserts, fps, selected, collect_issues=composition_review is not None)
    if composition_review is not None:
        composition_review.update(spacing)
    for shot, scene in zip(shots, rows):
        visible = [{"at": max(0, b["start_frame"] - shot.first) / fps,
                    "end": (min(shot.last, b["end_frame"]) - shot.first) / fps,
                    "layout": (b["layout"] or {}).get("kind", "full"), "source": b["source"]} for b in inserts
                   if b["start_frame"] < shot.last and b["end_frame"] > shot.first]
        if visible:
            scene["broll_intervals"] = visible
    for number in selected:
        row = rows[number - 1]
        row["picture"] += "（选中场景视频后使用白边人物）" if row["query"] else "（白边人物在清晰场景前）"
        row["portrait_focus"] = True
    for item in skipped:
        rows[item["beat"] - 1]["portrait_skip_reason"] = item["reason"]
    if portrait_review is not None:
        portrait_review.update(review)
    yield from rows


def _script_table(brief, name, scenes, joins=(), topics=()):
    def cell(value):
        return str(value).replace("|", "｜").replace("\n", " ")
    lines = [f"# {name}", "", brief, ""]
    unit = "本段" if topics else "本镜"
    in_topic = {}
    if topics:
        roles = {"question": "问题", "claim": "判断", "evidence": "依据", "condition": "条件",
                 "step": "步骤", "result": "结果", "myth": "误区", "operation": "操作", "cta": "行动"}
        lines.extend(["## 内容分镜", "", "| 分镜 | 成片秒数 | 内容与首句 | 取段序号 |", "| --- | --- | --- | --- |"])
        for topic in topics:
            takes = topic["takes"]
            for n in takes[1:]:
                in_topic[n] = topic["topic"]
            first = scenes[takes[0] - 1]
            a, b = (frame / 30 for frame in topic["frames"])
            function = " → ".join(roles[r] for r in topic["roles"])
            lead = next((cell(c["text"]) for c in first["caption_cues"] if first["at"] + c["at"] >= a - .018), "")
            lines.append(f'| {topic["topic"]} | {a:.2f}–{b:.2f} '
                         f'| {function} · {lead} | {", ".join(map(str, takes))} |')
        lines.extend(["", "## 原片取段", "", "同一分镜可以跨录次。分镜内部换素材时延续当前内容。", ""])
    lines.extend(["| 成片区间 | 原片与取段 | 口播与声音 | 画面、构图与执行 | 字幕 |",
                  "| --- | --- | --- | --- | --- |"])
    for number, s in enumerate(scenes, 1):
        layout = {"full": "全屏", "scene_window": "独立场景画窗", ROUNDED_FACE_BOX: "下栏圆角人脸框"}.get(
            s["layout"], "上栏主讲" if s["main"] == "top" else "下栏主讲")
        visual = [s["picture"], layout, s["intent"], s["query"]]
        if "playback_rate" in s:
            visual.append(f'同期声与画面 {s["playback_rate"]:.3f} 倍速')
        for b in s.get("broll_intervals", []):
            treatment = "全屏切入素材" if b["layout"] == "full" else b["layout"]
            visual.append(f'{unit} +{b["at"]:g}–{b["end"]:g}s {treatment} {Path(b["source"] or "").name}')
        if s.get("scene_preset"):
            visual.append({"story_push": "整镜轻推近", "pivot_circle": "转折处圆形聚焦",
                           "message_window": "人物前景与证据画窗"}[s["scene_preset"]])
        visual.extend(f'本镜 +{a["offset"]:g}s 叠加「{a["query"]}」{a["duration"]:g}s' for a in s["accents"])
        if s.get("point_overlay"):
            visual.append("分点卡 " + " / ".join(s[f"point_overlay_{key}"] for key in ("style", "palette", "tone", "layout")))
            visual.append(f'已出现的卡片保留至本镜 {s.get("point_overlay_until", s["duration"]):g}s')
        if (note := s.get("point_editing")) and note["consider"]:
            visual.append(f'{note["relation"]}，可考虑{note["consider"]}，按本段原话决定')
        visual.extend(f'本镜 +{p["at"]:g}s 揭示「{p["title"]}」' + (f'（{p["detail"]}）' if p["detail"] else "")
                      for p in s.get("point_overlay", []))
        if data := s["graphic_data"]:
            visual.extend([data.get("title") or s["recipe"], *(data[key] for key in ("brand", "slogan", "cta") if data.get(key))])
            for item in data.get("items", []):
                if isinstance(item, str):
                    visual.append(item)
                elif isinstance(item, dict) and item.get("title"):
                    stamp = f'本镜 +{item["at"]:g}s ' if isinstance(item.get("at"), (int, float)) else ""
                    visual.append(stamp + str(item["title"]))
        timed = "、".join(f'{unit} +{c["at"]:g}s ' + " ／ ".join(c["text"].splitlines()) for c in s["caption_cues"])
        source = f'{Path(s["source"]).name} {s["source_start"]:g}–{s["source_end"]:g}s' if s["source"] else "生成"
        if topics:
            source = f'{number} · {source}'
            if number in in_topic:
                visual.append(f'延续分镜 {in_topic[number]}，保持构图')
        captions = " · ".join(filter(None, (s["caption"], timed, s["caption_timing"])))
        audio = [s["audio"]]
        for cue in s["sound_cues"]:
            sound = cue.get("purpose") or cue.get("name") or (Path(cue["source"]).name if "source" in cue else "剪映音效")
            audio.append(f'{unit} +{cue["at"]:g}s 音效 {sound}')
        lines.append(f'| {s["at"]:.2f}–{s["at"]+s["duration"]:.2f}s | {cell(source)} | {cell(" · ".join(audio))} | '
                     f'{cell(" · ".join(filter(None, visual)))} | {cell(captions)} |')
    if joins:
        lines.extend(["", "## 取段接话" if topics else "## 跨镜接话", "", "间距按原片词时码或字幕估算。", "",
                      f"| {'取段与成片切点' if topics else '分镜'} | 前句收尾 | 后句开口 | 两句间距 | 剪辑复核 |",
                      "| --- | --- | --- | --- | --- |"])
        labels = {"continuous_source": "同一段原声", "ok": "已留气口",
                  "needs_pause": "需补原声气口", "review": "复听两句的承接"}
        for join in joins:
            n = join["scene"]
            where = f'{join["previous_scene"]} → {n}'
            review = labels[join["status"]]
            if topics:
                where += f' · {scenes[n-1]["at"]:.2f}s'
                if n in in_topic:
                    review += f' · 分镜 {in_topic[n]} 内接话'
                    if join["status"] != "continuous_source":
                        review += "，连播检查视线、手势和尾音"
                else:
                    review += " · 切换内容"
            lines.append(f'| {where} | {cell(join["ending"])} | '
                         f'{cell(join["opening"])} | {join["gap_ms"] / 1000:.2f} 秒 | {review} |')
    return "\n".join(lines) + "\n"


def _web_search(settings, query=None, *, collection="keyword", asset_type="video", limit=None):
    if query and len(query) > 100:
        return {"success": False, "status": "web_query_too_long", "error": "网页搜索词最多 100 字。"}
    try:
        args = {"asset_type": asset_type} if asset_type != "video" else {}
        if limit is not None:
            args["limit"] = limit
        return search_web_stock(settings, query=query or "", collection=collection, **args)
    except (OSError, ValueError) as error:
        return {"success": False, "status": "web_stock_unavailable", "error": str(error)}


def _local_candidates(settings, query, scene, *, explicit=False, scene_only=False, reserved=(), asset_type=None):
    target_us = round(scene["duration"] * 1e6)
    speed = scene.get("stock_speed")
    minimum = speed if speed is not None else MIN_AUTO_SCENE_SPEED if scene_only else 1
    duration_ms = math.ceil(round(target_us * minimum) / 1000)
    args = {"min_duration_ms": duration_ms, "source_pool": "jianying", "limit": 5}
    if asset_type:
        args["asset_type"] = asset_type
    if scene_only:
        args["limit"] = 20
    hits = search_broll_shots(settings, query, availability="timeline_ready", **args)["matches"]
    if scene_only:
        hits = _rank_scene_hits([hit for hit in hits if not stock_scene_keys(hit).intersection(reserved)], target_us, speed)
    if explicit and not hits:
        hits = search_broll_shots(settings, query, availability="editor_only", **args)["matches"]
        if scene_only:
            hits = _rank_scene_hits([hit for hit in hits if not stock_scene_keys(hit).intersection(reserved)], target_us, speed)
    return [{key: hit[key] for key in ("shot_id", "availability", "description", "start_ms", "end_ms",
                                     "preview_frame", "asset_title", "tags", "available_seconds", "suggested_speed",
                                     "timing_fit", "source", "asset_id", "resource_key", "cover_key") if key in hit} for hit in hits]


def _indexed_candidates(settings, query, asset_type):
    if not query:
        return []
    indexed = search_downloaded_stock(settings, query, asset_type, 8)
    return [row for row in indexed["candidates"] if row.get("compositing") != "opaque"]


def _scene_timing_hint(target_us, available_us, speed):
    used = fit_source_duration(target_us, available_us, speed)
    if used is None:
        return None
    multiplier = used / target_us
    return {"available_seconds": available_us / 1e6, "suggested_speed": round(multiplier, 6),
            "timing_fit": ("slow_down" if used < target_us else "speed_up" if used > target_us
                           else "trim" if available_us > used else "natural")}


def _rank_scene_hits(hits, target_us, speed):
    fitted = []
    for hit in hits:
        if is_stock_scene(hit) and (hint := _scene_timing_hint(target_us, (hit["end_ms"] - hit["start_ms"]) * 1000, speed)):
            fitted.append({**hit, **hint})
    return sorted(fitted, key=lambda row: row["timing_fit"] == "slow_down")[:5]


def _web_candidates(result, duration, *, scene_only=False, speed=None, reserved=()):
    # Web cards show whole seconds. The downloaded stream supplies the real duration.
    if not scene_only:
        return [item for item in result.get("candidates", [])
                if item.get("display_seconds") is None or item["display_seconds"] >= duration]
    fitted = []
    for item in result.get("candidates", []):
        if not is_stock_scene(item) or stock_scene_keys(item).intersection(reserved):
            continue
        seconds = item.get("display_seconds")
        if seconds is None:
            fitted.append(item)
        elif hint := _scene_timing_hint(round(duration * 1e6), round(seconds * 1e6), speed):
            fitted.append({**item, **hint})
    return sorted(fitted, key=lambda row: row.get("timing_fit") == "slow_down")


def _used_stock_scenes(settings, spec):
    roots = stock_roots(settings)
    sources = [((beat.get("layout") or {}).get("with") or {}).get("media") or {} for beat in spec["beats"]]
    sources.extend(row for row in spec.get("broll") or []
                   if isinstance(row, dict) and (row.get("layout") or {}).get("kind") != "inset")
    used = set()
    for row in sources:
        if row.get("shot_id"):
            shot = resolve_broll_shot(settings, row["shot_id"])
            if shot["source_pool"] == "jianying":
                used.update(stock_scene_keys(shot))
        elif row.get("source"):
            path = Path(row["source"]).resolve()
            if stock_origin(roots, path):
                used.update(stock_scene_keys(web_stock_record(settings, path), path))
    return used


def _distribute_stock_candidates(scenes, reserved):
    """Give each scene a distinct first choice before distributing alternatives."""
    groups = []
    for scene in scenes:
        web = scene.get("web_stock", {})
        buckets = [scene.get("candidates", []), web.get("candidates", []),
                   *(shelf["candidates"] for shelf in web.get("collections", {}).values())]
        rows = []
        for bucket in buckets:
            rows.extend((bucket, item, stock_scene_keys(item)) for item in bucket)
            bucket.clear()
        groups.append(rows)

    def allocate(rows, count):
        for bucket, item, keys in rows:
            if not keys or keys & reserved:
                continue
            reserved.update(keys)
            bucket.append(item)
            count -= 1
            if count == 0:
                break

    # A scene with fewer usable alternatives gets priority when two scenes share a source.
    for rows in sorted(groups, key=lambda rows: len(rows)):
        allocate(rows, 1)
    for rows in groups:
        allocate(rows, len(rows))


def _motion_suggestion(scenes, beats):
    cues = (("避坑|踩坑|最大的坑|风险|要注意|合规红线", "感叹号", "pop"),
            ("三件事|第一步|核对清单", "对勾", "tick"))
    for scene, beat in zip(scenes, beats):
        if scene["duration"] < 2 or beat.get("stock") is False or "accents" in beat or has_point_overlay(beat):
            continue
        for cue in scene["caption_cues"]:
            if cue["at"] >= scene["duration"] - 1:
                continue
            for pattern, query, sound in cues:
                if re.search(pattern, cue["text"]):
                    return {"scene": scene["scene"], "query": query, "phrase": cue["text"],
                            "offset": cue["at"], "sound": sound}
        if scene["recipe"] in {"list", "steps", "checklist", "compare", "number", "quote"}:
            compare = scene["recipe"] == "compare"
            checklist = scene["recipe"] in {"list", "steps", "checklist"}
            return {"scene": scene["scene"], "query": "箭头" if not checklist else "对勾",
                    "phrase": (scene["graphic_data"] or {}).get("title") or scene["intent"],
                    "offset": 0, "sound": "swipe" if compare else "tick" if checklist else "pop"}
    return None


def _auxiliary_sources(spec):
    scope = spec.get("auxiliary_sources", "allowed")
    if scope not in ("allowed", "provided_only"):
        raise ValueError("auxiliary_sources 支持 allowed 或 provided_only")
    return scope


def _review_auxiliary_materials(settings, spec, scenes, accents, blocked_web=None):
    if _auxiliary_sources(spec) == "provided_only":
        return {"status": "provided_only", "motion_suggestion": None, "sticker_queries": [], "sound_candidates": []}
    suggestion = None if accents else _motion_suggestion(scenes, spec["beats"])
    sticker_results = {}
    for mark in accents + ([suggestion] if suggestion else []):
        query = mark["query"]
        asset_type = mark.get("asset_type", "sticker")
        duration = mark.get("duration", 1.5)
        hits = _local_candidates(settings, query, {"duration": duration}, asset_type=asset_type)
        mark["candidates"] = hits
        if hits:
            continue
        indexed = _web_candidates({"candidates": _indexed_candidates(settings, query, asset_type)}, duration)
        if indexed:
            mark["web_stock"] = {"status": "indexed", "next_tool": "get_jianying_web_stock", "candidates": indexed}
            continue
        key = (asset_type, query)
        if key not in sticker_results:
            sticker_results[key] = blocked_web or _web_search(settings, query, asset_type=asset_type)
        result = sticker_results[key]
        mark["web_stock"] = {
            **{key: result[key] for key in ("status", "next_tool", "error", "alternative_calls") if key in result},
            "candidates": _web_candidates(result, duration),
        }
    sounds = []
    if suggestion or accents:
        cue_id = suggestion["sound"] if suggestion else "pop"
        sounds = [cue for cue in list_sfx()["cues"] if cue["id"] == cue_id]
    return {"status": "reviewed" if suggestion or accents else "no_accent_suggested",
            "motion_suggestion": suggestion, "sticker_queries": [query for kind, query in sticker_results if kind == "sticker"],
            "gif_queries": [query for kind, query in sticker_results if kind == "gif"],
            "sound_candidates": sounds,
            "authorization_required": any(row["status"] == "authorization_required" for row in sticker_results.values())}


def review_compiled_materials(settings, spec, compiled_beats, timeline_path, joins=()):
    scenes = list(_scenes(spec, caption_transcripts(settings, spec.get("asr_context", "")), compiled_beats))
    sheet = Path(timeline_path).with_name("视频脚本.md")
    with atomic_text_writer(sheet) as out:
        out.write(_script_table("按编译后的镜头时长列出视听安排。", spec["name"], scenes, joins, spec.get("topics")))
    return _review_auxiliary_materials(settings, spec, scenes, []), str(sheet)


def _library_queries(spec):
    queries = spec.get("library_queries", {})
    if not isinstance(queries, dict) or set(queries) - {"sticker", "gif", "sound", "music"} or any(
        not isinstance(query, str) or not 1 <= len(query.strip()) <= 100 for query in queries.values()
    ):
        raise ValueError("library_queries 支持 sticker、gif、sound、music 的关键词，长度为 1–100 字")
    return queries


def _library_candidates(settings, kind, keyword, login_required=False):
    indexed = _indexed_candidates(settings, keyword, kind)
    if indexed:
        return {"status": "indexed", "query": keyword, "next_tool": "get_jianying_web_stock", "candidates": indexed}
    if login_required:
        return {"status": "waiting_for_authorization"}
    result = _web_search(settings, keyword, collection="keyword" if keyword else "recommended", asset_type=kind, limit=5)
    return {**{k: result[k] for k in ("status", "next_tool", "error", "alternative_calls", "account_url",
                                      "next_action", "http_status") if k in result},
            "query": keyword, "candidates": result.get("candidates", [])}


def _review_library(settings, spec, scenes, split, auxiliary, audio, login_required, music):
    if _auxiliary_sources(spec) == "provided_only":
        return {"status": "provided_only", "assets": {}}
    queries = _library_queries(spec)
    explicit_video = [s["scene"] for s in scenes if s["query"]]
    assets = {"music": music, "video": {"status": "scene_candidates" if explicit_video else split["status"],
                                       "scenes": explicit_video, "source": split.get("source")}}
    accents = [a for scene in scenes for a in scene["accents"]]
    if suggestion := auxiliary.get("motion_suggestion"):
        accents.append(suggestion)
    audio_candidates = {"sound": [*audio["caption"], *audio["transition"]]} if audio else {}
    kinds = ("sticker", "gif", "sound")
    if not explicit_video and split["status"] != "selected":
        kinds = ("video", *kinds)
    for kind in kinds:
        marks = [a for a in accents if a.get("asset_type", "sticker") == kind]
        local_audio = audio_candidates.get(kind, [])
        if kind not in queries and marks:
            assets[kind] = {"status": "scene_candidates", "scenes": [a["scene"] for a in marks]}
            continue
        if kind not in queries and local_audio:
            assets[kind] = {"status": "audio_collection", "candidates": local_audio}
            continue
        keyword = queries.get(kind) or ("提示音" if kind == "sound" else None)
        assets[kind] = _library_candidates(settings, kind, keyword, login_required)
        login_required = login_required or assets[kind]["status"] == "authorization_required"
    return {"status": "authorization_required" if login_required else "reviewed", "assets": assets,
            "next_action": "核对用途、预览和来源。对适合的候选调用 get_jianying_web_stock。"
                           "场景和动效检查实际画面并入库，音效写入 sound_cues，配乐写入 bgm。"}


def review_stock_split(settings, spec: dict, scenes: list[dict] | None = None) -> dict:
    scope = _auxiliary_sources(spec)
    required = spec.get("require_scene_split", False)
    if type(required) is not bool:
        raise ValueError("require_scene_split 需要布尔值")
    beats = spec.get("beats") or []
    duration = sum(s["duration"] for s in scenes) if scenes is not None else estimate_seconds(spec)
    # A one-minute edit may land a few seconds under its target after trimming.
    if duration < 55 or not any(isinstance(b, dict) and b.get("kind", "talk") == "talk" for b in beats):
        return {"status": "not_required"}
    def stacked(layout):
        return isinstance(layout, dict) and layout.get("kind") == "stacked"

    rounded_scenes = [s["scene"] for s in (scenes or []) if s["layout"] == ROUNDED_FACE_BOX and s["duration"] >= 4]
    if rounded_scenes:
        return {"status": "selected", "source": "provided", "scenes": rounded_scenes}

    provided = [i for i, beat in enumerate(beats, 1) if isinstance(beat, dict)
                and beat.get("kind", "talk") == "talk" and stacked(layout := beat.get("layout"))
                and isinstance(secondary := layout.get("with"), dict)
                and isinstance(media := secondary.get("media"), dict) and isinstance(media.get("source"), str) and media["source"]
                and Path(media["source"]).expanduser().is_file()
                and (Path(media["source"]).resolve() != Path(beat.get("source") or "").resolve()
                     or media.get("start", 0) != beat.get("start", 0))
                and (scenes[i - 1]["duration"] if scenes is not None else estimate_seconds({"beats": [beat]})) >= 4]
    if provided:
        return {"status": "selected", "source": "provided", "scenes": provided}
    camera_paths = {Path(b["source"]).resolve() for b in beats
                    if isinstance(b, dict) and b.get("kind", "talk") == "talk" and isinstance(b.get("source"), str)}
    for row in spec.get("broll") or []:
        if not (isinstance(row, dict) and stacked(row.get("layout"))
                and isinstance(row.get("duration"), (int, float)) and row["duration"] >= 4):
            continue
        if (isinstance(row.get("source"), str) and Path(row["source"]).expanduser().is_file()
                and Path(row["source"]).resolve() not in camera_paths):
            return {"status": "selected", "source": "provided"}
        if isinstance(row.get("shot_id"), str) and row["shot_id"]:
            shot = get_broll_shot(settings, row["shot_id"])
            if not shot["timeline_ready"]:
                continue
            if shot["source_pool"] == "jianying" and scope == "allowed" and is_stock_scene(shot):
                return {"status": "selected", "source": "jianying"}
            if shot["source_pool"] == "personal" and Path(shot["media"]["path"]).resolve() not in camera_paths:
                return {"status": "selected", "source": "provided"}
    if scope == "provided_only":
        return {"status": "provided_only"}
    scheduled = [i for i, b in enumerate(beats, 1)
                 if isinstance(b, dict) and isinstance(b.get("stock"), dict)
                 and stacked(b["stock"].get("layout") or DEFAULT_STOCK_LAYOUT)
                 and (scenes[i - 1]["duration"] if scenes is not None else estimate_seconds({"beats": [b]})) >= 4]
    if scheduled:
        return {"status": "planned", "scenes": scheduled}
    if not required:
        return {"status": "optional"}
    return {"status": "required",
            "next_action": "先检查用户上传的镜头，合适就用 layout.with.media 做上下分屏。"
                           "缺合适镜头时用 stock.query 搜剪映库存，布局设 stacked。"
                           "提示需要登录就打开一次性授权窗口。场景建议连续停留约 5–8 秒。"}


def _untimed_lines(spec, scenes):
    return [{"scene": s["scene"], "source": s["source"], "source_start": s["source_start"] + c["at"],
             "source_end": s["source_start"] + c["end"], "text": c["text"]} for s in scenes
            if s.get("source") and timed_dialogue_lines(spec, spec["beats"][s["scene"] - 1])
            for c in s["caption_cues"] if "\n" in c["text"]]


def _transcription_calls(spec, sources):
    return [{"tool": "analyze_video_source", "arguments": {
        "source": source, "detail": "transcript", "transcription": "local", "prefer_subtitles": False,
        **({"asr_context": spec["asr_context"]} if spec.get("asr_context") else {}),
    }} for source in sources]


def _save_plan(settings, spec, brief, media_root, scenes, dialogue, reviews):
    folder = create_output_folder(settings, "scripts")
    path, sheet = folder / "script.json", folder / "视频脚本.md"
    media_dir = str(Path(media_root).expanduser().resolve()) if media_root else None
    with atomic_text_writer(path) as f:
        json.dump({**spec, "video_script": {"version": 1, "brief": brief, "media_root": media_dir, "scenes": scenes,
                                          "dialogue_cut_review": dialogue, **reviews}}, f, ensure_ascii=False, indent=2)
    sheet.write_text(_script_table(brief, spec["name"], scenes, dialogue["joins"], spec.get("topics")), encoding="utf-8")
    return {"script_path": str(path), "script_table_path": str(sheet)}


def plan_script(settings, brief, spec, media_root=None, *, open_login_if_needed=False, check_library=False,
                rough_cut_only=False):
    if not brief.strip():
        raise ValueError("请写明本期视频要讲清的问题")
    spec = {"style_preset": "seller_reference", **spec}
    if spec.get("caption_mode") == "single":
        spec.pop("caption_mode")
    # Explicit audio replaces the template's synthesized bed.
    if spec.get("bgm") is not None:
        spec.pop("music", None)
    try:
        if not rough_cut_only or spec.get("ending"):
            spec = prepare_ending(spec)
        resolved = resolve_episode_media(spec, Path(media_root).expanduser().resolve()) if media_root else spec
        portrait_review, composition_review = {}, {}
        transcripts = caption_transcripts(settings, spec.get("asr_context", ""))
        beats = resolved.get("beats")
        fps = spec.get("fps", 30)
        if not isinstance(beats, list) or not 1 <= len(beats) <= MAX_BEATS or not all(isinstance(b, dict) for b in beats):
            raise ValueError("口播粗剪需要非空的 beats 分镜对象数组")
        if type(fps) is not int or not 1 <= fps <= 120:
            raise ValueError("fps 需为 1–120 的整数")
        dialogue_review = review_dialogue_cuts(beats, transcripts, fps, resolved, include_source_cues=rough_cut_only)
        repeats = review_repeated_takes(beats, fps)
        if rough_cut_only:
            missing = list(dict.fromkeys(b["source"] for b in dialogue_review["boundaries"] if not b["first_cue"]))
            issue = repeated_take_issue(repeats) if repeats else dialogue_preflight(dialogue_review, [], [], final=False, check_joins=True)
            if missing and not issue:
                issue = {"status": "caption_source_timing_required", "next_action": "先补原片转写或绑定带源时码的 SRT，再核对所选台词。"}
            return {"stage": "rough_cut", "status": issue["status"] if issue else "rough_cut_review",
                    "dialogue_cut_review": dialogue_review, "repeated_take_review": repeats,
                    "missing_source_timing": missing, "caption_sync_calls": _transcription_calls(spec, missing),
                    "stock_calls": [], "next_tool": "plan_video_script",
                    "next_action": issue["next_action"] if issue else
                                   "按原片时码复听 cleanup_candidates、cuts 和 joins，选定要保留的完整原话。"
                                   "改好 beats 的入出点，再按美颜、BGM、素材的顺序完成视听脚本。"}
        scenes = list(_scenes(resolved, transcripts, portrait_review=portrait_review, composition_review=composition_review))
    except EndingError as exc:
        return exc.response()
    summary = ending_review(spec)
    untimed = _untimed_lines(spec, scenes)
    publication = _publication(spec, scenes)
    sync_review = [{"scene": s["scene"], "source": s["source"], "at": s["at"], **s["caption_sync"]}
                   for s in scenes if any(s.get("caption_sync", {}).get(key) for key in ("issues", "script_corrections"))]
    missing_sources = dict.fromkeys([*(row["source"] for row in sync_review if "missing_source_transcript" in row["issues"]),
                                     *(row["source"] for row in untimed)])
    sync_calls = _transcription_calls(spec, missing_sources)
    sync_rows = [{**s["caption_sync"], "scene": s["scene"], "source": s["source"],
                  "source_start": s["source_start"], "source_end": s["source_end"]} for s in scenes if s.get("caption_sync")]
    scope = _auxiliary_sources(spec)
    rough_issue = dialogue_preflight(dialogue_review, sync_rows, [], final=publication is not None, check_joins=True)
    if repeats or (rough_issue and (publication is not None or scope == "allowed")):
        issue = repeated_take_issue(repeats) if repeats else rough_issue
        paths = _save_plan(settings, spec, brief, media_root, scenes, dialogue_review,
                           {"summary_review": summary, "rough_cut_pending": True})
        return {**issue, **paths, "stage": "rough_cut", "success": False, "next_tool": "plan_video_script",
                "stock_calls": [], "scenes": scenes, "dialogue_cut_review": dialogue_review,
                "caption_sync_calls": sync_calls, "caption_sync_review": sync_review, "untimed_lines": untimed,
                "composition_review": composition_review, **({"repeated_take_review": repeats} if repeats else {})}
    if composition_review["violations"]:
        return {"success": False, "status": "layout_spacing_required", "next_tool": "plan_video_script",
                "composition_review": composition_review, "dialogue_cut_review": dialogue_review,
                "caption_sync_review": sync_review, "untimed_lines": untimed, "stock_calls": [],
                "next_action": "按镜号重排构图。将适合的实景通过 broll 覆盖到相关口播上，保持原声、字幕和总时长，再校对标出的切点。"}
    beauty = speaker_beauty(resolved)
    accents = [accent for scene in scenes for accent in scene["accents"]]
    if scope == "provided_only" and (accents or any(scene["query"] for scene in scenes)):
        raise ValueError("provided_only 限定使用已提供素材，库存检索请先明确允许的辅助素材范围")
    keyword_results, shelves = {}, {}
    stock_calls = []
    blocked_web = None
    audio_review = audio_library_plan(settings, resolved) if spec.get("audio_library") else None
    music = None
    if check_library and scope == "allowed":
        music_query = _library_queries(spec).get("music")
        if not music_query and resolved.get("bgm"):
            music = {"status": "selected", "bgm": resolved["bgm"]}
        elif not music_query and audio_review and audio_review["music"]:
            music = {"status": "audio_collection", "candidates": audio_review["music"]}
        else:
            music = _library_candidates(settings, "music", music_query or "纯音乐")
        if music["status"] == "authorization_required":
            blocked_web = {"status": "authorization_required", "next_tool": "authorize_jianying_web_stock"}
            stock_calls = [{"tool": "authorize_jianying_web_stock", "arguments": {}}]
    reserved = _used_stock_scenes(settings, resolved) if scope == "allowed" else set()
    for scene in scenes:
        query = scene["query"]
        if not query or scope == "provided_only":
            continue
        hits = _local_candidates(settings, query, scene, explicit=True, scene_only=True, reserved=reserved)
        scene["candidates"] = hits
        if any(hit["availability"] in ("local_video", "native_draft") for hit in hits):
            continue
        indexed = _web_candidates({"candidates": _indexed_candidates(settings, query, "video")}, scene["duration"],
                                  scene_only=True, speed=scene.get("stock_speed"), reserved=reserved)
        if indexed:
            scene["web_stock"] = {"status": "indexed", "next_tool": "get_jianying_web_stock", "candidates": indexed}
            continue
        if query not in keyword_results and blocked_web is None:
            lookup = keyword_results[query] = _web_search(settings, query)
            if lookup["status"] not in ("listed", "stock_search_error", "search_response_unknown", "web_query_too_long"):
                blocked_web = lookup
                if lookup["status"] == "authorization_required":
                    stock_calls = [{"tool": "authorize_jianying_web_stock", "arguments": {}}]
        result = keyword_results.get(query, blocked_web)
        scene["web_stock"] = {
            **{k: result[k] for k in ("status", "site_message", "next_tool", "error") if k in result},
            "candidates": _web_candidates(result, scene["duration"], scene_only=True, speed=scene.get("stock_speed"), reserved=reserved),
        }
        if (result["status"] in ("listed", "stock_search_error", "search_response_unknown") and not any(
            item.get("acquisition") != "preview_only" for item in scene["web_stock"]["candidates"]
        )):
            fallback = {}
            for collection in ("favorites", "recommended"):
                if collection not in shelves:
                    shelves[collection] = _web_search(settings, collection=collection)
                listing = shelves[collection]
                fallback[collection] = {"status": listing["status"], "candidates": _web_candidates(
                    listing, scene["duration"], scene_only=True, speed=scene.get("stock_speed"), reserved=reserved)}
            scene["web_stock"]["collections"] = fallback
    _distribute_stock_candidates(scenes, reserved)
    auxiliary = _review_auxiliary_materials(settings, spec, scenes, accents, blocked_web if stock_calls else None)
    split_review = review_stock_split(settings, resolved, scenes)
    if auxiliary.get("authorization_required"):
        stock_calls = [{"tool": "authorize_jianying_web_stock", "arguments": {}}]
    library = _review_library(settings, spec, scenes, split_review, auxiliary, audio_review, bool(stock_calls), music) if check_library else None
    if library and library["status"] == "authorization_required":
        stock_calls = [{"tool": "authorize_jianying_web_stock", "arguments": {}}]
    paths = _save_plan(settings, spec, brief, media_root, scenes, dialogue_review, {
        "auxiliary_review": auxiliary, "summary_review": summary, "composition_review": composition_review,
        "portrait_review": portrait_review, **({"library_review": library} if library is not None else {})})
    authorization = None
    if stock_calls and open_login_if_needed:
        try:
            authorization = open_stock_login()
        except (OSError, ValueError) as error:
            authorization = {"status": "login_window_failed", "error": str(error)}
        if authorization["status"] in ("login_window_opened", "session_busy"):
            stock_calls = []
        authorization["retry_tool"] = "plan_video_script"
        authorization["retry_arguments"] = {"brief": brief, "spec": spec,
                                           **({"media_root": str(Path(media_root).expanduser().resolve())} if media_root else {})}
    return {**paths, "scenes": scenes, "stock_calls": stock_calls, "summary_review": summary, "speaker_beauty": beauty,
            "dialogue_cut_review": dialogue_review,
            "untimed_lines": untimed,
            "composition_review": composition_review,
            **({"publication": publication} if publication else {}),
            "portrait_review": portrait_review,
            **({"repeated_take_review": repeats} if repeats else {}),
            "caption_sync_review": sync_review,
            "caption_sync_calls": sync_calls,
            **({"authorization": authorization} if authorization is not None else {}),
            **({"library_review": library} if library is not None else {}),
            "motion_suggestion": auxiliary["motion_suggestion"], "auxiliary_review": auxiliary,
            **({"audio_review": audio_review} if audio_review is not None else {}),
            "stock_split_review": split_review,
            "stock_review": {"local_searches": sum("candidates" in s for s in scenes),
                             "scenes_to_select": [s["scene"] for s in scenes if s["query"]],
                             "accents_to_select": [a["scene"] for a in accents],
                             "sticker_queries": auxiliary["sticker_queries"],
                             "web_queries": list(keyword_results)},
            "next_tool": ("plan_video_script" if authorization or split_review["status"] == "required" or repeats or
                          dialogue_review["needs_recut"] or untimed or
                          (publication and (dialogue_review["needs_pause"] or missing_sources or any("script_difference" in row for row in sync_review))) else
                          "authorize_jianying_web_stock" if stock_calls else "execute_video_script")}


def execute_script(settings, path, selections, media_root, dry_run, openfilm_project=False, stock_skip_reasons=None,
                   library_skip_reason=None, *, update_existing=False, export_mp4=False):
    if dry_run and export_mp4:
        raise ValueError("导出 MP4 需要 dry_run=false")
    file = absolute_file(path, "视频脚本")
    document = json.loads(file.read_text(encoding="utf-8-sig"))
    saved = document.get("video_script") or {}
    if saved.get("version") != 1:
        raise ValueError("请使用 plan_video_script 返回的 script_path")
    spec = read_episode_file(file, media_root or saved.get("media_root"))
    spec.pop("video_script")
    if export_mp4:
        spec.setdefault("require_timed_lines", True)
    if saved.get("summary_review", {}).get("required") or any(scene.get("recipe") for scene in saved["scenes"]):
        spec["require_summary"] = True
    if saved.get("summary_review", {}).get("requires_recap"):
        spec["require_recap"] = True
    try:
        spec = prepare_ending(spec)
        transcripts = caption_transcripts(settings, spec.get("asr_context", ""))
        composition_review = {}
        scenes = list(_scenes(spec, transcripts, composition_review=composition_review))
    except EndingError as exc:
        return {**exc.response(), "script_path": str(file), "draft_path": None}
    if repeats := review_repeated_takes(spec["beats"], spec.get("fps", 30)):
        return repeated_take_issue(repeats)
    publication_requested = export_mp4 or "publication" in spec
    check_caption_timing = not dry_run and (publication_requested or spec.get("require_timed_lines"))
    check_rough_cut = saved.get("rough_cut_pending") or (not dry_run and _auxiliary_sources(spec) == "allowed")
    if check_rough_cut or check_caption_timing:
        dialogue = review_dialogue_cuts(spec["beats"], transcripts, spec.get("fps", 30), spec)
        sync_rows = [{**{key: s[key] for key in ("scene", "source", "source_start", "source_end")}, **s["caption_sync"]}
                     for s in scenes if s.get("caption_sync")]
        if issue := dialogue_preflight(dialogue, sync_rows, _untimed_lines(spec, scenes) if check_caption_timing else [],
                                       final=publication_requested, check_joins=check_rough_cut):
            return issue
    if saved.get("rough_cut_pending"):
        return {"success": False, "status": "replan_required", "draft_path": None, "next_tool": "plan_video_script",
                "next_action": "原脚本在粗剪阶段暂停。请按改好的原片区间重新规划美颜、配乐和素材。"}
    if composition_review["violations"]:
        return {"success": False, "status": "layout_spacing_required", "draft_path": None,
                "next_action": "将相关实景作为 broll 覆盖已有口播并保留字幕，或调整分屏顺序，然后重新规划。",
                "composition_review": composition_review,
                "dialogue_cut_review": review_dialogue_cuts(spec["beats"], transcripts, spec.get("fps", 30), spec),
                "untimed_lines": _untimed_lines(spec, scenes), "next_tool": "plan_video_script"}
    library = saved.get("library_review")
    if _auxiliary_sources(spec) == "allowed" and library and library["status"] == "authorization_required":
        return {"success": False, "status": "authorization_required", "draft_path": None,
                "library_review": library, "next_tool": "plan_video_script",
                "next_action": "请用户完成一次性剪映登录并关闭窗口，再重新规划并选用库存素材。"}
    split_review = review_stock_split(settings, spec, scenes)
    if split_review["status"] == "required":
        return {"success": False, "status": "stock_split_required", "draft_path": None,
                "stock_split_review": split_review, "next_tool": "plan_video_script"}
    planned = {str(s["scene"]): s for s in saved["scenes"]}
    stock_scenes = {str(s["scene"]): s for s in scenes if s["query"]}
    accents = {a["scene"]: a for s in scenes for a in s["accents"]}
    accent_records = {a["scene"]: a for s in planned.values() for a in s.get("accents", [])}
    # Saved v1 plans may contain candidates inferred for an explicitly unplanned scene.
    legacy_scenes = {key for key, row in planned.items() if row.get("local_stock_query") and key not in stock_scenes}
    selections = {str(key): value for key, value in selections.items() if str(key) not in legacy_scenes}
    if selections.keys() - (stock_scenes.keys() | accents.keys()):
        raise ValueError("selections 的键须为库存场景编号或短动效编号")
    skip_reasons = {str(key): value.strip() for key, value in (stock_skip_reasons or {}).items()}
    placements, pending, decisions = [], [], []
    used_scene_keys = _used_stock_scenes(settings, spec) if stock_scenes else set()
    for number, scene in {**stock_scenes, **accents}.items():
        is_accent = number in accents
        if is_accent:
            layout = scene["layout"]
            record = accent_records[number]
        else:
            beat = spec["beats"][int(number)-1]
            stock = beat.pop("stock", None) or {}
            layout = stock.get("layout") or DEFAULT_STOCK_LAYOUT
            if beat.get("scene_preset") == "message_window":
                # The resolved window is now carried by the B-roll placement.
                beat.pop("scene_preset")
            record = planned[number]
        query = scene["query"] or record["query"]
        candidates = record.get("candidates", [])
        web = record.get("web_stock", {})
        can_review = candidates or web.get("candidates") or any(
            shelf["candidates"] for shelf in web.get("collections", {}).values())
        selection = {"scene": number, "query": query, "candidates": candidates}
        if web:
            selection["web_stock"] = web
        choice = selections.get(number) or ("keep_camera" if skip_reasons.get(number) else None)
        if web.get("status") == "authorization_required" and (choice is None or choice == "keep_camera"):
            pending.append({**selection, "status": "authorization_required", "next_action": "完成一次性登录后重新规划选材。"})
            continue
        if choice == "keep_camera":
            reason = skip_reasons.get(number, "").strip()
            if can_review and not reason:
                pending.append({**selection, "status": "stock_skip_reason_required"})
                continue
            decisions.append({"scene": number, "status": "kept_camera", "query": query,
                              "reason": reason or "本次检索未提供可核对的候选",
                              "web_status": web.get("status")})
            continue
        if not choice:
            pending.append(selection)
            continue
        hit = resolve_broll_shot(settings, choice)
        if hit["source_pool"] != "jianying" or not hit["timeline_ready"]:
            pending.append({"scene": number, "shot_id": choice, "availability": hit["availability"], "source_pool": hit["source_pool"]})
            continue
        if not is_accent and not is_stock_scene(hit):
            pending.append({**selection, "shot_id": choice, "status": "not_scene_footage"})
            continue
        keys = stock_scene_keys(hit) if not is_accent else set()
        if keys & used_scene_keys:
            pending.append({**selection, "shot_id": choice, "status": "duplicate_stock_source",
                            "next_action": "该源素材已用于另一镜，请换候选或填写保留主讲的原因。"})
            continue
        available_us = (hit["end_ms"] - hit["start_ms"]) * 1000
        target_us = round((scene["at"] + scene["duration"]) * 1e6) - round(scene["at"] * 1e6)
        speed = scene.get("stock_speed") if not is_accent else None
        used = fit_source_duration(target_us, available_us, speed, allow_slowdown=not is_accent)
        if used is None:
            pending.append({**selection, "shot_id": choice, "status": "stock_source_too_short",
                            "available_seconds": available_us / 1e6, "target_seconds": scene["duration"],
                            "next_action": "按动作缩短本段成片区间、检查指定倍速，或选择更长的同类镜头。"})
            continue
        used_scene_keys.update(keys)
        placements.append({"shot_id": choice, "at": scene["at"], "duration": scene["duration"],
                           **({"speed": speed} if speed is not None else {}),
                           **({"layout": layout} if layout else {})})
        decisions.append({"scene": number, "shot_id": choice, "query": query, "description": hit["description"],
                          "speed": used / target_us})
    if pending:
        if any(row.get("status") == "authorization_required" for row in pending):
            return {"success": False, "status": "authorization_required", "pending": pending, "draft_path": None,
                    "next_tool": "plan_video_script", "next_action": "主动请用户完成剪映授权。登录并关闭专用窗口后重新规划选材。"}
        return {"success": False, "status": "stock_selection_required", "pending": pending, "draft_path": None,
                "next_action": "核对本地和网页候选。选中网页候选时先导出、抽帧并入库，再提交 shot_id。"
                               "有候选却保留主讲时，在 stock_skip_reasons 写画面或时长不适合的具体原因。"}
    if spec.get("require_scene_split") and split_review["status"] == "planned" and not any(
        row.get("layout", {}).get("kind") == "stacked" and row["duration"] >= 4 for row in placements
    ):
        return {"success": False, "status": "stock_split_unavailable", "draft_path": None,
                "stock_decisions": decisions,
                "next_action": "已规划的库存分屏缺可用镜头。按此段实际动作换词搜库，并向用户报告缺口。"}
    if library and _auxiliary_sources(spec) == "allowed" and not (library_skip_reason or "").strip():
        has_candidates = any(item.get("acquisition") != "preview_only" for row in library["assets"].values()
                             for item in row.get("candidates", []))
        stock_ids = [row["shot_id"] for row in spec.get("broll") or [] if row.get("shot_id")]
        stock_selected = bool(placements) or any(get_broll_shot(settings, key)["source_pool"] == "jianying" for key in stock_ids)
        downloads = (settings.work_root / "stock_web/downloads").resolve()
        audio = [spec.get("bgm") or {}, *(cue for beat in spec["beats"] for cue in beat.get("sound_cues", []))]
        audio_selected = spec.get("audio_library") or any(
            row.get("jianying_audio") or (row.get("source") and Path(row["source"]).resolve().parent == downloads)
            for row in audio
        )
        if has_candidates and not (stock_selected or audio_selected):
            return {"success": False, "status": "library_selection_required", "draft_path": None,
                    "library_review": library,
                    "next_action": "请从已返回的库存候选选出适合本片的素材，获取预览并排进脚本。"
                                   "实际核对后仍无合适素材，填写具体 library_skip_reason。"}
    options = {"dry_run": dry_run, "openfilm_project": openfilm_project, "update_existing": update_existing}
    publication = _publication(spec, scenes)
    if publication and not dry_run:
        unresolved = [{"scene": scene["scene"], **entry} for scene in scenes
                      for entry in scene.get("caption_wrap_review", []) if entry["status"] == "needs_phrasing"]
        if unresolved:
            return {"success": False, "status": "caption_phrasing_required", "draft_path": None,
                    "caption_wrap_review": unresolved, "next_tool": "plan_video_script",
                    "next_action": "按原意在校对 SRT 中补换行或分句，保持词和原声时码完整，然后再执行。"}
        graphic = create_video_graphic(settings, "cover", publication["cover_text"], image_path=publication.get("image_path"),
                                       width=spec.get("width", 1080), height=spec.get("height", 1920),
                                       style_preset=spec.get("style_preset"))
        publication["cover_path"] = graphic["image_path"]
    result = (place_broll_shots(settings, spec, placements, **options) if placements else
              publish_episode(settings, spec, **options))
    if project := result.get("openfilm_project_path"):
        result["preview_call"] = {"tool": "look_openfilm", "arguments": {"project_path": project}}
    receipt = {**result, "script_path": str(file), "stock_decisions": decisions, "stock_split_review": split_review,
            **({"publication": publication} if publication and result.get("success") else {}),
            **({"library_review": library} if library is not None else {}),
            **({"library_skip_reason": library_skip_reason.strip()} if library_skip_reason else {}),
            **({"auxiliary_review": saved["auxiliary_review"]} if "auxiliary_review" in saved else {})}
    if export_mp4 and result.get("draft_path") and result.get("success"):
        if publication and result.get("caption_wrap_risks"):
            return {**receipt, "success": False, "status": "caption_phrasing_required", "draft_ready": True,
                    "next_action": "按 caption_wrap_risks 提供的原生文本框回读调整断行，修订已有草稿后再导出。"}
        native = export_draft_at_canvas(settings, Path(result["draft_path"]), spec.get("width", 1080),
                                        spec.get("height", 1920), spec.get("fps", 30))
        receipt.update(native)
        if native["success"]:
            receipt.update(status="exported", mp4_path=native["output_path"])
    return receipt
