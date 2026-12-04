"""준비: 키 확인과 모드 결정."""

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

    def test_normal_mode_unless_everyone_wants_fighter(self):
        ctx = self.use()
        room, parts = ctx.setup([{"name": "가", "fighter": True}, {"name": "나", "fighter": False},
                                 {"name": "다", "fighter": True}])
        self.assertIsNone(ctx.view(room, parts[0])["room"]["mode"], "마감 전에는 모드를 알 수 없다")
        with self.assertRaisesRegex(Problem, "방을 만든 사람"):
            ctx.act(room, parts[1], "close")
        ctx.act(room, parts[0], "close")
        self.assertEqual(room["mode"], "normal")
        shown = json.dumps(ctx.view(room, parts[0])["room"], ensure_ascii=False)
        self.assertNotIn("wantFighter", shown, "누가 원하지 않았는지는 전달되지 않는다")

        room, parts = ctx.setup([{"name": "가", "fighter": True}, {"name": "나", "fighter": True}])
        ctx.act(room, parts[0], "close")
        self.assertEqual(room["mode"], "fighter")
        with self.assertRaisesRegex(Problem, "마감"):
            ctx.join(room, {"name": "늦은사람", "password": "1234", "wantFighter": True})
        with self.assertRaisesRegex(Problem, "비밀번호"):
            ctx.join(room, {"name": "가", "password": "0000", "wantFighter": True})
        self.assertEqual(ctx.join(room, {"name": "가", "password": "1234"}).id, parts[0].id)


if __name__ == "__main__":
    unittest.main()
