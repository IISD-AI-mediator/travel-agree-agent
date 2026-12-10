"""음식점은 방장이 방을 만들 때 몇 곳을 정할지 고른다 (1~3곳). 심판은 그보다 2곳 많은 후보를 낸다."""

import unittest

from fixtures import FlowCase
from travel_app import decisions
from travel_app.domain import Problem
from travel_app.store import MAX_RETRIES
from travel_app.view import public_view, summary_view


class FoodCountTests(FlowCase, unittest.TestCase):
    def to_food(self, ctx, people, food_count):
        """여행지와 숙소를 정하고 음식점 단계 앞에 선다"""
        room, parts = ctx.setup(people, food_count=food_count)
        ctx.decide(room, parts, "dest", ["want:바다", *[""] * (len(parts) - 1)])
        ctx.decide(room, parts, "stay", ["want:조식", *[""] * (len(parts) - 1)])
        return room, parts

    def test_host_sets_how_many_restaurants_when_creating_the_room(self):
        ctx = self.use()
        room, _ = ctx.open({"title": "여행"})
        self.assertEqual(room["foodCount"], 1, "정하지 않으면 한 곳이다")
        self.assertEqual(public_view(room.load())["foodCount"], 1)
        room, _ = ctx.open({"title": "여행", "foodCount": 3})
        self.assertEqual(public_view(room.load())["foodCount"], 3)
        for bad in (0, 4, 1.5, "여러 곳", ""):
            with self.assertRaises(Problem, msg=f"{bad!r}: 1곳부터 3곳까지만 받는다") as raised:
                ctx.open({"title": "여행", "foodCount": bad})
            self.assertEqual(raised.exception.code, "bad_food_count")

    def test_counting_picks_as_many_as_asked(self):
        votes = {"a": {"x": True, "y": True, "z": False, "w": True},
                 "b": {"x": True, "y": True, "z": False, "w": False},
                 "c": {"x": False, "y": True, "z": True, "w": True}}
        counted = decisions.tally(votes, ["x", "y", "z", "w"], 3, 2)
        self.assertEqual(counted["passed"], ["x", "y", "w"])
        self.assertEqual(counted["winners"], ["y", "x"], "승인이 많은 순서, 같으면 심판의 순위가 앞선 곳")
        self.assertEqual(decisions.tally(votes, ["x", "y", "z", "w"], 3)["winners"], ["y"])
        self.assertEqual(decisions.tally(votes, ["x", "y", "z", "w"], 3, 3)["winners"], ["y", "x", "w"])

    def test_only_food_gets_more_candidates(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"], food_count=3)
        ctx.start(room, (a, b), "dest", ["want:바다", "want:바다"])
        self.assertEqual(len(ctx.review(room)["cands"]), 3, "여행지는 한 곳을 정하므로 후보는 3곳이다")
        self.assertEqual(ctx.view(room, a)["cur"]["pickCount"], 1)
        self.assertEqual(ctx.view(room, a)["room"]["foodCount"], 3)

    def test_two_restaurants_are_picked_from_four_candidates(self):
        cases, turns = [], []
        ctx = self.use(edit=lambda task, payload, out: (cases.append(payload) if task == "judge"
                                                        else turns.append(payload) if task == "debateTurn" else None))
        room, (a, b) = self.to_food(ctx, ["가", "나"], 2)
        ctx.start(room, (a, b), "food", ["want:한식", "want:고기"])
        review = ctx.review(room)
        stage = ctx.cur(room)
        self.assertEqual(len(review["cands"]), 4, "후보는 정할 곳 + 2곳이다")
        case = cases[-1]
        self.assertEqual((case["places_to_pick"], case["max_recommendations"]), (2, 4))
        self.assertTrue(all(turn["places_to_pick"] == 2 for turn in turns if turn["stage"] == "food"))
        self.assertIn("음식점 2곳을 정할게요", stage["debate"]["msgs"][0]["text"])

        # 토론은 예전처럼 한 곳을 두고 한다: 모두 같은 곳을 밀어야 합의이고, 나머지 자리는 심판이 채운다
        picks = stage["debate"]["picks"]
        self.assertEqual(picks[a.id], picks[b.id])
        self.assertEqual(case["mode"], "summarize")
        self.assertEqual(case["analysis"]["agreed_in_debate"], picks[a.id])
        self.assertEqual(review["cands"][0], picks[a.id], "합의한 곳이 1순위다")
        self.assertEqual(stage["judge"]["method"], "agreed")
        self.assertTrue(any("의견이 모였어요. 남은 1곳은 심판이 채울게요" in m["text"] for m in stage["debate"]["msgs"]))

        shown = ctx.view(room, a)["cur"]["review"]
        self.assertEqual((shown["pick"], shown["last"]), (2, False))
        self.assertEqual([row["alt"] for row in shown["ranking"]], [False, False, True, True])

        # 승인 / 거부: 절반을 넘게 승인받은 곳 가운데 두 곳이 확정된다
        ctx.vote(room, a, review["cands"][:3])
        ctx.vote(room, b, review["cands"][:2])
        ctx.until(lambda: room["results"].get("food"))
        result = room["results"]["food"]
        self.assertEqual(result["candIds"], review["cands"][:2])
        self.assertEqual((result["candId"], result["wanted"]), (review["cands"][0], 2))
        view = ctx.view(room, a)["results"]["food"]
        names = [room["cands"][ident]["name"] for ident in review["cands"][:2]]
        self.assertEqual([(pick["cand"]["name"], pick["approvals"]) for pick in view["picks"]],
                         [(names[0], 2), (names[1], 2)])
        self.assertEqual(view["cand"]["name"], names[0])
        self.assertTrue(any("2곳으로 정했어요" in m["text"] for m in ctx.cur(room)["debate"]["msgs"]))
        shared = summary_view(room.load())
        self.assertTrue(shared["done"])
        self.assertEqual(len(shared["results"]["food"]["picks"]), 2)
        self.assertEqual(len(shared["results"]["stay"]["picks"]), 1)

    def test_pushing_different_places_is_still_a_standoff(self):
        cases = []
        ctx = self.use(stubborn=True, edit=lambda task, payload, out: cases.append(payload) if task == "judge" else None)
        room, (a, b) = self.to_food(ctx, ["가", "나"], 2)
        ctx.start(room, (a, b), "food", ["want:한식", "want:고기"], default="must")
        review = ctx.review(room)
        picks = ctx.cur(room)["debate"]["picks"]
        self.assertNotEqual(picks[a.id], picks[b.id])
        self.assertEqual(cases[-1]["mode"], "mediate", "두 곳을 정해도 미는 곳이 다르면 합의가 아니다. 심판이 정한다")
        self.assertIsNone(cases[-1]["analysis"]["agreed_in_debate"])
        self.assertEqual(len(review["cands"]), 4)

    def test_three_restaurants_need_five_candidates(self):
        ctx = self.use()
        room, parts = self.to_food(ctx, ["가", "나", "다"], 3)
        ctx.start(room, parts, "food", ["want:한식", "want:고기", "want:면"])
        review = ctx.review(room)
        self.assertEqual(len(review["cands"]), 5)
        for part in parts:
            ctx.vote(room, part, review["cands"][:3])
        ctx.until(lambda: room["results"].get("food"))
        self.assertEqual(room["results"]["food"]["candIds"], review["cands"][:3])

    def test_too_few_approved_places_replan_and_the_last_try_keeps_what_passed(self):
        looked_back = []
        ctx = self.use(edit=lambda task, payload, out: looked_back.append(payload) if task == "reflect" else None)
        room, (a, b, c) = self.to_food(ctx, ["가", "나", "다"], 2)
        said = ["want:한식", "want:고기", ""]
        ctx.start(room, (a, b, c), "food", said)
        review = ctx.review(room)
        only = review["cands"][0]
        for part in (a, b, c):
            ctx.vote(room, part, [only], reason="한 곳만 마음에 들어요")
        ctx.until(lambda: ctx.cur(room)["attempt"] == 1 and ctx.cur(room)["questions"])
        self.assertFalse(room["results"].get("food"), "두 곳을 정해야 하는데 한 곳만 승인받았으면 확정하지 않는다")
        self.assertEqual(looked_back[-1]["why"], {"why": "vote", "detail": "2곳을 정해야 하는데 절반을 넘게 승인받은 후보는 1곳뿐이었어요."})

        # 마지막 시도: 승인받은 곳만이라도 확정한다
        def last_try(state):
            state["stages"]["food"]["attempt"] = MAX_RETRIES - 1
        ctx.store.update(room.id, last_try)
        ctx.start(room, (a, b, c), "food", said)
        review = ctx.review(room)
        self.assertTrue(ctx.view(room, a)["cur"]["review"]["last"])
        for part in (a, b, c):
            ctx.vote(room, part, [review["cands"][1]])
        ctx.until(lambda: room["results"].get("food"))
        self.assertFalse(room["failed"])
        result = ctx.view(room, a)["results"]["food"]
        self.assertEqual((len(result["picks"]), result["wanted"]), (1, 2))
        self.assertEqual(result["picks"][0]["cand"]["id"], review["cands"][1])

    def test_no_approved_place_on_the_last_try_still_ends_without_a_pick(self):
        ctx = self.use()
        room, (a, b) = self.to_food(ctx, ["가", "나"], 2)

        def last_try(state):
            state["stages"]["food"]["attempt"] = MAX_RETRIES - 1
        ctx.until(lambda: room["stages"]["food"]["questions"])
        ctx.store.update(room.id, last_try)
        ctx.start(room, (a, b), "food", ["want:한식", "want:고기"])
        ctx.review(room)
        ctx.vote(room, a, False)
        ctx.vote(room, b, False)
        ctx.until(lambda: room["failed"])
        self.assertFalse(room["results"].get("food"))


if __name__ == "__main__":
    unittest.main()
