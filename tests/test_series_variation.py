from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from jianying_ai_mcp.series_recipes import Overrides
from jianying_ai_mcp.series_variation import begin_rotation, variation_key


class VariantScopeTests(TestCase):
    def test_scope_uses_original_media_and_ignores_batch_ids_and_editor_pins(self):
        job = SimpleNamespace(batch_rights="local_edit", title="第一期", overrides=Overrides())
        a = SimpleNamespace(source=SimpleNamespace(source="first.mp4"), role="claim", start_frame=4, end_frame=95)
        b = SimpleNamespace(source=SimpleNamespace(source="second.mp4"), role="condition", start_frame=4, end_frame=95)
        scope = {"source_scope": "workflow", "library": "pinned"}
        key = variation_key(job, [a, b], "decision", scope)
        job.batch_id = "another-run"
        self.assertEqual(key, variation_key(job, [b, a], "decision", scope))
        self.assertNotEqual(key, variation_key(job, [a, b], "decision", {"source_scope": "provided_only"}))
        b.start_frame += 1
        self.assertNotEqual(key, variation_key(job, [a, b], "decision", scope))
        for override in ({"motion_style": "press"}, {"scene_motion": "simple"}, {"motion_variant": 0},
                         {"motion_pins": {"accent.choice": "fork_path"}}, {"captions": "plain"}):
            job.overrides = Overrides(**override)
            self.assertIsNone(variation_key(job, [a, b], "decision", scope))
        job.overrides = Overrides()
        job.batch_rights = "cleared"
        self.assertIsNone(variation_key(job, [a, b], "decision", scope))

    def test_parallel_drafts_record_only_last_three_landed_sets(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()

        def cut(_):
            with ExitStack() as stack:
                item = begin_rotation(stack, root, "same-cut", False)
                item.record({"style": "stage", "placed": [{"bank": "design", "id": str(item.variant)}],
                             "omitted": [{"bank": "accent", "id": "unused"}]})
                return item.variant

        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(sorted(pool.map(cut, range(6))), list(range(6)))
        with ExitStack() as stack:
            trial = begin_rotation(stack, root, "same-cut", True)
            self.assertEqual(trial.variant, 6)
            self.assertEqual(trial.recent, [{"motion_style": "stage", "motion_ids": {"design": [str(i)]}}
                                            for i in (5, 4, 3)])
            self.assertEqual(begin_rotation(stack, root, "other-cut", True).variant, 0)
