"""One recurring-show entry point over plan_script → execute_script. Never exports or updates a draft."""
from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from time import perf_counter

from .asset_batch import _write_batch_transcript, load_batch_catalog
from .config import Settings
from .draft_ops import _safe_name
from .edit_recipe import _digest
from .episode_sources import checked_policy
from .file_io import atomic_text_writer
from .production_graphics import absolute_file, create_output_folder
from .scene_continuity import DIVISION_BAND, UPPER_BAND
from .scene_product import EXAMPLE_BAND
from .series_assembly import FPS, MissingEvidence, NeedsReview, build_spec, read_clips, retain_breath
from .series_decision import decision_review
from .series_finish import clean_handles, finish, isolated_ordinal
from .series_intake import apply_readings, expand_candidate, spoken_terms
from .series_recipes import VERSION, IllustrationCatalog, Intake, SeriesFacts, SeriesJob, rank_recipes, repeat_cost
from .series_scene_review import compact, report_scenes, scene_state, source_report
from .series_variation import begin_rotation, variation_key
from .storyboard import _normalise
from .video_script import execute_script, plan_script


def _save(path: Path, data: dict):
    with atomic_text_writer(path) as out:
        json.dump(data, out, ensure_ascii=False, indent=2)


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _catalog(job: Intake) -> tuple[Intake, list[str]]:
    """Snapshot the local catalogue into this job. A later revision never changes a replay."""
    if not job.illustration_catalog_path or job.overrides.picture == "camera":
        return job, []
    try:
        path = absolute_file(job.illustration_catalog_path, "栏目示意镜头清单")
        catalog = IllustrationCatalog.model_validate(_read(path))
        actions = [*job.illustrations, *catalog.illustrations]
        # An episode-specific denial also blocks the matching shared sound.
        bank = {**catalog.action_sounds, **job.action_sounds}
        return Intake.model_validate({**job.model_dump(), "illustrations": actions, "action_sounds": bank}), []
    except (OSError, ValueError, RuntimeError):
        return job, ["共用示意镜头清单不可用或合计超过 120 条，只检查本期进料"]


def _resolve_batch(settings: Settings, job: Intake, folder: Path, *, policy: dict | None = None) -> Intake:
    if not job.batch_id:
        return job
    if job.batch_rights not in ("cleared", "local_edit"):
        raise NeedsReview("批次没有整体使用许可。授权不同时请逐片提供 source_subtitles")
    catalog = load_batch_catalog(settings, job.batch_id)
    if job.batch_rights == "local_edit" and catalog.get("local_edit") != {
        "title": job.title, "include_jianying": job.include_jianying,
    }:
        raise NeedsReview("本批次没有相符的本地制作请求，不能将素材盘点或受限进料改为自行装配")
    if job.batch_rights == "local_edit":
        current = checked_policy(catalog)
        if policy is not None:
            policy.update(current)
    # Never regenerate in the original batch folder. It may contain an editor's corrected SRT.
    _save(folder / "batch.json", catalog)
    result = _write_batch_transcript(folder, catalog["sources"], export_srt=True)
    # The authorization above applies to editing only. Keep that scope on the lock;
    # the per-source flags exist only in memory during this compilation.
    entries = [dict(s, rights="cleared") for s in result["source_subtitles"]]
    return Intake.model_validate({**job.model_dump(exclude={"batch_id", "batch_rights", "include_jianying"}),
                                  "source_subtitles": entries})


def _recent(settings: Settings, job: Intake, pending: list[dict]) -> list[dict]:
    root = settings.work_root / "production" / "series"
    episodes = {job.episode}
    signatures = []
    def rows():
        yield from reversed(pending)
        for path in sorted(root.glob("job-*/assembled.json"), key=lambda p: (p.stat().st_mtime_ns, p.parent.name),
                           reverse=True):
            try:
                yield _read(path)
            except (OSError, ValueError):
                continue  # A corrupt optional history record must not force a bad editorial choice.
    for row in rows():
        if (isinstance(row, dict) and row.get("series") == job.series and isinstance(row.get("episode"), str)
                and row["episode"] not in episodes and isinstance(row.get("signature"), dict)):
            signatures.append(row["signature"])
            episodes.add(row["episode"])
            if len(signatures) == 3:
                break
    return signatures


