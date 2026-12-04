"""테스트용 가짜 AI와 가짜 장소 데이터.

실제 서비스에서는 쓰이지 않는다. 키 없이도 진행 흐름과 조율 규칙을 검증하려고 둔다.

가짜 AI가 알아듣는 말 (질문지 직접 입력이나 대화에 쓴다)
  want:오션뷰            → 원하는 것
  avoid:비행기           → 피하고 싶은 것 (조건 이름은 "비행기 제외")
  max:1박 요금:100000:원 → 숫자 한도
개입: "loosen:0:120000" "to_flex:1" "to_must:0" "add" "tone:2" "intensity:9" "style:사투리" (세미콜론으로 여러 개)
"""

import logging
import re
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from travel_app import create_app
from travel_app.domain import number
from travel_app.fx import Fx
from travel_app.geo import Geo
from travel_app.hotels import Hotels
from travel_app.places import Places
from travel_app.store import part_of
from travel_app.view import build_view


# 일부러 일으킨 오류의 기록으로 테스트 출력이 덮이지 않게 한다
logging.getLogger("travel_app").setLevel(logging.CRITICAL)


def _dest(ident, name, lat, lng, tags, nums):
    return {"id": ident, "name": name, "lat": lat, "lng": lng, "tags": tags, "nums": nums}


DESTS = [
    _dest("d-gn", "강릉", 37.75, 128.88, ["바다", "휴양"], {"편도 이동 시간": 2}),
    _dest("d-sc", "속초", 38.2, 128.59, ["바다", "산"], {"편도 이동 시간": 2.5}),
    _dest("d-bs", "부산", 35.18, 129.07, ["바다", "도시", "붐빔"], {"편도 이동 시간": 3}),
    _dest("d-jj", "전주", 35.82, 127.15, ["역사", "도시"], {"편도 이동 시간": 2}),
    _dest("d-jeju", "제주", 33.5, 126.53, ["바다", "산", "휴양", "비행기", "붐빔"], {"편도 이동 시간": 3.5}),
    _dest("d-gp", "가평", 37.83, 127.51, ["산", "휴양", "차 필요"], {"편도 이동 시간": 1.5}),
]
ORIGIN = {"id": "o-seoul", "name": "서울", "lat": 37.56, "lng": 126.97}


# 숙소: 요금을 모르는 곳(None)도 섞어 둔다. 실제 Google 데이터에는 숙박 요금이 없는 경우가 많다
def _stay(dest, n, name, price, tags):
    return {"id": f"s-{dest}-{n}", "dest": dest, "name": name, "tags": tags,
            "nums": {} if price is None else {"1박 요금": price}}


def _food(dest, n, name, price, tags):
    return {"id": f"f-{dest}-{n}", "dest": dest, "name": name, "tags": tags, "nums": {"1인 식사 예산": price}}


PLACES = []
for _d in DESTS:
    _n = _d["name"]
    PLACES += [
        _stay(_n, 1, f"{_n} 바다호텔", 130000, ["호텔", "오션뷰", "조식"]),
        _stay(_n, 2, f"{_n} 바다펜션", 95000, ["펜션", "오션뷰", "바비큐"]),
        _stay(_n, 3, f"{_n} 한옥스테이", 110000, ["한옥", "조식"]),
        _stay(_n, 4, f"{_n} 게스트하우스", 45000, ["게스트하우스", "공용 욕실"]),
        _stay(_n, 5, f"{_n} 비밀리조트", None, ["리조트", "수영장"]),
        _food(_n, 1, f"{_n} 순두부집", 11000, ["한식", "단체석"]),
        _food(_n, 2, f"{_n} 횟집", 35000, ["해산물", "날것", "단체석"]),
        _food(_n, 3, f"{_n} 칼국수", 9000, ["면", "매운 음식"]),
        _food(_n, 4, f"{_n} 한우구이", 38000, ["고기", "조용한 곳"]),
        _food(_n, 5, f"{_n} 파스타", 19000, ["양식", "조용한 곳"]),
    ]
ATTR = {item["id"]: item for item in [*DESTS, *PLACES]}
for _d in DESTS:
    ATTR[f'osm:{_d["id"]}'] = _d  # 여행지는 OpenStreetMap에서 찾으므로 후보 id가 osm:으로 시작한다


def _raw(item, lat, lng):
    return {"id": item["id"], "displayName": {"text": item["name"]},
            "formattedAddress": f'{item.get("dest") or item["name"]} 어딘가',
            "location": {"latitude": lat, "longitude": lng},
            "primaryTypeDisplayName": {"text": (item.get("tags") or [""])[0]},
            "googleMapsUri": f'https://maps.example/{item["id"]}',
            "rating": 4.3, "userRatingCount": 120, "businessStatus": "OPERATIONAL"}


