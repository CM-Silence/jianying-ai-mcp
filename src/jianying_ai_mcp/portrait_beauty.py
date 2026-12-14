"""Attach Jianying's cached native skin smoothing resource to individual speaker segments."""
import json
from pathlib import Path
from uuid import uuid4

from .config import default_draft_root
from .production_graphics import ProductionError


SMOOTH_ID = "7408076339699322112"


def beauty_strength(value):
    if value is True:
        return .20
    if value is False:
        return 0.
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ProductionError("beauty 请填 true、false 或 0–1 的磨皮强度")
    return float(value)


def speaker_beauty(spec):
    return {number: beauty_strength(beat.get("beauty", spec.get("beauty", True)))
            for number, beat in enumerate(spec["beats"], 1) if beat.get("kind", "talk") == "talk"}


def attach_beauty(settings, content_path, requests):
    locations = [r.parent.parent / "Cache" for r in (settings.draft_root, default_draft_root())
                 if r.parent.name.lower() == "projects"]
    locations.append(Path.home() / "AppData/Local/JianyingPro/User Data/Cache")
    config = next((p for cache in locations for p in sorted((cache / "effect" / SMOOTH_ID).glob("*/config.json"))
                   if (p.parent / "algorithmConfig.json").is_file()), None)
    if not config:
        return {"status": "resource_missing", "resource_id": SMOOTH_ID, "segments": [],
                "next_action": "在剪映美颜里使用一次磨皮以缓存官方资源，然后重新生成草稿。"}
    content = json.loads(content_path.read_text(encoding="utf-8"))
    effects = content["materials"].setdefault("effects", [])
    rows = []
    for track in content["tracks"]:
        for segment in track["segments"]:
            strength = requests.get(segment["id"])
            if strength is None:
                continue
            uid = str(uuid4()).upper()
            effects.append({"id": uid, "resource_id": SMOOTH_ID, "third_resource_id": "6976822940608238093",
                            "name": "磨皮", "type": "figure", "sub_type": "auto_beauty", "path": config.parent.as_posix(),
                            "value": strength, "item_effect_type": 21, "category_id": "auto-beauty2",
                            "source_platform": 1, "color_match_info": {}, "beauty_face_auto_retouch_info": {}})
            segment.setdefault("extra_material_refs", []).append(uid)
            rows.append({"track": track["name"], "segment_id": segment["id"], "strength": strength,
                         "target_range_us": segment["target_timerange"]})
    content_path.write_text(json.dumps(content, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return {"status": "attached", "resource_id": SMOOTH_ID, "segments": rows}
