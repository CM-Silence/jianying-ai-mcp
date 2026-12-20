"""Unillustrated conditions retain their literal context after a word-timed page change."""
from unittest import TestCase
from unittest.mock import patch

from jianying_ai_mcp.series_illustrations import _context_labels, retain_context


class ContextLabelsTest(TestCase):
    def setUp(self):
        self.plan = {"role": "evidence", "tags": [], "continuous_framing": True, "parallel": ["忙季", "日常维护"],
                     "frames": [0, 330], "subtopics": [{"frame": 90}, {"frame": 210}]}
        self.pages = [(12, 75, "有两种做法"), (95, 148, "忙季的时候"), (148, 204, "几个人一起干"),
                      (211, 250, "日常维护的时候"), (250, 307, "一个人就够了")]
        self.row = {"first": 3, "last": 5, "page_onsets": [{"cue": 4, "source_ms": [5000]},
                                                           {"cue": 5, "source_ms": [8300]}]}

    def test_use_original_conditions_only_while_their_consequences_are_on_screen(self):
        labels = _context_labels(self.plan, self.pages, self.row)
        self.assertEqual([(row["text"], row["at"], row["end"]) for row in labels],
                         [("忙季", 148, 202), ("日常维护", 250, 304)])
        self.assertEqual([row["side"] for row in labels], [0, 1])
        self.assertEqual(self.plan["tags"], [])

    def test_ambiguous_partial_or_occupied_conditions_do_not_add_labels(self):
        for pages in (self.pages[2:], self.pages[:-1], self.pages + [self.pages[1]],
                      self.pages[:2] + [(148, 170, "太短")] + self.pages[3:],
                      self.pages[:2] + [(148, 215, "跨过子题")] + self.pages[3:],
                      self.pages[:-1] + [(250, 305, "日常维护不用")]):
            self.assertEqual(_context_labels(self.plan, pages, self.row), [])
        for changes in ({"role": "operation"}, {"parallel": ["忙季"]}, {"illustrations": [{"style": "workroom"}]},
                        {"tags": [{"kind": "action"}]}, {"continuous_framing": False}):
            self.assertEqual(_context_labels({**self.plan, **changes}, self.pages, self.row), [])

    def test_never_project_a_condition_onto_the_next_sentence(self):
        row = {**self.row, "last": 6, "page_onsets": self.row["page_onsets"][:1]}
        self.assertEqual(_context_labels(self.plan, self.pages, row), [])
        self.assertEqual(_context_labels(self.plan, self.pages, {}), [])

    def test_preserve_other_editorial_plans_and_camera_inserts(self):
        audit = {"source_policy": {"library": "disabled"}, "modules": {"picture": "camera"},
                 "notes": [], "timeline": [self.row]}
        spec = {"speaker_edit": [self.plan]}
        with patch("jianying_ai_mcp.series_illustrations._caption_edges", return_value=[self.pages]) as clocks:
            retain_context(spec, {"modules": audit["modules"]})
            retain_context(spec, {**audit, "modules": {"picture": "operation"}})
            retain_context({**spec, "broll": [{"start": 15}]}, audit)
            self.assertFalse(self.plan["tags"])
            clocks.assert_not_called()
            retain_context(spec, audit)
            self.assertEqual(len(self.plan["tags"]), 2)
            self.assertTrue(audit["notes"])