def _sources(spec: dict) -> set[str]:
    paths = {v["source"] for v in spec["broll"]}
    paths.update(spec.get("series_dependencies", []))
    if spec.get("bgm"):
        paths.add(spec["bgm"]["source"])
    for beat in spec["beats"]:
        paths.update(cue["source"] for cue in beat.get("sound_cues", []) if "source" in cue)
        paths.add((beat.get("voice") or beat)["source"])
        srt = Path(beat["caption"]["transcript_srt_path"])
        paths.add(str(srt))
        sidecar = srt.with_suffix(".srt.json")
        if srt.suffix.lower() == ".srt" and sidecar.is_file() and (srt.parent / "batch.json").is_file():
            paths.add(str(sidecar))
    return paths


def _checks(content: str, job: Intake, plan: dict, timeline: list[dict]) -> dict:
    """Screening timecodes for editorial review. These never imply comprehension or approval."""
    subject = next((s["at"] + c["at"] for s in plan["scenes"]
                    for c in s["caption_cues"] if job.subject in c["text"].replace("\n", "")), None)
    claim = next(row["speech_frame"] / FPS for row in timeline if row["role"] == "claim")
    # Timestamp the actual promised keywords, not just the start of the beat assigned to them.
    anchors = {}
    for scene, row in zip(plan["scenes"], timeline):
        for term in job.required_terms.get(row["role"], []):
            for cue in scene["caption_cues"]:
                if term in cue["text"].replace("\n", ""):
                    anchors.setdefault(row["role"], {}).setdefault(term, round(scene["at"] + cue["at"], 3))
                    break
    flags = []
    if content == "decision":
        if subject is None or subject > 4:
            flags.append("复核开场是否点明选择对象")
        if max(anchors.get("claim", {}).values(), default=claim) > 10:
            flags.append("复核核心判断是否可前移，核对条件是否已先回答问题")
    for row in timeline:
        if issue := row.get("audio", {}).get("channel_review"):
            flags.append(f"从 {row['speech_frame']/FPS:.2f} 秒起复听原声。左右相差 {issue['rms_gap_db']} dB，保留两侧")
        if "insert" in row and row["insert"]["duration"] < 1.5:
            flags.append(f"复看取段 {row['scene']} 的短画面，确认能看清新增细节或操作结果")
        elif content == "decision" and row["frames"][1] - row["frames"][0] < 1.5 * FPS:
            flags.append(f"复听取段 {row['scene']}，核对短句是否完整及画面是否闪切")
    fast = [{"scene": s["scene"], "at": round(s["at"] + cue["at"], 3)}
            for s in plan["scenes"] for cue in s["caption_cues"]
            if len("".join(cue["text"].split())) > 8 * (cue["end"] - cue["at"])]
    sync = [{"scene": row["scene"], "at": round(row["at"], 3), "issues": row["issues"]}
            for row in plan.get("caption_sync_review", []) if row.get("issues")]
    bounds = {b["scene"]: b for b in plan["dialogue_cut_review"].get("boundaries", [])}
    for item in sync:
        cut = bounds.get(item["scene"])
        if not cut or "cut_crosses_cue" not in item["issues"]:
            continue
        # A frame rounded a few milliseconds into an adjacent utterance can
        # trigger the scene-wide flag. Retain the overlap and the exact edge.
        if {"previous_cue_end_ms", "next_cue_start_ms", "source_start_ms", "source_end_ms"} <= cut.keys():
            overlap = {}
            if (end := cut["previous_cue_end_ms"]) is not None and end > cut["source_start_ms"]:
                overlap["in"] = end - cut["source_start_ms"]
            if (start := cut["next_cue_start_ms"]) is not None and start < cut["source_end_ms"]:
                overlap["out"] = cut["source_end_ms"] - start
            if overlap:
                item["overlap_ms"] = overlap
    joins = [{**{k: j[k] for k in ("scene", "gap_ms", "status")},
              "topic": timeline[j["scene"] - 1]["topic"], "join": timeline[j["scene"] - 1]["join"],
              "continuous_source": timeline[j["scene"] - 1].get("continuous_source", False),
              **({"audio": timeline[j["scene"] - 1]["splice_audio"]}
                 if "splice_audio" in timeline[j["scene"] - 1] else {}),
              "at": round(timeline[j["scene"] - 1]["frames"][0] / FPS, 3)}
             for j in plan["dialogue_cut_review"]["joins"]]
    if sync:
        flags.append("按 sync 时点复听源字幕与切点")
    if any(j["status"] == "review" for j in joins):
        flags.append("连播 joins 中需复听的两句，检查跨录次接话")
    if any(j.get("audio", {}).get("status") == "review" for j in joins):
        flags.append("同主题内有响度较高或无法确认的切点，复听后再签收")
    decision = decision_review(plan["scenes"], timeline, flags) if content == "decision" else []
    return {"subject_s": round(subject, 3) if subject is not None else None, "claim_s": round(claim, 3),
            **({"decision_windows": decision} if decision else {}),
            "anchor_cues_s": anchors, "screening": flags, "fast_captions": fast, "sync": sync,
            "joins": joins, "listen": _listen_points(timeline, sync, joins),
            "editorial_status": "待审片，未验证留存"}


