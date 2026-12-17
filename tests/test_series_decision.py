"""Source-only decision cues. The fixtures have no files, catalogue, show or episode history."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from jianying_ai_mcp.series_decision import decision_candidate, decision_review, setting_term
from jianying_ai_mcp.series_finish import _align_conditions, _pages
from jianying_ai_mcp.series_intake import expand_candidate, prepare_episode
from jianying_ai_mcp.series_recipes import Intake, SeriesFacts


def recording(key, *lines):
    return [(key, n, {"text": t, "start_ms": n*2000, "end_ms": n*2000+1500})
            for n, t in enumerate(lines, 1)]


class DecisionTest(TestCase):
    def setUp(self):
        self.ask = recording("s1", "很多人问过这个问题。", "海报是要印刷还是自制？", "这要看具体情况。")
        lines = ("我们是店里定方案，", "印刷厂做图，", "这样沟通很清楚。")
        self.clips = recording("s2", *lines) + recording("s3", *lines)
        self.proof = recording("s4", "印刷的好处是快，", "旺季的时候几个人一起赶工，", "淡季的时候一个人就行。")
        self.other = recording("s5", "第二，先试一份。", "那什么时候适合自制呢？", "如果是临时活动，",
                               "而且数量少，", "就可以自制海报。", "这样当天就能用。")
        self.rows = self.ask + self.clips + self.proof + self.other

    def test_only_literal_complete_ranges_keep_followup_with_its_answer(self):
        original = deepcopy(self.rows)
        result = decision_candidate(self.rows, "印刷")
        self.assertEqual(self.rows, original)
        form = SeriesFacts.model_validate(result)
        self.assertEqual([f.role for f in form.facts], ["question", "claim", "evidence", "condition"])
        self.assertEqual([(f.source_id, f.first, f.last, f.subtopics) for f in form.facts],
                         [("s1", 2, 2, []), ("s2", 1, 3, []), ("s4", 1, 3, [2, 3]),
                          ("s5", 2, 6, [3, 5])])
        self.assertEqual([f.topic for f in form.facts], [1, 2, 3, 4])
        self.assertFalse(any(f.verified_readings or f.quote for f in form.facts))

    def test_trial_and_draft_use_the_same_batch_bound_reference(self):
        folder = Path(self.enterContext(TemporaryDirectory())) / ("a"*32)
        folder.mkdir()
        groups, sources = {}, []
        for sid, _, cue in self.rows:
            groups.setdefault(sid, []).append(cue)
        catalog = {"local_edit": {"title": "是否印刷", "include_jianying": False}, "sources": []}
        for sid, group in groups.items():
            srt = folder / f"{sid}.srt"
            srt.with_suffix(".srt.json").write_text(json.dumps({"cues":group}), encoding="utf8")
            sources.append(dict(source_id=sid, source=sid+".mp4", transcript_srt_path=str(srt)))
            catalog["sources"].append(dict(source_id=sid, media_path=sid+".mp4",
                                            media_info={"type":"video","has_audio":True}))
        with patch("jianying_ai_mcp.series_intake._read_transcript", side_effect=lambda s:groups[s["source_id"]]):
            result = prepare_episode(folder, catalog)
        trial, draft = [json.loads(Path(result[key+"_args_path"]).read_text(encoding="utf8"))
                        for key in ("trial", "draft")]
        self.assertEqual(trial, {**draft, "dry_run": True})
        self.assertFalse(draft["dry_run"])
        self.assertEqual(set(trial["form"]), {"content_type", "candidate_id"})
        self.assertEqual(result["candidate_facts"][-1]["start_ms"], 4000)
        job = Intake.model_validate_json(Path(trial["intake_path"]).read_text(encoding="utf8"))
        resolved = Intake(series="本期", episode="本期", title=job.title, subject=job.subject, source_subtitles=sources)
        request = SeriesFacts.model_validate(trial["form"])
        expected = SeriesFacts.model_validate(decision_candidate(self.rows, "印刷"))
        self.assertEqual(expand_candidate(job, resolved, request), expected)
        for edit in ({"facts": [f.model_dump() for f in expected.facts]}, {"needs_cta": True},
                     {"content_type": "case"}, {"candidate_id": "../../files"}):
            with self.assertRaises(ValueError):
                SeriesFacts.model_validate({**trial["form"], **edit})
        with self.assertRaises(ValueError):
            expand_candidate(job.model_copy(update={"batch_id":"b"*32}), resolved, request)
        with self.assertRaises(ValueError):
            expand_candidate(job, resolved, request.model_copy(update={"verified_readings":["r12345"]}))
        # Even a text-identical but re-timed transcript invalidates the token.
        groups["s4"][0]["start_ms"] += 22
        (folder/"s4.srt.json").write_text(json.dumps({"cues":groups["s4"]}), encoding="utf8")
        with self.assertRaises(ValueError):
            expand_candidate(job, resolved, request)

    def test_no_template_without_support_or_when_a_qualification_would_be_lost(self):
        for sample in (self.ask + self.clips[:3] + self.proof + self.other,
                       self.ask + self.clips[:3]*2 + self.proof + self.other,
                       self.ask + self.clips + self.proof[:2] + self.other,
                       self.ask + self.clips + self.proof + self.other[:4],
                       self.ask + self.clips + self.proof + self.other[:3] + self.other[4:],
                       self.rows + recording("s6", "照片是要印刷还是手绘？"),
                       self.rows + [("s5", 7, {"text": "但也要看预算。", "start_ms": 14000, "end_ms": 15300})]):
            self.assertIsNone(decision_candidate(sample, "印刷"))
        self.assertIsNone(decision_candidate(self.rows, "摄影"))
        # Do not reach both sides of a large pause as one argument.
        self.proof[2][2]["start_ms"] += 1300
        self.assertIsNone(decision_candidate(self.rows, "印刷"))

    def test_keep_qualifications_on_both_sides_of_a_suggested_cut(self):
        proof = [cue["text"] for _, _, cue in self.proof]
        for lines in (["只有提前签了协议，", *proof], [*proof, "但只限同款海报。"],
                      [*proof, "前提是已有底稿。"], [*proof, "仅限本地订单。"]):
            with self.subTest(lines=lines):
                case = recording("s4", *lines)
                rows = self.ask + self.clips + case + self.other
                self.assertIsNone(decision_candidate(rows, "印刷"))
                # A pause prevents a cut across utterances. It does not cancel the caveat.
                for _, _, cue in case[1 if lines[0].startswith("只有") else -1:]:
                    cue["start_ms"] += 1100
                    cue["end_ms"] += 1100
                self.assertIsNone(decision_candidate(rows, "印刷"))
                backup = recording("s6", *proof)
                result = decision_candidate(rows + backup, "印刷")
                self.assertEqual(result["facts"][2]["source_id"], "s6")

    def test_do_not_promote_a_qualified_phrase_to_an_independent_rule(self):
        ask = recording("s1", "如果只能做一份，", "海报是要印刷还是自制？")
        self.assertIsNone(decision_candidate(ask + self.clips + self.proof + self.other, "印刷"))
        claim = recording("s2", "只有赶工时，", *(c["text"] for _, _, c in self.clips[:3]))
        self.assertIsNone(decision_candidate(self.ask + claim + self.clips[3:] + self.proof + self.other, "印刷"))

    def test_unfinished_examples_fall_back_instead_of_cutting_mid_sentence(self):
        def suggest(*lines):
            case = recording("s4", "印刷的好处是快，", "旺季的时候几个人一起赶工，", *lines)
            return decision_candidate(self.ask + self.clips + case + self.other, "印刷")

        for lines in (("淡季的时候只需要，", "请一个人帮忙。"), ("淡季的时候只需要",),
                      ("淡季的时候，", "嗯。"), ("淡季的时候，", "一个人就能", "做完全部海报。")):
            with self.subTest(lines=lines):
                self.assertIsNone(suggest(*lines))
        self.assertEqual(suggest("淡季的时候，", "一个人就行。")["facts"][2]["last"], 4)
        self.assertEqual(suggest("淡季的时候一个人就行")["facts"][2]["last"], 3)
        self.proof[1][2]["text"] = "旺季的时候只需要，"
        self.assertIsNone(decision_candidate(self.rows, "印刷"))

    def test_condition_starts_at_its_own_page_and_does_not_move_a_source_cut(self):
        self.assertEqual(setting_term("速度还快，旺季的时候可以赶工"), "旺季")
        self.assertEqual(setting_term("并不是旺季的时候"), "")
        self.assertEqual(setting_term("不是，旺季的时候"), "")
        self.assertEqual(setting_term("旺季的时候？"), "")
        rows = {"src": [{"text": "印刷的好处"}, {"text": "而且灵活，旺季的时候几个人一起赶工"},
                        {"text": "淡季的时候一个人就行"}]}
        markers = [{"topic": 2, "first_cue": 2, "frame": 42}, {"topic": 3, "first_cue": 3, "frame": 171}]
        onsets = [{"cue": 2, "source_ms": [3000]}]
        timeline = [{"source_id": "src", "first": 1, "last": 3, "role": "evidence", "subtopics": markers,
                     "source_frames": [30, 270], "frames": [0, 240], "page_onsets": onsets}]
        audit = {"topics": [{"frames": f} for f in [[0, 42], [42, 171], [171, 240]]], "timeline": timeline}
        spec = {}
        _align_conditions(spec, audit, rows)
        self.assertEqual(markers[0]["frame"], 42)
        onsets[0]["condition_start_ms"] = 3000
        _align_conditions(spec, audit, rows)
        self.assertEqual(markers[0]["frame"], 60)
        self.assertEqual([t["frames"] for t in spec["topics"]], [[0, 60], [60, 171], [171, 240]])
        self.assertEqual(timeline[0]["source_frames"], [30, 270])

    def test_unpunctuated_question_and_split_consequence_keep_their_actual_clocks(self):
        clips = recording("s2", "我们是店里定方案", "印刷厂做图", "这样沟通很清楚")
        other = recording("s5", "那什么时候适合自制呢", "如果是临时活动", "就可以自制海报",
                          "也能原地修改", "这样就能当天用")
        rows = recording("s1", "海报是要印刷还是自制") + clips + self.proof + other
        witness = recording("s3", "我们是店里定方案", "印刷厂做图", "这样沟通很清楚，")
        result = decision_candidate(rows+witness, "印刷")
        self.assertEqual(result["facts"][1]["source_id"], "s2")
        self.assertEqual(result["facts"][-1]["last"], 5)
        self.assertIsNone(decision_candidate(rows[:-1]+witness, "印刷"))
        rows[3][2]["text"] += "，"
        self.assertIsNone(decision_candidate(rows+witness, "印刷"))

    def test_when_short_first_page_is_unreadable_try_the_next_word_boundary(self):
        cue = {"text": "旺季的时候可以同时多安排几个工位", "start_ms": 0, "end_ms": 3300}
        words = [{"text": t, "start_ms": a, "end_ms": b} for t, a, b in
                 [("旺季的时候", 0, 670), ("可以同时", 670, 1630), ("多安排几个工位", 1630, 3300)]]
        pages = _pages(cue, words, [])
        self.assertEqual([p["text"] for p in pages], ["旺季的时候可以同时", "多安排几个工位"])
        self.assertEqual(pages[1]["start_ms"], 1630)
        self.assertEqual(_pages(cue, words, ["同时多安排"]), [cue])

    def test_initial_filler_is_kept_with_its_phrase_and_question_uses_the_aligned_word(self):
        for a, b in (("嗯,平常开车的人", "都有过这个想法"), ("我们先想一想", "什么样的方案适用"),
                     ("还有一个", "比较常见的用途需要注意")):
            cue = dict(text=a+b, start_ms=0, end_ms=4000)
            words = [dict(text=a, start_ms=0, end_ms=1390), dict(text=b, start_ms=1520, end_ms=4000)]
            result = _pages(cue, words, [])
            self.assertEqual([p["text"] for p in result], [a, b])
            self.assertEqual(result[1]["start_ms"], 1520)
            self.assertEqual(_pages(cue, [], []), [cue])

    def test_soft_review_does_not_confuse_the_start_of_a_caveat_with_an_answer(self):
        roles = ["question", "claim", "condition"]
        timeline = [{"role": r, "source_id": "s1", "first": i+1, "last": i+1} for i,r in enumerate(roles)]
        scenes = [{"at": i*3, "scene": i+1, "caption_cues": [{"at": .2, "end": 2, "text": text}]}
                  for i, text in enumerate(["印刷还是自制？", "还是要看情况。", "如果只需要一份"])]
        scenes[-1]["caption_cues"].append({"at": 2.1, "end": 4, "text": "就可以自己做。"})
        flags = []
        windows = decision_review(scenes, timeline, flags)
        self.assertEqual(len(flags), 1)
        self.assertIn("看情况", flags[0])
        self.assertEqual(windows[-1]["start_s"], 6.2)
        self.assertEqual(windows[-1]["action_cue_s"], 8.1)
        self.assertEqual(windows[-1]["end_s"], 10)
        flags = []
        decision_review(scenes[:-1], timeline[:-1], flags)
        self.assertIn("另一种选择", flags[-1])
