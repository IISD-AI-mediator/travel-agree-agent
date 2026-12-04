"""실제 공개 발언을 읽는 판사의 중재·추가 발언·최종 판단과 경계 검증."""

import copy
import json
import unittest
from unittest.mock import patch

from fixtures import FakeModel, FlowCase
from travel_app.agents import Agents
from travel_app.models import ModelError
from travel_app.supervisor import case_for, validate_verdict


class MediationValidationTests(unittest.TestCase):
    def setUp(self):
        self.case = {
            "mode": "fighter", "allowed_actions": ["discuss", "decide"], "tie_ids": [],
            "participants": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}],
            "candidates": [{"id": "ok", "eligible": True, "checks": [{"key": "budget"}]}],
        }
        self.verdict = {
            "action": "discuss", "candidate_ids": [], "rationale": "예산 안에서 어떤 선호를 타협할 수 있나요?",
            "turns": [{"participant": "b", "instruction": "A의 예산 우려에 답하고 타협 가능한 선호를 말해 주세요."}],
            "evidence": [{"candidate": "ok", "condition": "budget"}],
        }

    def test_only_real_participants_can_receive_nonempty_unique_turns(self):
        self.assertEqual(validate_verdict(self.verdict, self.case)["turns"], self.verdict["turns"])
        bad = [[], [None], [{"participant": "outsider", "instruction": "발언"}],
               [{"participant": "a", "instruction": " "}], [{"participant": "a", "instruction": 1}],
               [{"participant": "a", "instruction": "x" * 601}],
               [self.verdict["turns"][0], self.verdict["turns"][0]]]
        for turns in bad:
            with self.subTest(turns=turns), self.assertRaises(ModelError):
                validate_verdict({**self.verdict, "turns": turns}, self.case)

    def test_discussion_cannot_select_a_winner_or_run_after_the_limit(self):
        for verdict, case in [
            ({**self.verdict, "candidate_ids": ["ok"]}, self.case),
            (self.verdict, {**self.case, "allowed_actions": ["decide"]}),
            ({**self.verdict, "action": "decide", "candidate_ids": ["ok"]}, self.case),
        ]:
            with self.subTest(verdict=verdict, case=case), self.assertRaises(ModelError):
                validate_verdict(verdict, case)

    def test_case_contains_public_dialogue_but_not_private_conversations(self):
        room = {
            "stageIdx": 0, "mode": "fighter",
            "parts": [{"id": "a", "name": "A", "st": {"dest": {
                "conds": [], "chat": [{"text": "PRIVATE_CHAT"}], "priv": [{"text": "PRIVATE_INTERVENTION"}]}}}],
            "stages": {"dest": {"pool": [{"id": "ok", "name": "장소"}], "matrix": {},
                               "fight": {"alive": [], "msgs": [{"who": "a", "text": "PUBLIC_ARGUMENT"}]}}},
        }
        case = case_for(room)
        self.assertEqual(case["discussion"], [{"speaker": "a", "text": "PUBLIC_ARGUMENT"}])
        self.assertTrue(case["candidates"][0]["eligible"], "이전 alive 기록이 판사에게 후보를 숨기지 않는다")
        self.assertNotIn("PRIVATE_", json.dumps(case))

    def test_a_failed_verification_chunk_leaves_only_that_chunk_unknown(self):
        class PartialVerifier(FakeModel):
            def generate(self, task, **kwargs):
                if kwargs["payload"]["cands"][0]["id"] == "c0":
                    raise ModelError("검증 응답 누락", "bad_output")
                return {"rows": [{"cand": 0, "checks": [
                    {"cond": 0, "status": "ok", "value": None, "basis": "시설 안내에서 확인"}
                ]}]}

        cands = [{"id": f"c{i}", "name": f"숙소 {i}"} for i in range(5)]
        result = Agents(PartialVerifier()).verify(stage="stay", origin="서울", dest="강릉", cands=cands,
                                                  conds=[{"key": "pool", "label": "수영장", "type": "want"}])
        self.assertEqual([result[f"c{i}"]["pool"]["status"] for i in range(5)],
                         ["unknown", "unknown", "unknown", "unknown", "ok"])