def _listen_points(timeline: list[dict], sync: list[dict], joins: list[dict]) -> list[dict]:
    # Older or ambiguous reports have only a scene-level issue. Keep both
    # edges in that case, never claim to have verified the spoken syllable.
    edges = {}
    for row in sync:
        if "cut_crosses_cue" in row["issues"]:
            for direction, edge in (("in", row["scene"] - 1), ("out", row["scene"])):
                if not row.get("overlap_ms") or direction in row["overlap_ms"]:
                    edges.setdefault(edge, set()).add("cut_crosses_cue")
    for join in joins:
        if join["status"] in ("needs_pause", "review"):
            edges.setdefault(join["scene"] - 1, set()).add(join["status"])
        if join.get("join") == "continue" and not join.get("continuous_source"):
            edges.setdefault(join["scene"] - 1, set()).add("same_topic_splice")
            if join.get("audio", {}).get("status") == "review":
                edges[join["scene"] - 1].add("check_word_edge")

    def source(index, side):
        row = timeline[index]
        return {"source_id": row["source_id"], "at": round(row["source_frames"][side] / FPS, 3)}

    result = []
    for edge, issues in sorted(edges.items()):
        left = source(edge - 1, 1) if edge else None
        right = source(edge, 0) if edge < len(timeline) else None
        at = timeline[edge - 1]["frames"][1] if edge else 0
        result.append({"at": round(at / FPS, 3), "left": left, "right": right, "issues": sorted(issues)})
    return result