def hotels_fetch(calls=None):
    """가짜 Google 호텔(SerpApi): 요청 파라미터를 받아 응답 본문을 돌려준다.

    요금을 모르는 숙소(비밀리조트)는 목록에 없다. 실제로도 Google 호텔에 없는 숙소는 요금을 붙이지 못한다.
    """
    def fetch(params):
        if calls is not None:
            calls.append(params)
        dest = next((d for d in DESTS if params["q"].startswith(d["name"])), None)
        if not dest:
            return {"properties": []}
        nights = (date.fromisoformat(params["check_out_date"]) - date.fromisoformat(params["check_in_date"])).days
        # Google 호텔에만 있는 숙소도 하나 섞는다 (Google Places 검색에는 안 나온 곳)
        only = {"type": "hotel", "name": f'{dest["name"]} 호텔온리', "property_token": f'tok-{dest["id"]}',
                "gps_coordinates": {"latitude": dest["lat"] + 0.02, "longitude": dest["lng"] + 0.02},
                "overall_rating": 4.12, "reviews": 80, "rate_per_night": {"extracted_lowest": 70000},
                "total_rate": {"extracted_lowest": 70000 * nights}, "amenities": ["수영장", "조식"]}
        # 직선거리로는 가깝지만 이웃 지역에 있는 숙소 (약 22km)
        far = {"type": "hotel", "name": "이웃도시 호텔", "property_token": f'far-{dest["id"]}',
               "gps_coordinates": {"latitude": dest["lat"] + 0.2, "longitude": dest["lng"]},
               "rate_per_night": {"extracted_lowest": 30000}, "amenities": []}
        listed = [{"type": "hotel", "name": p["name"],
                   "gps_coordinates": {"latitude": dest["lat"] + 0.01, "longitude": dest["lng"] + 0.01},
                   "rate_per_night": {"lowest": "", "extracted_lowest": p["nums"]["1박 요금"]},
                   "total_rate": {"lowest": "", "extracted_lowest": p["nums"]["1박 요금"] * nights},
                   "amenities": p["tags"][1:]}
                  for p in PLACES if p["dest"] == dest["name"] and p["id"].startswith("s-") and "1박 요금" in p["nums"]]
        return {"properties": [*listed, only, far]}
    return fetch


def geo_fetch(calls=None):
    """가짜 OpenStreetMap(Nominatim): 요청 파라미터를 받아 결과 목록을 돌려준다. 출발지와 여행지의 위치만 안다"""
    def fetch(params):
        if calls is not None:
            calls.append(params)
        q = params["q"]
        hit = ORIGIN if q == ORIGIN["name"] else next((d for d in DESTS if d["name"] in q), None)
        if not hit:
            return []
        return [{"osm_type": "", "osm_id": hit["id"], "name": hit["name"], "display_name": f'{hit["name"]}, 대한민국',
                 "lat": str(hit["lat"]), "lon": str(hit["lng"]), "category": "boundary", "type": "administrative",
                 "importance": 0.6}]
    return fetch


def places_fetch(calls=None):
    """가짜 Google Places: Text Search 요청 본문을 받아 places 목록을 돌려준다"""
    def fetch(body, mask=None):
        if calls is not None:
            calls.append(body)
        q = body["textQuery"]
        if body.get("includedType") in ("lodging", "restaurant"):
            dest = next((d for d in DESTS if q.startswith(d["name"])), None)
            prefix = "s-" if body["includedType"] == "lodging" else "f-"
            return [_raw(p, dest["lat"] + 0.01, dest["lng"] + 0.01)
                    for p in PLACES if dest and p["dest"] == dest["name"] and p["id"].startswith(prefix)]
        if q == ORIGIN["name"]:
            return [_raw(ORIGIN, ORIGIN["lat"], ORIGIN["lng"])]
        dest = next((d for d in DESTS if d["name"] in q), None)
        return [_raw(dest, dest["lat"], dest["lng"])] if dest else []
    return fetch


