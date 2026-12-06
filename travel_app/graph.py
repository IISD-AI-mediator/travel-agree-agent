"""Durable room graph. Each node claims, computes outside the lock, then commits.

  resume ─┬─ design_questions                                  질문 설계 Agent (LLM)
          ├─ plan_search → fetch_places → verify_conditions    후보 탐색 Agent (LLM) → 장소 API → 필수조건 검증 (LLM)
          ├─ compare → supervisor → recommend                  일반 모드: AI 판사 → 추천
          └─ plan_beat → write_lines → speak → supervisor       파이터 모드: 토론 → AI 판사
                                              ↕ find_compromise  필요할 때 절충 후보 탐색·검증

사람의 입력을 기다리는 곳에서 그래프가 끝난다. 할 일은 방에 저장된 상태에서 정해지므로(store.step_of),
입력이 오거나 프로세스가 다시 시작되면 실행기가 그 단계부터 이어 간다.
"""

import logging
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from . import decisions
from .domain import STAGE_LABEL, Problem
from .geo import GeoError, in_area
from .hotels import HotelsError
from .models import ModelError
from .notices import direction, notice
from .places import PlacesError, distance_km
from .supervisor import case_for, validate_verdict
from .store import (DEST_COUNT, FIGHT_PICK_SIZE, MAX_ROUNDS, PLACE_COUNT, REGION_KM, STAY_POOL, adults_of,
                    announce_search, begin_fight, conds_of, cur_key, finish, say, stage_mode,
                    start_tie, step_of, wakeup)

log = logging.getLogger(__name__)

# 노드가 실패했을 때 화면에 알리는 자리. "다시 시도"를 누르면 저장된 단계부터 이어 간다
ERROR_STEP = {"design_questions": "questions", "plan_search": "search", "fetch_places": "search",
              "verify_conditions": "search", "compare": "search", "recommend": "search", "plan_beat": "fight",
              "write_lines": "fight", "speak": "fight", "supervisor": "judge", "find_compromise": "judge"}
EXPECTED = (Problem, ModelError, PlacesError, HotelsError, GeoError)


class RunState(TypedDict, total=False):
    room: str
    next_step: str