def _caption_issues(script: dict, result: dict) -> list[str]:
    planned = [(round((s["at"] + cue["at"]) * FPS), round((s["at"] + cue["end"]) * FPS), _normalise(cue["text"]))
               for s in script["video_script"]["scenes"] for cue in s["caption_cues"]]
    actual = result.get("caption_readback") or []
    bands = []
    for scene in (result.get("speaker_review") or {}).get("illustrations", ()):
        if scene.get("omitted"):
            continue
        if scene.get("caption_band") == "below":
            bands.append((scene["frames"], EXAMPLE_BAND, "商品示例下方"))
        elif scene.get("caption_band") == "above":
            bands.append((scene["frames"], UPPER_BAND, "主讲与手势上方"))
        elif scene.get("style") in ("brief", "delivery"):
            bands.append((scene["frames"], DIVISION_BAND, "分工对照下方"))
    issues = []
    if result.get("caption_wrap_risks"):
        issues.append("原生字幕换行风险")
    if (result.get("caption_overlap_review") or {}).get("peak_segments", 0) > 1:
        issues.append("单页字幕在原生时间线上重叠")
    if any(row["code"] == "no_safe_space" for row in (result.get("caption_safety") or {}).get("review", [])):
        issues.append("字幕无安全位置")
    if not planned or len(actual) != len(planned):
        return [*issues, f"字幕数量不一致，规划 {len(planned)} 条，回读 {len(actual)} 条"]
    for i, ((start, end, text), row) in enumerate(zip(planned, actual), 1):
        time = row["target_range_us"]
        a = round(time["start"] * FPS / 1_000_000)
        b = round((time["start"] + time["duration"]) * FPS / 1_000_000)
        if text != _normalise(row["text"]) or abs(a - start) > 1 or abs(b - end) > 1 or b <= a:
            issues.append(f"第 {i} 条字幕文字或时码与脚本不一致")
        # A native in-point can be one frame early. Check the full page,
        # including the first caption of the example in that case.
        for (first, last), band, where in bands:
            if first >= b or a >= last:
                continue
            y = (row.get("position") or {}).get("y")
            half = max(row.get("sizes") or [0])*3.75*len(row["text"].splitlines())
            if (type(y) not in (int, float) or not half
                    or not band[1]+half <= 960*(1-y) <= band[3]-half):
                issues.append(f"第 {i} 条字幕未落在{where}的预留区域")
                break
    return issues


