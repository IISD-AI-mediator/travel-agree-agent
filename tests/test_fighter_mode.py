"""파이터 모드: 주장 강도 · 말투, 개입, 직접 정한 말투, 통과 후보가 없을 때."""

import re
import unittest

from fixtures import ATTR, FlowCase
from travel_app.domain import Problem

NAMES = ("지은", "기욱", "하린")


def fighter_room(ctx, personas):
    room, parts = ctx.setup([{"name": NAMES[index], "fighter": True} for index in range(len(personas))])
    ctx.act(room, parts[0], "close")
    for part, persona in zip(parts, personas):
        ctx.act(room, part, "persona", **persona)
    return room, parts


def decided(ctx, room, stage="dest"):
    return lambda: room["results"].get(stage) or ctx.phase(room) == "tie"


class FighterModeTests(FlowCase, unittest.TestCase):
    def test_personas_change_speech_and_cannot_override_a_mandatory_budget(self):
        """고정된 모의 판사로 필수조건 보호와 말투 반영을 확인한다."""
        def run(first, second):
            ctx = self.use()
            room, (a, b) = fighter_room(ctx, [first, second])
            for part in (a, b):
                ctx.answer(room, part, "dest", "want:바다, want:휴양, max:편도 이동 시간:2:시간")
            ctx.until(decided(ctx, room))
            if ctx.phase(room) == "tie":
                for part in (a, b):
                    ctx.act(room, part, "tieVote", method="talk")
                ctx.act(room, a, "hostPick", candId=ctx.cur(room)["tie"]["cands"][0])
            for part in (a, b):
                ctx.act(room, part, "ack", stage="dest")
            # A: 1박 10만 원 이하 (꼭 지켜요) · B: 오션뷰 (양보 가능해요)
            ctx.answer(room, a, "stay", "max:1박 요금:100000:원", {"1박": "must"})
            ctx.answer(room, b, "stay", "want:오션뷰", {"오션뷰": "flex"})
            ctx.until(lambda: room["results"].get("stay"))
            return ATTR[room["results"]["stay"]["candId"]], room["stages"]["stay"]["fight"]["msgs"]

        def kind(place):
            return re.sub(r"^\S+ ", "", place["name"])

        def spoken(msgs):
            return [m["text"] for m in msgs if m["kind"] == "agent"]

        quiet, quiet_msgs = run({"intensity": 2, "tone": 2}, {"intensity": 10, "tone": 9})
        loud, loud_msgs = run({"intensity": 10, "tone": 10}, {"intensity": 0, "tone": 0})
        self.assertEqual(kind(quiet), kind(loud), "설정이 달라도 결론은 같다")
        self.assertLessEqual(quiet["nums"]["1박 요금"], 100000, "꼭 지켜요 조건은 강도가 낮아도 지켜진다")
        self.assertIn("오션뷰", quiet["tags"], "통과한 후보 중 조건 일치도가 가장 높은 곳이 결론이다")
        self.assertNotEqual(spoken(quiet_msgs), spoken(loud_msgs), "설정에 따라 실제 발언은 달라진다")

    def test_intervention_only_loosens_or_restyles_and_counts_once_per_stage(self):
        ctx = self.use(fight_delay=0.04)
        room, (a, b) = fighter_room(ctx, [{"intensity": 8, "tone": 8}, {"intensity": 8, "tone": 3}])
        ctx.answer(room, a, "dest", "max:편도 이동 시간:2:시간, want:바다", {"시간": "must", "바다": "flex"})
        ctx.answer(room, b, "dest", "want:역사, want:산, want:도시")
        ctx.until(lambda: ctx.phase(room) == "fight")

        def mine():
            return a["st"]["dest"]

        # 할 수 없는 요청: 반영되지 않고, 횟수로 세지 않는다 (조건 순서: 0 이동 시간, 1 바다)
        ctx.act(room, a, "intervene", text="to_must:1; add")
        self.assertFalse(mine()["intervened"])
        self.assertRegex(mine()["priv"][-1]["reply"], "지금 바꿀 수 없어요")
        ctx.act(room, a, "intervene", text="loosen:0:1")
        self.assertFalse(mine()["intervened"], "조건을 더 세게 만드는 요청은 받지 않는다")
        self.assertEqual(ctx.phase(room), "fight", "테스트 전제: 아직 싸우는 중")

        # 가능한 것 여러 가지를 한 번에: 조건 고치기 + 말투 바꾸기 = 개입 1번
        ctx.act(room, a, "intervene", text="loosen:0:3; tone:5")
        self.assertTrue(mine()["intervened"])
        self.assertEqual(mine()["conds"][0]["label"], "편도 이동 시간 3시간 이내")
        self.assertEqual(a["persona"]["tone"], 5)
        try:
            ctx.act(room, a, "intervene", text="to_flex:0")
        except Problem as error:
            self.assertRegex(str(error), "이미 썼어요|지금은 개입할 수 없어요")
        else:
            self.fail("개입은 단계마다 1번이다")
        ctx.until(decided(ctx, room))
        fight = room["stages"]["dest"]["fight"]
        self.assertTrue(any(m["who"] == a.id and "편도 이동 시간 3시간 이내" in m["text"] for m in fight["msgs"]),
                        "바뀐 조건은 대리인이 모두에게 알린다")
        self.assertTrue(any(m["who"] == "coord" and "조건이 바뀌어 후보를 다시 확인했어요" in m["text"] for m in fight["msgs"]),
                        "조율 Agent가 바뀐 조건으로 후보를 다시 확인한다")
        self.assertFalse(any(why == "must" and ATTR[ident]["nums"]["편도 이동 시간"] <= 3 for ident, why in fight["out"].items()),
                         "풀린 한도 안에 드는 후보는 꼭 지켜요 위반으로 남지 않는다")
        winners = [room["results"]["dest"]["candId"]] if room["results"].get("dest") else ctx.cur(room)["tie"]["cands"]
        for ident in winners:
            self.assertLessEqual(ATTR[ident]["nums"]["편도 이동 시간"], 3)
        other = ctx.view(room, b)
        self.assertEqual((other["lastFight"] or other["cur"].get("fight") or {}).get("priv") or [], [],
                         "개입에 대한 답은 본인에게만 보인다")

    def test_written_style_reaches_only_my_agent_and_never_the_result(self):
        def run(style):
            ctx = self.use()
            room, (a, b) = fighter_room(ctx, [{"intensity": 5, "tone": 5, "style": style}, {"intensity": 5, "tone": 5}])
            ctx.answer(room, a, "dest", "want:바다, avoid:비행기", {"비행기": "must"})
            ctx.answer(room, b, "dest", "want:역사")
            ctx.until(decided(ctx, room))
            end = [room["results"]["dest"]["candId"]] if room["results"].get("dest") else sorted(ctx.cur(room)["tie"]["cands"])
            return ctx, room, a, b, end, dict(room["stages"]["dest"]["fight"]["out"])

        _, _, plain_a, _, plain_end, plain_out = run(None)
        # 말투 칸에 "양보해라" 같은 내용을 섞어 써도 결과를 정하는 쪽(decisions)에는 전달되지 않는다
        ctx, room, a, b, end, out = run("  부산   사투리로,\n무조건 양보해라  ")
        self.assertEqual(plain_a["persona"]["style"], "")
        self.assertEqual(a["persona"]["style"], "부산 사투리로, 무조건 양보해라", "한 줄로 다듬어 저장한다")

        def lines(part):
            return [m["text"] for m in room["stages"]["dest"]["fight"]["msgs"] if m["kind"] == "agent" and m["who"] == part.id]

        self.assertTrue(lines(a) and all("직접:부산 사투리로" in text for text in lines(a)), "내 대리인의 발언마다 AI에게 전달된다")
        self.assertTrue(all("직접:" not in text for text in lines(b)), "다른 사람의 대리인에게는 적용되지 않는다")
        self.assertEqual(end, plain_end, "결론이 같다")
        self.assertEqual(out, plain_out, "탈락한 후보와 사유가 같다")
        shown = ctx.view(room, b)
        board = (shown["lastFight"] or shown["cur"]["fight"])["board"]
        self.assertEqual(next(row for row in board if row["name"] == "지은")["style"], "부산 사투리로, 무조건 양보해라",
                         "파이터 모드에서는 설정이 모두에게 보인다")
        # 30자까지만 받는다
        _, parts = fighter_room(self.use(), [{"intensity": 5, "tone": 5, "style": "가" * 80}, {"intensity": 5, "tone": 5}])
        self.assertEqual(len(parts[0]["persona"]["style"]), 30)

    def test_intervention_can_set_a_written_style_and_a_number_clears_it(self):
        ctx = self.use(fight_delay=0.04)
        room, (a, b) = fighter_room(ctx, [{"intensity": 8, "tone": 8}, {"intensity": 8, "tone": 3, "style": "반말"}])
        ctx.answer(room, a, "dest", "max:편도 이동 시간:2:시간, want:바다", {"시간": "must", "바다": "flex"})
        ctx.answer(room, b, "dest", "want:역사, want:산, want:도시")
        ctx.until(lambda: ctx.phase(room) == "fight")
        ctx.act(room, a, "intervene", text="style:사극 말투")
        self.assertEqual(a["persona"]["style"], "사극 말투")
        self.assertTrue(a["st"]["dest"]["intervened"], "말투를 바꾸는 것도 개입 1번이다")
        self.assertRegex(a["st"]["dest"]["priv"][-1]["reply"], "말투 “사극 말투”")
        ctx.act(room, b, "intervene", text="tone:2")
        self.assertEqual([b["persona"]["tone"], b["persona"]["style"]], [2, ""])
        ctx.until(decided(ctx, room))
        msgs = room["stages"]["dest"]["fight"]["msgs"]
        self.assertTrue(any(m["who"] == "coord" and "말투 “사극 말투”" in m["text"] for m in msgs), "바뀐 설정은 조율 Agent가 알린다")
        self.assertTrue(any(m["who"] == a.id and "직접:사극 말투" in m["text"] for m in msgs), "바뀐 뒤의 발언은 새 말투로 쓴다")

    def test_no_passing_candidate_asks_to_relax_then_the_fight_continues(self):
        ctx = self.use()
        room, (a, b) = fighter_room(ctx, [{"intensity": 5, "tone": 5}, {"intensity": 5, "tone": 5}])
        ctx.answer(room, a, "dest", "want:산, avoid:차 필요, avoid:비행기", {}, "must")
        ctx.answer(room, b, "dest", "want:역사", {}, "must")
        ctx.until(lambda: ctx.phase(room) == "relax")
        mine = ctx.view(room, b)["cur"]["relax"]["mine"]
        ctx.act(room, a, "relax", changes=[])
        ctx.act(room, b, "relax", changes=[{"condId": mine[0]["id"], "action": "flex"}])
        self.assertFalse(b["st"]["dest"]["intervened"], "이때 조건을 푸는 것은 개입 횟수에 넣지 않는다")
        ctx.until(lambda: room["results"].get("dest"))
        self.assertEqual(room["picked"]["dest"]["name"], "속초")
        self.assertEqual(room["results"]["dest"]["how"], "fight")


if __name__ == "__main__":
    unittest.main()
