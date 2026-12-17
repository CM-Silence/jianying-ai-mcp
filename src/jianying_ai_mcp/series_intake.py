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
from .series_recipes import Clip, Intake, SeriesFacts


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


def apply_readings(folder: Path, intake: Intake, form: SeriesFacts, notes: list[str]) -> None:
    """Apply only locally witnessed variants to the isolated SRT, preserving all source clocks."""
    from .series_finish import _write_cues
    changes = defaultdict(list)
    for fact in form.facts:
        for key in fact.verified_readings:
            changes[fact.source_id].append((key, fact.first, fact.last or fact.first))
    if not changes:
        return
    options = _variants(
        (s.source_id, i, c["text"]) for s in intake.source_subtitles
        for i, c in enumerate(json.loads(Path(s.transcript_srt_path + ".json").read_text(encoding="utf8"))["cues"], 1)
        if c.get("quality") != "review" and not is_retake_marker(c["text"])
    )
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
    lines = []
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
                    block.append(f"{i} {a}–{b} {'[复听] ' if review else ''}{line}")
            except (AttributeError, KeyError, OSError, TypeError, ValueError):
                omitted.append(sid)
                continue
            if not usable:
                omitted.append(sid)
                continue
            out.write(f"[{sid}] {Path(source['media_path']).name}\n" + "\n".join(block) + "\n\n")
            lines.extend((sid, i, cue["text"]) for i, cue in enumerate(cues, 1)
                         if cue.get("quality") != "review" and not is_retake_marker(cue["text"]))
        variants = _variants(lines)
        if variants:
            out.write("同音或近音的不同录次，仅供复听。核准后可在该段 verified_readings 填编号，未核准不改。\n")
            for key, item in sorted(variants.items(), key=lambda kv: (kv[1]["source_id"], kv[1]["cue"])):
                other, n = item["reference"]
                out.write(f"{key} {item['source_id']}#{item['cue']} {item['context']} → "
                          f"{item['alternate']}（{other}#{n}）\n")
    result = {"cue_sheet_path": str(sheet), "omitted_source_ids": omitted,
              "scope": "仅供用户指定素材的本次本地剪辑，发布及商用需另核对",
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
        if clip.role == "question" and len(lines) <= 2:
            question = re.fullmatch(
                r"([\u4e00-\u9fff]{2,4}?)(?:应该|到底|该|是|要|选|得){1,3}"
                r"([\u4e00-\u9fff]{2,4})[，,]?还是(?:应该|该|要|选)?([\u4e00-\u9fff]{2,4})[呢吗]?[?？]",
                "".join(lines),
            )
            if question and len(set(question.groups())) == 3 and not re.search(
                    r"不|没|只有|如果|无|除非|或者|才|别|未", question[0]):
                terms["question"] = list(question.groups())
        if clip.role == "claim" and 2 <= len(lines) <= 4:
            a, b = [t.rstrip("，,。；;") for t in lines[:2]]
            left = re.split(r"[，,:：是由]", a)[-1]
            if (not re.search("不|未|别|无|没|避免|如果|除非|只有|可能|或|才|[？?]", a+b)
                    and left != b and all(re.fullmatch(
                        r"[\u4e00-\u9fff]{1,3}[做定管用看选抓分给配留找带靠][\u4e00-\u9fff]{1,3}", t
                    ) and len(t) <= 6 for t in [left, b])):
                terms["claim"] = [left, b]
    return terms