def _run(settings: Settings, folder: Path, lock: dict, dry_run: bool, *, replay=False) -> dict:
    path = absolute_file(lock["script_path"], "栏目脚本")
    doc = _read(path)
    if replay:
        if _digest(path) != lock["script_hash"]:
            raise NeedsReview("原脚本已修改，复刻已停止。请用新进料重新装配")
        if not isinstance(doc, dict) or not isinstance(lock["inputs"], dict) or set(lock["inputs"]) != _sources(doc):
            raise NeedsReview("锁定素材清单与脚本不一致")
        for source, sha in lock["inputs"].items():
            if _digest(absolute_file(source, "锁定素材")) != sha:
                raise NeedsReview("锁定的原片、字幕或辅助素材已变化")
        doc["name"] = f'{lock["episode"]}-{folder.name}'
        path = folder / "script.json"
        _save(path, doc)
        lock = {**lock, "script_path": str(path), "script_hash": _digest(path)}
    _save(folder / "lock.json", lock)
    result = execute_script(settings, str(path), {}, None, dry_run, update_existing=False, export_mp4=False)
    ok = bool(result.get("success"))
    summary = {k: result.get(k) for k in ("status", "draft_path", "timeline_path")}
    if not ok and result.get("status") == "caption_phrasing_required":
        # A renderer deals in absolute frames. A production caller can
        # only check the current recording and the original source cues.
        locations = {r["scene"]: r for r in lock.get("timeline", [])}
        recheck = []
        for issue in result.get("caption_wrap_review", []):
            row = locations.get(issue.get("scene"))
            if row:
                recheck.append({k: row[k] for k in ("scene", "role", "source_id", "first", "last")})
                recheck[-1]["text"] = issue.get("text", "")
        summary["caption_recheck"] = recheck
        if lock.get("intake", {}).get("batch_rights") == "local_edit":
            result.update(next_tool="assemble_series_episode", caption_recheck=recheck,
                          next_action="按 caption_recheck 核对本批原句范围，优先使用完整候选或同义完整录次。"
                                      "保留判断和两边条件，无法安全换段就交编辑复核。不要改 SRT、草稿清单或绕开装配。")
    report = result.get("speaker_review")
    if ok and (report or "scene_state" in lock or "motion_state" in lock) and lock.get("timeline") and lock["modules"]["picture"] == "camera":
        report = report or {}
        review = report_scenes(report, lock["timeline"][-1]["frames"][1], lock.get("illustrations", ()))
        lock["checks"]["scene_review"] = review
        actual = scene_state(report)
        different = "scene_state" in lock and actual != lock["scene_state"]
        changed_motion = lock.get("motion_state") != report.get("motion")
        if replay and (different or changed_motion):
            ok = False
            summary["status"] = "scene_replay_review"
            result.update(success=False, status=summary["status"])
            result["scene_replay_review"] = {"expected": lock.get("scene_state", []), "actual": actual}
            if changed_motion:
                result["scene_replay_review"]["motion"] = {"expected": lock.get("motion_state"),
                                                           "actual": report.get("motion")}
            result["next_action"] = "本次编译的分镜与锁定记录不同，请检查抠像、构图或取色降级，不自动签收"
        elif not replay:
            if actual:
                lock["scene_state"] = actual
            if report.get("motion"):
                lock["motion_state"] = report["motion"]
        _save(folder / "lock.json", lock)
        if "illustrations" in report:
            report = {**report, "illustrations": [compact(s) for s in report["illustrations"]]}
    if ok and not dry_run:
        issues = _caption_issues(doc, result)
        if lock["modules"]["picture"] == "operation" and any(
            row.get("entrances") or row.get("transform_keyframes") for row in result.get("caption_readback", [])
        ):
            issues.append("演示段应使用静态字幕")
        result["series_caption_issues"] = issues
        if issues:
            ok = False
            summary["status"] = "caption_readback_review"
            summary["caption_issues"] = issues
        elif lock.get("intake", {}).get("batch_rights") == "local_edit":
            from .series_review import prepare_export
            try:
                summary.update(prepare_export(folder, lock, result))
            except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
                summary["review_notice"] = "本次未生成配套审片参数。请用草稿目录名导出并按原回执手动核对。"
    if "source_policy" in lock:
        details = source_report(lock, report or {}, ok)
        summary["source_report"] = result["source_report"] = lock["source_report"] = details
        _save(folder / "lock.json", lock)
    _save(folder / "receipt.json", result)
    if ok and not dry_run and not replay:
        _save(folder / "assembled.json", {k: lock[k] for k in ("series", "episode", "signature")})
    action = ("按原始回读或规划记录处理本期复核项" if not ok else
              "试编译完成，核对后用 dry_run=false 创建新草稿" if dry_run else
              "有导出委托时将 export_args 原样传入 export_jianying_mp4。CLI 直接用 export_args_path。"
              "再按导出回执核对画面和对白。" if "export_args" in summary else
              "对照审片时点检查原声、字幕和证据，再由编辑签收")
    return {**summary, "success": ok, "dry_run": dry_run, "script_path": str(path),
            "script_table_path": lock["script_table_path"],
            "lock_path": str(folder / "lock.json"), "receipt_path": str(folder / "receipt.json"),
            "version": lock["version"], "recipe": lock["recipe"], "modules": lock["modules"],
            **({"illustrations": [compact(s) for s in lock["illustrations"]]} if "illustrations" in lock else {}),
            "reason": lock["reason"], "alternatives": lock["alternatives"], "notes": lock["notes"],
            **({"stock": lock["stock"]} if "stock" in lock else {}),
            "checks": lock["checks"], "topics": lock.get("topics", []), "speaker_review": report,
            "caption_count": len(result.get("caption_readback", [])) if not dry_run else None,
            "layout_review": (result.get("caption_safety") or {}).get("review", []),
            "review_required": True, "next_action": result.get("next_action") or action}