# 질문지 선택지(사람이 읽는 말) → 가짜 AI가 알아듣는 표기
SAY = {
    "바다": "want:바다", "산·자연": "want:산", "도시·핫플": "want:도시", "역사·문화": "want:역사", "휴양·힐링": "want:휴양",
    "2시간": "max:편도 이동 시간:2:시간", "3시간": "max:편도 이동 시간:3:시간",
    "비행기": "avoid:비행기", "차가 꼭 필요한 곳": "avoid:차 필요", "사람 많은 곳": "avoid:붐빔",
    "10만 원": "max:1박 요금:100000:원", "15만 원": "max:1박 요금:150000:원",
    "오션뷰": "want:오션뷰", "조식": "want:조식", "바비큐": "want:바비큐", "수영장": "want:수영장", "공용 욕실": "avoid:공용 욕실",
    "해산물": "avoid:해산물", "매운 음식": "avoid:매운 음식", "날것(회)": "avoid:날것",
    "2만 원": "max:1인 식사 예산:20000:원", "3만 원": "max:1인 식사 예산:30000:원",
    "한식": "want:한식", "고기": "want:고기", "면": "want:면", "양식": "want:양식",
}
QUESTIONS = {
    "dest": [("어떤 여행을 원하세요?", True, ["바다", "산·자연", "도시·핫플", "역사·문화", "휴양·힐링"]),
             ("이동 시간은 편도 얼마까지 괜찮으세요?", False, ["2시간", "3시간"]),
             ("피하고 싶은 게 있나요?", True, ["비행기", "차가 꼭 필요한 곳", "사람 많은 곳"])],
    "stay": [("1박 요금은 얼마까지 괜찮으세요?", False, ["10만 원", "15만 원"]),
             ("있었으면 하는 게 있나요?", True, ["오션뷰", "조식", "바비큐", "수영장"]),
             ("피하고 싶은 게 있나요?", True, ["공용 욕실"])],
    "food": [("피하고 싶은 음식이 있나요?", True, ["해산물", "매운 음식", "날것(회)"]),
             ("1인 예산은 얼마까지?", False, ["2만 원", "3만 원"]),
             ("어떤 음식이 끌리세요?", True, ["한식", "고기", "면", "양식"])],
}


def parse_conds(text):
    out = []
    for word in (part.strip() for part in re.split(r"[,;]", str(text))):
        kind, a, b, c = ([part.strip() for part in SAY.get(word, word).split(":")] + [""] * 4)[:4]
        if kind == "want" and a:
            out.append({"label": a, "type": "want", "limit": None})
        elif kind == "avoid" and a:
            out.append({"label": f"{a} 제외", "type": "avoid", "limit": None})
        elif kind in ("max", "min") and a and (number(b) or 0) > 0:
            out.append({"label": "", "type": "limit", "limit": {"name": a, "value": number(b), "unit": c, "dir": kind}})
    return out


