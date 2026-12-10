"""AI가 하는 일: 질문지 · 대화 · 조건 정리 · 후보 조사 · 검증 · 토론 · 심판, 그리고 실패했을 때."""

import unittest

from fixtures import FlowCase
from travel_app.domain import Problem


class AgentFlowTests(FlowCase, unittest.TestCase):
    def test_every_step_goes_through_an_ai_agent(self):
        calls, place_calls, geo_calls = [], [], []
        ctx = self.use(calls=calls, place_calls=place_calls, geo_calls=geo_calls)
        room, (a, b) = ctx.setup(["가", "나"])
        self.assertEqual(calls, ["designQuestions"])
        self.assertEqual(len(ctx.view(room, a)["cur"]["questions"]), 3, "질문지는 질문 설계 Agent가 만든 것이다")

        # 대화형: 대리인 Agent가 답하고, 다 들으면 정리하자고 한다
        ctx.act(room, a, "method", stage="dest", method="chat")
        self.assertEqual(ctx.view(room, a)["cur"]["my"]["chat"][0]["role"], "agent")
        ctx.act(room, a, "chat", stage="dest", text="want:바다")
        ctx.act(room, a, "chat", stage="dest", text="max:편도 이동 시간:3:시간")
        self.assertTrue(ctx.view(room, a)["cur"]["my"]["chatDone"])
        ctx.act(room, a, "summarize", stage="dest")
        self.assertEqual([c["label"] for c in ctx.view(room, a)["cur"]["my"]["conds"]],
                         ["바다", "편도 이동 시간 3시간 이내"], "숫자 한도는 이름·값·단위로 조합된다")
        for cond in ctx.view(room, a)["cur"]["my"]["conds"]:
            ctx.act(room, a, "level", stage="dest", condId=cond["id"], level="flex")
        ctx.act(room, a, "submit", stage="dest")
        ctx.answer(room, b, "dest", "want:역사")
        ctx.act(room, a, "close")
        for part in (a, b):
            ctx.act(room, part, "persona", intensity=5, tone=5)
        self.assertTrue(ctx.review(room), "심판이 후보를 낼 때까지 간다")

        for task in ("chatReply", "extractConditions", "proposeDestinations", "verify", "debateTurn", "judge"):
            self.assertIn(task, calls)
        # 후보는 지도에서 확인한 실제 장소여야 한다. 여행지의 위치는 OpenStreetMap에 묻고, Google Places는 쓰지 않는다 (하루 한도를 아낀다)
        self.assertTrue(any(call["q"] == "서울" for call in geo_calls), "출발지 위치를 찾는다")
        self.assertGreaterEqual(len(geo_calls), 6, "제안된 여행지마다 위치를 확인한다")
        self.assertEqual(place_calls, [], "여행지 단계에서는 Google Places를 부르지 않는다")
        pool = room["stages"]["dest"]["pool"]
        self.assertTrue(all(cand["id"].startswith("osm:") and cand["source"] == "osm" for cand in pool))
        self.assertTrue(pool[0]["distanceKm"] > 0 and pool[0]["mapsUri"])
        # 대리인의 발언은 AI가 쓴 글이다
        msgs = room["stages"]["dest"]["debate"]["msgs"]
        verdict = next(index for index, m in enumerate(msgs) if m["kind"] == "judge")
        spoken = [m for m in msgs[:verdict] if m["kind"] == "agent"]
        self.assertEqual({m["who"] for m in spoken}, {a.id, b.id}, "심판 전에 참여자 전원의 대리인이 말한다")
        for word in ("강도", "말투", "꼭 지켜요", "양보 가능해요", "조건", "("):
            self.assertFalse(any(word in m["text"] for m in spoken), "설정 이름이나 꼬리표를 대화에 넣지 않는다")

    def test_choosing_chat_twice_opens_one_greeting_without_an_error(self):
        """대화형을 두 번 누르면(첫마디를 기다리는 사이 또 누름) 요청이 겹친다. 첫마디는 하나만 남고 오류가 나지 않는다"""
        nested = []

        def press_again(task, payload, out):
            if task == "chatReply" and not nested:
                nested.append(True)
                ctx.act(room, a, "method", stage="dest", method="chat")  # 첫 요청이 AI를 기다리는 사이 들어온 둘째 요청

        ctx = self.use(edit=press_again)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.act(room, a, "method", stage="dest", method="chat")
        my = ctx.view(room, a)["cur"]["my"]
        self.assertTrue(nested, "둘째 요청이 실제로 겹쳤다")
        self.assertEqual([m["role"] for m in my["chat"]], ["agent"], "첫마디는 하나만 남는다")
        self.assertEqual(my["method"], "chat")
        # 대화 중에 답변이 바뀐 경우는 여전히 거절한다 (말을 보낸 사이 다른 말이 먼저 저장됨)
        nested.clear()

        def talk_again(task, payload, out):
            if task == "chatReply" and not nested:
                nested.append(True)
                ctx.act(room, a, "chat", stage="dest", text="want:산")

        ctx.model.edit = talk_again
        with self.assertRaisesRegex(Problem, "답변이 바뀌었어요"):
            ctx.act(room, a, "chat", stage="dest", text="want:바다")

    def test_failed_ai_call_stops_and_retry_continues(self):
        broken = ["designQuestions"]
        ctx = self.use(fail=lambda task, payload: task == broken[0])
        room, host_key = ctx.open({"title": "여행"})
        a, b = (ctx.join(room, {"name": name, "password": "1234", "hostKey": None if index else host_key})
                for index, name in enumerate("가나"))
        ctx.until(lambda: room["stages"]["dest"]["error"])
        self.assertEqual(ctx.view(room, a)["cur"]["error"]["step"], "questions")
        with self.assertRaisesRegex(Problem, "질문을 준비"):
            ctx.act(room, a, "method", stage="dest", method="quick")
        broken[0] = None
        ctx.act(room, a, "retry")
        ctx.until(lambda: room["stages"]["dest"]["questions"])

        # 대화 중 실패: 보낸 말을 되돌려 다시 보낼 수 있게 한다
        ctx.act(room, a, "method", stage="dest", method="chat")
        broken[0] = "chatReply"
        with self.assertRaisesRegex(Problem, "가짜 AI 오류"):
            ctx.act(room, a, "chat", stage="dest", text="want:바다")
        self.assertEqual([m for m in ctx.view(room, a)["cur"]["my"]["chat"] if m["role"] == "user"], [])
        broken[0] = None
        ctx.act(room, a, "chat", stage="dest", text="want:바다")
        ctx.act(room, a, "summarize", stage="dest")
        for cond in ctx.view(room, a)["cur"]["my"]["conds"]:
            ctx.act(room, a, "level", stage="dest", condId=cond["id"], level="flex")
        ctx.act(room, a, "submit", stage="dest")
        ctx.answer(room, b, "dest", "want:산")
        ctx.act(room, a, "close")

        # 검증 실패 → 다시 시도 → 토론 중 발언 실패 → 다시 시도 → 심판 실패 → 다시 시도
        broken[0] = "verify"
        for part in (a, b):
            ctx.act(room, part, "persona", intensity=5, tone=5)
        ctx.until(lambda: room["stages"]["dest"]["error"])
        self.assertEqual(room["stages"]["dest"]["error"]["step"], "search")
        self.assertEqual(ctx.phase(room), "research")
        broken[0] = "debateTurn"
        ctx.act(room, a, "retry")
        ctx.until(lambda: (room["stages"]["dest"]["error"] or {}).get("step") == "debate")
        self.assertEqual(ctx.phase(room), "debate")
        self.assertEqual([m for m in room["stages"]["dest"]["debate"]["msgs"] if m["kind"] == "agent"], [],
                         "규칙 기반 문장으로 대신하지 않는다")
        broken[0] = "judge"
        ctx.act(room, b, "retry")
        ctx.until(lambda: (room["stages"]["dest"]["error"] or {}).get("step") == "judge")
        self.assertEqual(ctx.phase(room), "judge")
        self.assertIsNone(room["stages"]["dest"]["review"], "심판이 실패하면 후보를 대신 골라 주지 않는다")
        broken[0] = None
        ctx.act(room, a, "retry")
        self.assertTrue(ctx.review(room))
        self.assertIsNone(room["stages"]["dest"]["error"])


if __name__ == "__main__":
    unittest.main()