def _options(settings, job, clips, options, recent, folder):
    compatible, excluded = [], []
    for pick in options:
        try:
            spec, audit = build_spec(settings, job, clips, pick, f"{job.episode}-{folder.name}")
        except NeedsReview as exc:
            excluded.append({"recipe": pick["recipe"], "status": "review_required", "reason": str(exc)})
            continue
        # This is the existing no-render cut check. Only the chosen order will be compiled.
        rough = plan_script(settings, job.title, spec, check_library=False, open_login_if_needed=False,
                            rough_cut_only=True)
        if rough["status"] in ("rough_cut_review", "dialogue_pause_required"):
            revised = retain_breath(clips, pick["order"], rough["dialogue_cut_review"]["joins"])
            if revised != clips:
                try:
                    candidate, updated = build_spec(settings, job, revised, pick, spec["name"])
                except NeedsReview:
                    pass  # Do not lose a required operation or an editor-pinned asset.
                else:
                    if audit["modules"] == updated["modules"]:
                        spec, audit = candidate, updated
                        audit["notes"].append("按接话检查保留更多原片气口，没有增加静音或移动源字幕")
                        rough = plan_script(settings, job.title, spec, check_library=False, open_login_if_needed=False,
                                            rough_cut_only=True)
        if rough["status"] != "rough_cut_review":
            excluded.append({"recipe": pick["recipe"], "status": rough["status"], "reason": rough["next_action"],
                             "dialogue_cut_review": rough.get("dialogue_cut_review", {})})
            continue
        proof = pick["signature"]["proof"]
        mode = ("compare" if audit["modules"]["card"] == "compare" else
                "insert" if any("insert" in r and r["role"] == proof for r in audit["timeline"]) else "spoken")
        signature = {**pick["signature"], "proof": f"{proof}/{mode}"}
        audit["cut_gaps"] = [{k: j.get(k) for k in ("scene", "gap_ms", "target_ms", "status")}
                             for j in rough["dialogue_cut_review"]["joins"]]
        soft_joins = sum(j["status"] == "review" for j in rough["dialogue_cut_review"]["joins"])
        pick = {**pick, "signature": signature, "repeat": repeat_cost(signature, recent), "soft_joins": soft_joins,
                "proof_fit": int(mode != "spoken")}
        compatible.append((pick, spec, audit))
    compatible.sort(key=lambda row: (-row[0]["fit"], row[0]["soft_joins"], -row[0]["proof_fit"], row[0]["repeat"]))
    return compatible, excluded


