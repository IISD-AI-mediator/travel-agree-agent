"""일반 모드: 세 단계 진행, 미확인 조건, 조건 표시, 개인에게만 되묻기, 동률, 통과 후보 없음."""

import json
import unittest

from fixtures import ATTR, FlowCase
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

    def test_few_passing_candidates_ask_only_the_owner_with_a_real_value(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(TWO)
        ctx.act(room, a, "close")
        # 편도 1.5시간 이내(꼭) → 가평만 통과. 2시간으로 풀면 강릉·전주가 더 통과한다
        ctx.answer(room, a, "dest", "max:편도 이동 시간:1.5:시간", {}, "must")
        ctx.answer(room, b, "dest", "")
        ctx.until(lambda: (ctx.cur(room)["coord"] or {}).get("status") == "ask")
        self.assertIsNone(ctx.view(room, b)["cur"]["coord"]["ask"], "질문은 조건의 주인에게만 간다")
        ask = ctx.view(room, a)["cur"]["coord"]["ask"]
        self.assertEqual(ask["keep"], "편도 이동 시간 1시간 30분 이내")
        self.assertEqual(ask["accept"], "편도 이동 시간 2시간 이내", "막힌 후보의 실제 값(2시간)까지만 풀자고 제안한다")
        ctx.act(room, a, "askAnswer", accept=True)
        ctx.until(lambda: ctx.phase(room) == "pick")
        self.assertLessEqual(ctx.cur(room)["coord"]["round"], 3)
        self.assertEqual(sorted(x["name"] for x in ctx.view(room, a)["cur"]["pick"]["cands"]), sorted(["가평", "강릉", "전주"]))

    def test_tie_goes_to_a_vote_and_a_tied_vote_means_talking(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(TWO)
        ctx.act(room, a, "close")
        for part in (a, b):
            ctx.answer(room, part, "dest", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        ids = [x["id"] for x in ctx.view(room, a)["cur"]["pick"]["cands"]]
        ctx.act(room, a, "picks", ids=[ids[0]])
        ctx.act(room, b, "picks", ids=[ids[1]])
        self.assertEqual(ctx.phase(room), "tie")
        ctx.act(room, a, "tieVote", method="random")
        ctx.act(room, b, "tieVote", method="talk")
        self.assertEqual(ctx.cur(room)["tie"]["method"], "talk")
        with self.assertRaisesRegex(Problem, "방을 만든 사람"):
            ctx.act(room, b, "hostPick", candId=ids[1])
        with self.assertRaisesRegex(Problem, "보이는 후보"):
            ctx.act(room, a, "hostPick", candId=ids[3])
        ctx.act(room, a, "hostPick", candId=ids[1])
        self.assertEqual(room["results"]["dest"]["candId"], ids[1])
        self.assertEqual(room["results"]["dest"]["how"], "talk")

    def test_no_passing_candidate_asks_to_relax_then_lets_the_host_decide(self):
        ctx = self.use()

        def stuck():
            room, parts = ctx.setup(TWO)
            ctx.act(room, parts[0], "close")
            # 가: 산(꼭) + 차 필요 제외(꼭) + 비행기 제외(꼭) → 속초뿐 / 나: 역사(꼭) → 전주뿐. 겹치는 곳이 없다
            ctx.answer(room, parts[0], "dest", "want:산, avoid:차 필요, avoid:비행기", {}, "must")
            ctx.answer(room, parts[1], "dest", "want:역사", {}, "must")
            ctx.until(lambda: ctx.phase(room) == "relax")
            return room, parts

        room, (a, b) = stuck()
        self.assertEqual(len(ctx.view(room, a)["cur"]["relax"]["mine"]), 3)
        ctx.act(room, a, "relax", changes=[])
        ctx.act(room, b, "relax", changes=[])
        self.assertEqual(ctx.phase(room), "nomatch")
        near = ctx.view(room, a)["cur"]["nomatch"]["near"]
        self.assertTrue(near and all(item["violated"] for item in near), "가까운 후보와 맞지 않는 조건을 함께 보여 준다")
        ctx.act(room, a, "hostPick", candId=near[0]["cand"]["id"])
        self.assertEqual(room["results"]["dest"]["how"], "nomatch")

        # 누군가 풀면 바뀐 조건으로 다시 본다
        room, (a, b) = stuck()
        mine = ctx.view(room, b)["cur"]["relax"]["mine"]
        ctx.act(room, a, "relax", changes=[])
        ctx.act(room, b, "relax", changes=[{"condId": mine[0]["id"], "action": "flex"}])

        def settled():
            for part in (a, b):
                if ctx.phase(room) == "coord" and part.id in ctx.cur(room)["coord"]["asks"]:
                    try:
                        ctx.act(room, part, "askAnswer", accept=False)
                    except Problem:
                        pass
            return ctx.phase(room) == "pick"

        ctx.until(settled)
        self.assertEqual([x["name"] for x in ctx.view(room, a)["cur"]["pick"]["cands"]], ["속초"])


if __name__ == "__main__":
    unittest.main()