class FakeModel:
    """가짜 AI. fail(task, payload)이 True를 돌려주면 그 호출은 실패한다 (AI 오류 상황 테스트용).

    calls에 호출한 task 이름이 쌓인다. forget(답)이 True인 답은 조건 정리에서 빠뜨린다 (AI가 조건을 빼먹는 상황).
    edit(task, payload, out)으로 응답을 고칠 수 있다.
    """

    provider = "mock"

    def __init__(self, *, calls=None, fail=None, forget=None, priced=False, edit=None, delay=0):
        self.calls, self.fail, self.forget, self.priced, self.edit, self.delay = calls, fail, forget, priced, edit, delay

    def status(self):
        return {"ready": True, "provider": "mock", "text": "테스트용 가짜 AI"}

    def generate(self, task, *, payload=None, **_):
        if self.delay:
            time.sleep(self.delay)
        if self.calls is not None:
            self.calls.append(task)
        if self.fail and self.fail(task, payload):
            raise RuntimeError("가짜 AI 오류")
        out = getattr(self, task)(payload)
        if self.edit:
            self.edit(task, payload, out)
        return out

    def designQuestions(self, p):
        return {"questions": [{"question": question, "hint": "", "multi": multi, "options": options,
                               "none": "상관없어요", "other": "직접 입력"}
                              for question, multi, options in QUESTIONS[p["stage"]]]}

    def chatReply(self, p):
        said = sum(1 for message in p["chat"] if message["role"] == "user")
        if said >= 2:
            return {"reply": "조건을 정리해 드릴게요.", "done": True}
        return {"reply": "더 알려주실 게 있나요?" if said else "어떤 조건이 있으세요?", "done": False}

    def extractConditions(self, p):
        # 질문지 답변은 번호(from)를 붙여, 대화에서 나온 조건은 -1로 돌려준다
        parts = [("" if self.forget and self.forget(r["a"]) else r["a"], i) for i, r in enumerate(p["recap"])]
        parts.append((",".join(m["text"] for m in p["chat"] if m["role"] == "user"), -1))
        return {"conditions": [
            {"label": c["label"], "type": c["type"], "limit_name": (c["limit"] or {}).get("name", ""),
             "limit_value": (c["limit"] or {}).get("value"), "limit_unit": (c["limit"] or {}).get("unit", ""),
             "limit_dir": (c["limit"] or {}).get("dir", "none"), "hint": "none", "from": origin}
            for text, origin in parts for c in parse_conds(text)]}

    def proposeDestinations(self, p):
        return {"destinations": [{"name": d["name"], "query": f'대한민국 {d["name"]}'} for d in DESTS]}

    def planSearch(self, p):
        return {"queries": [f'{p["dest"]} {"숙소" if p["stage"] == "stay" else "맛집"}']}

    def verify(self, p):
        rows = []
        for ci, cand in enumerate(p["cands"]):
            # Google 호텔에만 있는 숙소는 시설 목록으로 판정한다
            known = ATTR.get(cand["id"]) or {"tags": cand.get("hotelAmenities") or [], "nums": {}}
            checks = []
            for ki, cond in enumerate(p["conds"]):
                limit = cond.get("limit")
                if limit:
                    # 숙박 요금 조회를 켠 테스트: 요금은 Google 호텔 데이터에서만 읽는다
                    value = ((cand.get("stayPrice") or {}).get("perNight") if limit["name"] == "1박 요금" and self.priced
                             else known["nums"].get(limit["name"]))
                    if value is None:
                        checks.append({"cond": ki, "status": "unknown", "value": None, "basis": "요금 정보 없음"})
                        continue
                    passed = value >= limit["value"] if limit["dir"] == "min" else value <= limit["value"]
                    checks.append({"cond": ki, "status": "ok" if passed else "violate", "value": value,
                                   "basis": f'{limit["name"]} {value}'})
                    continue
                tag = re.sub(r" 제외$", "", cond["label"]) if cond["type"] == "avoid" else cond["label"]
                has = tag in known["tags"]
                checks.append({"cond": ki, "status": "ok" if (not has if cond["type"] == "avoid" else has) else "violate",
                               "value": None, "basis": f"{tag} 있음" if has else f"{tag} 없음"})
            rows.append({"cand": ci, "checks": checks})
        return {"rows": rows}

    def writeLines(self, p):
        return {"lines": [{"i": line["i"], "text": (
            f'({line["speaker"]} 강도{line["intensity"]} 말투{line["tone"]}'
            f'{" 직접:" + line["style"] if line.get("style") else ""}) {line["direction"]}')} for line in p["lines"]]}

    def judge(self, p):
        actions = p["allowed_actions"]
        action = ("relax" if "relax" in actions else "ask" if "ask" in actions else
                  "recommend" if p["mode"] == "normal" else "tie" if "tie" in actions else "decide")
        ids = (p["ranked_ids"][:p["max_recommendations"]] if action == "recommend" else
               p["tie_ids"] if action == "tie" else p["ranked_ids"][:1] if action == "decide" else [])
        # 테스트 모델은 일관된 판정을 반환한다. 실제 실행은 모델의 Structured Output을 사용한다.
        candidates = [c for c in p["candidates"] if not ids or c["id"] in ids]
        evidence = [{"candidate": c["id"], "condition": c["checks"][0]["key"]}
                    for c in candidates if c["checks"]][:4]
        return {"action": action, "candidate_ids": ids, "turns": [],
                "rationale": "검증표의 필수조건과 선호 일치도를 검토한 판정입니다.", "evidence": evidence}

    def parseIntervention(self, p):
        ops = []
        for token in (part.strip() for part in str(p["text"]).split(";")):
            if not token:
                continue
            op, a, b = ([part for part in token.split(":")] + [None, None])[:3]
            if op == "loosen":
                ops.append({"op": op, "cond": number(a), "value": number(b), "level": None})
            elif op in ("to_flex", "to_must"):
                ops.append({"op": op, "cond": number(a), "value": None, "level": None})
            elif op in ("tone", "intensity"):
                ops.append({"op": op, "cond": -1, "value": None, "level": number(a)})
            elif op == "style":
                ops.append({"op": op, "cond": -1, "value": None, "level": None, "text": a})
            else:
                ops.append({"op": "add" if op == "add" else "other", "cond": -1, "value": None, "level": None})
        return {"ops": ops}


class Live:
    """저장소에서 그때그때 다시 읽는 방 또는 참여자. 방은 DB에 있으므로 읽을 때마다 최신 상태다"""

    def __init__(self, ident, load):
        self.id, self.load = ident, load

    def __getitem__(self, key):
        return self.load()[key]

    def get(self, key, default=None):
        return self.load().get(key, default)