def _assemble(settings: Settings, intake_path: str, form: SeriesFacts, dry_run: bool,
              pending: list[dict] | None, stack: ExitStack) -> dict:
    try:
        job = Intake.model_validate(_read(absolute_file(intake_path, "本期进料")))
        _safe_name(job.episode)
        folder = create_output_folder(settings, "series")
        expanded, catalog_notes = _catalog(job)
        policy = {}
        resolved = _resolve_batch(settings, expanded, folder, policy=policy)
        candidate_id = form.candidate_id
        if candidate_id:
            form = expand_candidate(job, resolved, form)
            catalog_notes.append(f"按本批已核对的候选 {candidate_id} 展开源句与主题，详见锁定的事实表")
        if any(f.verified_readings for f in form.facts):
            if job.batch_rights != "local_edit":
                raise NeedsReview("仅本次独立口播可选用异文，既有栏目请沿用编辑校对的源字幕")
            apply_readings(folder, resolved, form, catalog_notes)
        standalone = job.batch_rights == "local_edit"
        if standalone:
            settings = replace(settings, use_transcript_pool=False)
        clips = read_clips(settings, resolved, form)
        key = variation_key(job, clips, form.content_type, policy)
        resolved, original_inputs, prep_notes = isolated_ordinal(settings, resolved, form, clips, folder)
        if original_inputs:
            clips = read_clips(settings, resolved, form)
        clips = clean_handles(settings, clips, prep_notes)
        if standalone and form.content_type == "decision":
            resolved = resolved.model_copy(update={"required_terms": {**spoken_terms(clips), **job.required_terms}})
        recent = [] if standalone else _recent(settings, job, pending or [])
        options = rank_recipes(form.content_type, clips, job.subject, [])
        if not options:
            if form.content_type == "decision" and any(c.role in {"step", "result"} for c in clips):
                raise NeedsReview("二选一表单只收 question、claim、evidence、condition 及按需的 cta。"
                                  "将选择依据与操作教程分开，先复核本批能直接回答标题的判断和另一种选择的适用条件")
            raise NeedsReview("没有兼容配方。核对题材、必需的原话及证据，不能猜测或丢弃事实")
        if not any(job.subject in c.text for c in clips):
            raise NeedsReview("保留原话无法核对标题主题")
        compatible, excluded = _options(settings, resolved, clips, options, recent, folder)
        manual = job.overrides.recipe
        selected = next((item for item in compatible if not manual or item[0]["recipe"] == manual), None)
        if selected is None:
            issue = next((e for e in excluded if not manual or e["recipe"] == manual), None)
            if not issue:
                raise NeedsReview("人工指定的配方与题材或可用证据不兼容")
            _save(folder / "plan.json", {"excluded": excluded})
            return {"success": False, "status": issue["status"], "review_required": True,
                    "recipe": issue["recipe"], "plan_path": str(folder / "plan.json"),
                    "reason": issue["reason"], "draft_path": None}
        pick, spec, audit = selected
        library = None
        if standalone:
            audit["source_policy"] = policy
            if policy.get("notice"):
                audit["notes"].append(policy["notice"])
            if policy.get("library") == "pinned":
                from .series_stock import enrich, matching_groups
                audit["library_groups"] = matching_groups(resolved, clips)
                if job.include_jianying and form.content_type == "decision":
                    resolved = enrich(settings, resolved, clips, audit, spec)
            else:
                from .series_search import Library, enrich
                library = Library(settings, audit)
                resolved = enrich(settings, resolved, clips, audit, spec, library=library)
            expanded = expanded.model_copy(update={"illustrations": resolved.illustrations,
                                                    "music": resolved.music, "action_sounds": resolved.action_sounds})
        if original_inputs:
            spec["series_dependencies"] = original_inputs
        audit["notes"].extend([*prep_notes, *catalog_notes])
        # Outside decision shows a catalogue hit alone can enable the speaker pass.
        # A rejected illustration must not change timing, emphasis or the mix.
        fallback = None
        if (form.content_type != "decision" and audit["modules"]["motion"] == "speaker"
                and not any(audit["modules"].get(k) for k in ("numbered_steps", "matched_splice", "topic_cuts"))
                and job.overrides.illustration_policy == "story" and not job.overrides.motion
                and job.overrides.pace != "adaptive"):
            fallback = deepcopy((spec, audit))
        rotation = None
        if key and audit["modules"].get("motion") == "speaker":
            try:
                rotation = begin_rotation(stack, settings.work_root, key, dry_run)
            except (OSError, ValueError, sqlite3.Error):
                audit["notes"].append("本期动效轮换记录不可用，按默认顺序选配，可能与前版重复")
            if rotation:
                overrides = resolved.overrides.model_copy(update={"motion_variant": rotation.variant})
                resolved = resolved.model_copy(update={"overrides": overrides})
                expanded = expanded.model_copy(update={"overrides": overrides})
        scene_notes = finish(settings, resolved, spec, audit, folder, recent=recent, library=library,
                             motion_recent=rotation.recent if rotation else None)
        if fallback and not audit.get("illustrations"):
            spec, audit = fallback
            audit["notes"].extend(scene_notes)
            audit["modules"]["motion"] = "still"
            audit["notes"].append("示意镜头均未采用，恢复本配方的原始语速、字幕和混音")
            finish(settings, resolved.model_copy(update={"illustrations": []}), spec, audit, folder, recent=recent)
        if job.overrides.motion_pins and not audit.get("motion_direction"):
            raise NeedsReview("素材降级后没有可承载指定动效的镜头，请复核或取消指定")
        if rotation and (direction := audit.get("motion_direction")):
            direction.update(lookback=len(rotation.recent),
                             reason="按叙事用途、风格和读时筛选，同等适合时避开本片相邻动作和同素材最近三版")
        if scene_history := audit.pop("scene_history", None):
            pick["signature"].update(scene_history)
        plan = plan_script(settings, job.title, spec, check_library=False, open_login_if_needed=False)
        _save(folder / "plan.json", plan)
        if plan.get("success") is False or plan.get("next_tool") != "execute_video_script":
            return {"success": False, "status": plan.get("status", "review_required"), "review_required": True,
                    "recipe": pick["recipe"], "plan_path": str(folder / "plan.json"),
                    "reason": plan.get("next_action", "检查源时码、原话和剪点"), "draft_path": None}
        reason = ("人工指定兼容配方" if manual else "按本期主题、接话和实证素材选配，独立制作不读取往期"
                  if job.batch_rights == "local_edit" else "先看开场主题、接话和实证素材，再比较近三期，最后按目录顺序")
        reason += "。" + pick["purpose"]
        if recent:
            repeats = [k for k, v in pick["signature"].items() if recent[0].get(k) == v and k != "scene_assets"]
            if repeats:
                reason += "。与上期相同的部分有 " + "、".join(repeats)
        path = Path(plan["script_path"])
        lock = {"version": VERSION, "series": job.series, "episode": job.episode, "recipe": pick["recipe"],
                "reason": reason, "signature": pick["signature"], "recent": recent,
                "candidates": [p for p, _, _ in compatible],
                "excluded": [{k: e[k] for k in ("recipe", "status", "reason")} for e in excluded],
                "alternatives": [p["recipe"] for p, _, _ in compatible if p != pick][:2],
                "form": form.model_dump(exclude={"candidate_id", "verified_readings"}),
                **({"candidate_id": candidate_id} if candidate_id else {}),
                "intake": expanded.model_dump(), **audit,
                "checks": _checks(form.content_type, resolved, plan, audit["timeline"]),
                "script_path": str(path), "script_table_path": plan["script_table_path"],
                "script_hash": _digest(path), "inputs": {p: _digest(Path(p)) for p in sorted(_sources(spec))}}
        result = _run(settings, folder, lock, dry_run)
        if rotation and result["success"] and not dry_run:
            try:
                rotation.record(lock.get("motion_state", {}))
            except sqlite3.Error:
                result["rotation_notice"] = "草稿已创建，轮换记录未写入，下次选配可能重复"
        if pending is not None and dry_run and result["success"]:
            pending.append({k: lock[k] for k in ("series", "episode", "signature")})
        return result
    except MissingEvidence as exc:
        return {"success": False, "status": "review_required", "reason": str(exc), "review_required": True,
                "recheck": exc.recheck, "draft_path": None}
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        return {"success": False, "status": "review_required", "reason": str(exc), "review_required": True,
                "draft_path": None}


