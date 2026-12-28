"""Curated Jianying text-to-speech identities and optional read-only catalogue checks.

The export label is not an account entitlement. Do not access logins or issue synthesis requests.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Literal

Membership = Literal["unknown", "free", "pro"]


@dataclass(frozen=True)
class Tone:
    name: str
    speaker: str
    resource_id: str
    gender: str
    access: str
    traits: str

    def identity(self):
        return {"name": self.name, "speaker": self.speaker, "resource_id": self.resource_id}


# Public text-reader + export catalogue, desktop 12.0. Never identify a voice from its label alone.
PRESETS = (
    Tone("解说小帅", "BV411_streaming", "7163921689061888543", "男", "free", "青年男声，语气平实，适合游戏和知识解说"),
    Tone("知识讲解", "BV102_streaming", "7023301746793386504", "男", "free", "中低音，稳重，适合分步教学"),
    Tone("沉稳男声", "zh_male_vopyounan", "7317623416691888650", "男", "free", "低沉有磁性，适合悬疑和影视叙述"),
    Tone("甜美解说", "BV405_streaming", "7086002278993236510", "女", "free", "年轻可爱，适合轻松介绍"),
    Tone("随性女声", "BV149_streaming", "7350942233593385508", "女", "free", "平淡自然，适合日常分享"),
    Tone("深情诉说", "zh_female_iclvop_wuxinyunvzhu", "7387680189611774505", "女", "free", "温柔，有情感，适合故事回顾"),
    Tone("混剪解说", "mobeigai_meet_24k", "7455283130140725787", "男", "pro", "青年多情绪，适合节奏变化多的叙事"),
    Tone("清晰主播", "zh_male_iclvop_gzymxyboyin", "7478596633467294218", "男", "pro", "温和有磁性，适合播客和播报"),
    Tone("稳重男声", "zh_male_syhzhongnianren_emo_v2_mars_bigtts", "7434069253487071754", "男", "pro",
         "低沉大气，适合纪录片和深度讲解"),
    Tone("亲切闺蜜", "ICL_zh_female_yansansan", "7485215422602547721", "女", "pro", "亲切温柔，适合闲聊和体验分享"),
    Tone("成熟讲师", "ICL_zh_female_yixiaoli", "7478205944862609957", "女", "pro", "稳重平实，适合知识讲解"),
    Tone("影视解说女", "saturn_zh_female_yishijieshuons1", "7575126685847129398", "女", "pro",
         "语气柔和稳定，适合剧情复盘"),
)
DEFAULT = PRESETS[0]
# Explicit requests and older projects only. A voice changer also uses this display name.
MANBO = Tone("曼波讲故事", "ICL_zh_female_xinmanbo", "7481554487442674186", "女", "pro", "角色感，适合动漫故事")
LEGACY_VOICE = "ICL_zh_female_manbo_jianying"
VC_RESOURCE = "7517562443405544740"
VOICE = DEFAULT.speaker
NOTICE = "权益以当前剪映朗读和导出提示为准。只准备本地文案，不自动提交、扣费或换音色。"


def membership(value: Membership = "unknown") -> Membership:
    if value == "unknown":
        value = os.getenv("JIANYING_MEMBERSHIP", "unknown").strip().lower()
    return value if value in ("pro", "free") else "unknown"


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _entries(data):
    """The service returns either lists of resources or keyed groups of lists."""
    if isinstance(data, dict):
        if "common_attr" in data:
            yield data
        else:
            for child in data.values():
                yield from _entries(child)
    elif isinstance(data, list):
        for child in data:
            yield from _entries(child)


def _policy(common, extra):
    billing = _object(_object(common.get("business_info")).get("json_str"))
    if billing.get("is_expired") is True:
        return "expired"
    export = _object(_object(billing.get("commercial_strategy")).get("resource_export"))
    rows = export.get("paid_strategy_list")
    if not isinstance(rows, list) or not rows:
        return "unknown"
    if (billing.get("paid_type") == "free" and billing.get("is_vip") is False
            and extra.get("is_vip") is False and all(_object(p).get("paid_mode") == "free" for p in rows)):
        return "free"
    if all(_object(p).get("subscribe_package") == "Pro" for p in rows):
        return "pro"
    return "unknown"


def _tone(item, names, at):
    common = _object(item.get("common_attr"))
    title = common.get("title")
    if not isinstance(title, str) or title not in names:
        return None
    extra = {**_object(common.get("biz_extra")), **_object(common.get("extra"))}
    rid = str(common.get("effect_id", ""))
    key = _object(extra.get("tonetype")).get("voice_type") or _object(item.get("timbre")).get("voice_type")
    if (extra.get("is_voice_conversion") or rid == VC_RESOURCE or str(key).startswith("VC_")
            or str(extra.get("speaker_id", "")).startswith("VC_")):
        return title, None, at
    if ("timbre" not in item or not re.fullmatch(r"\d{5,24}", rid)
            or not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{2,128}", key)):
        return None
    tags = common.get("tag_list")
    gender = next((g for g in ("男", "女") if isinstance(tags, list)
                   and any(_object(p).get("name") == g for p in tags)), "")
    return title, Tone(title, key, rid, gender, _policy(common, extra), "本机剪映目录，建议先试听"), at


def _cached_tones(db, names):
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True, timeout=.5)) as conn:
        conn.execute("PRAGMA query_only=1")
        conn.execute("PRAGMA trusted_schema=OFF")
        # Do not return response bodies, profile paths, signatures or URLs.
        sql = """SELECT response_body, timestamp FROM http_cache
                 WHERE length(response_body) <= 16777216
                   AND instr(CAST(response_body AS BLOB), ?) > 0
                 ORDER BY timestamp DESC LIMIT 24"""
        needle = next(iter(names)).encode("utf-8") if len(names) == 1 else b'"timbre"'
        for body, at in conn.execute(sql, (needle,)):
            try:
                for item in _entries(_object(json.loads(body)).get("data")):
                    entry = _tone(item, names, str(at)[:19])
                    if entry:
                        yield entry
            except (TypeError, ValueError, RecursionError):
                continue


def _catalogue(names, root=None):
    rows, converters, readable = {}, set(), False
    if root is None and os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        root = Path(os.environ["LOCALAPPDATA"])/"JianyingPro/User Data/Cache/ressdk_db"
    try:
        if root is not None and root.is_absolute() and not root.drive.startswith("\\\\") and root.is_dir():
            for path in sorted(root.glob("*/rp.db"))[:16]:
                try:
                    if not path.parent.name.isdecimal() or path.resolve() != path:
                        continue
                    for name, voice, at in _cached_tones(path, names):
                        if voice is None:
                            converters.add(name)
                        elif voice.resource_id not in rows or rows[voice.resource_id][1] < at:
                            rows[voice.resource_id] = (voice, at)
                    readable = True
                except (OSError, sqlite3.Error):
                    continue
    except OSError:
        pass
    return list(rows.values()), converters, readable


def voice_menu(tier: Membership = "unknown", *, root=None):
    tier = membership(tier)
    offered = [v for v in PRESETS if v.access == "free" or tier == "pro"]
    rows, converters, _ = _catalogue({v.name for v in offered}, root)
    options = []
    for tone in offered:
        matches = [v for v, _ in rows if v.name == tone.name]
        if not matches and tone.name in converters:
            continue
        if matches and (len(matches) != 1 or matches[0].identity() != tone.identity()
                        or matches[0].access not in (("free", "pro") if tier == "pro" else ("free",))):
            continue
        info = replace(tone, access=matches[0].access) if matches else tone
        options.append({**asdict(info), "source": "local_catalogue" if matches else "preset"})
    return {"membership": tier, "options": options, "notice": NOTICE,
            "next": "按性别和权益列出名字及特点，等用户选定后填 voice_name。权益未知时只列免费候选。"}


def _preset(name):
    return next((v for v in (*PRESETS, MANBO) if v.name == name or v.speaker == name), None)


def narrator_status(root: Path | None = None, *, name=""):
    """An optional catalogue inspection. Never a claim of synthesis or entitlement."""
    requested, _, resource = (name.strip() or DEFAULT.name).partition("#")
    preset = _preset(requested)
    title = preset.name if preset else requested
    rows, converters, readable = _catalogue({title}, root)
    if resource:
        rows = [(v, at) for v, at in rows if v.resource_id == resource]
    result = {"name": title, "source": "local_catalogue", "status": "not_cached" if readable else "unavailable",
              "export_policy": "unknown", "same_name_voice_change": title in converters,
              "account_entitlement": "unknown", "synthesis_tested": False, "can_generate_free": None,
              "next": NOTICE}
    if preset:
        result.update(preset.identity())
    if len(rows) == 1:
        voice, at = rows[0]
        if not preset or voice.identity() == preset.identity():
            result.update(voice.identity(), status="listed", catalogue_time=at, gender=voice.gender,
                          export_policy="Pro" if voice.access == "pro" else voice.access)
        else:
            result["status"] = "unverified_identity"
    elif rows:
        result["status"] = "ambiguous"
        result["matches"] = [{**v.identity(), "access": v.access} for v, _ in rows]
    return result


def resolve_voice(name="", *, root=None):
    """Reserve a specific TTS identity, including named voices outside the shortlist."""
    name = name.strip()
    if not name:
        return DEFAULT
    preset = _preset(name)
    status = narrator_status(root, name=name)
    if status["status"] == "listed" and status["export_policy"] != "expired":
        return Tone(status["name"], status["speaker"], status["resource_id"], status["gender"],
                    status["export_policy"].lower(), preset.traits if preset else "本机剪映目录")
    if preset and status["status"] in ("not_cached", "unavailable") and not status["same_name_voice_change"]:
        return preset
    raise ValueError(f"请在剪映文字朗读中核对「{name}」的唯一音色和权益，无法确认时不自动换声")


def select_narrator(name: str, tier: Membership, *, choose=False, existing_audio=False) -> Tone | dict:
    """One intake policy for screen production and standalone narration."""
    name = name.strip()
    tier = membership(tier)

    def prompt(reason, **details):
        return {"status": "voice_selection_required", "reason": reason, "voice_menu": voice_menu(tier), **details}

    if choose and not name:
        return prompt("按用户要求先选音色，尚未制作")
    if not name and existing_audio:
        return DEFAULT  # Verify the actual recording against the expected identity at import.
    try:
        tone = resolve_voice(name or DEFAULT.name)
    except ValueError as exc:
        info = narrator_status(name=name)
        choices = [v for v in info.get("matches", []) if v["access"] == "free"
                   or (tier == "pro" and v["access"] == "pro")]
        return prompt(str(exc), matches=choices)
    free_only = tier == "free" or (tier == "unknown" and not name)
    if free_only and tone.access != "free" and not existing_audio:
        return prompt(f"「{tone.name}」未确认可免费使用，请重新选择")
    return tone


def draft_speaker(item, tone=DEFAULT):
    """A display name can also match a voice changer. Require corroborating IDs."""
    keys = ("speaker_id", "speaker", "tone_speaker", "tone_type", "voice_type", "tts_speaker")
    labels = {str(item.get(k) or "").strip() for k in keys}
    resources = {str(item[k]) for k in ("tone_effect_id", "tone_resource_id", "resource_id") if item.get(k)}
    allowed = {tone.speaker}
    if tone.speaker == MANBO.speaker:
        allowed.add(LEGACY_VOICE)
    ids = labels.intersection(allowed)
    names = {item.get(k) for k in ("tone_type_name", "tone_name") if item.get(k)}
    if (item.get("is_voice_conversion") or resources.difference({tone.resource_id}) or len(ids) > 1
            or names.difference({tone.name})
            or any(s.startswith(("VC_", "ICL_", "zh_", "en_", "BV", "saturn_")) and s not in allowed for s in labels)):
        raise ValueError("音色信息冲突或为同名变声，请使用选定的剪映文字朗读")
    if ids:
        return next(iter(ids))
    if tone.resource_id in resources and tone.name in names.union(labels):
        return tone.speaker
    raise ValueError("剪映草稿缺少可核实的朗读音色编号。同名变声不可混用，请由编辑核实后导入音频清单")
