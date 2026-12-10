"""Durable room graph. Each node claims, computes outside the lock, then commits.

docs/langraph의 그래프를 방 단위로 돌린다. 항목(여행지 → 숙소 → 음식점)마다:

  resume ─ planner ─▶ (HITL ① 조건 입력) ─▶ research ─▶ verify ─▶ supervisor ⇄ personal_agent ─▶ speak
                                              │ Send × N                  │ 토론 종료
                                              ▼                           ▼
                                        personal_agent              judge ⇄ find_compromise
                                        (agent ⇄ tools)                   │ goal_met
                                                                          ▼
                             planner ◀─ reflect ◀─ (승인 ≤ 50%) ─ (HITL ② 승인 / 거부) ─ (승인 > 50%) ─▶ advance

사람의 입력을 기다리는 곳(HITL)에서 그래프가 끝난다. 할 일은 방에 저장된 상태에서 정해지므로(store.step_of),
입력이 오거나 프로세스가 다시 시작되면 실행기가 그 노드부터 이어 간다. 방 저장소가 Checkpointer, 방 코드가 thread_id다.
"""

import logging
import operator
import time
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from . import decisions
from .domain import STAGE_LABEL, Problem, josa
from .geo import GeoError, in_area
from .hotels import HotelsError
from .judge import case_for, earlier_concessions, goal_check, grounded, second_thought, settle
from .models import ModelError
from .places import PlacesError, distance_km
from .store import (DEST_COUNT, MAX_RETRIES, MAX_ROUNDS, PLACE_COUNT, REGION_KM, RESEARCH_PICKS, STAY_POOL,
                    adults_of, conds_by_pid, conds_of, cur_key, finish, give_up, leveled, new_debate,
                    pick_count, replan, say, shortlist_size, step_of, wakeup)
from .view import cand_line

log = logging.getLogger(__name__)

# 노드가 실패했을 때 화면에 알리는 자리. "다시 시도"를 누르면 저장된 노드부터 이어 간다
TURNS_EACH = 3  # 한 라운드에서 한 사람이 받아칠 수 있는 횟수
FIT = {"ok": "yes", "violate": "no", "unknown": "unknown"}
ERROR_STEP = {"planner": "questions", "research": "search", "verify": "search", "supervisor": "debate",
              "personal_agent": "debate", "speak": "debate", "judge": "judge", "find_compromise": "judge",
              "reflect": "judge", "advance": "judge"}
EXPECTED = (Problem, ModelError, PlacesError, HotelsError, GeoError)
# A restarted process may enter at any previously committed node.
ROUTES = {
    "planner": [],
    "research": ["verify"],
    "verify": ["supervisor", "personal_agent", "speak", "judge", "find_compromise"],
    "supervisor": ["personal_agent", "supervisor", "judge"],
    "personal_agent": ["speak"],
    "speak": ["speak", "personal_agent", "supervisor"],
    "judge": ["find_compromise", "reflect", "judge"],
    "find_compromise": ["judge"],
    "reflect": ["planner"],
    "advance": ["planner"],
}


class RunState(TypedDict, total=False):
    room: str
    next_step: str


class ResearchState(TypedDict, total=False):
    """조사 fan-out: 참여자마다 personal_agent를 하나씩 띄우고(Send), 찾은 후보를 reducer로 모은다"""
    jobs: list[dict]
    candidates: Annotated[list[dict], operator.add]


class AgentState(TypedDict, total=False):
    """SubGraph · personal_agent (참여자 1명분, mode = research)"""
    job: dict
    calls: list      # agent가 요청한 검색 (tool call). 비어 있으면 끝낸다
    found: list
    flags: dict
    tries: int


def _batchim(word):
    last = str(word).strip()[-1:]
    return bool(last) and "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 != 0


def _same(name):
    return " ".join(str(name).casefold().split())


