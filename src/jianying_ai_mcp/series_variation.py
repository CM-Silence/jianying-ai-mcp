"""Rotate only interchangeable motion choices on fresh cuts of the same footage."""
from __future__ import annotations

from contextlib import ExitStack, closing
from dataclasses import dataclass
from hashlib import sha256
import json
from os.path import normcase
from pathlib import Path
import sqlite3


def variation_key(job, clips, content_type: str, policy: dict) -> str | None:
    # Inspect the original intake: expansion materialises defaults, including an
    # explicit zero, which is an editor's valid request for the initial variant.
    ov = job.overrides
    if (job.batch_rights != "local_edit" or "motion_variant" in ov.model_fields_set
            or ov.motion_pins or ov.motion_style != "auto" or ov.scene_motion != "auto"
            or ov.picture or ov.captions == "plain" or ov.illustration_policy != "story"):
        return None
    # Neither temporary proxy names nor per-run batch IDs identify the footage.
    ranges = sorted((normcase(str(Path(c.source.source).resolve())), c.start_frame, c.end_frame, c.role)
                    for c in clips)
    key = [job.title, content_type, policy.get("source_scope"), policy.get("library"), ranges]
    return sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()


@dataclass
class MotionRotation:
    variant: int
    recent: list[dict]
    db: sqlite3.Connection | None = None

    def record(self, motion: dict) -> None:
        """Called after a real draft passes readback. Only remember landed IDs."""
        if self.db is None or not motion.get("placed"):
            return
        ids = {}
        for entry in motion["placed"]:
            ids.setdefault(entry["bank"], []).append(entry["id"])
        current = {"motion_style": motion["style"], "motion_ids": ids}
        self.db.execute("INSERT OR REPLACE INTO rotation VALUES (1, ?, ?)",
                        ((self.variant + 1) % 65536, json.dumps([current, *self.recent[:2]])))
        self.db.commit()


def begin_rotation(stack: ExitStack, work_root: Path, key: str, dry_run: bool) -> MotionRotation:
    # One tiny store per cut. Serialize only competing drafts of this cut across
    # MCP processes. Closing an uncommitted connection rolls a failed cut back.
    path = work_root / "production" / "motion_variants" / f"{key}.sqlite3"
    if dry_run:
        if not path.exists():
            return MotionRotation(0, [])
        db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = stack.enter_context(closing(sqlite3.connect(path, timeout=300)))
        db.execute("CREATE TABLE IF NOT EXISTS rotation (slot INTEGER PRIMARY KEY, variant INTEGER, recent TEXT)")
        db.execute("BEGIN IMMEDIATE")
    row = db.execute("SELECT variant, recent FROM rotation WHERE slot=1").fetchone()
    variant, recent = (row[0], json.loads(row[1])) if row else (0, [])
    if not (isinstance(variant, int) and 0 <= variant <= 65535 and isinstance(recent, list)
            and len(recent) <= 3 and all(isinstance(r, dict) and isinstance(r.get("motion_ids"), dict)
                                        and all(isinstance(v, list) for v in r["motion_ids"].values())
                                        for r in recent)):
        raise ValueError("无效的动效轮换记录")
    return MotionRotation(variant, recent, None if dry_run else db)
