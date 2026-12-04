"""AI 판사의 실제 분기·추천·결론, 경계 검증, 비공개 정보, 실패/개입 후 재개."""

import copy
import json
import threading
import unittest

from fixtures import FlowCase
from travel_app.models import ModelError
from travel_app.store import step_of
from travel_app.supervisor import validate_verdict


class VerdictValidationTests(unittest.TestCase):
    def setUp(self):
        self.case = {"allowed_actions": ["recommend", "ask"], "max_recommendations": 5, "tie_ids": [],
                     "candidates": [{"id": "good", "eligible": True, "checks": [{"key": "budget"}]},
                                    {"id": "bad", "eligible": False, "checks": [{"key": "budget"}]}]}
        self.verdict = {"action": "recommend", "candidate_ids": ["good"], "rationale": "검증된 예산 조건을 반영했습니다.",
                        "evidence": [{"candidate": "good", "condition": "budget"}]}

    def test_rejects_ineligible_fabricated_duplicate_and_empty_candidates(self):
        for ids in [["bad"], ["invented"], ["good", "good"], [], [None], [True]]:
            with self.subTest(ids=ids), self.assertRaises(ModelError):
                validate_verdict({**self.verdict, "candidate_ids": ids}, self.case)

    def test_rejects_unavailable_actions_and_ungrounded_evidence(self):
        for patch in [{"action": "decide"}, {"action": "relax"}, {"rationale": ""}, {"rationale": "x" * 1001},
                      {"evidence": []}, {"evidence": [{"candidate": "good", "condition": "invented"}]},
                      {"evidence": [{"candidate": "bad", "condition": "budget"}]}]:
            with self.subTest(patch=patch), self.assertRaises(ModelError):
                validate_verdict({**self.verdict, **patch}, self.case)

    def test_no_conditions_allows_an_empty_evidence_list(self):
        case = copy.deepcopy(self.case)
        for c in case["candidates"]:
            c["checks"] = []
        self.assertEqual(validate_verdict({**self.verdict, "evidence": []}, case)["candidate_ids"], ["good"])

    def test_tie_only_uses_permitted_tied_candidates(self):
        case = {**self.case, "allowed_actions": ["tie"], "tie_ids": ["good", "other"],
                "candidates": [*self.case["candidates"], {"id": "other", "eligible": True, "checks": []}]}
        self.assertEqual(validate_verdict({**self.verdict, "action": "tie", "candidate_ids": ["good", "other"]}, case)["action"], "tie")
        with self.assertRaises(ModelError):
            validate_verdict({**self.verdict, "action": "tie"}, case)