class Workflow:
    def __init__(self, store, agents, places, hotels, geo, fx, images, *, fight_delay=2.4, close_delay=10.0, rng=None):
        self.store, self.agents = store, agents
        # rng: 다음에 누가 말할지를 뽑는 난수. None이면 가장 말하고 싶은 사람이 말한다 (시험에서 순서를 고정할 때)
        self.rng = rng
        self.places, self.hotels, self.geo, self.fx, self.images = places, hotels, geo, fx, images
        self.fight_delay, self.close_delay = max(0, fight_delay), max(0, close_delay)
        self.personal = self.build_personal_agent()
        self.researchers = self.build_research()
        self.compiled = self.build()

    def build(self):
        graph = StateGraph(RunState)
        graph.add_node("resume", self.resume)
        graph.add_edge(START, "resume")
        graph.add_conditional_edges("resume", lambda state: state["next_step"], [*ROUTES, END])
        for step, following in ROUTES.items():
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
        sk = cur_key(room)
        stage = room["stages"][sk]
        stage["error"] = {"step": ERROR_STEP[step], "message": str(error)}
        if step == "research":  # 다시 시도하면 조사를 처음부터 다시 한다
            for part in room["parts"]:
                part["st"][sk]["research"] = {"status": "run", "log": [], "cands": []}

    # ---------- planner: 항목별 공통 질문 ----------

    def planner(self, snapshot):
        sk = cur_key(snapshot)
        trip, picked = snapshot["trip"], snapshot["picked"]
        priced = sk == "stay" and self.hotels.ready and trip
        questions = self.agents.design_questions(
            stage=sk, origin=snapshot["origin"],
            dest=(picked.get("dest") or {}).get("name"), stay=(picked.get("stay") or {}).get("name"),
            trip=f'{trip["checkIn"]} 체크인, {trip["nights"]}박' if trip else None,
            price_basis=f"객실 1개 · 성인 {adults_of(snapshot)}명 기준 1박 최저가" if priced else None,
            # Reflexion: 지난 시도에서 쌓인 교훈으로 질문을 다시 만든다
            lessons=[item["text"] for item in snapshot["reflections"] if item["stage"] == sk])

        def apply(room):
            room["stages"][sk]["questions"] = questions
        return apply

    # ---------- personal_agent (mode = research): 내 사용자의 조건으로 후보를 조사한다 ----------

    def build_personal_agent(self):
        """SubGraph: START → agent ⇄ tools → END. agent가 검색을 요청하지 않으면 끝난다 (tools_condition)"""
        graph = StateGraph(AgentState)
        graph.add_node("agent", self.research_agent)
        graph.add_node("tools", self.research_tools)
        graph.add_edge(START, "agent")
        graph.add_conditional_edges("agent", lambda state: "tools" if state["calls"] else END, ["tools", END])
        graph.add_edge("tools", "agent")
        return graph.compile(name="personal_agent")

    def build_research(self):
        """supervisor의 조사 배정: 참여자 수만큼 personal_agent를 Send로 동시에 띄운다 (개수는 실행할 때 정해진다)"""
        def run(job):
            try:
                out = self.personal.invoke({"job": job, "calls": [], "found": [], "flags": {}, "tries": 0})
                result = {"pid": job["pid"], "cands": out["found"], "flags": out["flags"]}
            except EXPECTED as error:
                log.warning("[%s:research:%s] %s", job["room"]["id"], job["pid"], error)
                self.note(job, "note", "조사를 마치지 못했어요. 다른 대리인이 찾은 후보로 이어 갈게요.")
                result = {"pid": job["pid"], "cands": [], "flags": {}, "error": error}
            return {"candidates": [result]}

        graph = StateGraph(ResearchState)
        graph.add_node("personal_agent", run)
        graph.add_conditional_edges(START, lambda state: [Send("personal_agent", job) for job in state["jobs"]],
                                    ["personal_agent"])
        graph.add_edge("personal_agent", END)
        return graph.compile(name="research")

    def note(self, job, kind, text, items=None):
        """조사 과정을 그 참여자의 화면에 한 줄씩 남긴다 (조사가 끝나기 전에도 보인다)"""
        room_id, pid, sk, attempt = job["room"]["id"], job["pid"], job["stage"], job["attempt"]
        entry = {"kind": kind, "text": text, **({"items": items[:6]} if items else {})}

        def write(room):
            stage = room["stages"].get(sk)
            if not stage or stage["phase"] != "research" or stage["attempt"] != attempt:
                return
            for part in room["parts"]:
                if part["id"] == pid:
                    part["st"][sk]["research"]["log"].append(entry)
        try:
            self.store.update(room_id, write)
        except Problem:
            pass

    def research_agent(self, state):
        """agent: 무엇을 검색할지 정한다. 결과가 모자라면 한 번 더 넓게 찾는다"""
        job, tries, found = state["job"], state["tries"], state["found"]
        sk, snapshot, conds = job["stage"], job["room"], job["conds"]
        need = RESEARCH_PICKS[sk]
        if tries == 0:
            labels = [cond["label"] for cond in conds]
            self.note(job, "plan", f'{job["name"]} 님의 조건을 확인했어요.' if labels else "따로 조건이 없어 두루 찾아볼게요.",
                      labels)
            if sk == "dest":
                calls = self.agents.propose_destinations(origin=snapshot["origin"], conds=conds, count=need)
            else:
                stay = snapshot["picked"].get("stay") if sk == "food" else None
                calls = self.agents.plan_search(stage=sk, dest=snapshot["picked"]["dest"]["name"],
                                                stay=stay["name"] if stay else None, conds=conds)
        elif tries == 1 and sk != "dest" and len(found) < shortlist_size(snapshot, sk):
            # 조건이 좁아 후보가 모자라면 같은 여행지에서 범용 검색을 한 번 더 한다
            dest = snapshot["picked"]["dest"]["name"]
            wide = f"{dest} {'숙박시설' if sk == 'stay' else '음식점'}"
            calls = [] if _same(wide) in {_same(query) for query in job["asked"]} else [wide]
            if calls:
                self.note(job, "plan", "조건에 맞는 곳이 적어서 범위를 넓혀 볼게요.")
        else:
            calls = []
        return {"calls": calls, "tries": tries + 1}

    def research_tools(self, state):
        """tools: 검색을 실행한다 (여행지는 지도, 숙소는 Google 호텔, 음식점은 웹 검색)"""
        job, calls = state["job"], state["calls"]
        sk, snapshot = job["stage"], job["room"]
        asked = [call["name"] if sk == "dest" else call for call in calls]
        job["asked"].extend(asked)
        self.note(job, "search", "검색 중" if sk != "dest" else "지도에서 위치를 확인하는 중", asked)
        if sk == "dest":
            result = self.find_destinations(snapshot, calls)
        else:
            result = self.find_places(snapshot, sk, calls)
        pool = result.pop("pool")
        known = {cand["id"] for cand in state["found"]} | {_same(cand["name"]) for cand in state["found"]}
        fresh = [cand for cand in pool if cand["id"] not in known and _same(cand["name"]) not in known]
        # 앞의 몇 곳(RESEARCH_PICKS)은 내가 토론에 들고 가는 후보, 나머지는 공동 후보 목록을 채울 때 쓴다
        found = [*state["found"], *fresh][:DEST_COUNT if sk == "dest" else PLACE_COUNT]
        if fresh:
            self.note(job, "found", f"{len(fresh)}곳을 찾았어요.", [cand_line(cand) for cand in fresh])
        else:
            self.note(job, "found", "새로 찾은 곳이 없어요.")
        return {"calls": [], "found": found, "flags": {**state["flags"], **result}}

    def research(self, snapshot):
        """supervisor의 조사 배정 (rule-based): 전원의 personal_agent를 동시에 띄우고, 돌아온 후보를 pool로 합친다"""
        sk = cur_key(snapshot)
        found = {}
        if sk == "dest" and "originPlace" not in snapshot:
            origin, failed = self.locate_origin(snapshot["origin"])
            if origin or not failed:  # 오류로 못 찾았으면 다음에 다시 찾는다
                found["originPlace"] = snapshot["originPlace"] = origin
        jobs = [{"room": snapshot, "stage": sk, "attempt": snapshot["stages"][sk]["attempt"], "pid": part["id"],
                 "name": part["name"], "conds": leveled(part["st"][sk]), "asked": []} for part in snapshot["parts"]]
        answer = self.researchers.invoke({"jobs": jobs, "candidates": []}, {"max_concurrency": 4})
        order = {part["id"]: index for index, part in enumerate(snapshot["parts"])}
        results = sorted(answer["candidates"], key=lambda result: order[result["pid"]])

        # 한 사람의 후보로 쏠리지 않게 돌아가며 한 곳씩 넣는다. 같은 곳을 여럿이 찾았으면 한 번만 넣고 찾은 사람을 모두 적는다
        pool, seen = [], {}
        for rank in range(max((len(result["cands"]) for result in results), default=0)):
            for result in results:
                if rank >= len(result["cands"]):
                    continue
                cand = result["cands"][rank]
                key = seen.get(cand["id"]) or seen.get(_same(cand["name"]))
                if key:
                    if result["pid"] not in key["by"]:
                        key["by"].append(result["pid"])
                    continue
                if len(pool) >= (DEST_COUNT if sk == "dest" else PLACE_COUNT):
                    continue
                cand["by"] = [result["pid"]]
                seen[cand["id"]] = seen[_same(cand["name"])] = cand
                pool.append(cand)
        for result in results:
            found.update(result["flags"])
        if not pool:
            errors = [result["error"] for result in results if result.get("error")]
            if errors:
                raise errors[0]
            raise Problem(f"{STAGE_LABEL[sk]} 후보를 찾지 못했어요. 다시 시도해 주세요.", code="no_cands")
        # 행정 구역의 경계는 방에 한 번만 둔다 (숙소가 여행지 안인지 가릴 때 쓴다. 화면이나 AI에게는 보내지 않는다)
        areas = {cand["id"]: cand.pop("area") for cand in pool if cand.get("area")}
        pooled = {cand["id"] for cand in pool} | {_same(cand["name"]) for cand in pool}
        mine = {result["pid"]: [seen[cand["id"]]["id"] if cand["id"] in seen else seen[_same(cand["name"])]["id"]
                                for cand in result["cands"][:RESEARCH_PICKS[sk]]
                                if cand["id"] in pooled or _same(cand["name"]) in pooled] for result in results}

        def apply(room):
            stage = room["stages"][sk]
            room.update(found)
            room["areas"].update(areas)
            stage["pool"] = pool
            for cand in pool:
                room["cands"][cand["id"]] = cand
            for part in room["parts"]:
                progress = part["st"][sk]["research"]
                progress["cands"], progress["status"] = mine.get(part["id"], []), "done"
                names = [room["cands"][ident]["name"] for ident in progress["cands"]]
                progress["log"].append({"kind": "pick", "items": names,
                                        "text": f"토론에 {len(names)}곳을 들고 갈게요." if names
                                        else "내 조건에 맞는 곳을 찾지 못했어요. 다른 후보를 보고 얘기할게요."})
            stage["research"] = {"status": "verify"}
        return apply

    def locate(self, query, errors, any_kind=False):
        """지명의 위치는 OpenStreetMap에 먼저 묻는다 (geo.py). 못 찾았을 때는 Claude로 웹 검색을 한다."""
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

    def locate_origin(self, name):
        errors = []
        origin = self.locate(name, errors, any_kind=True)
        return ({key: value for key, value in origin.items() if key != "area"} if origin else None), bool(errors)

    def find_destinations(self, snapshot, proposed, *, confirmed_names=False):
        """AI가 제안한 여행지가 실제로 있는 곳인지 지도에서 확인하고 위치를 붙인다."""
        errors = []
        origin = snapshot.get("originPlace") or {}
        pool = {}
        for item in proposed:
            place = self.locate(item["query"], errors)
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
        return {"pool": list(pool.values())[:DEST_COUNT]}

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

    # ---------- 조건 검증표: supervisor가 쟁점을 뽑을 근거 ----------

    def verify_cells(self, snapshot, sk, pool):
        """검증표에서 비어 있는 칸만 채운다. 같은 조건을 여러 사람이 냈으면 한 번만 검증한다"""
        matrix = snapshot["stages"][sk]["matrix"]
        unique = {cond["vkey"]: {"key": cond["vkey"], "label": cond["label"], "type": cond["type"], "limit": cond["limit"]}
                  for cond in conds_of(snapshot, sk)}
        conds = [cond for key, cond in unique.items() if any(key not in matrix.get(cand["id"], {}) for cand in pool)]
        keys = {cond["key"] for cond in conds}
        cands = [cand for cand in pool if keys - set(matrix.get(cand["id"], {}))]
        if not conds or not cands:
            return {}
        return self.agents.verify(
            stage=sk, origin=snapshot["origin"], dest=(snapshot["picked"].get("dest") or {}).get("name"),
            cands=cands, conds=conds)

    def verify(self, snapshot):
        sk = cur_key(snapshot)
        cells = self.verify_cells(snapshot, sk, snapshot["stages"][sk]["pool"])

        def apply(room):
            stage = room["stages"][sk]
            for cand_id, row in cells.items():
                stage["matrix"].setdefault(cand_id, {}).update(row)
            stage["reverify"] = False
            if stage["phase"] == "research":
                stage["research"] = {"status": "done"}
                # 내 대리인이 무엇을 찾았는지 볼 틈을 두고 토론을 연다
                room["next_at"] = time.time() + self.fight_delay * 1.5
        return apply

    # ---------- supervisor: 토론 진행자 (과정만 맡는다. 내용 평가는 심판이 한다) ----------

    def supervisor(self, snapshot):
        """쟁점을 뽑고, 다음에 말할 대리인을 정하고, 토론을 끝낼 때를 정한다. 규칙으로만 움직인다 (AI를 부르지 않는다)"""
        sk = cur_key(snapshot)

        def apply(room):
            stage = room["stages"][sk]
            pids = [part["id"] for part in room["parts"]]
            names = {part["id"]: part["name"] for part in room["parts"]}
            now = time.time()
            if stage["phase"] == "research":
                # 조사가 끝났다: 토론을 연다. 첫 라운드는 전원이 자기가 조사한 후보를 들고 한 명씩 말한다
                # 앞 항목에서 더 많이 양보한 사람이 먼저 말한다
                owed = [pid for pid in earlier_concessions(room, sk)[1] if pid in pids]
                # 순서는 정해 두지 않는다: 첫마디만 정하고(양보한 사람이 있으면 그 사람), 그 뒤로는 말하고 싶은 사람이 말한다
                first = owed[0] if owed else self.rng.choice(pids) if self.rng else pids[0]
                stage["debate"] = {**new_debate(), "round": 1, "turns": [first], "parties": list(pids),
                                   "left": (2 if self.rng else 1) * len(pids) - 1}
                stage["phase"] = "debate"
                count = pick_count(room, sk)
                say(room, sk, {"who": "coord", "text": (
                    (f'{josa(STAGE_LABEL[sk], "을/를")} 정할게요. ' if count == 1 else f'{STAGE_LABEL[sk]} {count}곳을 정할게요. ')
                    + f'대리인들이 조사한 후보는 {len(stage["pool"])}곳이에요. '
                    + (f'지난번에 {", ".join(names[pid] for pid in owed)} 님이 더 많이 양보했으니 이번엔 먼저 들을게요. ' if owed else "")
                    + "대리인들이 서로 설득해 볼게요. 끼어들고 싶으면 아래에 적어 주세요.")})
                room["next_at"] = now + self.fight_delay * 0.5
                return
            debate = stage["debate"]
            if debate["closing"]:  # 끼어들 시간을 둔 뒤 심판에게 넘긴다
                stage["phase"] = "judge"
                return
            cands = {cand["id"]: cand for cand in stage["pool"]}
            picks = debate["picks"]
            issues = decisions.find_issues(stage["matrix"], cands, conds_by_pid(room, sk), picks)
            debate["issues"] = issues
            if decisions.agreed(picks, pids):
                closing = f'모두 {josa(cands[picks[pids[0]]]["name"], "으로/로")} 의견이 모였어요.'
                # 음식점을 여러 곳 정할 때도 토론은 한 곳을 두고 한다: 나머지 자리는 심판이 채운다
                left = pick_count(room, sk) - 1
                closing += f" 남은 {left}곳은 심판이 채울게요." if left else ""
            elif debate["round"] >= MAX_ROUNDS:
                closing = "충분히 주고받았어요. 남은 쟁점은 심판에게 넘길게요."
            elif debate["prev"] is not None and debate["prev"] == picks:
                closing = "더 얘기해도 입장이 바뀌지 않네요. 남은 쟁점은 심판에게 넘길게요."
            else:
                closing = None
            if closing:
                debate["closing"] = True
                say(room, sk, {"who": "coord", "text": f"{closing} 덧붙일 말이 있으면 지금 대리인에게 말해 주세요."})
                room["next_at"] = now + self.close_delay
                return
            # 다음 라운드: 쟁점의 당사자끼리 맞붙는다. 반대하는 쪽이 먼저 말하고, 그 뒤로는 지목받은 사람이 바로 받아친다
            # (speak가 한 차례가 끝날 때마다 다음 사람을 정한다). 쟁점 없이 미는 곳만 다르면 전원이 맞붙는다
            debate["prev"] = dict(picks)
            debate["round"] += 1
            against = list(dict.fromkeys(issue["against"] for issue in issues))
            parties = list(dict.fromkeys([*against, *(pid for issue in issues for pid in issue["supporters"])]))
            order = [pid for pid in parties if pid in pids] or pids[debate["round"] % len(pids):] + \
                pids[:debate["round"] % len(pids)]
            debate["parties"] = order if len(order) > 1 else pids
            spoke_last = (debate.get("last") or {}).get("who")
            if len(order) > 1 and order[0] == spoke_last:  # 방금 말한 사람이 또 먼저 말하지 않게 한다
                order = [*order[1:], order[0]]
            # 한 사람이 세 번까지 받아칠 수 있다 (공격 → 설득 → 거래)
            first = self.next_speaker(room, sk, debate["parties"], lean=order[0]) if self.rng else order[0]
            debate["turns"], debate["left"], debate["holds"] = [first], TURNS_EACH * len(debate["parties"]) - 1, 0
            if issues:
                lines = [f'{josa(cands[issue["cand"]]["name"], "은/는")} {names[issue["against"]]} 님이 바라는 '
                         f'‘{issue["conds"][0]["label"]}’{"과" if _batchim(issue["conds"][0]["label"]) else "와"} 안 맞아요'
                         for issue in issues[:2]]
                text = f'아직 안 풀린 게 있어요. {" / ".join(lines)}. 서로 설득해 보세요.'
            else:
                chosen = list(dict.fromkeys(cands[pick]["name"] for pick in picks.values() if pick in cands))
                text = f'미는 곳이 아직 달라요: {" · ".join(chosen)}. 서로 설득해 보세요.'
            say(room, sk, {"who": "coord", "text": text})
            room["next_at"] = now + self.fight_delay * 0.5
        return apply

    # ---------- personal_agent (mode = debate): 한 번에 한 명씩, 앞의 말을 읽고 답한다 ----------

    def turn_for(self, room, sk, part):
        """대리인 한 명이 이번 차례에 보는 것: 내 조건, 후보별 검증 결과, 지금까지의 대화, 배정된 쟁점"""
        stage = room["stages"][sk]
        debate, matrix, pool = stage["debate"], stage["matrix"], stage["pool"]
        names = {p["id"]: p["name"] for p in room["parts"]}
        mine = leveled(part["st"][sk])
        others = [cond for p in room["parts"] if p["id"] != part["id"] for cond in leveled(p["st"][sk])]
        own = part["st"][sk]["research"]["cands"]
        said = [index for index, m in enumerate(debate["msgs"]) if m["who"] == part["id"]]
        since = debate["msgs"][said[-1] + 1:] if said else debate["msgs"]
        gave, owed = earlier_concessions(room, sk)
        favorite = decisions.favorite_of(matrix, mine, pool, own)
        persona = part["persona"]

        def speaker(message):
            return ("진행자" if message["who"] == "coord" else "심판" if message["who"] == "judge"
                    else f'{names.get(message["who"], "?")}의 대리인')

        candidates = []
        for cand in pool:
            candidates.append({
                "id": cand["id"], "name": cand["name"], "info": cand_line(cand),
                "researched_by": [names[pid] for pid in cand.get("by") or [] if pid in names] or ["심판"],
                "mine": [{"want": c["label"], "firm": c["level"] == "must", "fit": FIT[decisions.stat(matrix, c, cand)],
                          "basis": (decisions.cell_of(matrix, c, cand) or {}).get("basis", "")} for c in mine],
                "bad_for_others": [{"who": names[c["pid"]], "want": c["label"], "firm": c["level"] == "must"}
                                   for c in others if decisions.stat(matrix, c, cand) == "violate"],
                "good_for_others": [{"who": names[c["pid"]], "want": c["label"], "firm": c["level"] == "must",
                                     "basis": (decisions.cell_of(matrix, c, cand) or {}).get("basis", "")}
                                    for c in others if decisions.stat(matrix, c, cand) == "ok"],
            })
        issues = []
        for issue in debate["issues"]:
            if part["id"] == issue["against"] or part["id"] in issue["supporters"]:
                cand = next(c for c in pool if c["id"] == issue["cand"])
                issues.append({"place": cand["name"], "who_minds": names[issue["against"]],
                               "because": [c["label"] for c in issue["conds"]],
                               "wont_give_up": any(c["level"] == "must" for c in issue["conds"])})
        return {
            "stage": sk, "round": debate["round"], "max_rounds": MAX_ROUNDS,
            # 이 항목에서 정할 곳의 수 (음식점만 여러 곳일 수 있다). 토론은 그중 가장 먼저 정할 한 곳을 두고 한다
            "places_to_pick": pick_count(room, sk),
            "opening": not any(m["who"] == part["id"] for m in debate["msgs"]),
            "speaker": {"name": part["name"], "intensity": persona["intensity"], "tone": persona["tone"],
                        **({"style": persona["style"]} if persona["style"] else {})},
            "wants": [{"want": c["label"], "firm": c["level"] == "must"} for c in mine],
            "my_research": [cand["name"] for cand in pool if cand["id"] in own],
            "suggested_pick": favorite["id"] if favorite else "none",
            "my_pick": debate["picks"].get(part["id"]) or "none",
            "others": [{"name": p["name"], "pick_id": debate["picks"].get(p["id"]) or "none",
                        "pick": next((c["name"] for c in pool if c["id"] == debate["picks"].get(p["id"])), None),
                        "wants": [{"want": c["label"], "firm": c["level"] == "must"} for c in leveled(p["st"][sk])]}
                       for p in room["parts"] if p["id"] != part["id"]],
            "open_points": issues,
            # 내가 마지막으로 말한 뒤에 친구들이 한 말: 이 말에 답한다
            "heard": [{"who": names[m["who"]], "text": m["text"]}
                      for m in ([m for m in since if m["kind"] == "agent"]
                                or [m for m in debate["msgs"] if m["kind"] == "agent" and m["who"] != part["id"]][-3:])][-6:],
            "my_lines": [m["text"] for m in debate["msgs"] if m["who"] == part["id"]][-8:],
            "my_turns": sum(1 for m in debate["msgs"] if m["who"] == part["id"] and m.get("move")),
            "turns_left": debate.get("left", 0),
            # 아무도 대꾸하기 전에 내가 한마디 더 얹는 차례인가
            "following_up": (debate.get("last") or {}).get("who") == part["id"],
            # 앞 항목에서 내가 내려놓은 것: 이번에 돌려받자고 말할 수 있다
            "gave_up_before": [f'{STAGE_LABEL[item["stage"]]}: {item["label"]}' for item in gave.get(part["id"], [])],
            "owed": part["id"] in owed,
            "announce": debate.get("reopened") == part["id"],
            # 사용자가 토론 중에 남긴 부탁: 항목이 끝날 때까지 기억한다. new_notes는 아직 반영하지 않은 것
            "user_notes": debate["notes"].get(part["id"], []),
            "new_notes": debate["notes"].get(part["id"], [])[debate.get("told", {}).get(part["id"], 0):],
            "candidates": candidates,
            "recent": [f'{speaker(m)}: {m["text"]}' for m in debate["msgs"][-24:] if m["kind"] != "search"],
        }

    def personal_agent(self, snapshot):
        """이번 차례 대리인의 말을 쓴다. 필요하면 그 자리에서 검색하고(agent ⇄ tools), 권하는 곳의 사진을 찾는다"""
        sk = cur_key(snapshot)
        stage = snapshot["stages"][sk]
        debate = stage["debate"]
        pid = debate["turns"][0]
        part = next(p for p in snapshot["parts"] if p["id"] == pid)
        turn = self.turn_for(snapshot, sk, part)
        out = self.agents.debate_turn(turn)
        looked = None
        if out["lookup"]:
            # tools: 대화 중 실시간 웹 검색. 못 찾으면 못 찾았다고 알려 주고 다시 말하게 한다
            try:
                found = self.places.lookup(out["lookup"])
            except EXPECTED:
                found = None
            looked = {"who": pid, "kind": "search", "text": out["lookup"],
                      **({"source": found["source"]} if found and found.get("source") else {})}
            out = self.agents.debate_turn({**turn, "looked_up": True, "lookup_query": out["lookup"],
                                           "lookup_result": found["text"] if found else "검색으로 확인하지 못했어요."})
        if not out["messages"]:
            raise ModelError("대리인이 할 말을 쓰지 못했어요. 다시 시도해 주세요.", "bad_output")
        # 장소 카드는 같은 대리인이 같은 곳을 다시 꺼낼 때는 붙이지 않는다
        shown = {m.get("card") for m in debate["msgs"] if m["who"] == pid}
        card = out["card"] or (out["pick"] if turn["opening"] else None)
        card = card if card and card not in shown else None
        image = None
        if card and not snapshot["cands"][card].get("image"):
            image = self.images.find(snapshot["cands"][card], (snapshot["picked"].get("dest") or {}).get("name"))

        # 누구의 말에 답하는가: 그 사람의 마지막 말을 말풍선 위에 인용으로 붙이고, 그 사람이 다음에 받아친다
        to_pid = next((p["id"] for p in snapshot["parts"] if p["name"] == out["to"] and p["id"] != pid), None)
        quoted = next((m["text"] for m in reversed(debate["msgs"]) if m["who"] == to_pid and m["kind"] == "agent"), None)

        def apply(room):
            current = room["stages"][sk]["debate"]
            current["turns"].pop(0)
            current["queue"] = [*([looked] if looked else []),
                                *({"who": pid, "text": text, **({"card": card} if card and index == 0 else {})}
                                  for index, text in enumerate(out["messages"]))]
            if quoted and not turn["opening"]:
                current["queue"][1 if looked else 0]["re"] = {"who": to_pid, "text": quoted[:60]}
            current["queue"][-1]["move"] = out["move"]
            before = current.get("last") or {}
            current["turn_no"] = current.get("turn_no", 0) + 1
            current.setdefault("spoke", {})[pid] = current["turn_no"]
            current["last"] = {"who": pid, "to": to_pid, "move": out["move"],
                               "streak": before.get("streak", 0) + 1 if before.get("who") == pid else 1}
            current["holds"] = current.get("holds", 0) + 1 if out["move"] == "hold" else 0
            if out["pick"]:  # 미는 후보는 말을 다 한 뒤에 바뀐다 (말하기 전에 화면에 먼저 보이지 않게 한다)
                current["queue"][-1]["pick"] = out["pick"]
            current.setdefault("told", {})[pid] = len(turn["user_notes"])
            if current.get("reopened") == pid:
                current["reopened"] = None
            if image:
                room["cands"][card]["image"] = image
            room["next_at"] = time.time() + self.pause(current["queue"][0]["text"])
        return apply

    def pause(self, text):
        """말풍선 사이의 틈: 읽고 쓰는 시간만큼, 긴 말일수록 조금 더 둔다"""
        return self.fight_delay * (0.5 + min(len(text), 90) / 75) * (self.rng.uniform(0.7, 1.35) if self.rng else 1)

    def speak(self, snapshot):
        """말풍선 하나를 대화방에 내보낸다"""
        sk = cur_key(snapshot)

        def apply(room):
            debate = room["stages"][sk]["debate"]
            bubble = debate["queue"].pop(0)
            say(room, sk, bubble)
            if bubble.get("pick"):
                debate["picks"][bubble["who"]] = bubble["pick"]
            if not debate["queue"] and not debate["turns"] and debate.get("left", 0) > 0:
                # 한 차례가 끝났다: 의견이 모였거나 모두 버티기만 하면 라운드를 끝내고, 아니면 받아칠 사람을 정한다
                pids = [part["id"] for part in room["parts"]]
                parties = debate.get("parties") or pids
                if decisions.agreed(debate["picks"], pids) or debate.get("holds", 0) >= len(parties):
                    debate["left"] = 0
                else:
                    debate["turns"] = [self.next_speaker(room, sk, parties)]
                    debate["left"] -= 1
            # 남은 말풍선이 있으면 이어서, 없으면 다음 사람이 읽고 답할 틈을 둔다
            # 사람마다 답하는 속도가 다르다: 틈의 길이도 그때그때 다르게 둔다
            gap = self.fight_delay * (self.rng.uniform(0.25, 1.3) if self.rng else 0.6)
            room["next_at"] = time.time() + (self.pause(debate["queue"][0]["text"]) if debate["queue"] else gap)
        return apply

    def next_speaker(self, room, sk, parties, lean=None):
        """다음에 누가 말할까. 순서는 정해져 있지 않다: 사람마다 '지금 말하고 싶은 정도'를 재고 그 크기만큼의 확률로 뽑는다.

        지목받은 사람은 대꾸하고 싶고, 오래 조용했던 사람과 아직 한마디도 안 한 사람은 끼어들고 싶고,
        주장이 센 사람은 더 자주 끼어든다. 방금 말한 사람이 한마디 더 얹을 수도 있다 (연달아 두 번까지).
        lean: 이번에 먼저 말할 만한 사람 (쟁점에서 반대하는 쪽). rng가 없으면 가장 말하고 싶은 사람이 말한다.
        """
        debate = room["stages"][sk]["debate"]
        last = debate.get("last") or {}
        spoke, turn_no = debate.get("spoke") or {}, debate.get("turn_no", 0)
        intensity = {part["id"]: part["persona"].get("intensity", 5) for part in room["parts"]}
        silent = [pid for pid in parties if pid not in spoke]
        if silent and debate.get("left", 0) <= len(silent):  # 아직 한마디도 못 한 사람이 있으면 남은 차례는 그 사람들 것이다
            parties = silent
        urge = {}
        for pid in parties:
            if pid == last.get("who"):
                want = 0.8 if last.get("streak", 1) < 2 and len(parties) > 1 else 0.0
            else:
                want = 1.0 + 0.4 * min(turn_no - spoke.get(pid, 0), 4)
                want += 3.0 if pid not in spoke else 0.0
                want += 2.5 if pid == last.get("to") else 0.0
                want += 1.0 if pid == lean else 0.0
            urge[pid] = want * (0.6 + 0.08 * intensity.get(pid, 5))
        if not any(urge.values()):
            return parties[0]
        if self.rng is None:
            return max(parties, key=lambda pid: urge[pid])
        return self.rng.choices(parties, weights=[urge[pid] for pid in parties])[0]

    # ---------- judge (심판 SubGraph): evaluate → (compromise) → select_top3 → Goal 점검 ----------

    def judge(self, snapshot):
        sk = cur_key(snapshot)
        case = case_for(snapshot)
        verdict = goal = None
        if case["max_recommendations"]:
            verdict = self.agents.judge(case)
            if verdict["action"] == "recommend":
                doubt = second_thought(verdict, case)
                if doubt:  # 누가 봐도 더 나은 후보를 제쳤으면 이유를 대거나 순서를 바꾸게 한다
                    verdict = self.agents.judge({**case, "allowed_actions": ["recommend"], "review_note": doubt})
                verdict = settle(verdict, case)  # 대리인들이 합의했으면 그곳이 1순위다 (심판은 정리만 한다)
                goal = goal_check(verdict, case)
                if not goal["goal_met"]:  # 근거 인용이 빠졌으면 한 번 더 묻는다
                    verdict = settle(self.agents.judge({**case, "allowed_actions": ["recommend"]}), case)
                    goal = goal_check(verdict, case)
        else:
            goal = {"G2": False, "G3": False, "goal_met": False, "detail": "출처가 확인된 후보가 없어요."}
        # 추천한 후보는 사진과 함께 보여 준다 (대화에 카드로 나온 적이 없는 후보, 심판이 새로 찾은 후보)
        photos = {}
        if verdict and verdict["action"] == "recommend":
            dest = (snapshot["picked"].get("dest") or {}).get("name")
            for ident in verdict["candidate_ids"]:
                if not snapshot["cands"][ident].get("image"):
                    photos[ident] = self.images.find(snapshot["cands"][ident], dest)

        def apply(room):
            stage = room["stages"][sk]
            for ident, image in photos.items():
                if image:
                    room["cands"][ident]["image"] = image
            if verdict and verdict["action"] == "search_compromise":
                stage["compromise"] = {"status": "pending", "searches": verdict["searches"]}
                return
            stage["judge"] = {**(verdict or {"action": "recommend", "candidate_ids": [], "ranking": []}),
                              "goal": goal, "at": time.time()}
            if not goal["goal_met"]:
                # G2 · G3 미달 (goal_met = False) → reflect
                stage["reflect"] = {"why": "goal", "detail": goal["detail"]}
                stage["phase"] = "reflect"
                say(room, sk, {"who": "coord", "text": f'심판의 후보가 기준을 채우지 못했어요. {goal["detail"]} 다시 계획할게요.'})
                return
            say(room, sk, {"who": "judge", "text": verdict["rationale"], "explanation": verdict["explanation"]})
            # HITL ②: 각자 승인 / 거부를 누를 때까지 멈춘다
            stage["review"] = {"cands": list(verdict["candidate_ids"]), "votes": {}, "reasons": {}}
            stage["phase"] = "review"
        return apply

    def find_compromise(self, snapshot):
        """compromise: 절충 후보를 실제로 찾아 새 후보만 검증한 뒤 심판에게 돌려준다."""
        sk = cur_key(snapshot)
        stage = snapshot["stages"][sk]
        searches = stage["compromise"]["searches"]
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
            names = {_same(cand["name"]) for cand in stage["pool"]}
            for cand in found.pop("pool"):
                if cand["id"] in ids or _same(cand["name"]) in names or not self.in_compromise_region(snapshot, sk, cand):
                    continue
                cand["by"] = []  # 대리인이 아니라 심판이 찾은 후보
                additions.append(cand)
                ids.add(cand["id"])
                names.add(_same(cand["name"]))
                if len(additions) == shortlist_size(snapshot, sk):
                    break
            if additions:
                matrix = self.verify_cells({**snapshot, "stages": {**snapshot["stages"], sk: {**stage, "matrix": {}}}},
                                           sk, additions)
                status = "found"
        except EXPECTED as error:
            log.warning("[%s] 절충 후보를 더 확인하지 못했어요: %s", sk, error)
            additions, matrix, found, status = [], {}, {}, "unavailable"

        areas = {cand["id"]: cand.pop("area") for cand in additions if cand.get("area")}

        def apply(room):
            stage = room["stages"][sk]
            stage["compromise"] = {"status": status}
            if additions:
                room["areas"].update(areas)
                for cand in additions:
                    room["cands"][cand["id"]] = cand
                stage["pool"].extend(additions)
                stage["matrix"].update(matrix)
                if found.get("stayPriced"):
                    room["stayPriced"] = True
                say(room, sk, {"who": "coord", "text": (
                    f'심판이 절충 후보를 더 찾았어요: {", ".join(cand["name"] for cand in additions)}.')})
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

    # ---------- reflect (Reflexion · 교훈 누적) · advance (확정 저장 · index + 1) ----------

    def reflect(self, snapshot):
        sk = cur_key(snapshot)
        stage = snapshot["stages"][sk]
        names = {part["id"]: part["name"] for part in snapshot["parts"]}
        verdict, review = stage["judge"] or {}, stage["review"] or {"cands": [], "votes": {}, "reasons": {}}
        ids = verdict.get("candidate_ids") or []
        counted = decisions.tally(review["votes"], ids, len(snapshot["parts"]))

        def name_of(ident):
            return snapshot["cands"][ident]["name"]

        lesson = self.agents.reflect({
            "stage": sk, "attempt": stage["attempt"] + 1, "max_attempts": MAX_RETRIES,
            "why": stage["reflect"],
            "participants": len(snapshot["parts"]),
            "candidates": [{"name": name_of(row["id"]), "why": row["why"], "approvals": counted["counts"].get(row["id"], 0)}
                           for row in verdict.get("ranking") or []],
            "votes": [{"participant": names[pid], "approved": [name_of(i) for i in ids if ballot.get(i) is True],
                       "rejected": [{"candidate": name_of(i), "reason": why.get(i, "")}
                                    for i in ids if ballot.get(i) is False]}
                      for pid, ballot in review["votes"].items()
                      for why in [decisions.reject_reasons(review, pid)]],
            "conditions": [{"owner": names[c["pid"]], "label": c["label"], "level": c["level"]}
                           for c in conds_of(snapshot, sk)],
            "lessons": [item["text"] for item in snapshot["reflections"] if item["stage"] == sk],
        })

        def apply(room):
            current = room["stages"][sk]
            current["attempt"] += 1  # retry_count + 1
            room["reflections"].append({"stage": sk, "attempt": current["attempt"], "why": current["reflect"]["why"],
                                        "text": lesson, "at": time.time()})
            if current["attempt"] >= MAX_RETRIES:
                give_up(room, sk, lesson, voted=current["reflect"]["why"] != "goal")  # 자동으로 확정하면 G1을 어긴다: 확정하지 않고 끝낸다
            else:
                replan(room, sk)
        return apply

    def advance(self, snapshot):
        sk = cur_key(snapshot)

        def apply(room):
            stage = room["stages"][sk]
            finish(room, sk, stage.get("winners") or [stage["winner"]])  # winner: 이 기능 전에 저장된 방
        return apply


__all__ = ["Workflow", "grounded"]
