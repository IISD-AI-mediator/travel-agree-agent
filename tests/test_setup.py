"""준비: 키 확인과 입장 · 마감."""

import json
import unittest

from fixtures import FlowCase
from travel_app.domain import Problem
from travel_app.hotels import Hotels
from travel_app.models import build_model
from travel_app.places import Places


class SetupTests(FlowCase, unittest.TestCase):
    def test_no_room_without_keys_and_no_rule_based_fallback(self):
        ctx = self.use(model=build_model({}), places=Places(""), hotels=Hotels(""))
        self.assertFalse(ctx.actions.setup_status()["ready"])
        with self.assertRaisesRegex(Problem, "AI 키가 없어요"):
            ctx.actions.create_room({"title": "여행"})
        ctx = self.use(places=Places(""))
        with self.assertRaisesRegex(Problem, "ANTHROPIC_API_KEY"):
            ctx.actions.create_room({"title": "여행"})

    def test_provider_choice_follows_keys_and_ai_provider(self):
        keys = {"ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k", "GEMINI_API_KEY": "k"}
        self.assertEqual(build_model(keys).provider, "claude")
        self.assertEqual(build_model(keys).model, "claude-opus-5-5")
        self.assertEqual(build_model({**keys, "AI_PROVIDER": "Gemini"}).provider, "gemini")
        self.assertFalse(build_model({"GEMINI_API_KEY": "k", "AI_PROVIDER": "claude"}).status()["ready"])
        self.assertIn("AI_PROVIDER=claude인데 ANTHROPIC_API_KEY가 비어 있어요",
                      build_model({"AI_PROVIDER": "claude"}).status()["text"])

    def test_only_the_host_closes_entry_and_a_closed_room_takes_no_newcomers(self):
        ctx = self.use()
        room, parts = ctx.setup(["가", "나", "다"])
        self.assertFalse(ctx.view(room, parts[0])["room"]["closed"])
        with self.assertRaisesRegex(Problem, "방을 만든 사람"):
            ctx.act(room, parts[1], "close")
        ctx.act(room, parts[0], "close")
        self.assertTrue(room["closed"])
        view = ctx.view(room, parts[1])
        self.assertTrue(view["room"]["closed"])
        # 흐름은 하나뿐이다: 모드를 고르거나 알리는 값은 방에도 화면에도 없다
        self.assertNotIn("mode", room.load())
        self.assertNotIn("mode", view["room"])
        self.assertNotIn("wantFighter", json.dumps(view, ensure_ascii=False))
        self.assertEqual(ctx.phase(room), "collect", "마감만으로는 조사를 시작하지 않는다 (조건과 대리인 설정을 기다린다)")

        with self.assertRaisesRegex(Problem, "마감"):
            ctx.join(room, {"name": "늦은사람", "password": "1234"})
        with self.assertRaisesRegex(Problem, "비밀번호"):
            ctx.join(room, {"name": "가", "password": "0000"})
        # 이전 화면이 보내던 값(wantFighter)이 섞여 와도 무시하고 같은 자리로 돌아온다
        again = ctx.join(room, {"name": "가", "password": "1234", "wantFighter": True})
        self.assertEqual(again.id, parts[0].id)
        self.assertNotIn("wantFighter", again.load())

    def test_one_person_cannot_close_the_room(self):
        ctx = self.use()
        room, host_key = ctx.open({"title": "여행"})
        host = ctx.join(room, {"name": "가", "password": "1234", "hostKey": host_key})
        with self.assertRaisesRegex(Problem, "두 명 이상"):
            ctx.act(room, host, "close")
        self.assertFalse(room["closed"])


if __name__ == "__main__":
    unittest.main()