class Context:
    """가짜 AI와 가짜 장소 데이터를 꽂은 앱 하나. 방은 임시 폴더의 SQLite에 저장한다"""

    def __init__(self, *, priced=False, fight_delay=0.001, coord_delay=0.001, model=None, places=None, hotels=None,
                 geo=None, fx=None, place_calls=None, geo_calls=None, hotel_calls=None, database=None, config=None,
                 **ai):
        self.folder = None if database else tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.database = database or str(Path(self.folder.name) / "rooms.sqlite")
        self.model = model or FakeModel(priced=priced, **ai)
        self.places = places or Places(fetch=places_fetch(place_calls))
        self.hotels = hotels or (Hotels(fetch=hotels_fetch(hotel_calls)) if priced else Hotels(""))
        self.geo = geo or Geo(fetch=geo_fetch(geo_calls))
        self.fx = fx or Fx(fetch=lambda: {"rates": {}, "date": "2026-11-27"})
        self.app = create_app({"DATABASE_URL": self.database, "FIGHT_DELAY": fight_delay, "COORD_DELAY": coord_delay,
                               **(config or {})},
                              model=self.model, places=self.places, hotels=self.hotels, geo=self.geo, fx=self.fx)
        self.store = self.app.extensions["travel_store"]
        self.actions = self.app.extensions["travel_actions"]
        self.runner = self.app.extensions["travel_runner"]

    def close(self):
        self.runner.close()
        if self.folder:
            self.folder.cleanup()

    def until(self, check, seconds=10):
        started = time.time()
        while time.time() - started < seconds:
            if check():
                return
            time.sleep(0.005)
        raise AssertionError("시간 안에 끝나지 않았어요")

    def room(self, room_id):
        return Live(room_id, lambda: self.store.read(room_id))

    def open(self, data):
        """방을 만든다. 반환 (방, 방장 열쇠)"""
        created = self.actions.create_room(data)
        return self.room(created["id"]), created["hostKey"]

    def join(self, room, data):
        joined = self.store.join(room.id, data)
        return Live(joined["id"], lambda: part_of(self.store.read(room.id), joined["id"]))

    def setup(self, people, trip=None, title="테스트 여행"):
        """방을 만들고 참여자를 넣는다. 첫 사람이 방장"""
        room, host_key = self.open({"title": title, "origin": "서울", "trip": trip})
        parts = [self.join(room, {"name": person["name"], "password": "1234", "wantFighter": person["fighter"],
                                  "hostKey": host_key if index == 0 else None})
                 for index, person in enumerate(people)]
        self.until(lambda: room["stages"]["dest"]["questions"])
        return room, parts

    def view(self, room, part):
        return build_view(self.store.read(room.id), part.id, self.model.status()["provider"])

    def act(self, room, part, kind, **body):
        return self.actions.act(room.id, part.id, kind, body)

    @staticmethod
    def cur(room):
        state = room.load()
        return state["stages"][("dest", "stay", "food")[state["stageIdx"]]]

    def phase(self, room):
        return self.cur(room)["phase"]

    def answer(self, room, part, stage, said, levels=None, default="flex"):
        """조건을 말하고(가짜 AI가 알아듣는 표기) 표시한 뒤 보낸다. levels: {조건 이름에 든 말: must 또는 flex}"""
        self.until(lambda: (room["stages"].get(stage) or {}).get("questions"))
        self.act(room, part, "method", stage=stage, method="quick")
        key = self.view(room, part)["cur"]["questions"][0]["key"]
        if said:
            self.act(room, part, "answer", stage=stage, key=key, custom=said)
        else:
            self.act(room, part, "answer", stage=stage, key=key, none=True)
        self.act(room, part, "summarize", stage=stage)
        for cond in self.view(room, part)["cur"]["my"]["conds"]:
            hit = next((word for word in (levels or {}) if word in cond["label"]), None)
            self.act(room, part, "level", stage=stage, condId=cond["id"], level=levels[hit] if hit else default)
        self.act(room, part, "submit", stage=stage)


def soon(days=20):
    """오늘(UTC)에서 days일 뒤의 날짜"""
    return (datetime.now(timezone.utc).date() + timedelta(days=days)).isoformat()


class FlowCase:
    """unittest.TestCase와 함께 쓴다: use()로 만든 앱은 테스트가 끝나면 닫는다."""

    def use(self, **options):
        ctx = Context(**options)
        self.addCleanup(ctx.close)
        return ctx