class MediationFlowTests(FlowCase, unittest.TestCase):
    def fighter(self, ctx):
        room, parts = ctx.setup([{"name": "가", "fighter": True}, {"name": "나", "fighter": True}])
        ctx.act(room, parts[0], "close")
        for p in parts:
            ctx.act(room, p, "persona", intensity=5, tone=5)
        ctx.answer(room, parts[0], "dest", "want:바다, avoid:비행기", {"비행기": "must"})
        ctx.answer(room, parts[1], "dest", "want:역사")
        return room, parts

    @staticmethod
    def discussion(out, case, instruction="상대의 주장에 답하고 타협안을 제안해 주세요."):
        out.update(action="discuss", candidate_ids=[], rationale="판사의 중재: 서로의 선호를 비교해 주세요.",
                   turns=[{"participant": case["participants"][1]["id"], "instruction": instruction}])

    def test_judge_reads_actual_dialogue_requests_a_reply_and_then_decides(self):
        judgments, speeches = [], []
        requests = []
        chosen = []

        class RecordingModel(FakeModel):
            def generate(self, task, **kwargs):
                if task in ("judge", "writeLines"):
                    requests.append((task, json.loads(kwargs["messages"][0]["content"])))
                return super().generate(task, **kwargs)

        def edit(task, data, out):
            if task == "writeLines":
                speeches.append(copy.deepcopy(data))
                for line in out["lines"]:
                    line["text"] = f"실제 대리인 응답 {len(speeches)}: 후보의 예산과 선호를 비교합니다."
            if task != "judge":
                return
            judgments.append(copy.deepcopy(data))
            if len(judgments) == 1:
                self.discussion(out, data, "첫 번째 대리인의 예산 우려에 구체적으로 답해주세요.")
            else:
                chosen[:] = list(reversed(data["ranked_ids"]))[:data["max_recommendations"]]
                cand = next(c for c in data["candidates"] if c["id"] == chosen[0])
                out.update(action="recommend", candidate_ids=list(chosen), turns=[],
                           rationale="추가 답변을 읽고 타협 가능한 이 후보로 조율합니다.",
                           evidence=[{"candidate": cand["id"], "condition": cand["checks"][0]["key"]}])

        ctx = self.use(model=RecordingModel(edit=edit))
        room, parts = self.fighter(ctx)
        ctx.until(lambda: room["results"].get("dest"))
        self.assertEqual(len(judgments), 2)
        self.assertEqual(len(speeches), 3, "처음에는 전원 발언, 중재 이후에는 지정된 대리인만 답한다")
        self.assertIn("실제 대리인 응답 1", json.dumps(speeches[1]["recent"], ensure_ascii=False))
        self.assertIn("실제 대리인 응답 2", json.dumps(judgments[0]["discussion"], ensure_ascii=False))
        self.assertIn("판사의 중재", json.dumps(speeches[2]["recent"], ensure_ascii=False))
        self.assertIn("예산 우려", speeches[2]["lines"][0]["direction"])
        self.assertEqual(speeches[2]["lines"][0]["speaker"], "나")
        self.assertIn("실제 대리인 응답 3", json.dumps(judgments[1]["discussion"], ensure_ascii=False))
        self.assertEqual(judgments[1]["discussion_round"], 1)
        sent_judges = [data for task, data in requests if task == "judge"]
        sent_speeches = [data for task, data in requests if task == "writeLines"]
        self.assertEqual(sent_judges[1]["discussion"], judgments[1]["discussion"],
                         "실제 모델 메시지에도 같은 대화가 전달되어야 한다")
        self.assertIn("실제 대리인 응답 1", json.dumps(sent_speeches[1]["직전_대화"], ensure_ascii=False))
        self.assertTrue(sent_speeches[2]["발언"][0]["내_확인조건"])
        self.assertTrue(sent_speeches[2]["발언"][0]["후보_검증표"])
        self.assertNotEqual(chosen[0], judgments[1]["ranked_ids"][0], "판사는 점수순으로 미리 정해진 승자에 묶이지 않는다")
        self.assertEqual(room["results"]["dest"]["candId"], chosen[0])
        self.assertTrue(room["results"]["dest"]["judge"]["evidence"])
        must = [c for c in parts[0]["st"]["dest"]["conds"] if c["level"] == "must"]
        self.assertTrue(any("비행기" in c["label"] for c in must), "중재가 사용자 필수조건을 수정하지 않는다")

    def test_invalid_speaker_stops_before_posting_and_retry_resumes(self):
        broken = [True]

        def edit(task, data, out):
            if task == "judge" and broken[0]:
                self.discussion(out, data)
                out["turns"][0]["participant"] = "not-a-participant"

        ctx = self.use(edit=edit)
        room, parts = self.fighter(ctx)
        ctx.until(lambda: ctx.cur(room)["error"])
        stage = ctx.cur(room)
        self.assertEqual(stage["error"]["step"], "judge")
        self.assertEqual(stage["fight"]["discussionRounds"], 0)
        self.assertFalse(any(m["kind"] == "judge" for m in stage["fight"]["msgs"]))
        broken[0] = False
        ctx.act(room, parts[0], "retry")
        ctx.until(lambda: room["results"].get("dest") or ctx.phase(room) == "tie")
        self.assertIsNone(room["stages"]["dest"]["error"])

    def test_discussion_limit_requires_final_judgment(self):
        cases = []

        def edit(task, data, out):
            if task == "judge":
                cases.append(copy.deepcopy(data))
                if "discuss" in data["allowed_actions"]:
                    self.discussion(out, data)

        with patch("travel_app.supervisor.MAX_DISCUSSION_ROUNDS", 2):
            ctx = self.use(edit=edit)
            room, _ = self.fighter(ctx)
            ctx.until(lambda: room["results"].get("dest") or ctx.phase(room) == "tie")
        self.assertEqual([c["discussion_round"] for c in cases], [0, 1, 2])
        self.assertNotIn("discuss", cases[-1]["allowed_actions"])
        self.assertEqual(room["stages"]["dest"]["fight"]["discussionRounds"], 2)


if __name__ == "__main__":
    unittest.main()