class SupervisorFlowTests(FlowCase, unittest.TestCase):
    def normal(self, ctx, text="want:바다"):
        room, parts = ctx.setup([{"name": "가", "fighter": False}, {"name": "나", "fighter": False}])
        ctx.act(room, parts[0], "close")
        ctx.answer(room, parts[0], "dest", text)
        ctx.answer(room, parts[1], "dest", "")
        return room, parts

    def fighter(self, ctx):
        room, parts = ctx.setup([{"name": "가", "fighter": True}, {"name": "나", "fighter": True}])
        ctx.act(room, parts[0], "close")
        for part in parts:
            ctx.act(room, part, "persona", intensity=5, tone=5)
        ctx.answer(room, parts[0], "dest", "want:바다, avoid:비행기", {"비행기": "must"})
        ctx.answer(room, parts[1], "dest", "want:역사")
        return room, parts

    def test_normal_recommendation_uses_llm_order_and_keeps_its_rationale_private(self):
        chosen = []

        def edit(task, case, out):
            if task != "judge":
                return
            chosen[:] = list(reversed(case["ranked_ids"]))[:case["max_recommendations"]]
            out.update(action="recommend", candidate_ids=list(chosen), rationale="PRIVATE_JUDGE_REASON")
            c = next(c for c in case["candidates"] if c["id"] == chosen[0])
            out["evidence"] = [{"candidate": c["id"], "condition": c["checks"][0]["key"]}]

        calls = []
        ctx = self.use(edit=edit, calls=calls)
        room, parts = self.normal(ctx)
        ctx.until(lambda: ctx.phase(room) == "pick")
        self.assertIn("judge", calls)
        self.assertEqual(ctx.cur(room)["pick"]["cands"], chosen)
        self.assertNotIn("PRIVATE_JUDGE_REASON", json.dumps(ctx.view(room, parts[1])))
        for part in parts:
            ctx.act(room, part, "picks", ids=[chosen[0]])
        self.assertNotIn("PRIVATE_JUDGE_REASON", json.dumps(ctx.view(room, parts[1])))

    def test_invalid_ai_selection_stops_then_retry_resumes_the_judge(self):
        broken = [True]
        calls = []

        def edit(task, case, out):
            if task == "judge" and broken[0]:
                out["candidate_ids"] = ["not-a-real-place"]

        ctx = self.use(edit=edit, calls=calls)
        room, parts = self.normal(ctx)
        ctx.until(lambda: ctx.cur(room)["error"])
        self.assertEqual(ctx.cur(room)["error"]["step"], "judge")
        self.assertFalse(room["results"])
        verify_count = calls.count("verify")
        broken[0] = False
        ctx.act(room, parts[0], "retry")
        ctx.until(lambda: ctx.phase(room) == "pick")
        self.assertEqual(calls.count("judge"), 2)
        self.assertEqual(calls.count("verify"), verify_count)

    def test_fighter_uses_ai_verdict_not_the_rule_rank_and_publishes_evidence(self):
        chosen, first = [], []

        def edit(task, case, out):
            if task != "judge" or case["mode"] != "fighter" or not case["ranked_ids"]:
                return
            first[:] = case["ranked_ids"][:1]
            chosen[:] = list(reversed(case["ranked_ids"]))[:case["max_recommendations"]]
            c = next(c for c in case["candidates"] if c["id"] == chosen[0])
            out.update(action="recommend", candidate_ids=list(chosen), rationale="참여자 간 균형을 검토한 AI 판사의 결론입니다.",
                       evidence=[{"candidate": c["id"], "condition": c["checks"][0]["key"]}])

        ctx = self.use(edit=edit)
        room, parts = self.fighter(ctx)
        ctx.until(lambda: room["results"].get("dest"))
        self.assertNotEqual(chosen, first, "규칙 순위와 다른 허용 후보도 AI가 선택할 수 있다")
        self.assertEqual(room["results"]["dest"]["candId"], chosen[0])
        result = ctx.view(room, parts[0])["results"]["dest"]
        self.assertTrue(result["judge"]["evidence"])
        self.assertTrue(any(m["kind"] == "judge" for m in room["stages"]["dest"]["fight"]["msgs"]))
        from travel_app.view import judge_view
        self.assertIsNone(judge_view(room.load(), "dest", None, room["results"]["dest"]["judge"]))

    def test_an_intervention_discards_an_in_flight_judgment(self):
        entered, release = threading.Event(), threading.Event()
        judgments = []

        def edit(task, case, out):
            if task != "judge":
                return
            judgments.append(case)
            out["rationale"] = "이전 조건의 판정" if len(judgments) == 1 else "변경된 조건으로 다시 검토한 판정"
            if len(judgments) == 1:
                entered.set()
                release.wait(5)

        ctx = self.use(edit=edit)
        self.addCleanup(release.set)
        room, parts = self.fighter(ctx)
        ctx.until(entered.is_set)
        ctx.act(room, parts[0], "intervene", text="tone:7")
        release.set()
        ctx.until(lambda: room["results"].get("dest") or ctx.phase(room) == "tie")
        self.assertGreaterEqual(len(judgments), 2)
        self.assertEqual(room["stages"]["dest"]["judge"]["rationale"], "변경된 조건으로 다시 검토한 판정")
        self.assertFalse(any("이전 조건의 판정" in m["text"] for m in room["stages"]["dest"]["fight"]["msgs"]))

    def test_legacy_open_round_routes_to_supervisor_without_new_fields(self):
        room = {"stageIdx": 0, "stages": {"dest": {"questions": ["q"], "error": None, "phase": "coord",
                                                     "coord": {"status": "compare", "open": True}}}}
        self.assertEqual(step_of(room), "supervisor")

    def test_restarting_same_step_discards_old_plan_and_keeps_recheck_notice(self):
        from travel_app.store import refight
        ctx = self.use(config={"START_WORKER": False})
        room, _ = ctx.open({"title": "판사 재검토"})
        def prepare(state):
            state["stages"]["dest"].update(questions=["q"], phase="fight",
                fight={"epoch": 0, "queue": [], "draft": None, "prefix": [], "alive": [], "out": {},
                       "phase": "must", "beats": 2})
        ctx.store.update(room.id, prepare)
        claimed = ctx.store.claim(room.id, "plan_beat")
        ctx.store.update(room.id, lambda state: refight(state, "dest", []))
        self.assertEqual(step_of(room.load()), "plan_beat")
        self.assertFalse(ctx.store.complete(claimed, lambda state: state["stages"]["dest"]["fight"].update(prefix=[])))
        self.assertEqual(room["stages"]["dest"]["fight"]["prefix"][0]["type"], "recheck")

    def test_legacy_queued_conclusion_waits_for_judge_before_announcing_winner(self):
        from travel_app.graph import Workflow
        room = {"stageIdx": 0, "stages": {"dest": {"questions": ["q"], "error": None, "phase": "fight",
                "fight": {"phase": "conclusion", "beats": 3, "seq": 0, "msgs": [],
                          "queue": [{"who": "coord", "text": "OLD_WINNER",
                                     "effect": {"pending": {"type": "result", "id": "old"}}}]}}}}
        Workflow(None, None, None, None, None, None).speak(room)(room)
        self.assertEqual(step_of(room), "supervisor")
        self.assertEqual(room["stages"]["dest"]["phase"], "fight")
        self.assertNotIn("OLD_WINNER", json.dumps(room))


if __name__ == "__main__":
    unittest.main()
