"""일반 모드: 참여자 선택, AI 추천 순서, 충돌 시 자동 파이터 전환."""

import json
import unittest

from fixtures import ATTR, FlowCase, soon
from travel_app.domain import Problem

TWO = [{"name": "가", "fighter": False}, {"name": "나", "fighter": False}]


class NormalModeTests(FlowCase, unittest.TestCase):
    def test_three_stages_in_order_without_showing_other_peoples_conditions(self):
        ctx = self.use()
        room, (a, b, c) = ctx.setup([{"name": "지은", "fighter": False}, {"name": "기욱", "fighter": True},
                                     {"name": "하린", "fighter": True}])
        # 입장 마감 전에도 여행지 의견은 바로 입력할 수 있다
        ctx.answer(room, a, "dest", "want:바다, max:편도 이동 시간:3:시간, avoid:비행기", {"시간": "must", "비행기": "must"})
        ctx.answer(room, b, "dest", "want:바다, want:휴양")
        ctx.act(room, a, "close")
        self.assertEqual(ctx.phase(room), "collect", "모두 제출해야 조율을 시작한다")
        ctx.answer(room, c, "dest", "want:도시")
        ctx.until(lambda: ctx.phase(room) == "pick")

        shown = ctx.view(room, a)["cur"]["pick"]["cands"]
        self.assertTrue(1 <= len(shown) <= 5)
        self.assertNotIn("제주", [x["name"] for x in shown], "비행기 제외(꼭 지켜요)를 위반한 제주는 후보에 없다")
        self.assertNotIn("비행기 제외", json.dumps(ctx.view(room, b), ensure_ascii=False), "다른 사람의 조건은 전달되지 않는다")
        self.assertEqual([check["label"] for check in shown[0]["checks"]], ["바다", "편도 이동 시간 3시간 이내", "비행기 제외"],
                         "내 조건의 검증 결과와 근거는 볼 수 있다")
        self.assertTrue(all(check["basis"] for check in shown[0]["checks"]))

        ids = [x["id"] for x in shown]
        ctx.act(room, a, "picks", ids=[ids[0]])
        ctx.act(room, b, "picks", ids=[ids[0], ids[1]])
        ctx.act(room, c, "picks", ids=[ids[0]])
        self.assertEqual(room["results"]["dest"]["candId"], ids[0], "선택 수가 가장 많은 후보로 다음 단계를 진행한다")
        self.assertEqual(ctx.view(room, a)["pending"], "dest")
        for part in (a, b, c):
            ctx.act(room, part, "ack", stage="dest")

        # 숙소: 정해진 여행지 안에서만 찾는다
        dest_name = room["picked"]["dest"]["name"]
        for part in (a, b, c):
            ctx.answer(room, part, "stay", "max:1박 요금:150000:원", {"1박": "must"})
        ctx.until(lambda: ctx.phase(room) == "pick")
        stay = ctx.view(room, a)["cur"]["pick"]["cands"]
        self.assertTrue(all(ATTR[x["id"]]["dest"] == dest_name for x in stay))
        for part in (a, b, c):
            ctx.act(room, part, "picks", ids=[stay[0]["id"]])
        for part in (a, b, c):
            ctx.act(room, part, "ack", stage="stay")

        # 음식점: 마지막 단계는 동률이어도 순위만 보여 준다
        for part in (a, b, c):
            ctx.answer(room, part, "food", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        food = ctx.view(room, a)["cur"]["pick"]["cands"]
        ctx.act(room, a, "picks", ids=[food[0]["id"]])
        ctx.act(room, b, "picks", ids=[food[1]["id"]])
        ctx.act(room, c, "picks", ids=[food[0]["id"], food[1]["id"]])
        self.assertEqual(ctx.phase(room), "done")
        result = ctx.view(room, a)["results"]["food"]
        self.assertTrue(result["rankOnly"] and len(result["ranking"]) == len(food))
        for part in (a, b, c):
            ctx.act(room, part, "ack", stage="food")
        self.assertTrue(ctx.view(room, a)["finished"])

    def test_unverified_condition_stays_unknown_and_is_reported(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(TWO)
        ctx.act(room, a, "close")
        for part in (a, b):
            ctx.answer(room, part, "dest", "want:바다")
        ctx.until(lambda: ctx.phase(room) == "pick")
        dest = ctx.view(room, a)["cur"]["pick"]["cands"][0]["id"]
        for part in (a, b):
            ctx.act(room, part, "picks", ids=[dest])
        for part in (a, b):
            ctx.act(room, part, "ack", stage="dest")
        # 가: 1박 10만 원 이하(꼭) · 수영장(양보 가능) → 요금을 모르는 리조트가 수영장이 있어 1위가 된다
        ctx.answer(room, a, "stay", "max:1박 요금:100000:원, want:수영장", {"1박": "must"})
        ctx.answer(room, b, "stay", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        shown = ctx.view(room, a)["cur"]["pick"]["cands"]
        resort = next((x for x in shown if "비밀리조트" in x["name"]), None)
        self.assertTrue(resort, "요금을 알 수 없는 곳은 위반이 아니므로 후보에 남는다")
        self.assertEqual(next(k for k in resort["checks"] if "1박" in k["label"])["status"], "unknown")
        self.assertFalse(any("바다호텔" in x["name"] for x in shown), "요금이 한도를 넘는 것이 확인된 곳은 빠진다")
        for part in (a, b):
            ctx.act(room, part, "picks", ids=[resort["id"]])
        self.assertEqual(ctx.view(room, a)["results"]["stay"]["unknown"], ["1박 요금 10만 원 이하"])
        self.assertEqual(ctx.view(room, b)["results"]["stay"]["unknown"], [], "일반 모드에서 다른 사람의 조건은 알리지 않는다")

    def test_levels_are_chosen_by_the_user_never_preselected(self):
        def hint(task, payload, out):
            if task == "extractConditions":
                for index, cond in enumerate(out["conditions"]):
                    cond["hint"] = "flex" if index else "must"

        ctx = self.use(edit=hint)
        room, (a, _) = ctx.setup(TWO)
        ctx.act(room, a, "method", stage="dest", method="quick")
        key = ctx.view(room, a)["cur"]["questions"][0]["key"]
        ctx.act(room, a, "answer", stage="dest", key=key, custom="avoid:비행기, want:바다")
        ctx.act(room, a, "summarize", stage="dest")
        conds = ctx.view(room, a)["cur"]["my"]["conds"]
        self.assertEqual([(c["level"], c.get("hint")) for c in conds], [(None, None), (None, None)],
                         "어느 조건도 미리 골라져 있지 않고, 추천도 보여 주지 않는다")
        with self.assertRaisesRegex(Problem, "하나씩 골라"):
            ctx.act(room, a, "submit", stage="dest")
        for cond in conds:
            ctx.act(room, a, "level", stage="dest", condId=cond["id"], level="flex")
        ctx.act(room, a, "submit", stage="dest")

    def test_picked_answers_always_become_conditions_even_if_ai_drops_them(self):
        def pick(ctx, room, part, picks):
            ctx.act(room, part, "method", stage="dest", method="quick")
            questions = ctx.view(room, part)["cur"]["questions"]
            for question, values in zip(questions, picks):
                if values:
                    ctx.act(room, part, "answer", stage="dest", key=question["key"], values=values)
                else:
                    ctx.act(room, part, "answer", stage="dest", key=question["key"], none=True)
            ctx.act(room, part, "summarize", stage="dest")
            return [cond["label"] for cond in ctx.view(room, part)["cur"]["my"]["conds"]]

        # AI가 "산·자연"을 빼먹는다 → 고른 말 그대로 조건이 된다. "상관없어요"로 답한 질문은 조건이 아니다
        ctx = self.use(forget=lambda answer: answer == "산·자연")
        room, parts = ctx.setup(TWO)
        self.assertEqual(pick(ctx, room, parts[0], [["바다", "산·자연"], ["2시간"], None]),
                         ["바다", "산·자연", "편도 이동 시간 2시간 이내"])
        self.assertEqual(pick(ctx, room, parts[1], [None, None, None]), [])

        # AI가 답 번호를 틀리게 적어도, 같은 말의 조건이 이미 있으면 겹쳐 넣지 않는다
        def unnumbered(task, payload, out):
            if task == "extractConditions":
                for cond in out["conditions"]:
                    cond["from"] = -1

        ctx = self.use(edit=unnumbered)
        room, parts = ctx.setup(TWO)
        self.assertEqual(pick(ctx, room, parts[0], [["바다"], ["2시간"], None]), ["바다", "편도 이동 시간 2시간 이내"])

    def test_one_passing_candidate_still_reaches_the_recommendation(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(TWO)
        ctx.act(room, a, "close")
        # 편도 1.5시간 이내에는 가평만 통과한다.
        ctx.answer(room, a, "dest", "max:편도 이동 시간:1.5:시간", {}, "must")
        ctx.answer(room, b, "dest", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        self.assertEqual([x["name"] for x in ctx.view(room, a)["cur"]["pick"]["cands"]], ["가평"])

    def test_equal_participant_votes_follow_ai_recommendation_order(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(TWO)
        ctx.act(room, a, "close")
        for part in (a, b):
            ctx.answer(room, part, "dest", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        ids = [x["id"] for x in ctx.view(room, a)["cur"]["pick"]["cands"]]
        ctx.act(room, a, "picks", ids=[ids[0]])
        ctx.act(room, b, "picks", ids=[ids[1]])
        self.assertEqual(room["results"]["dest"]["candId"], ids[0])

    def test_conflicting_required_budgets_auto_fight_for_stay_and_food(self):
        ctx = self.use(priced=True)
        room, (a, b) = ctx.setup(TWO, trip={"checkIn": soon(), "nights": 1})
        ctx.act(room, a, "close")
        for part in (a, b):
            ctx.answer(room, part, "dest", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        dest = ctx.cur(room)["pick"]["cands"][0]
        for part in (a, b):
            ctx.act(room, part, "picks", ids=[dest])
        for part in (a, b):
            ctx.act(room, part, "ack", stage="dest")

        for stage, name, amount in (("stay", "1박 요금", 100000), ("food", "1인 식사 예산", 20000)):
            with self.subTest(stage=stage):
                ctx.answer(room, a, stage, f"lt:{name}:{amount}:원", {}, "must")
                ctx.answer(room, b, stage, f"min:{name}:{amount}:원", {}, "must")
                ctx.until(lambda: room["results"].get(stage))
                self.assertTrue(room["stages"][stage]["autoFight"])
                self.assertEqual(room["mode"], "normal", "자동 전환은 충돌한 단계에 적용된다")
                result = ctx.view(room, a)["results"][stage]
                self.assertEqual((result["mode"], result["how"]), ("fighter", "fight"))
                ids = [item["cand"]["id"] for item in result["recommendations"]]
                self.assertEqual(len(set(ids)), 3)
                self.assertTrue(all(item["violated"] for item in result["recommendations"]))
                self.assertEqual(room["picked"][stage]["id"], ids[0])
                messages = room["stages"][stage]["fight"]["msgs"]
                self.assertEqual({m["who"] for m in messages if m["kind"] == "agent"}, {a.id, b.id})
                self.assertTrue(any(m["kind"] == "judge" for m in messages))
                self.assertIn("미만", a["st"][stage]["conds"][0]["label"])
                self.assertEqual(b["st"][stage]["conds"][0]["level"], "must")
                for part in (a, b):
                    ctx.act(room, part, "ack", stage=stage)

    def test_ai_can_escalate_a_conflict_even_with_eligible_candidates(self):
        def judge_conflict(task, case, out):
            if task == "judge" and case["mode"] == "normal":
                out.update(action="fight", candidate_ids=[], rationale="참여자들의 선호 차이를 토론합니다.")

        ctx = self.use(edit=judge_conflict)
        room, (a, b) = ctx.setup(TWO)
        ctx.act(room, a, "close")
        ctx.answer(room, a, "dest", "want:바다")
        ctx.answer(room, b, "dest", "want:산")
        ctx.until(lambda: room["results"].get("dest"))
        self.assertTrue(room["stages"]["dest"]["autoFight"])
        self.assertEqual(len(ctx.view(room, a)["results"]["dest"]["recommendations"]), 3)


if __name__ == "__main__":
    unittest.main()
