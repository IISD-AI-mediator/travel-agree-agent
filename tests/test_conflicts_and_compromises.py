"""개인 입력의 모순 수정과 그룹 절충 후보를 실제 방 흐름에서 검증한다."""

import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fixtures import ATTR, DESTS, FakeModel, FlowCase, _raw, places_fetch
from travel_app.domain import Problem
from travel_app.places import Places, PlacesError

TWO = [{"name": "가", "fighter": False}, {"name": "나", "fighter": False}]
PRIVATE_REASON = "바다를 원한다는 답과 피한다는 답이 함께 있어요."


def conflict(answers, chat=()):
    return {"answer_indexes": answers, "chat_indexes": list(chat), "reason": PRIVATE_REASON,
            "question": "바다는 원하세요, 피하고 싶으세요?"}


class InputConflictTests(FlowCase, unittest.TestCase):
    def test_quick_correction_is_private_preserves_answers_and_requires_recheck(self):
        def edit(task, payload, out):
            if task == "extractConditions":
                texts = [answer["a"] for answer in payload["recap"]]
                if "바다" in texts and "avoid:바다" in texts:
                    out["conflicts"] = [conflict([texts.index("바다"), texts.index("avoid:바다")])]

        ctx = self.use(edit=edit)
        room, (a, b) = ctx.setup(TWO)
        q_want, q_trip, q_avoid = [q["key"] for q in ctx.view(room, a)["cur"]["questions"]]
        for key, values in [(q_want, ["바다", "산·자연"]), (q_trip, ["3시간"]), (q_avoid, ["비행기"])]:
            ctx.act(room, a, "answer", stage="dest", key=key, values=values)
        ctx.act(room, a, "answer", stage="dest", key=q_avoid, custom="avoid:바다")
        ctx.act(room, a, "summarize", stage="dest")
        before = ctx.view(room, a)["cur"]["my"]
        issue = before["inputConflict"]
        self.assertEqual(set(issue["questionKeys"]), {q_want, q_avoid})
        self.assertEqual(issue["reason"], PRIVATE_REASON)
        self.assertFalse(issue["canChat"])
        self.assertFalse(before["drafted"])
        self.assertNotIn(PRIVATE_REASON, json.dumps(ctx.view(room, b), ensure_ascii=False))

        with self.assertRaises(Problem):
            ctx.act(room, a, "submit", stage="dest")
        with self.assertRaises(Problem):
            ctx.act(room, a, "resolveInput", stage="dest", conflictId="stale", key=q_avoid, none=True)
        with self.assertRaises(Problem):
            ctx.act(room, a, "resolveInput", stage="dest", conflictId=issue["id"], key=q_trip, none=True)
        ctx.act(room, a, "resolveInput", stage="dest", conflictId=issue["id"], key=q_avoid, values=["비행기"])
        pending = ctx.view(room, a)["cur"]["my"]
        self.assertTrue(pending["inputConflict"]["pending"])
        self.assertEqual(pending["answers"][q_want], before["answers"][q_want])
        self.assertEqual(pending["answers"][q_trip], before["answers"][q_trip])
        self.assertEqual(pending["answers"][q_avoid], {"values": ["비행기"], "customs": []})
        with self.assertRaises(Problem):
            ctx.act(room, a, "submit", stage="dest")

        ctx.act(room, a, "summarize", stage="dest")
        reviewed = ctx.view(room, a)["cur"]["my"]
        self.assertTrue(reviewed["drafted"])
        self.assertIsNone(reviewed["inputConflict"])
        self.assertEqual({item["label"] for item in reviewed["conds"]},
                         {"바다", "산", "편도 이동 시간 3시간 이내", "비행기 제외"})
        for cond in reviewed["conds"]:
            ctx.act(room, a, "level", stage="dest", condId=cond["id"], level="must")
        ctx.act(room, a, "submit", stage="dest")
        self.assertTrue(ctx.view(room, a)["cur"]["my"]["submitted"])

    def test_mixed_correction_preserves_unrelated_part_of_same_written_answer(self):
        def edit(task, payload, out):
            if task != "extractConditions":
                return
            if any(msg.get("clarification") for msg in payload["chat"]):
                out["superseded_answers"] = [0]
                out["conditions"] = [cond for cond in out["conditions"] if cond["label"] != "바다"]
            else:
                user_index = next(i for i, msg in enumerate(payload["chat"]) if msg["role"] == "user")
                out["conflicts"] = [conflict([0], [user_index])]

        ctx = self.use(edit=edit)
        room, (a, _) = ctx.setup(TWO)
        key = ctx.view(room, a)["cur"]["questions"][0]["key"]
        ctx.act(room, a, "answer", stage="dest", key=key, custom="want:바다, want:휴양")
        ctx.act(room, a, "method", stage="dest", method="chat")
        ctx.act(room, a, "chat", stage="dest", text="avoid:바다")
        ctx.act(room, a, "summarize", stage="dest")
        issue = ctx.view(room, a)["cur"]["my"]["inputConflict"]
        self.assertTrue(issue["canChat"])
        self.assertEqual(issue["questionKeys"], [key])
        ctx.act(room, a, "resolveInput", stage="dest", conflictId=issue["id"], text="avoid:바다")
        ctx.act(room, a, "summarize", stage="dest")
        mine = ctx.view(room, a)["cur"]["my"]
        self.assertIsNone(mine["inputConflict"])
        self.assertEqual({cond["label"] for cond in mine["conds"]}, {"휴양", "바다 제외"})

    def test_failed_inflight_chat_does_not_enter_concurrent_draft(self):
        started, release = threading.Event(), threading.Event()
        fail_chat = True

        def fail(task, payload):
            if task == "chatReply" and fail_chat and any(m["text"] == "want:바다" for m in payload["chat"]):
                started.set()
                if not release.wait(5):
                    raise AssertionError("waiting for concurrent summarize")
                return True
            return False

        ctx = self.use(fail=fail)
        room, (a, _) = ctx.setup(TWO)
        ctx.act(room, a, "method", stage="dest", method="chat")
        with ThreadPoolExecutor(max_workers=1) as pool:
            sent = pool.submit(ctx.act, room, a, "chat", stage="dest", text="want:바다")
            try:
                self.assertTrue(started.wait(5))
                ctx.act(room, a, "summarize", stage="dest")
                mine = ctx.view(room, a)["cur"]["my"]
                self.assertTrue(mine["drafted"])
                self.assertEqual(mine["conds"], [])
                self.assertFalse(any(m["role"] == "user" for m in mine["chat"]))
            finally:
                release.set()
            with self.assertRaises(Problem):
                sent.result(5)
        self.assertEqual(ctx.view(room, a)["cur"]["my"]["conds"], [])

        fail_chat = False
        ctx.act(room, a, "chat", stage="dest", text="want:바다")
        self.assertFalse(ctx.view(room, a)["cur"]["my"]["drafted"])
        with self.assertRaises(Problem):
            ctx.act(room, a, "submit", stage="dest")
        ctx.act(room, a, "summarize", stage="dest")
        self.assertEqual([cond["label"] for cond in ctx.view(room, a)["cur"]["my"]["conds"]], ["바다"])