class Workflow:
    def __init__(self, store, agents, places, hotels, geo, fx, *, fight_delay=2.4, coord_delay=2.0):
        self.store, self.agents = store, agents
        self.places, self.hotels, self.geo, self.fx = places, hotels, geo, fx
        self.fight_delay, self.coord_delay = max(0, fight_delay), max(0, coord_delay)
        self.compiled = self.build()

    def build(self):
        # A restarted process may enter at any previously committed node.
        routes = {"design_questions": [], "plan_search": ["fetch_places"], "fetch_places": ["verify_conditions"],
                  "verify_conditions": ["compare", "plan_beat"], "compare": ["supervisor"], "recommend": [],
                  "supervisor": ["recommend", "plan_beat", "speak", "find_compromise"],
                  "find_compromise": ["supervisor"],
                  "plan_beat": ["write_lines"], "write_lines": ["speak"],
                  "speak": ["speak", "plan_beat", "supervisor", "design_questions"]}
        graph = StateGraph(RunState)
        graph.add_node("resume", self.resume)
        graph.add_edge(START, "resume")
        graph.add_conditional_edges("resume", lambda state: state["next_step"], [*routes, END])
        for step, following in routes.items():
            graph.add_node(step, self.bound_node(step, following))
            graph.add_conditional_edges(step, lambda state: state["next_step"], [*following, END])
        return graph.compile(name="travel_coordination")

    def resume(self, state):
        try:
            room = self.store.read(state["room"])
        except Problem:
            return {"next_step": END}
        due = wakeup(room)
        return {"next_step": step_of(room) if due is not None and due <= time.time() else END}

    def bound_node(self, step, allowed):
        def run(state):
            try:
                snapshot = self.store.claim(state["room"], step)
            except Problem:
                snapshot = None
            if not snapshot:
                return {"next_step": END}
            try:
                change = getattr(self, step)(snapshot)
            except Exception as error:
                if isinstance(error, EXPECTED):
                    log.warning("[%s:%s] %s", snapshot["id"], step, error)
                else:
                    log.exception("Room stage %s failed", step)
                self.store.complete(snapshot, lambda room, reason=error: self.fail(room, step, reason))
                return {"next_step": END}
            following = END

            def commit(room):
                nonlocal following
                change(room)
                due = wakeup(room)
                if due is not None and due <= time.time() and step_of(room) in allowed:
                    following = step_of(room)
            try:
                self.store.complete(snapshot, commit)
            except Exception as error:
                log.exception("Room stage %s could not be saved", step)
                self.store.complete(snapshot, lambda room, reason=error: self.fail(room, step, reason))
                return {"next_step": END}
            return {"next_step": following}
        return run

    @staticmethod
    def fail(room, step, error):
        """AI나 장소 API가 답하지 못했다: 멈추고 알린다. 규칙 기반으로 대신 진행하지 않는다"""
        stage = room["stages"][cur_key(room)]
        stage["error"] = {"step": ERROR_STEP[step], "message": str(error)}
        if step == "fetch_places":
            stage["search"] = {"step": "find"}  # 다시 시도하면 무엇을 찾을지부터 다시 정한다

    # ---------- 질문 설계 Agent ----------

    def design_questions(self, snapshot):
        sk = cur_key(snapshot)
        trip, picked = snapshot["trip"], snapshot["picked"]
        priced = sk == "stay" and self.hotels.ready and trip
        questions = self.agents.design_questions(
            stage=sk, origin=snapshot["origin"],
            dest=(picked.get("dest") or {}).get("name"), stay=(picked.get("stay") or {}).get("name"),
            trip=f'{trip["checkIn"]} 체크인, {trip["nights"]}박' if trip else None,
            price_basis=f"객실 1개 · 성인 {adults_of(snapshot)}명 기준 1박 최저가" if priced else None)

        def apply(room):
            room["stages"][sk]["questions"] = questions
        return apply

    # ---------- 05 후보 탐색 Agent · 필수조건 검증 ----------

    def plan_search(self, snapshot):
        sk = cur_key(snapshot)
        conds, picked = conds_of(snapshot, sk), snapshot["picked"]
        if sk == "dest":
            plan = {"destinations": self.agents.propose_destinations(
                origin=snapshot["origin"], conds=conds, count=DEST_COUNT)}
        else:
            stay = picked.get("stay") if sk == "food" else None
            plan = {"queries": self.agents.plan_search(
                stage=sk, dest=picked["dest"]["name"], stay=stay["name"] if stay else None, conds=conds)}

        def apply(room):
            room["stages"][sk]["search"] = {"step": "find", "plan": plan}
        return apply

    def fetch_places(self, snapshot):
        sk = cur_key(snapshot)
        plan = snapshot["stages"][sk]["search"]["plan"]
        found = (self.find_destinations(snapshot, plan["destinations"]) if sk == "dest"
                 else self.find_places(snapshot, sk, plan["queries"]))
        pool = found.pop("pool")
        if sk != "dest" and len(pool) < FIGHT_PICK_SIZE:
            self.expand_place_pool(snapshot, sk, plan["queries"], pool, found)
        if not pool:
            raise Problem(f"{STAGE_LABEL[sk]} 후보를 찾지 못했어요. 다시 시도해 주세요.", code="no_cands")
        # 행정 구역의 경계는 방에 한 번만 둔다 (숙소가 여행지 안인지 가릴 때 쓴다. 화면이나 AI에게는 보내지 않는다)
        areas = {cand["id"]: cand.pop("area") for cand in pool if cand.get("area")}

        def apply(room):
            room.update(found)
            room["areas"].update(areas)
            room["stages"][sk]["pool"] = pool
            for cand in pool:
                room["cands"][cand["id"]] = cand
            announce_search(room, sk)
        return apply

    def expand_place_pool(self, snapshot, sk, queries, pool, found):
        """조건이 좁아서 후보가 부족하면 같은 여행지에서 범용 검색을 한 번 더 한다."""
        dest = snapshot["picked"]["dest"]["name"]
        query = f"{dest} {'숙박시설' if sk == 'stay' else '음식점'}"
        if query.casefold() in {term.strip().casefold() for term in queries}:
            return
        try:
            extra = self.find_places(snapshot, sk, [query])
        except EXPECTED as error:
            if not pool:
                raise
            log.warning("[%s] 추가 장소 검색을 마치지 못했어요: %s", sk, error)
            return
        names = {" ".join(cand["name"].split()).casefold() for cand in pool}
        ids = {cand["id"] for cand in pool}
        for cand in extra["pool"]:
            name = " ".join(cand["name"].split()).casefold()
            if cand["id"] in ids or name in names:
                continue
            pool.append(cand)
            names.add(name)
            ids.add(cand["id"])
            if len(pool) == PLACE_COUNT:
                break
        if sk == "stay":
            found["stayPriced"] = bool(found.get("stayPriced") or extra.get("stayPriced"))

    def find_destinations(self, snapshot, proposed, *, confirmed_names=False):
        """AI가 제안한 여행지가 실제로 있는 곳인지 지도에서 확인하고 위치를 붙인다.

        지명의 위치는 OpenStreetMap에 먼저 묻는다 (geo.py). 못 찾았을 때는 Claude로 웹 검색을 한다.
        """
        errors, found = [], {}

        def locate(query, any_kind=False):
            try:
                hit = self.geo.find_place(query, any_kind=any_kind)
                if hit:
                    return hit
            except Exception as error:
                errors.append(error)
            try:
                return self.places.find_place(query)
            except Exception as error:
                errors.append(error)
                return None

        origin = snapshot.get("originPlace")
        if "originPlace" not in snapshot:
            origin = locate(snapshot["origin"], any_kind=True)
            if origin or not errors:  # 오류로 못 찾았으면 다음에 다시 찾는다
                origin = {key: value for key, value in origin.items() if key != "area"} if origin else None
                found["originPlace"] = origin
        origin = origin or {}
        pool = {}
        for item in proposed:
            place = locate(item["query"])
            if not place or not place.get("location"):
                continue
            name = place.get("name") if confirmed_names else str(item["name"]).strip()[:20]
            if not name:
                continue
            if place["id"] not in pool and place["id"] != origin.get("id"):
                pool[place["id"]] = {**place, "name": name, "stage": "dest",
                                     "distanceKm": distance_km(origin.get("location"), place["location"])}
        # 지도가 응답하지 않아 한 곳도 확인하지 못했으면, 후보가 없다고 하지 않고 그 오류를 알린다
        if not pool and errors:
            raise errors[0]
        return {**found, "pool": list(pool.values())[:DEST_COUNT]}

    def find_places(self, snapshot, sk, queries):
        """음식점은 정해진 숙소 근처에서, 숙소는 여행지 전체에서 찾는다."""
        dest = snapshot["picked"]["dest"]
        stay = snapshot["picked"].get("stay") if sk == "food" else None
        trip, adults = snapshot["trip"], adults_of(snapshot)
        area = snapshot["areas"].get(dest["id"])
        center = (stay or {}).get("location") or dest.get("location")
        priced = sk == "stay" and self.hotels.ready and bool(trip)

        # 여행지 안인가: 여행지의 행정 구역 경계(OpenStreetMap)를 알면 그 안인지로, 모르면 중심에서의 거리로 가른다
        def in_dest(cand, km=REGION_KM):
            if area:
                return in_area(area, cand.get("location"))
            return (distance_km(center, cand.get("location")) or 0) <= km

        if priced:
            # Google 호텔에서 여행지 안의 숙소를 요금과 함께 충분히 찾으면 지도 검색을 생략한다
            try:
                listed = self.hotels.search_stays(queries, trip["checkIn"], trip["nights"], adults)
                stays = [cand for cand in listed if in_dest(cand)]
                if len(stays) >= 3:
                    return {"stayPriced": True, "pool": stays[:PLACE_COUNT]}
            except HotelsError as error:
                # Google 호텔을 못 쓰면(월 한도 등) 지도 검색으로 대신한다. 요금은 없으므로 요금 조건은 미확인이 된다
                log.warning("[stay] Google 호텔을 쓰지 못해 Claude 웹 검색으로 숙소를 찾아요: %s", error)
                priced = False
            # 여행지 안의 숙소가 3곳이 안 되면 아래에서 지도 검색 결과와 합친다

        limit = STAY_POOL if priced else PLACE_COUNT + 6 if sk == "stay" else PLACE_COUNT
        pool = self.places.search_places(sk, queries, center, 8000 if (stay or {}).get("location") else 25000, limit)
        # 해외에서는 가격대가 현지 통화로 내려온다. 실제 환율로 환산한 금액을 붙여 원화 예산 조건과 대조할 수 있게 한다
        self.fx.attach_home(pool)
        if sk != "stay":
            return {"pool": pool}
        # 숙소는 정해진 여행지 안이어야 한다. 직선거리만으로는 이웃 지역(강릉 ↔ 평창)이 섞이므로 주소로 확인하고,
        # 주소로 알 수 없으면 중심에서 가까운 곳만 받는다.
        # 해외는 주소가 현지 표기(예: "Chuo Ward, Fukuoka")라 여행지 이름이 들어 있지 않아 주소로 가를 수 없다.
        # 그때는 지도 검색 결과가 퍼져 있는 범위까지를 여행지로 본다 (섬이나 넓은 휴양지는 숙소가 중심에서 멀다)
        def addressed(cand):
            return bool(cand.get("address")) and dest["name"] in cand["address"]

        reach = REGION_KM if any(addressed(cand) for cand in pool) else max(
            [REGION_KM, *((distance_km(center, cand.get("location")) or 0) for cand in pool)])

        def in_region(cand):
            return addressed(cand) or in_dest(cand, reach)

        def settle(chosen, everything):  # 너무 적게 남으면 걸러 내지 않는다
            return (chosen if len(chosen) >= 3 else everything)[:PLACE_COUNT]

        if not priced:
            return {"pool": settle([cand for cand in pool if in_region(cand)], pool)}

        # 숙박 요금: 같은 검색어를 Google 호텔에서 여행 날짜로 조회해 후보에 붙인다
        extra = self.hotels.attach_prices(pool, queries, trip["checkIn"], trip["nights"], adults)["extra"]
        both = [cand for cand in pool if cand.get("stayPrice") and in_region(cand)]
        # Google 호텔에만 있는 숙소는 주소가 없으므로 중심에서 가까운 곳만 받는다
        only = [cand for cand in extra if in_region(cand)]
        # 순서: 양쪽에 다 있고 요금이 확인된 곳 → Google 호텔에만 있는 요금 확인된 곳 → 요금을 못 찾은 곳
        ordered = [*both, *only, *(cand for cand in pool if not cand.get("stayPrice") and in_region(cand))]
        return {"stayPriced": True,
                "pool": settle(ordered, [*ordered, *(cand for cand in pool if not in_region(cand))])}

    def verify_pool(self, snapshot, sk, pool):
        # 같은 조건을 여러 사람이 냈으면 한 번만 검증한다
        unique = {cond["vkey"]: {"key": cond["vkey"], "label": cond["label"], "type": cond["type"], "limit": cond["limit"]}
                  for cond in conds_of(snapshot, sk)}
        return self.agents.verify(
            stage=sk, origin=snapshot["origin"], dest=(snapshot["picked"].get("dest") or {}).get("name"),
            cands=pool, conds=list(unique.values()))

    def verify_conditions(self, snapshot):
        sk = cur_key(snapshot)
        matrix = self.verify_pool(snapshot, sk, snapshot["stages"][sk]["pool"])

        def apply(room):
            stage = room["stages"][sk]
            stage["matrix"] = matrix
            stage["search"] = {"step": "done"}
            conds = conds_of(room, sk)
            passing = decisions.pass_set(matrix, stage["pool"], conds)
            if stage_mode(room, sk) == "fighter" or not passing or decisions.conflicting_limits(conds):
                begin_fight(room, sk)
            else:
                stage["phase"] = "coord"
        return apply

    # ---------- 05 일반 모드 조율 ----------

    def compare(self, snapshot):
        """조율 회차를 연다. 화면에 회차를 보여 준 뒤 잠시 있다가 판단한다"""
        sk = cur_key(snapshot)

        def apply(room):
            coord = room["stages"][sk]["coord"]
            coord["round"] = min(coord["round"] + 1, MAX_ROUNDS)
            coord["status"], coord["open"] = "compare", True
            room["stages"][sk]["judge"] = None
            room["stages"][sk]["judgePending"] = True
            room["next_at"] = time.time() + self.coord_delay
        return apply

    def supervisor(self, snapshot):
        """실제 LLM 판정. API 호출은 트랜잭션 밖에서, 적용은 기존 임대/수정 버전 검사 뒤에 한다."""
        sk = cur_key(snapshot)
        case = case_for(snapshot)
        verdict = self.agents.judge(case)

        def apply(room):
            # 미래에 호출 경로가 늘어나더라도 현재 조건으로 다시 검증한다.
            current_case = case_for(room)
            checked = validate_verdict(verdict, current_case)
            stage = room["stages"][sk]
            action, ids = checked["action"], checked["candidate_ids"]
            if action == "search_compromise":
                stage["compromiseSearch"] = {"status": "pending", "searches": checked["searches"]}
                stage["judgePending"] = True
                room["next_at"] = 0
                return
            stage["judge"] = {**checked, "at": time.time()}
            stage["judgePending"] = False
            if action == "fight":
                begin_fight(room, sk)
                return
            if stage_mode(room, sk) == "normal":
                stage["coord"]["status"], stage["coord"]["open"] = "recommend", True
                return
            fight = stage["fight"]
            if action == "discuss":
                fight["discussionRounds"] = fight.get("discussionRounds", 0) + 1
                fight["nextTurns"] = checked["turns"]
                pending = {"type": "discuss"}
                heading = ""
            else:
                score = decisions.score(stage["matrix"], room["cands"][ids[0]], conds_of(room, sk))
                pending = {"type": "result", "id": ids[0], "score": score, "judged": True}
                heading = "" if checked.get("explanation") else f'후보 {len(ids)}곳 중 1순위는 {room["cands"][ids[0]]["name"]}입니다. '
            fight["queue"] = [{"who": "coord", "kind": "judge", "text": heading + checked["rationale"],
                               **({"explanation": checked["explanation"]} if checked.get("explanation") else {}),
                               "effect": {"pending": pending}}]
            room["next_at"] = 0
        return apply

    def find_compromise(self, snapshot):
        """실제 절충 후보를 찾아 새 후보만 검증한 뒤 판사에게 돌려준다."""
        sk = cur_key(snapshot)
        stage = snapshot["stages"][sk]
        searches = stage["compromiseSearch"]["searches"]
        additions, matrix, found, status = [], {}, {}, "empty"
        try:
            if sk == "dest":
                found = self.find_destinations(snapshot, searches, confirmed_names=True)
            else:
                dest = snapshot["picked"]["dest"]["name"]
                queries = [item["query"] if item["query"].startswith(dest) else f'{dest} {item["query"]}'
                           for item in searches]
                found = self.find_places(snapshot, sk, queries)

            ids = {cand["id"] for cand in stage["pool"]}
            names = {" ".join(cand["name"].casefold().split()) for cand in stage["pool"]}
            for cand in found.pop("pool"):
                name = " ".join(cand["name"].casefold().split())
                if cand["id"] in ids or name in names or not self.in_compromise_region(snapshot, sk, cand):
                    continue
                additions.append(cand)
                ids.add(cand["id"])
                names.add(name)
                if len(additions) == FIGHT_PICK_SIZE:
                    break
            if additions:
                matrix = self.verify_pool(snapshot, sk, additions)
                status = "found"
        except EXPECTED as error:
            log.warning("[%s] 절충 후보를 더 확인하지 못했어요: %s", sk, error)
            additions, matrix, found, status = [], {}, {}, "unavailable"

        areas = {cand["id"]: cand.pop("area") for cand in additions if cand.get("area")}

        def apply(room):
            stage = room["stages"][sk]
            stage["compromiseSearch"] = {"status": status}
            if additions:
                room["areas"].update(areas)
                for cand in additions:
                    room["cands"][cand["id"]] = cand
                    stage["fight"]["alive"].append(cand["id"])
                stage["pool"].extend(additions)
                stage["matrix"].update(matrix)
                if found.get("stayPriced"):
                    room["stayPriced"] = True
                if "originPlace" in found:
                    room["originPlace"] = found["originPlace"]
            room["next_at"] = 0
        return apply

    @staticmethod
    def in_compromise_region(room, sk, cand):
        location = cand.get("location")
        if sk == "dest" or not location:
            return bool(location)
        dest = room["picked"]["dest"]
        stay = room["picked"].get("stay") if sk == "food" else None
        area = room["areas"].get(dest["id"])
        if area and not in_area(area, location):
            return False
        if stay and stay.get("location"):
            km = distance_km(stay["location"], location)
            return km is not None and km <= 8
        if area:
            return True
        km = distance_km(dest.get("location"), location)
        return km is not None and km <= REGION_KM

    def recommend(self, snapshot):
        sk = cur_key(snapshot)

        def apply(room):
            stage = room["stages"][sk]
            coord = stage["coord"]
            coord["open"] = False
            verdict = validate_verdict(stage.get("judge"), case_for(room))
            stage["pick"] = {"cands": list(verdict["candidate_ids"]), "aiOrder": True}
            stage["phase"] = "pick"
        return apply

    # ---------- 05 파이터 모드 ----------

    def plan_beat(self, snapshot):
        """첫 입장 또는 판사가 요청한 다음 화자·질문을 대리인에게 전달한다."""
        sk = cur_key(snapshot)
        fight = snapshot["stages"][sk]["fight"]
        moves = list(fight["prefix"])
        if fight["phase"] == "open":
            moves.append({"who": "coord", "type": "start", "stage": sk,
                          "names": [cand["name"] for cand in snapshot["stages"][sk]["pool"]]})
        turns = fight.get("nextTurns") or [
            {"participant": part["id"], "instruction":
             "확인된 내 조건과 후보 검증표를 보고 원하는 후보와 이유를 말한다. "
             "직전 대화가 있으면 바뀐 조건과 상대 의견에 답하고, 양보 가능한 선호의 타협 가능성을 설명한다."}
            for part in snapshot["parts"]]
        moves.extend({"who": turn["participant"], "type": "dialogue", "instruction": turn["instruction"]}
                     for turn in turns)
        by_id = {part["id"]: part for part in snapshot["parts"]}
        case = case_for(snapshot)
        lines = []
        for index, move in enumerate(moves):
            if move["who"] == "coord":
                move["text"] = notice(move)
                continue
            part = by_id[move["who"]]
            persona = part["persona"]
            lines.append({"i": index, "speaker": part["name"], "intensity": persona["intensity"],
                          "tone": persona["tone"], "style": persona["style"],
                          "direction": move.get("instruction") or direction(move),
                          "conditions": [{"label": c["label"], "level": c["level"]}
                                         for c in part["st"][sk]["conds"] if c["level"]],
                          "candidates": case["candidates"]})
        recent = [f'{"조율 Agent" if said["who"] == "coord" else by_id[said["who"]]["name"] + "의 대리인"}: {said["text"]}'
                  for said in fight["msgs"][-40:]]

        def apply(room):
            room["stages"][sk]["fight"].update(phase="debate", beats=fight["beats"] + 1, rechecked=False,
                                             nextTurns=[], draft={"moves": moves, "lines": lines, "recent": recent})
        return apply

    def write_lines(self, snapshot):
        """계획한 장면의 발언을 쓴다. AI가 답하지 못하면 계획을 그대로 둔 채 멈추고, 다시 시도하면 같은 장면부터 이어 간다"""
        sk = cur_key(snapshot)
        draft = snapshot["stages"][sk]["fight"]["draft"]
        moves = draft["moves"]
        recent = list(draft["recent"])
        for line in draft["lines"]:
            # 한 대리인의 실제 응답을 다음 대리인에게 전달한다.
            written = self.agents.write_lines(stage=sk, lines=[line], recent=recent[-40:])
            moves[line["i"]]["text"] = written.get(line["i"])
            recent.append(f'{line["speaker"]}의 대리인: {written[line["i"]]}')

        def apply(room):
            room["stages"][sk]["fight"].update(draft=None, prefix=[], queue=moves)
            room["next_at"] = time.time() + self.fight_delay
        return apply

    def speak(self, snapshot):
        """발언 하나를 대화방에 내보내고, 탈락 · 결론을 반영한다."""
        sk = cur_key(snapshot)

        def apply(room):
            stage = room["stages"][sk]
            fight = stage["fight"]
            move = fight["queue"].pop(0)
            pending = (move.get("effect") or {}).get("pending") or {}
            if pending.get("type") in ("result", "tie", "empty") and not pending.get("judged"):
                # 배포 전 저장된 결론도 먼저 판사에게 보낸다. 이전 규칙의 승자를 화면에 먼저 발표하지 않는다.
                move = {"who": "coord", "kind": "coord", "text": "대리인들의 의견을 AI 판사에게 전달할게요.",
                        "effect": {"pending": {"type": "judge"}}}
            say(room, sk, move)
            effect = move.get("effect") or {}
            if effect.get("out"):
                for ident in effect["out"]:
                    fight["out"][ident] = effect["why"]
                fight["alive"] = [ident for ident in fight["alive"] if ident not in effect["out"]]
            pending = effect.get("pending") or {}
            if pending.get("type") == "judge":
                stage["judgePending"] = True
            elif pending.get("type") == "discuss":
                fight["phase"] = "debate"  # 판사의 중재 발언 다음에는 지정된 대리인이 답한다.
            elif pending.get("type") == "result":
                finish(room, sk, pending["id"], "fight", pending["score"])
            elif pending.get("type") == "tie":
                start_tie(room, sk, pending["ids"], pending["score"])
            elif pending.get("type") == "empty":
                begin_fight(room, sk)
            if stage["phase"] == "fight" and fight["queue"]:
                room["next_at"] = time.time() + self.fight_delay
            elif stage["phase"] == "fight" and pending.get("type") != "discuss":
                # 모든 실제 발언이 게시된 뒤 판사가 읽는다. 중재 지시 직후에는 대리인이 먼저 응답한다.
                stage["judgePending"] = True
        return apply
