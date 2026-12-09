"""방 저장과 복구: 프로세스가 다시 시작돼도 저장된 단계부터 이어 가고, 한 번에 한 실행만 방을 맡는다."""

import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fixtures import Context, FlowCase
from travel_app.domain import Problem
from travel_app.store import Store, step_of

TWO = ["가", "나"]


class RoomRecoveryTests(FlowCase, unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.database = str(Path(self.folder) / "rooms.sqlite")

    def test_a_restarted_process_continues_the_debate_from_the_saved_step(self):
        first = self.use(database=self.database, fight_delay=0.15)
        room, (a, b) = first.setup(TWO)
        first.start(room, (a, b), "dest", ["want:바다, avoid:비행기", "want:역사"], {"비행기": "must"})
        first.until(lambda: len((first.cur(room)["debate"] or {}).get("msgs") or []) >= 2)
        first.close()  # 서버가 내려간다
        before = first.cur(room)
        self.assertEqual(before["phase"], "debate", "테스트 전제: 토론하는 중에 내려갔다")
        self.assertIsNone(before["review"])
        time.sleep(0.4)
        self.assertEqual(len(first.cur(room)["debate"]["msgs"]), len(before["debate"]["msgs"]), "내려간 동안에는 진행하지 않는다")

        second = self.use(database=self.database)  # 같은 DB로 다시 켠다
        again = second.room(room.id)
        self.assertTrue(second.review(again), "저장된 노드부터 이어서 심판의 후보까지 간다")
        said = second.cur(again)["debate"]["msgs"]
        self.assertGreater(len(said), len(before["debate"]["msgs"]))
        self.assertEqual([m["id"] for m in said], list(range(1, len(said) + 1)), "발언은 빠지거나 겹치지 않고 이어진다")
        self.assertEqual(said[:len(before["debate"]["msgs"])], before["debate"]["msgs"])
        self.assertEqual(second.cur(again)["pool"], before["pool"], "조사는 다시 하지 않는다")
        # 입장할 때 받은 열쇠도 그대로 쓸 수 있다
        token = second.store.join(room.id, {"name": "가", "password": "1234"})
        self.assertEqual(token["id"], a.id)

    def test_a_claimed_step_is_not_run_twice_and_resumes_after_the_lease_expires(self):
        ctx = self.use(database=self.database, config={"START_WORKER": False})
        room, _ = ctx.open({"title": "여행"})
        self.assertEqual(step_of(room.load()), "planner")
        self.assertEqual(ctx.store.due(), [room.id])
        claimed = ctx.store.claim(room.id, "planner")
        self.assertTrue(claimed["lease"])
        self.assertIsNone(ctx.store.claim(room.id, "planner"), "임대 중인 방은 다시 맡지 않는다")
        self.assertEqual(ctx.store.due(), [])
        self.assertIsNone(ctx.store.claim(room.id, "research"))

        # 맡은 실행이 응답 없이 사라져도, 임대가 만료되면 다른 실행이 같은 단계를 이어받는다
        brief = Store(self.database, lease_seconds=0.05)
        other, _ = ctx.open({"title": "여행 2"})
        with patch("travel_app.store.time.time", return_value=time.time()) as clock:
            lost = brief.claim(other.id, "planner")
            clock.return_value = lost["lease"]["until"] + 0.001
            self.assertEqual(brief.due(), [other.id])
            taken = brief.claim(other.id, "planner")
            self.assertTrue(taken and taken["lease"]["id"] != lost["lease"]["id"])
            self.assertFalse(brief.complete(lost, lambda state: state.update(title="늦은 결과")),
                             "만료된 임대의 결과는 버린다")
            self.assertTrue(brief.complete(taken, lambda state: state["stages"]["dest"].update(questions=[{"key": "q1"}])))
        saved = other.load()
        self.assertEqual((saved["title"], saved["revision"], saved["lease"], step_of(saved)), ("여행 2", 1, None, None))

    def test_a_step_changed_by_people_drops_the_stale_result_and_frees_the_room(self):
        ctx = self.use(database=self.database, config={"START_WORKER": False})
        room, _ = ctx.open({"title": "여행"})
        claimed = ctx.store.claim(room.id, "planner")
        # 계산하는 사이 사람의 입력으로 할 일이 바뀌었다 (여기서는 오류 표시로 흉내 낸다)
        ctx.store.update(room.id, lambda state: state["stages"]["dest"].update(error={"step": "questions", "message": "x"}))
        self.assertFalse(ctx.store.complete(claimed, lambda state: state["stages"]["dest"].update(questions=[{"key": "q1"}])))
        saved = room.load()
        self.assertEqual((saved["stages"]["dest"]["questions"], saved["lease"], saved["revision"]), (None, None, 0))

    def test_last_two_submissions_at_once_start_the_research_exactly_once(self):
        ctx = self.use(database=self.database, config={"START_WORKER": False})
        room, host_key = ctx.open({"title": "여행"})
        a, b = (ctx.join(room, {"name": name, "password": "1234", "hostKey": None if index else host_key})
                for index, name in enumerate("가나"))
        ctx.app.extensions["travel_runner"].advance(room.id)  # 질문지
        ctx.act(room, a, "close")
        key = ctx.view(room, a)["cur"]["questions"][0]["key"]
        for part in (a, b):
            ctx.act(room, part, "persona", intensity=5, tone=5)
            ctx.act(room, part, "method", stage="dest", method="quick")
            ctx.act(room, part, "answer", stage="dest", key=key, none=True)
            ctx.act(room, part, "summarize", stage="dest")
        self.assertIsNone(step_of(room.load()), "모두 보낼 때까지는 사람의 입력을 기다린다")
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda part: ctx.act(room, part, "submit", stage="dest"), (a, b)))
        saved = room.load()
        stage = saved["stages"]["dest"]
        self.assertEqual((stage["phase"], stage["research"], stage["debate"]), ("research", {"status": "run"}, None))
        self.assertEqual([part["st"]["dest"]["research"] for part in saved["parts"]],
                         [{"status": "run", "log": [], "cands": []}] * 2)
        self.assertEqual((step_of(saved), saved["revision"], saved["lease"]), ("research", 1, None),
                         "조사는 아직 아무도 맡지 않았고, 한 번만 예약됐다")
        with self.assertRaisesRegex(Problem, "이미 조건을 보냈어요"):
            ctx.act(room, a, "submit", stage="dest")

    def test_stale_rooms_are_removed_and_the_room_limit_is_enforced(self):
        ctx = self.use(database=self.database, config={"START_WORKER": False, "ROOM_LIMIT": 2, "ROOM_DAYS": 1})
        old, _ = ctx.open({"title": "오래된 방"})
        kept, _ = ctx.open({"title": "쓰는 방"})
        with self.assertRaisesRegex(Problem, "방을 더 만들 수 없어요"):
            ctx.open({"title": "세 번째"})
        with ctx.store.transaction() as db:
            ctx.store.execute(db, "UPDATE trip_rooms SET touched=? WHERE id=?", (time.time() - 2 * 86400, old.id))
        ctx.open({"title": "새 방"})
        with self.assertRaisesRegex(Problem, "방을 찾을 수 없어요"):
            old.load()
        self.assertEqual(kept["title"], "쓰는 방")


class ContextIsolationTests(unittest.TestCase):
    def test_each_context_keeps_its_rooms_in_its_own_database(self):
        one, two = Context(config={"START_WORKER": False}), Context(config={"START_WORKER": False})
        try:
            room, _ = one.open({"title": "여행"})
            with self.assertRaises(Problem):
                two.store.read(room.id)
        finally:
            one.close()
            two.close()


if __name__ == "__main__":
    unittest.main()