def assemble(settings: Settings, intake_path: str, form: SeriesFacts, *, dry_run: bool = True,
             pending: list[dict] | None = None) -> dict:
    start = perf_counter()
    with ExitStack() as stack:
        result = _assemble(settings, intake_path, form, dry_run, pending, stack)
    return {**result, "assembly_s": round(perf_counter() - start, 3)}


def assemble_batch(settings: Settings, jobs: list[SeriesJob], *, dry_run: bool = True) -> dict:
    if not jobs:
        raise ValueError("需要至少一期进料")
    pending, results = [], []
    for i, job in enumerate(jobs, 1):
        result = assemble(settings, job.intake_path, job.form, dry_run=dry_run, pending=pending)
        results.append({"index": i, **result})
    return {"success": all(r["success"] for r in results), "dry_run": dry_run, "results": results,
            "review_required": True}


def replay(settings: Settings, lock_path: str, *, dry_run: bool = True) -> dict:
    try:
        lock = _read(absolute_file(lock_path, "栏目配方记录"))
        if not isinstance(lock, dict) or lock.get("version") not in (
                "1.0", "1.1", "1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.9.1", "1.10",
                "1.10.1", "1.11", "1.11.1", "1.11.2", "1.12", "1.13", VERSION):
            raise NeedsReview("栏目配方版本不兼容")
        _safe_name(lock["episode"])
        if not all(k in lock for k in ("series", "recipe", "signature", "reason", "alternatives", "modules",
                                      "notes", "checks", "script_table_path")):
            raise NeedsReview("复刻记录不完整")
        if lock.get("intake", {}).get("batch_rights") == "local_edit":
            settings = replace(settings, use_transcript_pool=False)
        return _run(settings, create_output_folder(settings, "series"), lock, dry_run, replay=True)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        return {"success": False, "status": "review_required", "reason": str(exc), "review_required": True,
                "draft_path": None}
