"""A one-off local edit uses the normal series assembler, without a prior show or draft."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

from .asset_batch import _cue_clock, _read_transcript, is_retake_marker
from .file_io import atomic_text_writer
from .audio_production import _pronunciation
from .series_decision import cue_terms, decision_candidate
from .series_recipes import Clip, Intake, SeriesFacts
from .series_steps import tutorial_candidate


def _variants(rows):
    """A repeated five-syllable window is a pointer for listening, never a vote on spelling."""
    groups = defaultdict(dict)
    for sid, number, line in rows:
        for match in re.finditer(r"[\u3400-\u9fff]{5,}", line):
            run = match[0]
            phones = [re.sub(r"^([zsc])h", r"\1", s.rstrip("12345")) for s in _pronunciation(run)]
            if len(phones) != len(run):
                continue
            for offset in range(len(run) - 4):
                key = tuple(phones[offset:offset+5])
                groups[key].setdefault(run[offset:offset+5], []).append((sid, number, match.start()+offset))
    found = {}
    for spellings in groups.values():
        if not 2 <= len(spellings) <= 8:
            continue
        for a, occurrences in spellings.items():
            for b, references in spellings.items():
                diff = [i for i in range(5) if a[i] != b[i]]
                if not diff or diff[-1]-diff[0] > 1:
                    continue
                lo, hi = diff[0], diff[-1]+1
                if re.search(r"[零一二三四五六七八九十百千万亿两不无是否未没别仅才需能要]", a[lo:hi]+b[lo:hi]):
                    continue
                for sid, number, offset in occurrences:
                    ref = next((r for r in references if r[0] != sid), None)
                    if not ref:
                        continue
                    identity = (sid, number, offset+lo, a[lo:hi], b[lo:hi])
                    key = "r" + sha256(repr(identity).encode()).hexdigest()[:10]
                    found.setdefault(key, dict(source_id=sid, cue=number, offset=offset+lo,
                                               before=a[lo:hi], after=b[lo:hi], context=a,
                                               alternate=b, reference=[ref[0], ref[1]]))
    return found


def _current_rows(intake):
    for src in intake.source_subtitles:
        sidecar = Path(src.transcript_srt_path + ".json")
        for n, cue in enumerate(json.loads(sidecar.read_text(encoding="utf8"))["cues"], 1):
            if cue.get("quality") != "review" and not is_retake_marker(cue["text"]):
                yield src.source_id, n, cue


def _candidate_key(job, candidate, rows):
    # Only this batch can reproduce the reference. All usable words and
    # clocks are bound, including alternate readings outside the selection.
    record = [job.batch_id, job.title, job.subject, candidate,
              [(s, i, c["start_ms"], c["end_ms"], c["text"]) for s, i, c in rows]]
    return "c" + sha256(json.dumps(record, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def expand_candidate(job: Intake, resolved: Intake, request: SeriesFacts) -> SeriesFacts:
    """Rebuild against the batch being edited. Never load facts from another plan or a supplied path."""
    if job.batch_rights != "local_edit":
        raise ValueError("候选编号只适用于本批独立口播，编辑清单请直接交原话 facts")
    rows = list(_current_rows(resolved))
    candidate = decision_candidate(rows, job.subject) or tutorial_candidate(rows, job.subject)
    if (not candidate or candidate["content_type"] != request.content_type
            or _candidate_key(job, candidate, rows) != request.candidate_id):
        raise ValueError("候选编号与本批原话或时码不符，请重新核对本期进料，或按原句手填 facts")
    form = SeriesFacts.model_validate(candidate)
    if request.verified_readings:
        variants = _variants((s, n, cue["text"]) for s, n, cue in rows)
        for key in request.verified_readings:
            item = variants.get(key)
            fact = next((f for f in form.facts if item and item["source_id"] == f.source_id
                         and f.first <= item["cue"] <= (f.last or f.first)), None)
            if not fact:
                raise ValueError("异文编号不属于所选候选，请核对本期 cues.txt")
            fact.verified_readings.append(key)
    return form


def apply_readings(folder: Path, intake: Intake, form: SeriesFacts, notes: list[str]) -> None:
    """Apply only locally witnessed variants to the isolated SRT, preserving all source clocks."""
    from .series_finish import _write_cues
    changes = defaultdict(list)
    for fact in form.facts:
        for key in fact.verified_readings:
            changes[fact.source_id].append((key, fact.first, fact.last or fact.first))
    if not changes:
        return
    options = _variants((s, n, cue["text"]) for s, n, cue in _current_rows(intake))
    sources = {s.source_id: s for s in intake.source_subtitles}
    selected = {}
    for sid, wanted in changes.items():
        if sid not in sources:
            raise ValueError("异文不属于本批实拍")
        srt = Path(sources[sid].transcript_srt_path)
        sidecar = srt.with_suffix(".srt.json")
        raw = json.loads(sidecar.read_text(encoding="utf8"))
        for key, first, last in wanted:
            item = options.get(key)
            if not item or item["source_id"] != sid or not first <= item["cue"] <= min(last, len(raw["cues"])):
                raise ValueError(f"{sid} 的异文编号不属于本次选段，请核对 cues.txt")
            cue = raw["cues"][item["cue"]-1]
            text, start, old = cue["text"], item["offset"], item["before"]
            if text[start:start+len(old)] != old:
                raise ValueError(f"{sid} 校对范围重叠或原话已改变")
            cue.setdefault("asr_text", text)
            cue["text"] = text[:start]+item["after"]+text[start+len(old):]
            selected[key] = item
            notes.append(f"{sid} 第 {item['cue']} 句按异文 {key} 校对，复听 {cue['start_ms']}–{cue['end_ms']} ms")
        _write_cues(srt, raw["cues"])
        with atomic_text_writer(sidecar) as out:
            json.dump(raw, out, ensure_ascii=False)
    with atomic_text_writer(folder / "readings.json") as out:
        json.dump(selected, out, ensure_ascii=False, indent=2)


def _topic(title: str, lines: list[str]) -> str | None:
    """Pick a literal title fragment heard in the footage. Never generate a new title."""
    parts = re.split(r"该不该|要不要|适不适合|是否要?|怎么|如何|为什么|还是|应该|到底|[^\w]+", title)
    candidates = []
    for part in parts:
        for size in range(min(len(part), 24), 1, -1):
            prior = len(candidates)
            for start in range(len(part) - size + 1):
                word = part[start:start + size]
                if word.isdigit() or word in ("这个", "那个", "什么", "可以", "需要", "时候", "我们", "自己"):
                    continue
                if any(word in line for line in lines):
                    candidates.append(word)
            if len(candidates) != prior:
                break
    return max(candidates, key=lambda w: (len(w), sum(w in t for t in lines)), default=None)


def prepare_episode(directory: Path, catalog: dict) -> dict:
    """Only called on a newly analysed, explicitly requested local edit, never on batch lookup."""
    request = catalog["local_edit"]
    title = request["title"]
    sheet = directory / "cues.txt"
    rows = []
    omitted = []
    with atomic_text_writer(sheet) as out:
        for source in catalog["sources"]:
            sid = source["source_id"]
            info = source.get("media_info", {})
            if info.get("type") != "video" or not info.get("has_audio"):
                omitted.append(sid)
                continue
            try:
                cues = _read_transcript(source)
                block, usable = [], []
                for i, cue in enumerate(cues, 1):
                    line = cue["text"].strip()
                    review = cue.get("quality") == "review" or is_retake_marker(line)
                    if not review:
                        usable.append(line)
                    a, b = (_cue_clock(cue[k]) for k in ("start_ms", "end_ms"))
                    check = (f" [短段复核，原起点 {_cue_clock(cue['asr_start_ms'])}]"
                             if "asr_start_ms" in cue else "")
                    block.append(f"{i} {a}–{b} {'[复听] ' if review else ''}{line}{check}")
            except (AttributeError, KeyError, OSError, TypeError, ValueError):
                omitted.append(sid)
                continue
            if not usable:
                omitted.append(sid)
                continue
            out.write(f"[{sid}] {Path(source['media_path']).name}\n" + "\n".join(block) + "\n\n")
            rows.extend((sid, i, cue) for i, cue in enumerate(cues, 1)
                        if cue.get("quality") != "review" and not is_retake_marker(cue["text"]))
        lines = [(sid, i, cue["text"]) for sid, i, cue in rows]
        variants = _variants(lines)
        if variants:
            out.write("同音或近音的不同录次，仅供复听。核准后可在该段 verified_readings 填编号，未核准不改。\n")
            for key, item in sorted(variants.items(), key=lambda kv: (kv[1]["source_id"], kv[1]["cue"])):
                other, n = item["reference"]
                out.write(f"{key} {item['source_id']}#{item['cue']} {item['context']} → "
                          f"{item['alternate']}（{other}#{n}）\n")
    result = {"cue_sheet_path": str(sheet), "omitted_source_ids": omitted,
              "scope": "仅供用户指定素材的本次本地剪辑，发布及商用需另核对",
              "source_scope": "workflow" if request["include_jianying"] else "provided_only",
              **({"source_policy": catalog["source_policy"]} if "source_policy" in catalog else {}),
              "include_jianying": request["include_jianying"]}
    subject = _topic(title, [text for _, _, text in lines])
    if not subject:
        return {**result, "status": "review_required", "intake_path": None,
                "reason": "无法在可用原话和标题之间核对具体主题词。请确认原题、转写与实拍是否对应"}
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title).strip(" .")[:44]
    intake = Intake(series="独立口播", episode=f"口播-{stem or directory.name[:8]}", title=title, subject=subject,
                    batch_id=directory.name, batch_rights="local_edit", include_jianying=request["include_jianying"])
    path = directory / "intake.json"
    with atomic_text_writer(path) as stream:
        stream.write(intake.model_dump_json(indent=2, exclude_defaults=True))
    if candidate := decision_candidate(rows, subject) or tutorial_candidate(rows, subject):
        form = {"content_type": candidate["content_type"], "candidate_id": _candidate_key(intake, candidate, rows)}
        result["candidate_form"] = form
        # CLI and MCP both use the same typed arguments. These files contain
        # no editable design decisions and are never used as a source of facts.
        for mode, dry in (("trial", True), ("draft", False)):
            args = directory / f"{mode}.json"
            with atomic_text_writer(args) as stream:
                json.dump({"intake_path": str(path), "form": form, "dry_run": dry}, stream, ensure_ascii=False)
            result[mode+"_args_path"] = str(args)
        lookup = {(s, i): c for s, i, c in rows}
        result["candidate_facts"] = []
        for fact in candidate["facts"]:
            section = [lookup[fact["source_id"], n] for n in range(fact["first"], fact["last"]+1)]
            result["candidate_facts"].append(dict(**fact, start_ms=section[0]["start_ms"],
                                                  end_ms=section[-1]["end_ms"],
                                                  text="".join(c["text"] for c in section)))
        selected = {(f["source_id"], n) for f in candidate["facts"]
                    for n in range(f["first"], f.get("last", f["first"])+1)}
        readings = {k: item for k, item in variants.items() if (item["source_id"], item["cue"]) in selected}
        if readings:
            result["candidate_readings"] = readings
        review = "步骤顺序、数量和结果" if form["content_type"] == "tutorial" else "两种情形和适用条件"
        result["candidate_review"] = (f"核对 candidate_facts 的原话、{review}。candidate_readings 仅列录次差异，"
                                      "复听确认需要改字才在 form 填 verified_readings。")
        return {**result, "status": "ready", "intake_path": str(path), "subject": subject,
                "next_tool": "assemble_series_episode",
                "next_action": "确认候选完整无误后用 candidate_form 作 form，保留主题与子题。CLI 可直接用 "
                               "--args-file trial_args_path 试编译，通过后用 draft_args_path 建稿。"
                               "需要更换选段时才手选 facts，保留步骤、条件和后续问答。"}
    return {**result, "status": "ready", "intake_path": str(path), "subject": subject,
            "next_tool": "assemble_series_episode",
            "next_action": "从 cues.txt 按原编号选完整事实，填 content_type、facts、needs_cta。"
                           "围绕原题保留具体判断、依据和适用条件。另一个选题单独留用，不按文件顺序拼全稿。"
                           "同一小问题跨文件用同一 topic，段内换题用 subtopics。只传 intake_path 和事实表。"}


def spoken_terms(clips: list[Clip]) -> dict[str, list[str]]:
    """Read a parallel construction from the selected utterance, never from the requested title."""
    terms = {}
    for clip in clips:
        lines = [c["text"].strip() for c in clip.cues]
        pair = cue_terms(clip.role, lines)
        if pair:
            terms[clip.role] = pair
    return terms
