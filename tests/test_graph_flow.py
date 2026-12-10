"""docs/langraph의 흐름: planner → 조건 입력 → 조사 → 토론 → 심판 → 승인 / 거부 → advance | reflect."""

import unittest

from fixtures import FlowCase
from travel_app import decisions
from travel_app.domain import Problem
from travel_app.graph import TURNS_EACH
from travel_app.store import MAX_INTERVENTIONS, MAX_RETRIES, MAX_ROUNDS


class GraphFlowTests(FlowCase, unittest.TestCase):
    def test_one_item_runs_through_every_node(self):
        calls = []
        ctx = self.use(calls=calls)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:산"], default="must")
        review = ctx.review(room)
        stage = ctx.cur(room)
        self.assertEqual(stage["phase"], "review", "심판이 후보를 내면 승인 / 거부를 기다리며 멈춘다 (HITL ②)")
        for task in ("designQuestions", "proposeDestinations", "verify", "debateTurn", "judge"):
            self.assertIn(task, calls)
        self.assertEqual(calls.count("proposeDestinations"), 2, "대리인마다 자기 사용자의 조건으로 따로 조사한다")
        self.assertEqual(len(review["cands"]), 3, "심판은 후보 3곳을 낸다")
        # 토론: 진행자가 열고, 대리인이 한 명씩 말한다
        msgs = stage["debate"]["msgs"]
        self.assertEqual(msgs[0]["who"], "coord")
        self.assertEqual({m["who"] for m in msgs if m["kind"] == "agent"}, {a.id, b.id})
        self.assertEqual(msgs[-1]["kind"], "judge")
        self.assertLessEqual(stage["debate"]["round"], MAX_ROUNDS)
        # 승인 / 거부: 절반을 넘겨야 확정된다
        ctx.vote(room, a, [review["cands"][0]])
        self.assertEqual(ctx.phase(room), "review", "모두 누를 때까지 기다린다")
        waiting = ctx.view(room, a)["cur"]["review"]
        self.assertEqual([(p["name"], p["me"], p["voted"]) for p in waiting["people"]],
                         [("가", True, True), ("나", False, False)], "기다리는 화면에 누가 보냈는지 보여 준다 (1/2)")
        ctx.vote(room, b, [review["cands"][0]])
        ctx.until(lambda: room["results"].get("dest"))
        self.assertEqual(room["results"]["dest"]["candId"], review["cands"][0])
        self.assertEqual(room["stageIdx"], 1, "advance: 다음 항목으로 넘어간다")
        ctx.until(lambda: room["stages"]["stay"]["questions"])

    def test_three_items_finish_the_trip(self):
        ctx = self.use()
        room, parts = ctx.setup(["가", "나", "다"])
        for stage, said in (("dest", ["want:바다", "want:바다", ""]), ("stay", ["want:조식", "", ""]),
                            ("food", ["want:한식", "", ""])):
            ctx.decide(room, parts, stage, said)
        self.assertEqual(set(room["results"]), {"dest", "stay", "food"})
        for part in parts:
            for stage in ("dest", "stay", "food"):
                ctx.act(room, part, "ack", stage=stage)
        view = ctx.view(room, parts[0])
        self.assertTrue(view["finished"])
        self.assertEqual(view["results"]["stay"]["approvals"], 3)

    def test_approval_needs_more_than_half(self):
        self.assertTrue(decisions.tally({"a": {"x": True}, "b": {"x": True}, "c": {"x": False}}, ["x"], 3)["winner"])
        self.assertIsNone(decisions.tally({"a": {"x": True}, "b": {"x": False}}, ["x"], 2)["winner"],
                          "2명 중 1명(정확히 50%)은 통과가 아니다")
        self.assertIsNone(decisions.tally({"a": {"x": True}, "b": {"x": True}, "c": {"x": False}, "d": {"x": False}},
                                          ["x"], 4)["winner"])
        both = decisions.tally({"a": {"x": True, "y": True}, "b": {"x": False, "y": True}, "c": {"x": True, "y": True}},
                               ["x", "y"], 3)
        self.assertEqual(both["winner"], "y", "가장 많이 승인받은 후보로 정한다")

    def test_rejected_candidates_reflect_and_replan(self):
        calls = []
        ctx = self.use(calls=calls)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"], default="must")
        ctx.review(room)
        ctx.vote(room, a, True)
        ctx.vote(room, b, False, reason="역사 유적이 없어요")
        ctx.until(lambda: ctx.phase(room) == "collect" and ctx.cur(room)["questions"])
        self.assertIn("reflect", calls)
        self.assertEqual(ctx.cur(room)["attempt"], 1, "retry_count + 1")
        self.assertEqual(len(room["reflections"]), 1, "교훈이 쌓인다")
        self.assertEqual(calls.count("designQuestions"), 2, "planner가 교훈을 받아 질문을 다시 만든다")
        view = ctx.view(room, a)
        self.assertEqual(view["cur"]["attempt"], 2)
        self.assertEqual([c["label"] for c in view["cur"]["my"]["kept"]], ["바다"], "지난 조건은 남아 있어 고칠 수 있다")
        self.assertFalse(view["cur"]["my"]["submitted"])
        self.assertIsNone(room["results"].get("dest"))

    def test_gives_up_without_confirming_after_max_retries(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        for attempt in range(MAX_RETRIES):
            ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"])
            ctx.review(room)
            ctx.vote(room, a, False)
            ctx.vote(room, b, False)
            ctx.until(lambda: room["failed"] or (ctx.phase(room) == "collect" and ctx.cur(room)["questions"]
                                                 and ctx.cur(room)["attempt"] == attempt + 1))
        self.assertTrue(room["failed"], "자동으로 확정하지 않고 끝낸다")
        self.assertEqual(room["results"], {})
        view = ctx.view(room, a)
        self.assertEqual(view["failed"]["stage"], "dest")
        self.assertEqual(len(view["failed"]["lessons"]), MAX_RETRIES)
        with self.assertRaises(Problem):
            ctx.act(room, a, "intervene", text="say:다시")

    def test_judge_reasons_cite_verified_conditions(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "avoid:붐빔"], default="must")
        ctx.review(room)
        verdict = ctx.cur(room)["judge"]
        self.assertTrue(verdict["goal"]["goal_met"])
        self.assertTrue(all(row["reflected"] or row["conceded"] for row in verdict["ranking"]), "G3: 이유마다 조건을 인용한다")
        view = ctx.view(room, a)["cur"]["review"]
        first = view["ranking"][0]
        self.assertTrue(first["why"])
        cited = [*first["reflected"], *first["conceded"]]
        self.assertTrue(cited and all(item["label"] and item["owners"] for item in cited))
        self.assertEqual(view["need"], 2)

    def test_reject_reasons_are_kept_per_candidate(self):
        seen = []
        ctx = self.use(edit=lambda task, payload, out: seen.append(payload) if task == "reflect" else None)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"], default="must")
        first, second, third = ctx.review(room)["cands"]
        ctx.vote(room, a, [first], reasons={first: "승인한 곳의 글은 버린다", second: "  너무   멀어요 ", third: ""})
        mine = ctx.view(room, a)["cur"]["review"]
        self.assertEqual(mine["myReasons"], {second: "너무 멀어요"}, "거부한 후보에 적은 이유만 후보별로 남는다")
        self.assertEqual(ctx.view(room, b)["cur"]["review"]["myReasons"], {}, "다른 사람의 이유는 보이지 않는다")
        ctx.vote(room, b, False, reasons={first: "역사 유적이 없어요"})
        ctx.until(lambda: seen)
        names = {ident: room["cands"][ident]["name"] for ident in (first, second, third)}
        by_name = {vote["participant"]: vote["rejected"] for vote in seen[0]["votes"]}
        self.assertEqual(by_name["가"], [{"candidate": names[second], "reason": "너무 멀어요"},
                                        {"candidate": names[third], "reason": ""}], "회고는 후보마다 거부 이유를 읽는다")
        self.assertEqual(by_name["나"][0], {"candidate": names[first], "reason": "역사 유적이 없어요"})

    def test_legacy_single_reason_covers_every_rejected_candidate(self):
        review = {"cands": ["x", "y"], "votes": {"p": {"x": True, "y": False}}, "reasons": {"p": "예산을 넘겨요"}}
        self.assertEqual(decisions.reject_reasons(review, "p"), {"y": "예산을 넘겨요"})
        self.assertEqual(decisions.reject_reasons(review, "q"), {})

    def test_intervention_count_survives_a_replan(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"], default="must")
        ctx.review(room)
        ctx.act(room, a, "intervene", text="say:바다 얘기를 더 해 줘")
        ctx.review(room)
        ctx.vote(room, a, True)
        ctx.vote(room, b, False, reason="역사 유적이 없어요")
        ctx.until(lambda: ctx.phase(room) == "collect" and ctx.cur(room)["questions"])
        mine = lambda part: next(p for p in room["parts"] if p["id"] == part.id)["st"]["dest"]["interventions"]
        self.assertEqual(mine(a), 1, "다시 계획해도 한 항목에 쓴 끼어들기 횟수는 그대로다")
        self.assertEqual(mine(b), 0)

    def test_uncited_reasons_fail_the_goal_and_replan(self):
        def strip(task, payload, out):
            if task == "judge":
                for row in out["ranking"]:
                    row["reflected"], row["conceded"] = [], []

        calls = []
        ctx = self.use(edit=strip, calls=calls)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:산"])
        ctx.until(lambda: ctx.cur(room)["attempt"] == 1)
        self.assertEqual(calls.count("judge"), 2, "근거 인용이 빠지면 한 번 더 묻는다")
        self.assertEqual(room["reflections"][0]["why"], "goal", "G3 미달이면 reflect로 간다")

    def test_debate_is_split_into_short_bubbles_with_cards(self):
        image_calls = []
        ctx = self.use(image_calls=image_calls)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"], default="must")
        ctx.review(room)
        view = ctx.view(room, a)["cur"]["debate"]
        agent = [m for m in view["msgs"] if m["kind"] == "agent"]
        self.assertTrue(all(len(m["text"]) <= 90 for m in agent), "말풍선은 두세 줄을 넘지 않는다")
        cards = [m["card"] for m in agent if m.get("card")]
        self.assertGreaterEqual(len(cards), 2, "대리인이 권하는 곳은 사진 · 지도 카드로 붙는다")
        self.assertTrue(all(card["image"].startswith("https://") and card["location"] for card in cards))
        self.assertTrue(image_calls)
        self.assertEqual(len({(m["who"], m["card"]["id"]) for m in agent if m.get("card")}), len(cards),
                         "같은 대리인이 같은 곳의 카드를 두 번 붙이지 않는다")

    def test_persona_style_shapes_the_speech_without_labels(self):
        seen = []
        ctx = self.use(edit=lambda task, payload, out: seen.append(payload["speaker"]) if task == "debateTurn" else None)
        room, (a, b) = ctx.setup(["가", "나"])
        for part, words in ((a, "want:바다"), (b, "want:역사")):
            ctx.answer(room, part, "dest", words, default="must")
        ctx.act(room, a, "close")
        ctx.act(room, a, "persona", intensity=9, tone=8, style="부산 사투리를 사용하며 웃긴 개그맨")
        ctx.act(room, b, "persona", intensity=3, tone=2, style="mz 말투로 해줘")
        ctx.review(room)
        self.assertIn({"name": "가", "intensity": 9, "tone": 8, "style": "부산 사투리를 사용하며 웃긴 개그맨"}, seen)
        self.assertIn({"name": "나", "intensity": 3, "tone": 2, "style": "mz 말투로 해줘"}, seen)
        spoken = [m for m in ctx.cur(room)["debate"]["msgs"] if m["kind"] == "agent"]
        self.assertTrue(all(any(mark in m["text"] for mark in ("마!", "아이고", "니 봐라")) for m in spoken if m["who"] == a.id),
                        "직접 정한 말투로 말한다")
        self.assertTrue(all(any(mark in m["text"] for mark in ("ㄹㅇ", "ㅋㅋ", "ㅇㅈ")) for m in spoken if m["who"] == b.id))
        for word in ("강도", "말투", "꼭 지켜요", "양보 가능해요", "조건", "위반", "must", "flex"):
            self.assertFalse(any(word in m["text"] for m in spoken), f"‘{word}’ 같은 설정 · 꼬리표는 대화에 나오지 않는다")
        self.assertTrue(all(len(m["text"]) <= 90 for m in spoken))

    def test_typing_indicator_names_the_next_speaker(self):
        ctx = self.use(fight_delay=0.25)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"])
        seen = set()

        def watch():
            debate = ctx.view(room, a)["cur"].get("debate")
            if debate and debate["typing"]:
                seen.add((debate["typing"]["kind"], debate["typing"]["who"]))
            return ctx.phase(room) == "review"
        ctx.until(watch, 40)
        self.assertIn(("agent", a.id), seen)
        self.assertIn(("agent", b.id), seen)
        self.assertIsNone(ctx.view(room, a)["cur"]["debate"]["typing"], "승인을 기다릴 때는 아무도 쓰고 있지 않다")

    def test_agents_can_search_the_web_mid_debate(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"])
        ctx.review(room)
        ctx.act(room, a, "intervene", text="say:검색:강릉 주차 요금")
        ctx.review(room)
        msgs = ctx.view(room, a)["cur"]["debate"]["msgs"]
        search = [m for m in msgs if m["kind"] == "search"]
        self.assertEqual(len(search), 1)
        self.assertEqual(search[0]["text"], "강릉 주차 요금")
        self.assertTrue(search[0]["source"]["url"].startswith("https://"))
        after = [m["text"] for m in msgs if m["id"] > search[0]["id"] and m["who"] == a.id]
        self.assertTrue(any("확인했어요" in text for text in after), "검색 결과를 읽고 말한다")
        self.assertEqual(ctx.view(room, a)["cur"]["debate"]["typing"], None)

    def test_research_log_is_personal(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"])
        ctx.review(room)
        mine, theirs = ctx.view(room, a)["cur"]["research"], ctx.view(room, b)["cur"]["research"]
        self.assertEqual([entry["kind"] for entry in mine["log"]][:3], ["plan", "search", "found"])
        self.assertEqual(mine["log"][0]["items"], ["바다"], "내 조건으로 조사한다")
        self.assertEqual(theirs["log"][0]["items"], ["역사"])
        self.assertEqual(mine["log"][-1]["kind"], "pick")
        self.assertTrue(mine["cands"] and mine["status"] == "done")
        pool = ctx.cur(room)["pool"]
        self.assertTrue(all(cand["by"] for cand in pool), "후보마다 누가 조사했는지 남는다")


class InterventionTests(FlowCase, unittest.TestCase):
    def ready(self, **options):
        ctx = self.use(**options)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["max:편도 이동 시간:2:시간", "want:역사"], default="must")
        return ctx, room, a, b

    def test_intervening_after_the_judge_reopens_the_debate(self):
        ctx, room, a, b = self.ready()
        ctx.review(room)
        ctx.vote(room, b, True)
        before = len(ctx.cur(room)["debate"]["msgs"])
        ctx.act(room, a, "intervene", text="set:0:3")
        self.assertIn(ctx.phase(room), ("debate", "judge", "review"))
        review = ctx.review(room)
        self.assertEqual(review["votes"], {}, "토론을 다시 했으므로 승인도 다시 받는다")
        msgs = ctx.cur(room)["debate"]["msgs"]
        change = next(m for m in msgs[before:] if m["kind"] == "change")
        self.assertIn("편도 이동 시간 3시간 이내", change["text"])
        self.assertEqual(msgs[before + 1]["who"], a.id, "끼어든 사람의 대리인이 먼저 말한다")
        self.assertEqual(part_conds(room, a), ["편도 이동 시간 3시간 이내"])
        view = ctx.view(room, a)["cur"]["debate"]
        self.assertTrue(view["priv"][-1]["ok"])
        self.assertEqual(view["left"], MAX_INTERVENTIONS - 1)
        self.assertEqual(ctx.view(room, b)["cur"]["debate"]["priv"], [], "답은 본인에게만 보인다")

    def test_conditions_can_be_added_dropped_and_tightened(self):
        calls = []
        ctx, room, a, b = self.ready(calls=calls)
        ctx.review(room)
        verified = calls.count("verify")
        ctx.act(room, a, "intervene", text="add:want:바다;to_flex:0")
        ctx.review(room)
        self.assertEqual(part_conds(room, a), ["편도 이동 시간 2시간 이내", "바다"])
        self.assertGreater(calls.count("verify"), verified, "새 조건으로 후보를 다시 검증한다")
        matrix = ctx.cur(room)["matrix"]
        self.assertTrue(all("바다" in row for row in matrix.values()))
        ctx.act(room, a, "intervene", text="drop:1;set:0:1.5")
        ctx.review(room)
        self.assertEqual(part_conds(room, a), ["편도 이동 시간 1시간 30분 이내"], "더 엄격하게도 바꿀 수 있다")

    def test_limit_and_unparsed_requests(self):
        ctx, room, a, b = self.ready()
        ctx.review(room)
        ctx.act(room, a, "intervene", text="drop:7")
        self.assertFalse(ctx.view(room, a)["cur"]["debate"]["priv"][-1]["ok"])
        self.assertEqual(ctx.view(room, a)["cur"]["debate"]["left"], MAX_INTERVENTIONS, "반영되지 않은 말은 세지 않는다")
        self.assertEqual(ctx.phase(room), "review", "반영되지 않으면 진행 중인 승인은 그대로다")
        for index in range(MAX_INTERVENTIONS):
            ctx.act(room, a, "intervene", text=f"say:부탁 {index}")
            ctx.review(room)
        with self.assertRaisesRegex(Problem, "끼어들 수"):
            ctx.act(room, a, "intervene", text="say:한 번 더")
        self.assertFalse(ctx.view(room, a)["cur"]["debate"]["canIntervene"])

    def test_persona_change_alone_keeps_the_verdict(self):
        ctx, room, a, b = self.ready()
        ctx.review(room)
        ctx.act(room, a, "intervene", text="tone:1;intensity:9")
        self.assertEqual(ctx.phase(room), "review")
        self.assertEqual(a["persona"]["intensity"], 9)
        self.assertEqual(ctx.cur(room)["debate"]["msgs"][-1]["kind"], "persona")

    def test_typing_holds_the_conversation(self):
        ctx, room, a, b = self.ready(fight_delay=0.05, close_delay=0.05)
        ctx.until(lambda: ctx.phase(room) == "debate" and len(ctx.cur(room)["debate"]["msgs"]) >= 2)
        ctx.act(room, a, "hold", on=True)
        ctx.until(lambda: not room["lease"])
        count = len(ctx.cur(room)["debate"]["msgs"])
        import time
        time.sleep(0.6)
        self.assertLessEqual(len(ctx.cur(room)["debate"]["msgs"]), count + 1, "쓰는 동안 대화가 멈춘다")
        self.assertEqual(ctx.view(room, b)["cur"]["debate"]["typing"]["kind"], "user")
        ctx.act(room, a, "intervene", text="say:강릉을 밀어 줘")
        self.assertIsNone(room["hold"])
        ctx.review(room)
        self.assertEqual(ctx.cur(room)["debate"]["picks"][a.id], "osm:d-gn", "대리인이 부탁을 따른다")

    def test_closing_notice_gives_time_to_step_in(self):
        ctx, room, a, b = self.ready(close_delay=30)
        ctx.until(lambda: ctx.phase(room) == "debate" and ctx.cur(room)["debate"]["closing"])
        self.assertEqual(ctx.phase(room), "debate", "마무리 안내 뒤에도 바로 심판으로 넘어가지 않는다")
        self.assertTrue(ctx.view(room, a)["cur"]["debate"]["canIntervene"])
        ctx.act(room, a, "intervene", text="to_flex:0")
        ctx.until(lambda: ctx.cur(room)["debate"]["closing"] and not room["lease"])
        self.assertIn("양보 가능해요", next(m for m in ctx.cur(room)["debate"]["msgs"] if m["kind"] == "change")["text"])

    def test_stubborn_agents_stop_at_max_rounds(self):
        ctx = self.use(stubborn=True)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"], default="must")
        ctx.review(room)
        debate = ctx.cur(room)["debate"]
        self.assertLessEqual(debate["round"], MAX_ROUNDS)
        self.assertNotEqual(debate["picks"][a.id], debate["picks"][b.id])
        self.assertTrue(debate["closing"])


class LiveArgumentTests(FlowCase, unittest.TestCase):
    """토론은 차례대로 한마디씩 하는 발표가 아니라, 서로의 말을 받아치는 말싸움이다"""

    def fight(self, **options):
        seen = []
        ctx = self.use(stubborn=True, edit=lambda task, payload, out: seen.append((payload, out)) if task == "debateTurn" else None,
                       **options)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"], default="must")
        ctx.review(room)
        return ctx, room, a, b, seen

    def test_agents_answer_each_other_and_change_tactics(self):
        ctx, room, a, b, seen = self.fight()
        msgs = ctx.cur(room)["debate"]["msgs"]
        turns = [m for m in msgs if m["kind"] == "agent" and m.get("move")]  # 한 차례의 마지막 말풍선
        self.assertGreaterEqual(len(turns), 6, "첫마디 뒤에도 여러 번 주고받는다")
        after = turns[2:]
        self.assertTrue(all(x["who"] != y["who"] for x, y in zip(after, after[1:])), "지목받은 사람이 바로 받아친다")
        for part in (a, b):
            moves = [m["move"] for m in turns if m["who"] == part.id]
            self.assertEqual(moves[:4], ["propose", "attack", "persuade", "propose"], "공격 → 설득 → 거래로 수를 바꾼다")
            said = [m["text"] for m in msgs if m["who"] == part.id]
            self.assertEqual(len(said), len(set(said)), "같은 말을 되풀이하지 않는다")
        quoted = [m for m in msgs if m.get("re")]
        self.assertTrue(quoted, "누구의 어떤 말에 답하는지 인용이 붙는다")
        for m in quoted:
            self.assertNotEqual(m["re"]["who"], m["who"])
            self.assertTrue(any(prev["who"] == m["re"]["who"] and prev["text"].startswith(m["re"]["text"])
                                for prev in msgs if prev["id"] < m["id"]))
        view = ctx.view(room, a)["cur"]["debate"]["msgs"]
        self.assertTrue(any(m.get("re") and m["re"]["name"] in ("가", "나") for m in view), "화면에도 답장 인용이 간다")

    def test_each_turn_sees_what_was_just_said_and_what_the_other_wants(self):
        ctx, room, a, b, seen = self.fight()
        later = [payload for payload, _ in seen if not payload["opening"]]
        self.assertTrue(later and all(payload["heard"] for payload in later), "내가 마지막으로 말한 뒤 친구가 한 말을 받는다")
        self.assertTrue(all(payload["heard"][-1]["who"] != payload["speaker"]["name"] for payload in later))
        mine = next(payload for payload, _ in seen if payload["speaker"]["name"] == "가" and not payload["opening"])
        self.assertEqual(mine["others"][0]["wants"], [{"want": "역사", "firm": True}], "상대가 바라는 것을 알고 설득한다")
        self.assertTrue(any(cand["good_for_others"] for cand in mine["candidates"]))
        self.assertTrue(all(len(payload["my_lines"]) > 0 for payload in later), "내가 한 말을 기억해 되풀이하지 않는다")

    def test_round_ends_early_when_everyone_only_holds(self):
        def only_hold(task, payload, out):
            if task == "debateTurn" and not payload["opening"]:
                out.update({"move": "hold", "messages": ["난 그대로야"]})

        ctx = self.use(stubborn=True, edit=only_hold)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"], default="must")
        ctx.review(room)
        turns = [m for m in ctx.cur(room)["debate"]["msgs"] if m["kind"] == "agent" and m.get("move")]
        self.assertEqual(len(turns), 4, "첫마디 2번 + 버티기 2번이면 더 끌지 않고 심판에게 넘긴다")
        self.assertLess(len(turns), 2 + TURNS_EACH * 2)


class SmartJudgeTests(FlowCase, unittest.TestCase):
    """심판은 사람별 만족도와 공정함을 따지고, 내려놓는 사람에게 돌려줄 것을 정한다"""

    def test_fair_order_prefers_the_least_unhappy_person(self):
        conds = {
            "a": [{"vkey": "sea", "level": "must", "label": "바다"}, {"vkey": "quiet", "level": "flex", "label": "조용"}],
            "b": [{"vkey": "old", "level": "must", "label": "역사"}, {"vkey": "near", "level": "flex", "label": "가까움"}],
        }

        def cell(status):
            return {"status": status, "value": None, "basis": ""}

        matrix = {
            "x": {"sea": cell("ok"), "quiet": cell("ok"), "old": cell("violate"), "near": cell("violate")},   # a만 좋다
            "y": {"sea": cell("ok"), "quiet": cell("violate"), "old": cell("ok"), "near": cell("violate")},   # 둘 다 조금씩 내려놓는다
            "z": {"sea": cell("ok"), "quiet": cell("violate"), "old": cell("unknown"), "near": cell("violate")},
        }
        rows = decisions.fairness(matrix, [{"id": "x"}, {"id": "y"}, {"id": "z"}], conds)
        self.assertEqual([row["id"] for row in rows], ["y", "z", "x"], "꼭 지켜요를 깨지 않고, 가장 아쉬운 사람이 덜 아쉬운 곳이 앞이다")
        self.assertEqual(rows[0]["people"]["a"]["score"], rows[0]["people"]["b"]["score"])
        self.assertEqual(next(row for row in rows if row["id"] == "z")["dominated_by"], "y", "모두에게 더 나은 후보가 있으면 표시한다")
        owed = decisions.fairness(matrix, [{"id": "x"}, {"id": "y"}], {**conds, "b": conds["b"][1:]}, owed=["a"])
        self.assertEqual(owed[0]["id"], "x", "이미 양보한 사람의 조건을 또 깨지 않는 곳이 앞이다")

    def test_verdict_explains_who_gives_up_what_and_gets_what(self):
        ctx = self.use(stubborn=True)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:휴양", "want:역사"], default="must")  # 둘 다 되는 곳이 어디에도 없다
        review = ctx.review(room)
        verdict = ctx.cur(room)["judge"]
        self.assertEqual(verdict["method"], "compensation")
        self.assertEqual(len(verdict["deals"]), 1)
        view = ctx.view(room, a)["cur"]["review"]
        deal = view["judge"]["deals"][0]
        self.assertIn(deal["who"], ("가", "나"))
        self.assertIn(deal["gives"], ("휴양", "역사"))
        self.assertIn("숙소", deal["gets"], "이번에 내려놓으면 다음 항목에서 돌려받는다")
        self.assertTrue(view["judge"]["method"])
        people = view["ranking"][0]["people"]
        self.assertEqual({row["name"] for row in people}, {"가", "나"})
        loser = next(row for row in people if row["name"] == deal["who"])
        self.assertEqual(loser["must"], [0, 1])
        self.assertEqual(loser["broken"], [deal["gives"]])
        self.assertEqual(next(row for row in people if row["name"] != deal["who"])["score"], 100)
        # 다음 항목: 양보한 사람이 먼저 말하고, 심판도 그 사람을 먼저 챙긴다
        loser_part = a if deal["who"] == "가" else b
        cases = []
        ctx.model.edit = lambda task, payload, out: cases.append(payload) if task == "judge" else None
        for part in (a, b):
            ctx.vote(room, part, [review["cands"][0]])
        ctx.until(lambda: room["results"].get("dest"))
        ctx.start(room, (a, b), "stay", ["want:조식", "want:조식"])
        ctx.review(room)
        debate = room["stages"]["stay"]["debate"]
        self.assertIn(f'{deal["who"]} 님이 더 많이 양보', debate["msgs"][0]["text"])
        self.assertEqual(next(m["who"] for m in debate["msgs"] if m["kind"] == "agent"), loser_part.id)
        self.assertEqual(cases[-1]["analysis"]["owed"], [loser_part.id])
        self.assertEqual(cases[-1]["analysis"]["earlier_concessions"][0]["gave_up"][0]["label"], deal["gives"])

    def test_judge_looks_for_a_place_that_keeps_both_firm_wants(self):
        calls = []
        ctx = self.use(stubborn=True, calls=calls)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"], default="must")
        review = ctx.review(room)
        stage = ctx.cur(room)
        self.assertEqual(calls.count("judge"), 2, "절충 후보를 찾게 한 뒤 다시 판단한다")
        self.assertEqual(stage["compromise"]["status"], "found")
        top = room["cands"][review["cands"][0]]
        self.assertEqual((top["name"], top["by"]), ("경주", []), "대리인이 아니라 심판이 찾은 곳이다")
        self.assertEqual(stage["judge"]["method"], "new_option")
        self.assertEqual(stage["judge"]["deals"], [], "아무도 꼭 바라는 것을 내려놓지 않는다")
        self.assertTrue(any("절충 후보" in m["text"] and "경주" in m["text"] for m in stage["debate"]["msgs"]))
        people = ctx.view(room, a)["cur"]["review"]["ranking"][0]["people"]
        self.assertTrue(all(row["must"] == [1, 1] for row in people))
        chat = [m for m in ctx.view(room, a)["cur"]["debate"]["msgs"] if m["kind"] == "judge"][-1]
        self.assertTrue(chat["explanation"]["method"], "대화방의 심판 카드에도 절충 방식이 보인다")

    def test_judge_respects_a_place_everyone_agreed_on_in_the_debate(self):
        from travel_app.judge import second_thought
        row = lambda ident, broken, by=None: {"id": ident, "firm_broken": broken, "dominated_by": by}
        case = {"candidates": [{"id": "x", "name": "완도"}, {"id": "y", "name": "경주"}],
                "analysis": {"fair_order": ["x", "y"], "agreed_in_debate": "y",
                             "per_candidate": [row("x", 0), row("y", 0, by="x")]}}
        verdict = lambda top: {"action": "recommend", "candidate_ids": [top, "y" if top == "x" else "x"]}
        self.assertIn("경주", second_thought(verdict("x"), case), "점수가 더 높아도 합의한 곳을 제치면 다시 묻는다")
        self.assertIsNone(second_thought(verdict("y"), case), "합의한 곳이 1순위면 그대로 둔다")
        case["analysis"]["agreed_in_debate"] = None
        self.assertIsNone(second_thought(verdict("x"), case), "합의가 없으면 공정한 순서의 1순위를 그대로 둔다")

    def test_judge_only_summarizes_an_agreement_and_mediates_a_standoff(self):
        from travel_app.judge import case_for
        cases = []
        ctx = self.use(edit=lambda task, payload, out: cases.append(payload) if task == "judge" else None)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:바다"], default="must")
        ctx.review(room)
        agreed = case_for(room.load())
        self.assertEqual(agreed["mode"], "summarize", "대화로 합의했으면 심판은 정리만 한다")
        self.assertEqual(agreed["allowed_actions"], ["recommend"], "합의했으면 절충 후보를 찾지 않는다")
        verdict = ctx.cur(room)["judge"]
        self.assertEqual(verdict["candidate_ids"][0], agreed["analysis"]["agreed_in_debate"])
        self.assertEqual(verdict["method"], "agreed")

        ctx2 = self.use(stubborn=True)
        room2, (c, d) = ctx2.setup(["다", "라"])
        ctx2.start(room2, (c, d), "dest", ["want:바다", "want:역사"], default="must")
        ctx2.review(room2)
        standoff = case_for(room2.load())
        self.assertEqual(standoff["mode"], "mediate", "맞선 채 끝났으면 심판이 절충안을 낸다")
        self.assertIsNone(standoff["analysis"]["agreed_in_debate"])
        self.assertNotEqual(ctx2.cur(room2)["judge"]["method"], "agreed")

    def test_who_speaks_next_is_not_scripted(self):
        import random
        from travel_app.graph import Workflow
        parts = [{"id": pid, "persona": {"intensity": 5}} for pid in "abc"]

        def run(seed, turns=40):
            flow = Workflow.__new__(Workflow)
            flow.rng = random.Random(seed)
            debate = {"left": turns, "last": {}, "spoke": {}, "turn_no": 0}
            room = {"parts": parts, "stages": {"dest": {"debate": debate}}}
            order = []
            for _ in range(turns):
                who = flow.next_speaker(room, "dest", ["a", "b", "c"])
                last = debate["last"]
                debate["turn_no"] += 1
                debate["spoke"][who] = debate["turn_no"]
                debate["last"] = {"who": who, "to": None, "streak": last.get("streak", 0) + 1 if last.get("who") == who else 1}
                debate["left"] -= 1
                order.append(who)
            return "".join(order)

        orders = {run(seed) for seed in range(8)}
        self.assertGreater(len(orders), 4, "순서는 그때그때 다르다")
        for order in orders:
            self.assertEqual(set(order[:8]), set("abc"), "아직 말하지 않은 사람이 곧 끼어든다")
            self.assertFalse(any(x * 3 in order for x in "abc"), "한 사람이 세 번 연달아 말하지는 않는다")
        self.assertTrue(any(x * 2 in order for order in orders for x in "abc"), "한마디 더 얹을 때도 있다")
        self.assertTrue(any(order[:3] != "abc" for order in orders))

    def test_judge_is_asked_again_when_it_ranks_a_worse_place_first(self):
        asked = []

        def worse_first(task, payload, out):
            if task == "judge":
                asked.append(payload.get("review_note"))
                if not payload.get("review_note"):  # 모두의 꼭 지켜요를 지키는 곳을 두고 깨는 곳을 1순위로 올린다
                    order = payload["analysis"]["fair_order"]
                    worst = max(order, key=lambda ident: next(
                        row["firm_broken"] for row in payload["analysis"]["per_candidate"] if row["id"] == ident))
                    ids = [worst, *[ident for ident in order if ident != worst]][:len(out["candidate_ids"])]
                    rows = {row["candidate"]: row for row in out["ranking"]}
                    checks = {c["id"]: c["checks"] for c in payload["candidates"]}
                    out.update({"candidate_ids": ids, "deals": [], "ranking": [
                        rows.get(ident) or {"candidate": ident, "why": "그냥요", "conceded": [],
                                            "reflected": [c["key"] for c in checks[ident] if c["status"] == "ok"][:1]
                                            or [checks[ident][0]["key"]]} for ident in ids]})

        ctx = self.use(edit=worse_first)
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:바다"], default="must")
        ctx.review(room)
        self.assertEqual(len(asked), 2, "한 번 더 묻는다")
        self.assertIsNone(asked[0])
        self.assertTrue(asked[1], "무엇이 이상한지 짚어서 다시 묻는다")
        verdict = ctx.cur(room)["judge"]
        self.assertEqual(verdict["method"], "agreed", "둘 다 같은 곳을 밀었으므로 합의한 곳을 정리한다")


def part_conds(room, part):
    return [cond["label"] for cond in part["st"]["dest"]["conds"]]


class OneScreenFormTests(FlowCase, unittest.TestCase):
    def test_answers_and_levels_are_sent_together(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        questions = ctx.view(room, a)["cur"]["questions"]
        keys = [q["key"] for q in questions]
        ctx.act(room, a, "form", stage="dest", answers={
            keys[0]: {"values": ["바다", "산·자연"], "levels": {"바다": "must", "산·자연": "flex"}},
            keys[1]: {"values": ["3시간"], "levels": {"3시간": "must"}},
            keys[2]: {"none": True}})
        mine = a["st"]["dest"]
        self.assertTrue(mine["submitted"], "고르면서 표시했으므로 확인 화면 없이 바로 보낸다")
        self.assertEqual([(c["label"], c["level"]) for c in mine["conds"]],
                         [("바다", "must"), ("산", "flex"), ("편도 이동 시간 3시간 이내", "must")])

    def test_every_choice_needs_a_level_and_every_question_an_answer(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        keys = [q["key"] for q in ctx.view(room, a)["cur"]["questions"]]
        with self.assertRaisesRegex(Problem, "꼭 지켜요"):
            ctx.act(room, a, "form", stage="dest", answers={
                keys[0]: {"values": ["바다"], "levels": {}}, keys[1]: {"none": True}, keys[2]: {"none": True}})
        with self.assertRaisesRegex(Problem, "답하지 않은"):
            ctx.act(room, a, "form", stage="dest", answers={keys[0]: {"none": True}})
        self.assertFalse(a["st"]["dest"]["submitted"])

    def test_custom_text_and_kept_conditions(self):
        ctx = self.use()
        room, (a, b) = ctx.setup(["가", "나"])
        ctx.start(room, (a, b), "dest", ["want:바다", "want:역사"], default="must")
        ctx.review(room)
        ctx.vote(room, a, False)
        ctx.vote(room, b, False)
        ctx.until(lambda: ctx.phase(room) == "collect" and ctx.cur(room)["questions"])
        view = ctx.view(room, a)["cur"]
        kept = view["my"]["kept"]
        keys = [q["key"] for q in view["questions"]]
        ctx.act(room, a, "form", stage="dest", kept=[{"id": kept[0]["id"], "level": "flex"}], answers={
            keys[0]: {"customs": ["want:휴양"], "levels": {"want:휴양": "must"}},
            keys[1]: {"none": True}, keys[2]: {"none": True}})
        self.assertEqual([(c["label"], c["level"]) for c in a["st"]["dest"]["conds"]],
                         [("휴양", "must"), ("바다", "flex")], "지난 조건은 표시를 바꿔 남길 수 있다")
        ctx.act(room, b, "form", stage="dest", kept=[], answers={key: {"none": True} for key in keys})
        self.assertEqual(b["st"]["dest"]["conds"], [], "지난 조건을 빼고 낼 수 있다")
        ctx.until(lambda: ctx.phase(room) != "collect")


if __name__ == "__main__":
    unittest.main()
