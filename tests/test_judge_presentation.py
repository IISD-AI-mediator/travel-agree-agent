"""닉네임 치환, 구조화된 판결의 저장/표시, 이전 판결과 비공개 모드의 호환성."""

import copy
import json
import unittest

from fixtures import FlowCase
from travel_app.models import ModelError
from travel_app.presentation import display_names, explanation_view, validate_explanation
from travel_app.supervisor import validate_verdict


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.people = [{"id": "p1", "name": "욥"}, {"id": "p2", "name": "하루"}, {"id": "p10", "name": "민"}]
        self.explanation = {"summary": "금돈숯불갈비를 1순위로 추천해요.",
                            "reasons": ["p1의 고기 선호를 충족해요."],
                            "checks": ["p2는 해산물을 다른 식사로 나눌 수 있는지 확인해 주세요."]}

    def test_ids_use_real_names_with_korean_particles_without_partial_or_recursive_replacement(self):
        self.assertEqual(display_names("p1의 예산, p2은 해산물, p10과 P1를 비교해요.", self.people),
                         "욥의 예산, 하루는 해산물, 민과 욥을 비교해요.")
        self.assertEqual(display_names("p1님은 p2님에게 물어요.", self.people), "욥님은 하루님에게 물어요.")
        unchanged = "xp1 p100 p1_test p1식당 https://example.com/p1"
        self.assertEqual(display_names(unchanged, self.people), unchanged)
        self.assertEqual(display_names("p1과 p2", [{"id": "p1", "name": "p2"}, {"id": "p2", "name": "하루"}]), "p2와 하루")

    def test_legacy_rationale_keeps_every_sentence_in_expandable_details(self):
        text = "p1의 예산과 p2의 예산이 충돌해요. 금액은 3.6만 원이에요. 동의가 필요해요."
        view = explanation_view(text, self.people, fallback_summary="1순위는 금돈숯불갈비입니다.")
        self.assertEqual(view["summary"], "1순위는 금돈숯불갈비입니다.")
        self.assertEqual(view["details"], ["욥의 예산과 하루의 예산이 충돌해요.", "금액은 3.6만 원이에요.", "동의가 필요해요."])
        long = "긴 설명 " * 100
        self.assertEqual(explanation_view(long, self.people)["details"], [long.strip()])

    def test_structured_verdict_survives_validation_twice_and_does_not_change_ids(self):
        case = {"allowed_actions": ["discuss"], "participants": self.people,
                "candidates": [{"id": "c1", "eligible": True, "checks": [{"key": "p1:budget"}]}]}
        raw = {"action": "discuss", "candidate_ids": [], "rationale": self.explanation,
               "turns": [{"participant": "p2", "instruction": "고기와 해산물을 나눌 수 있나요?"}],
               "evidence": [{"candidate": "c1", "condition": "p1:budget"}]}
        checked = validate_verdict(raw, case)
        self.assertEqual(validate_verdict(checked, case), checked)
        self.assertEqual(checked["turns"][0]["participant"], "p2")
        self.assertEqual(checked["evidence"][0]["condition"], "p1:budget")
        self.assertIn("핵심 이유", checked["rationale"])
        self.assertEqual(checked["explanation"], self.explanation)
        with self.assertRaises(ModelError):
            validate_verdict({**checked, "rationale": "다른 결론"}, case)

    def test_bad_or_overlong_sections_are_rejected_instead_of_truncated(self):
        bad = [None, {}, {**self.explanation, "summary": " "}, {**self.explanation, "summary": "가" * 101},
               {**self.explanation, "summary": "첫 줄\n둘째 줄"}, {**self.explanation, "reasons": []},
               {**self.explanation, "reasons": ["너무 많음"] * 4}, {**self.explanation, "checks": "문자열"},
               {**self.explanation, "checks": [None]}, {**self.explanation, "checks": ["가" * 141]}]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ModelError):
                validate_explanation(value)
        self.assertEqual(validate_explanation({**self.explanation, "checks": []})["checks"], [])


class PresentationFlowTests(FlowCase, unittest.TestCase):
    def start(self, ctx, fighter=True):
        room, parts = ctx.setup([{"name": "욥", "fighter": fighter}, {"name": "하루", "fighter": fighter}])
        ctx.act(room, parts[0], "close")
        if fighter:
            for part in parts:
                ctx.act(room, part, "persona", intensity=5, tone=5)
        ctx.answer(room, parts[0], "dest", "want:바다")
        ctx.answer(room, parts[1], "dest", "want:역사")
        return room, parts

    def test_chat_and_result_keep_their_own_structured_explanations_and_render_nicknames(self):
        calls = []

        def edit(task, case, out):
            if task == "writeLines":
                out["lines"][0]["text"] = "p2의 의견도 확인할게요."
            if task != "judge":
                return
            calls.append(case)
            if len(calls) == 1:
                out.update(action="discuss", candidate_ids=[],
                           turns=[{"participant": "p2", "instruction": "바다 여행지에서도 역사를 볼 수 있나요?"}],
                           rationale={"summary": "두 선호를 함께 살릴 방법을 확인할게요.",
                                      "reasons": ["p1의 바다와 p2의 역사 선호를 함께 검토했어요."],
                                      "checks": ["p2는 바다 여행지의 역사 명소를 받아들일 수 있나요?"]})
            else:
                out["rationale"] = {"summary": "검증한 후보를 추천해요.",
                                    "reasons": ["p1의 바다 선호와 p2의 역사 선호를 비교했어요."],
                                    "checks": ["p2의 동의가 필요해요."]}

        ctx = self.use(edit=edit)
        room, parts = self.start(ctx)
        ctx.until(lambda: room["results"].get("dest"))
        saved = copy.deepcopy(room.load())
        before = copy.deepcopy(saved)
        from travel_app.view import build_view
        view = build_view(saved, parts[0].id, "mock")
        messages = view["lastFight"]["msgs"]
        judged = [m for m in messages if m["kind"] == "judge"]
        self.assertEqual(len(judged), 2)
        self.assertEqual(judged[0]["explanation"]["summary"], "두 선호를 함께 살릴 방법을 확인할게요.")
        self.assertIn("하루는", judged[0]["explanation"]["checks"][0])
        self.assertTrue(any(m["text"] == "하루의 의견도 확인할게요." for m in messages))
        result = view["results"]["dest"]["judge"]
        self.assertEqual(result["explanation"], judged[-1]["explanation"])
        self.assertNotRegex(json.dumps(result, ensure_ascii=False), r"\bp[12]\b")
        self.assertEqual(saved, before, "화면에서 닉네임을 표시해도 저장된 ID/원문은 변경하지 않는다")

    def test_structured_judgment_stays_private_in_normal_mode_and_public_summary(self):
        def edit(task, case, out):
            if task == "judge":
                out["rationale"] = {"summary": "PRIVATE_SUMMARY", "reasons": ["PRIVATE_REASON"], "checks": ["PRIVATE_CHECK"]}

        ctx = self.use(edit=edit)
        room, parts = self.start(ctx, fighter=False)
        ctx.until(lambda: ctx.phase(room) == "pick")
        for part in parts:
            ctx.act(room, part, "picks", ids=[ctx.cur(room)["pick"]["cands"][0]])
        self.assertNotIn("PRIVATE_", json.dumps(ctx.view(room, parts[1])))
        from travel_app.view import result_view
        self.assertIsNone(result_view(room.load(), "dest", None)["judge"])


if __name__ == "__main__":
    unittest.main()