class ObservedJudge(FakeModel):
    def __init__(self, edit):
        super().__init__(edit=edit)
        self.stay_judge_prompt = None

    def generate(self, task, *, payload=None, **kwargs):
        if task == "judge" and payload["stage"] == "stay":
            self.stay_judge_prompt = kwargs["system"]
        return super().generate(task, payload=payload, **kwargs)


class CompromiseTests(FlowCase, unittest.TestCase):
    def stay_with_compromise(self, outcome):
        attempts, rounds = [], []
        extra_id, distant_id = "s-compromise-grounded", "s-compromise-distant"
        normal_fetch = places_fetch()

        def fetch(body, mask=None):
            query = body["textQuery"]
            if "절충 숙소" not in query:
                return normal_fetch(body, mask)
            attempts.append(query)
            if outcome == "unavailable":
                raise PlacesError("테스트용 장소 검색 실패")
            if outcome == "empty":
                return []
            region = next(dest for dest in DESTS if query.startswith(dest["name"]))
            extra = {"id": extra_id, "name": "확인된 절충 숙소", "dest": region["name"]}
            distant = {"id": distant_id, "name": "멀리 떨어진 숙소", "dest": "다른 지역"}
            return [_raw(extra, region["lat"] + .01, region["lng"] + .01), _raw(distant, 20, 100)]

        def edit(task, case, out):
            if task != "judge" or case["stage"] != "stay":
                return
            rounds.append(case)
            if case["mode"] == "normal":
                out.update(action="fight", candidate_ids=[], rationale="가격 기준이 달라 절충 대안을 논의합니다.")
            elif case["compromise_search"] is None:
                out.update(action="search_compromise", candidate_ids=[], searches=[{"name": "", "query": "절충 숙소 10만원"}],
                           rationale="두 가격 기준 사이에 가까운 숙소를 찾겠습니다.")
            elif case["compromise_search"] == "found":
                out["candidate_ids"] = [extra_id, *[i for i in case["ranked_ids"] if i != extra_id]][:case["max_recommendations"]]
                checks = next(c["checks"] for c in case["candidates"] if c["id"] == extra_id)
                out["evidence"] = [{"candidate": extra_id, "condition": check["key"]} for check in checks]
                out["rationale"] = "확인한 10만 원 숙소를 두 가격 기준 사이의 절충안으로 추천합니다."

        ctx = self.use(model=ObservedJudge(edit), places=Places(fetch=fetch))
        room, parts = ctx.setup(TWO)
        ctx.act(room, parts[0], "close")
        for part in parts:
            ctx.answer(room, part, "dest", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        dest_id = ctx.cur(room)["pick"]["cands"][0]
        for part in parts:
            ctx.act(room, part, "picks", ids=[dest_id])
        for part in parts:
            ctx.act(room, part, "ack", stage="dest")
        with patch.dict(ATTR, {extra_id: {"nums": {"1박 요금": 100000}, "tags": []}}):
            ctx.answer(room, parts[0], "stay", "max:1박 요금:80000:원", default="must")
            ctx.answer(room, parts[1], "stay", "min:1박 요금:120000:원")
            ctx.until(lambda: room["results"].get("stay") or ctx.cur(room)["error"])
        self.assertTrue(room["results"].get("stay"), ctx.cur(room)["error"])
        self.assertEqual([case["mode"] for case in rounds], ["normal", "fighter", "fighter"])
        self.assertEqual(rounds[-1]["compromise_search"], outcome)
        self.assertIn("search_compromise", rounds[1]["allowed_actions"])
        self.assertNotIn("search_compromise", rounds[-1]["allowed_actions"])
        dest_name = room["picked"]["dest"]["name"]
        self.assertEqual(attempts, [f"{dest_name} 절충 숙소 10만원"])
        self.assertIn("절충", ctx.model.stay_judge_prompt)
        self.assertIn("search_compromise", ctx.model.stay_judge_prompt)
        original = {cand["id"] for cand in rounds[1]["candidates"]}
        pool = {cand["id"] for cand in room["stages"]["stay"]["pool"]}
        result = ctx.view(room, parts[0])["results"]["stay"]
        if outcome == "found":
            self.assertEqual(pool, original | {extra_id})
            self.assertNotIn(distant_id, pool)
            self.assertEqual(result["recommendations"][0]["cand"]["id"], extra_id)
            candidate = next(c for c in rounds[-1]["candidates"] if c["id"] == extra_id)
            self.assertEqual({(check["status"], check["value"]) for check in candidate["checks"]}, {("violate", 100000)})
            unknown_candidate = next(c for c in rounds[-1]["candidates"] if "비밀리조트" in c["name"])
            self.assertTrue(all(check["status"] == "unknown" for check in unknown_candidate["checks"]))
        else:
            self.assertEqual(pool, original)
            self.assertIn(result["recommendations"][0]["cand"]["id"], original)

    def test_new_scoped_stay_is_verified_and_ranked_over_original_candidates(self):
        self.stay_with_compromise("found")

    def test_empty_compromise_search_continues_with_original_candidates(self):
        self.stay_with_compromise("empty")

    def test_failed_compromise_search_continues_with_original_candidates(self):
        self.stay_with_compromise("unavailable")
