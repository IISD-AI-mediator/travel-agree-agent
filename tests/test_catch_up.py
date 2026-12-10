"""시간차 참여: 늦게 들어온 참여자가 지금까지의 토론을 요약으로 따라잡는다 (다시 보기는 화면이 토론 기록으로 한다)."""

import json
import unittest

from fixtures import FlowCase
from travel_app.domain import Problem


class CatchUpTests(FlowCase, unittest.TestCase):
    def ready(self, **options):
        ctx = self.use(**options)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["max:편도 이동 시간:2:시간", "want:역사"], default="must")
        return ctx, room, a, b

    def test_recap_is_written_by_the_ai_and_shared(self):
        calls = []
        ctx, room, a, b = self.ready(calls=calls)
        ctx.review(room)
        debate = ctx.cur(room)["debate"]
        recap = ctx.act(room, b, "recap", stage="dest")
        self.assertEqual(calls.count("recapDebate"), 1, "요약은 AI가 쓴다")
        self.assertEqual(recap["upto"], debate["msgs"][-1]["id"], "마지막 말까지 요약한다")
        self.assertIn("승인 / 거부를 기다리고", recap["headline"])
        self.assertTrue(recap["flow"] and all(isinstance(scene, str) for scene in recap["flow"]))
        self.assertEqual([(s["id"], s["name"]) for s in recap["stances"]], [(a.id, "가"), (b.id, "나")])
        self.assertEqual(set(recap), {"upto", "headline", "flow", "stances", "open"})
        # 토론은 모두에게 보이는 기록이다: 같은 곳까지의 요약은 다시 만들지 않고 함께 쓴다
        self.assertEqual(ctx.act(room, a, "recap", stage="dest"), recap)
        self.assertEqual(calls.count("recapDebate"), 1)
        self.assertEqual(ctx.phase(room), "review", "요약은 진행을 건드리지 않는다")
        self.assertEqual(ctx.cur(room)["review"]["votes"], {})

    def test_recap_is_remade_when_the_debate_moves_on(self):
        calls = []
        ctx, room, a, b = self.ready(calls=calls)
        ctx.review(room)
        first = ctx.act(room, b, "recap", stage="dest")
        ctx.act(room, a, "intervene", text="set:0:3")
        ctx.review(room)
        second = ctx.act(room, b, "recap", stage="dest")
        self.assertEqual(calls.count("recapDebate"), 2)
        self.assertGreater(second["upto"], first["upto"])
        self.assertTrue(any("편도 이동 시간 3시간 이내" in scene for scene in second["flow"]), "조건을 바꾼 일도 요약에 넘긴다")

    def test_recap_reads_only_what_everyone_can_see(self):
        seen = []
        ctx, room, a, b = self.ready(edit=lambda task, payload, out: seen.append(payload) if task == "recapDebate" else None)
        ctx.review(room)
        ctx.act(room, a, "intervene", text="drop:7")  # 알아듣지 못한 말: 답은 a에게만 보인다
        self.assertTrue(ctx.view(room, a)["cur"]["debate"]["priv"])
        ctx.act(room, b, "recap", stage="dest")
        case = seen[0]
        sent = json.dumps(case, ensure_ascii=False)
        self.assertNotIn("drop:7", sent)
        self.assertNotIn("알아듣지 못했어요", sent, "끼어들기에 대한 답은 본인만 본다. 함께 보는 요약에는 넣지 않는다")
        self.assertEqual(case["status"], "voting")
        self.assertEqual([m["n"] for m in case["transcript"]], [m["id"] for m in ctx.cur(room)["debate"]["msgs"]])
        self.assertEqual(case["transcript"][0]["speaker"], "진행자")
        self.assertEqual(case["transcript"][-1]["speaker"], "심판")
        self.assertIn("가의 대리인", {m["speaker"] for m in case["transcript"]})
        self.assertEqual([(p["name"], [c["label"] for c in p["conditions"]]) for p in case["participants"]],
                         [("가", ["편도 이동 시간 2시간 이내"]), ("나", ["역사"])])

    def test_recap_shows_nicknames_not_ids(self):
        def leak(task, payload, out):
            if task == "recapDebate":
                out["headline"] = "p1 님이 물러섰고 p2는 그대로예요."

        ctx, room, a, b = self.ready(edit=leak)
        ctx.review(room)
        self.assertEqual(ctx.act(room, a, "recap", stage="dest")["headline"], "가 님이 물러섰고 나는 그대로예요.")

    def test_recap_needs_a_debate(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        for stage in ("dest", "stay", "nowhere", None, ["dest"]):
            with self.assertRaisesRegex(Problem, "아직 요약할 토론이 없어요"):
                ctx.act(room, a, "recap", stage=stage)

    def test_failed_recap_leaves_the_room_alone(self):
        ctx, room, a, b = self.ready(fail=lambda task, payload: task == "recapDebate")
        ctx.review(room)
        stamp = ctx.view(room, a)["stamp"]
        with self.assertRaises(Problem) as raised:
            ctx.act(room, b, "recap", stage="dest")
        self.assertEqual((raised.exception.status, raised.exception.code), (500, "server"))
        self.assertEqual(ctx.view(room, a)["stamp"], stamp)
        self.assertIsNone(ctx.cur(room)["error"], "요약에 실패해도 토론과 승인은 멈추지 않는다")
        self.assertEqual(ctx.phase(room), "review")

    def test_finished_debate_can_still_be_recapped(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        result = ctx.decide(room, (a, b), "dest", ["want:바다", "want:바다"])
        view = ctx.view(room, b)
        self.assertEqual((view["pending"], view["lastDebate"]["id"], view["lastDebate"]["stage"]), ("dest", "dest:1", "dest"))
        recap = ctx.act(room, b, "recap", stage="dest")
        self.assertIn(room["cands"][result["candId"]]["name"], recap["headline"])
        self.assertEqual(recap["open"], [])

    def test_recap_over_http(self):
        ctx, room, a, b = self.ready()
        ctx.review(room)
        client = ctx.app.test_client()
        joined = client.post(f"/api/rooms/{room.id}/join", json={"name": "나", "password": "1234"})
        late = {"X-Token": joined.get_json()["token"]}  # 마감한 뒤에도 같은 이름과 비밀번호로는 다시 들어올 수 있다
        answer = client.post(f"/api/rooms/{room.id}/act", json={"type": "recap", "stage": "dest"}, headers=late)
        body = answer.get_json()
        self.assertEqual((answer.status_code, body["ok"]), (200, True))
        self.assertEqual(body["data"]["upto"], body["view"]["cur"]["debate"]["msgs"][-1]["id"])
        self.assertEqual(body["data"]["stances"][1], {"id": b.id, "name": "나", "text": body["data"]["stances"][1]["text"]})
        early = client.post(f"/api/rooms/{room.id}/act", json={"type": "recap", "stage": "stay"}, headers=late)
        self.assertEqual((early.status_code, early.get_json()["error"]), (400, "no_debate"))

    def test_each_attempt_is_a_separate_debate(self):
        ctx, room, a, b = self.ready()
        ctx.review(room)
        self.assertEqual(ctx.view(room, a)["cur"]["debate"]["id"], "dest:1")
        ctx.act(room, a, "recap", stage="dest")
        for part in (a, b):
            ctx.vote(room, part, False)
        ctx.until(lambda: ctx.phase(room) == "collect")
        with self.assertRaisesRegex(Problem, "아직 요약할 토론이 없어요"):
            ctx.act(room, a, "recap", stage="dest")
        ctx.start(room, (a, b), "dest", ["max:편도 이동 시간:2:시간", "want:역사"], default="must")
        ctx.review(room)
        self.assertEqual(ctx.view(room, a)["cur"]["debate"]["id"], "dest:2", "다시 계획한 토론은 읽은 곳을 따로 센다")


class WatchTests(FlowCase, unittest.TestCase):
    """구경: 방에 들어오지 않은 사람도 토론을 보고 요약을 받는다."""

    def ready(self, **options):
        ctx = self.use(**options)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["max:편도 이동 시간:2:시간", "want:역사"], default="must")
        return ctx, room, a, b

    def test_anyone_with_the_room_code_can_watch_the_debate(self):
        ctx, room, a, b = self.ready()
        ctx.review(room)
        ctx.act(room, a, "intervene", text="drop:7")  # 답은 a에게만 보인다
        client = ctx.app.test_client()
        late = client.post(f"/api/rooms/{room.id}/join", json={"name": "다", "password": "1234"})
        self.assertEqual((late.status_code, late.get_json()["error"]), (403, "closed"), "마감한 뒤에는 새로 참여할 수 없다")
        answer = client.get(f"/api/rooms/{room.id.lower()}/watch")
        self.assertEqual(answer.status_code, 200, "그래도 열쇠 없이 구경은 할 수 있다")
        view = answer.get_json()
        self.assertEqual((view["showing"], view["people"], view["closed"], view["done"]), ("dest", 2, True, False))
        dest, stay, food = view["stages"]
        self.assertEqual((dest["phase"], dest["voted"], stay["phase"], food["phase"]), ("review", 0, None, None))
        seen = ctx.view(room, a)["cur"]["debate"]
        self.assertEqual([(m["id"], m["text"]) for m in dest["debate"]["msgs"]], [(m["id"], m["text"]) for m in seen["msgs"]],
                         "참여자가 보는 대화방과 같은 말이 보인다")
        self.assertEqual(dest["debate"]["id"], "dest:1")
        self.assertFalse(any(m["mine"] for m in dest["debate"]["msgs"]))
        self.assertEqual((dest["debate"]["priv"], dest["debate"]["canIntervene"], dest["debate"]["left"]), ([], False, 0))
        sent = json.dumps(view, ensure_ascii=False)
        for secret in ("drop:7", "알아듣지 못했어요", "sessions", "hash", "salt", '"research"', '"chat"', '"votes"'):
            self.assertNotIn(secret, sent, "본인만 보는 것과 입장 정보는 구경하는 사람에게 보내지 않는다")

    def test_watcher_gets_the_shared_recap_and_changes_nothing(self):
        calls = []
        ctx, room, a, b = self.ready(calls=calls)
        ctx.review(room)
        client = ctx.app.test_client()
        stamp = room["stamp"]
        answer = client.post(f"/api/rooms/{room.id}/watch/recap", json={"stage": "dest"})
        recap = answer.get_json()["data"]
        self.assertEqual((answer.status_code, calls.count("recapDebate")), (200, 1))
        self.assertEqual(ctx.act(room, a, "recap", stage="dest"), recap, "참여자와 같은 요약을 함께 쓴다")
        self.assertEqual(client.post(f"/api/rooms/{room.id}/watch/recap", json={"stage": "dest"}).get_json()["data"], recap)
        self.assertEqual(calls.count("recapDebate"), 1, "같은 곳까지의 요약은 누가 청해도 AI를 다시 부르지 않는다")
        self.assertEqual(room["stamp"], stamp + 1, "요약을 저장한 것 말고는 방이 바뀌지 않는다")
        self.assertEqual((ctx.phase(room), ctx.cur(room)["review"]["votes"]), ("review", {}))
        early = client.post(f"/api/rooms/{room.id}/watch/recap", json={"stage": "stay"})
        self.assertEqual((early.status_code, early.get_json()["error"]), (400, "no_debate"))
        # 구경하는 사람은 참여자의 행동을 할 수 없다
        denied = client.post(f"/api/rooms/{room.id}/act", json={"type": "intervene", "text": "set:0:3"})
        self.assertEqual((denied.status_code, denied.get_json()["error"]), (401, "auth"))

    def test_watcher_can_look_back_at_a_finished_item(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        result = ctx.decide(room, (a, b), "dest", ["want:바다", "want:바다"])
        ctx.until(lambda: room["stages"]["stay"]["questions"])
        client = ctx.app.test_client()
        view = client.get(f"/api/rooms/{room.id}/watch").get_json()
        dest, stay, food = view["stages"]
        self.assertEqual(view["showing"], "dest", "지금 항목에 토론이 아직 없으면 가장 최근에 토론한 항목을 보여 준다")
        self.assertEqual(dest["result"], {"total": 2, "picks": [{"name": room["cands"][result["candId"]]["name"], "approvals": 2}]})
        self.assertTrue(dest["debate"]["msgs"] and dest["debate"]["typing"] is None)
        self.assertEqual((stay["phase"], stay["submitted"], stay["hasDebate"], stay["debate"]), ("collect", 0, False, None))
        picked = client.get(f"/api/rooms/{room.id}/watch?stage=stay").get_json()
        self.assertEqual((picked["showing"], picked["stages"][0]["debate"]), ("stay", None), "대화 기록은 고른 항목 하나만 싣는다")
        self.assertEqual(client.get(f"/api/rooms/{room.id}/watch?stage=food").get_json()["showing"], "dest",
                         "아직 차례가 오지 않은 항목은 고를 수 없다")
        self.assertEqual(client.get("/api/rooms/ZZZZ/watch").status_code, 404)
        self.assertEqual(client.get(f"/w/{room.id}").status_code, 200)

    def test_watching_before_the_debate_starts(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        view = ctx.app.test_client().get(f"/api/rooms/{room.id}/watch").get_json()
        dest = view["stages"][0]
        self.assertEqual((view["showing"], view["closed"], dest["phase"], dest["submitted"], dest["debate"]),
                         ("dest", False, "collect", 0, None))


if __name__ == "__main__":
    unittest.main()
