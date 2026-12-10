"""테스트용 가짜 AI와 가짜 장소 데이터.

실제 서비스에서는 쓰이지 않는다. 키 없이도 진행 흐름과 조율 규칙을 검증하려고 둔다.

가짜 AI가 알아듣는 말 (질문지 직접 입력이나 대화에 쓴다)
  want:오션뷰            → 원하는 것
  avoid:비행기           → 피하고 싶은 것 (조건 이름은 "비행기 제외")
  max:1박 요금:100000:원 → 숫자 한도
끼어들기: "set:0:120000" "to_flex:1" "to_must:0" "drop:0" "add:want:수영장" "tone:2" "intensity:9" "style:사투리"
          "say:강릉을 밀어 줘" "say:검색:주차 요금" (세미콜론으로 여러 개. "검색:"으로 시작하는 부탁은 대리인이 웹 검색을 한다)
토론 요약(recapDebate)은 대화방에 올라온 말을 그대로 옮겨 적는다.
"""

import logging
import re
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from travel_app import create_app
from travel_app.domain import josa, number
from travel_app.fx import Fx
from travel_app.geo import Geo
from travel_app.hotels import Hotels
from travel_app.images import Images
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
    # 대리인들은 제안하지 않는 곳: 심판이 절충 후보를 찾을 때만 나온다
    _dest("d-gj", "경주", 35.86, 129.22, ["역사", "바다", "도시"], {"편도 이동 시간": 2.5}),
]
PROPOSED = DESTS[:6]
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
            "webSource": {"url": f'https://web.example/{item["id"]}', "title": "가짜 검색 결과"},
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
        elif kind in ("max", "min", "lt", "gt") and a and (number(b) or 0) > 0:
            out.append({"label": "", "type": "limit", "limit": {
                "name": a, "value": number(b), "unit": c,
                "dir": {"lt": "max", "gt": "min"}.get(kind, kind), "strict": kind in ("lt", "gt")}})
    return out


class FakeModel:
    """가짜 AI. fail(task, payload)이 True를 돌려주면 그 호출은 실패한다 (AI 오류 상황 테스트용).

    calls에 호출한 task 이름이 쌓인다. forget(답)이 True인 답은 조건 정리에서 빠뜨린다 (AI가 조건을 빼먹는 상황).
    edit(task, payload, out)으로 응답을 고칠 수 있다.
    """

    provider = "mock"

    def __init__(self, *, calls=None, fail=None, forget=None, priced=False, edit=None, delay=0, stubborn=False, patience=0):
        self.patience = patience  # 친구의 후보로 옮기기 전에 몇 번 더 맞서는가
        self.calls, self.fail, self.forget, self.priced, self.edit, self.delay = calls, fail, forget, priced, edit, delay
        self.stubborn = stubborn  # True면 대리인이 끝까지 자기 후보만 민다 (합의가 안 되는 상황)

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
             "limit_dir": (c["limit"] or {}).get("dir", "none"), "limit_strict": (c["limit"] or {}).get("strict", False),
             "hint": "none", "from": origin}
            for text, origin in parts for c in parse_conds(text)]}

    def proposeDestinations(self, p):
        return {"destinations": [{"name": d["name"], "query": f'대한민국 {d["name"]}'} for d in PROPOSED]}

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

    def debateTurn(self, p):
        """가짜 대리인: 내가 포기 못 하는 것을 지키는 곳을 밀고, 친구가 미는 곳이 그것을 지키면 그쪽으로 옮긴다.

        친구가 방금 한 말을 받아치고, 차례가 거듭되면 공격 → 설득 → 거래 → 버티기로 수를 바꾼다.
        설정 이름 · 숫자나 꼬리표는 말에 넣지 않는다 (말투는 talk()가 입힌다).
        """
        me = p["speaker"]
        cands = {c["id"]: c for c in p["candidates"]}
        by_name = {c["name"]: c["id"] for c in p["candidates"]}

        def fine(cand):  # 내가 포기 못 하는 것과 어긋나지 않는다
            return not any(c["firm"] and c["fit"] == "no" for c in cand["mine"])

        notes = p["user_notes"]
        search = next((note[3:].strip() for note in p["new_notes"] if note.startswith("검색:")), None)
        if search and not p.get("looked_up"):
            return {"messages": [], "to": "all", "move": "ask", "pick": "none", "card": "none", "lookup": search}
        before = p["my_pick"] if p["my_pick"] != "none" else p["suggested_pick"]
        pick = before
        pushed = next((by_name[name] for note in notes for name in by_name if name in note), None)
        theirs = [(o["name"], o["pick_id"]) for o in p["others"] if o["pick_id"] in cands]
        if pushed:
            pick = pushed
        elif not self.stubborn and not p["opening"] and p["my_turns"] > self.patience:
            if pick == "none" or not fine(cands[pick]) or any(fine(cands[i]) for _, i in theirs):
                pick = next((i for _, i in theirs if fine(cands[i])), pick)
        if pick == "none" or (pick in cands and not fine(cands[pick])):
            pick = next((c["id"] for c in p["candidates"] if fine(c)), pick)
        name = cands[pick]["name"] if pick in cands else None
        good = next((c["want"] for c in cands[pick]["mine"] if c["fit"] == "yes"), None) if name else None
        heard = p["heard"]
        speaker = heard[-1]["who"] if heard else None
        # 맞붙는 상대: 방금 말한 친구가 다른 곳을 밀면 그 친구, 아니면 다른 곳을 미는 아무나
        rival = (next(((who, i) for who, i in theirs if who == speaker and i != pick), None)
                 or next(((who, i) for who, i in theirs if i != pick), None))
        lines, move, card, to = [], "hold", "none", (rival[0] if rival else speaker or "all")
        if p.get("announce"):
            lines.append("아 잠깐, 나 생각이 좀 바뀌었어")
        if p.get("lookup_result"):
            lines.append(f'방금 찾아봤는데, {p["lookup_result"]}')
        if not name:
            lines.append("음 난 아직 딱 끌리는 데가 없네")
        elif p["opening"]:
            move, card = "propose", pick
            if rival:
                lines.append(f'{rival[0]}, {cands[rival[1]]["name"]}도 나쁘진 않은데')
            lines.append(f"나는 {name} 어때?")
            if good:
                lines.append(f"{good} 생각하면 거기만 한 데가 없어")
        elif pick != before and before in cands:
            move = "concede"
            friend = next((who for who, i in theirs if i == pick), None)
            to = friend or to
            kept = next((c["want"] for c in cands[pick]["mine"] if c["firm"] and c["fit"] == "yes"), None)
            lines.append(f'하... {friend + " 말 듣다 보니 " if friend else ""}{name}도 괜찮네')
            if kept:
                lines.append(f"{kept}만 되면 난 됐어")
            lines.append(f'오케이, 나도 {josa(name, "으로/로")} 갈게')
        elif rival:
            who, place = rival[0], cands[rival[1]]["name"]
            clash = sorted((c for c in cands[rival[1]]["mine"] if c["fit"] == "no"), key=lambda c: not c["firm"])
            sells = [g for g in cands[pick]["good_for_others"] if g["who"] == who]
            third = next((c for c in p["candidates"] if c["id"] not in (pick, rival[1]) and fine(c)
                          and not any(bad["firm"] for bad in c["bad_for_others"])), None)
            following = {"dest": "숙소", "stay": "음식점"}.get(p["stage"])
            step = p["my_turns"] if clash else p["my_turns"] + 1
            if step <= 1:
                move = "attack"
                if p.get("owed"):
                    lines.append("저번엔 내가 접었잖아. 이번엔 내 차례야")
                lines.append(f'{who}, {josa(place, "은/는")} 좀 아니지')
                lines.append(f'거긴 {clash[0]["want"]} 안 되잖아' + (f'. {clash[0]["basis"]}' if clash[0].get("basis") else ""))
                lines.append(f"난 {name} 못 놔")
            elif step == 2:
                move = "persuade"
                if sells:
                    lines.append(f'{who} 너 {sells[0]["want"]} 원한다며')
                    lines.append(f'{josa(name, "은/는")} 그것도 돼' + (f'. {sells[0]["basis"]}' if sells[0].get("basis") else ""))
                    lines.append("너한테도 손해 아니라니까")
                else:
                    lines.append(f"{who}, 아까 한 말 다시 생각해 봐")
                    lines.append(f'{josa(place, "은/는")} 나한테 진짜 안 맞고, {josa(name, "은/는")} 너도 갈 만하잖아')
            elif step == 3:
                move = "propose"
                if third:
                    card = third["id"]
                    lines.append(f'이러다 날 새겠다. 그럼 {third["name"]} 어때?')
                    lines.append("거긴 너도 나도 크게 걸리는 게 없어")
                elif following:
                    lines.append(f"그럼 이렇게 하자. 이번엔 {name} 가고")
                    lines.append(f"대신 {following}는 {who} 네 맘대로 골라")
                else:
                    lines.append(f"이번엔 {name} 가고, 다음 여행은 {who} 네가 정해")
            else:
                lines.append("난 할 말 다 했어. 심판한테 맡기자")
        else:
            lines.append(f"난 그대로 {name}!")
        return {"messages": [talk(line, me, index + p["my_turns"]) for index, line in enumerate(lines[:3])],
                "to": to, "move": move, "pick": pick, "card": card, "lookup": ""}

    def judge(self, p):
        """가짜 심판: 공정성 계산(analysis)의 순서를 따르고, 내려놓는 사람에게 돌려줄 것을 정한다"""
        analysis = p["analysis"]
        ids = analysis["fair_order"][:p["max_recommendations"]]
        by_id = {c["id"]: c for c in p["candidates"]}
        names = {part["id"]: part["name"] for part in p["participants"]}
        rows = {row["id"]: row for row in analysis["per_candidate"]}

        def label(ident, key):
            return next(check["label"] for check in by_id[ident]["checks"] if check["key"] == key)

        def losers(ident):
            return [(person["participant"], key) for person in rows[ident]["people"] for key in person["firm_broken"]]

        # 2 · 3순위는 1순위와 성격이 다른 대안으로: 내려놓는 사람이 같은 후보만 줄 세우지 않는다
        ids, sides = [], set()
        for strict in (True, False):
            for ident in analysis["fair_order"]:
                side = frozenset(pid for pid, _ in losers(ident))
                if len(ids) < p["max_recommendations"] and ident not in ids and not (strict and side and side in sides):
                    ids.append(ident)
                    sides.add(side)
        ids.sort(key=lambda ident: (ident != analysis["fair_order"][0], rows[ident]["firm_broken"]))
        ranking = []
        for ident in ids:
            checks, lost = by_id[ident]["checks"], losers(ident)
            if lost:
                happy = [names[person["participant"]] for person in rows[ident]["people"] if not person["firm_broken"]]
                why = (f'{names[lost[0][0]]} 님이 ‘{label(ident, lost[0][1])}’{josa(label(ident, lost[0][1]), "을/를")[-1]} 내려놓아야 해요.'
                       + (f' 대신 {", ".join(happy)} 님이 꼭 바라는 건 다 지켜요.' if happy else ""))
            else:
                worst = min(rows[ident]["people"], key=lambda person: person["score"], default=None)
                why = "아무도 꼭 바라는 걸 포기하지 않아도 돼요." + (
                    f' {names[worst["participant"]]} 님이 조금 아쉽지만 대부분 맞아요.'
                    if worst and worst["score"] < 1 and len(rows[ident]["people"]) > 1 else "")
            ranking.append({
                "candidate": ident, "why": why,
                "reflected": list(dict.fromkeys(c["key"] for c in checks if c["status"] == "ok")),
                "conceded": [{"condition": key, "how": "직접 확인이 필요해요" if status == "unknown" else "이건 내려놓아야 해요"}
                             for key, status in dict.fromkeys((c["key"], c["status"]) for c in checks if c["status"] != "ok")]})
        # 꼭 바라는 것끼리 부딪혀 지금 후보로는 누군가 포기해야 하면, 둘 다 되는 곳을 먼저 찾아본다
        clash = list(dict.fromkeys(cond["label"] for issue in p["unresolved_issues"] for cond in issue["conditions"]
                                   if cond["level"] == "must"))
        if "search_compromise" in p["allowed_actions"] and ids and losers(ids[0]) and len(clash) > 1:
            known = {c["name"] for c in p["candidates"]}
            both = next((d for d in DESTS if d["name"] not in known and all(label in d["tags"] for label in clash)), None)
            if p["stage"] == "dest" and both:
                return {"action": "search_compromise", "candidate_ids": [], "ranking": [], "method": "new_option", "deals": [],
                        "searches": [{"name": both["name"], "query": f'대한민국 {both["name"]}'}],
                        "rationale": {"summary": f'{", ".join(clash)}{josa(clash[-1], "을/를")[-1]} 함께 채우는 곳을 더 찾아볼게요.',
                                      "reasons": ["지금 후보로는 누군가 꼭 바라는 것을 포기해야 해요."], "checks": []}}
        deals, reasons = [], []
        found = bool(ids) and not by_id[ids[0]]["researched_by"] and p["compromise_search"] == "found"
        if ids:
            top, following = ids[0], analysis["next_stage"]
            for pid, key in losers(top)[:3]:
                kept = sum(1 for c in by_id[top]["checks"] if c["owner"] == pid and c["status"] == "ok")
                deals.append({"who": pid, "gives": key, "gets": (
                    f'다음 {STAGE_NAMES[following]}{josa(STAGE_NAMES[following], "을/를")[-1]} 정할 때 {names[pid]} 님 조건을 먼저 챙겨요'
                    if following else f"{names[pid]} 님의 다른 조건 {kept}개는 지켰어요")})
            fights = [f'{names[issue["against"]]} 님의 ‘{issue["conditions"][0]["label"]}’' for issue in p["unresolved_issues"][:2]]
            reasons.append(f'{" · ".join(fights)} 때문에 의견이 갈렸어요.' if fights else "크게 부딪히는 조건은 없었어요.")
            kept = ", ".join(f'{names[person["participant"]]} {person["firm_kept"]}' for person in rows[top]["people"])
            reasons.append(f'꼭 바라는 것을 가장 덜 깨고, 가장 아쉬운 사람이 덜 아쉬운 순서로 봤어요 ({kept}).'[:140])
            if analysis["owed"]:
                reasons.append(f'앞에서 {", ".join(names[pid] for pid in analysis["owed"])} 님이 더 양보해서 이번엔 그쪽을 먼저 챙겼어요.')
        if found:
            reasons.insert(1, f'그래서 둘 다 되는 {josa(by_id[ids[0]]["name"], "을/를")} 새로 찾았어요.')
            reasons = reasons[:3]
        method = ("new_option" if found and not deals else "all_kept" if not deals
                  else "compensation" if analysis["next_stage"] else "tradeoff")
        return {"action": "recommend", "candidate_ids": ids, "searches": [], "ranking": ranking, "method": method, "deals": deals,
                "rationale": {"summary": f'{josa(by_id[ids[0]]["name"], "을/를")} 1순위로 골랐어요.' if ids else "후보가 없어요.",
                              "reasons": reasons or ["후보가 없어요."], "checks": []}}

    def reflect(self, p):
        why = {"vote": "절반을 넘게 승인받은 후보가 없었어요", "goal": "모두의 꼭 지켜요를 지키는 후보를 찾지 못했어요"}
        reasons = list(dict.fromkeys(item["reason"] for vote in p.get("votes", [])
                                     for item in vote["rejected"] if item["reason"]))
        return {"lesson": f'{p["attempt"]}번째 시도: {why.get(p["why"]["why"], "합의하지 못했어요")}.'
                          + (f' 거부 이유: {" / ".join(reasons[:2])}.' if reasons else "") + " 조건을 좁혀 다시 물어요."}

    def recapDebate(self, p):
        """가짜 기록 담당: 대화방에 올라온 말을 그대로 옮겨 적는다 (실제 서비스에서는 AI가 요약한다)"""
        spoken = [m for m in p["transcript"] if m["kind"] == "agent"]
        where = {"debating": "아직 토론 중이에요", "judging": "심판이 후보를 고르고 있어요",
                 "voting": "심판의 후보에 승인 / 거부를 기다리고 있어요", "replanning": "승인받지 못해 다시 계획해요",
                 "decided": f'{", ".join(p.get("decided") or [])}{josa((p.get("decided") or ["?"])[-1], "으로/로")[-1]} 정해졌어요'}
        changes = [m["text"] for m in p["transcript"] if m["kind"] == "change"]
        verdict = next((m["text"].split("\n")[0] for m in reversed(p["transcript"]) if m["kind"] == "judge"), None)
        picks = {person["pick"] for person in p["participants"]}
        return {"headline": f'{p["item"]} 토론은 말 {len(p["transcript"])}개가 오갔고, {where[p["status"]]}.',
                "flow": [f'{m["speaker"]}: {m["text"]}' for m in spoken[:2]] + changes[-1:] + ([f"심판: {verdict}"] if verdict else []),
                "stances": [{"who": person["id"], "text": f'{person["pick"] or "아직 정하지 못한 곳"}{josa(person["pick"] or "곳", "을/를")[-1]} 밀고 있어요'}
                            for person in p["participants"] if any(m["speaker"].startswith(person["name"]) for m in spoken)],
                "open": [] if len(picks) == 1 or p["status"] == "decided" else ["미는 곳이 아직 달라요"]}

    def parseIntervention(self, p):
        ops = []
        for token in (part.strip() for part in str(p["text"]).split(";")):
            if not token:
                continue
            op, _, rest = token.partition(":")
            a, _, b = rest.partition(":")
            if op in ("set", "loosen"):
                ops.append({"op": "set_limit", "cond": number(a), "value": number(b), "level": None, "text": None})
            elif op in ("to_flex", "to_must", "drop"):
                ops.append({"op": op, "cond": number(a), "value": None, "level": None, "text": None})
            elif op in ("tone", "intensity"):
                ops.append({"op": op, "cond": -1, "value": None, "level": number(a), "text": None})
            elif op in ("style", "add", "say"):
                ops.append({"op": op, "cond": -1, "value": None, "level": None, "text": rest})
        return {"ops": ops}


STAGE_NAMES = {"dest": "여행지", "stay": "숙소", "food": "음식점"}
SATOORI = (("마!", "아이가"), ("아이고", "카이"), ("니 봐라,", "안 카나"))
MZ = ("ㄹㅇ", "ㅋㅋ", "ㅇㅈ?")


def talk(line, speaker, turn=0):
    """가짜 말투: 실제 서비스에서는 AI가 말투를 입힌다. 여기서는 눈에 띄는 표시만 붙여 설정이 전달되는지 본다"""
    style = speaker.get("style", "")
    if "사투리" in style:
        head, tail = SATOORI[turn % len(SATOORI)]
        line = f"{head} {line} {tail}"
    elif "mz" in style.casefold():
        line = f"{line} {MZ[turn % len(MZ)]}"
    elif style:
        line = f"{line} ({style})"
    if speaker["intensity"] >= 8:
        line += "!!"
    elif speaker["intensity"] <= 2:
        line += "... 괜찮을까?"
    return line


def lookup_answer(question):
    """가짜 실시간 웹 검색"""
    return {"text": f"{question}: 확인했어요.", "source": {"url": "https://web.example/lookup", "title": "가짜 검색"}}


def image_fetch(calls=None):
    def fetch(kind, query):
        if calls is not None:
            calls.append((kind, query))
        return f'https://img.example/{kind}/{len(query)}.jpg'
    return fetch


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

    def __init__(self, *, priced=False, fight_delay=0.001, close_delay=0.001, model=None, places=None, hotels=None,
                 geo=None, fx=None, images=None, place_calls=None, geo_calls=None, hotel_calls=None, image_calls=None,
                 database=None, config=None, **ai):
        self.folder = None if database else tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.database = database or str(Path(self.folder.name) / "rooms.sqlite")
        self.model = model or FakeModel(priced=priced, **ai)
        self.places = places or Places(fetch=places_fetch(place_calls), answer=lookup_answer)
        self.hotels = hotels or (Hotels(fetch=hotels_fetch(hotel_calls)) if priced else Hotels(""))
        self.geo = geo or Geo(fetch=geo_fetch(geo_calls))
        self.fx = fx or Fx(fetch=lambda: {"rates": {}, "date": "2026-11-27"})
        self.images = images or Images(fetch=image_fetch(image_calls))
        self.app = create_app({"DATABASE_URL": self.database, "FIGHT_DELAY": fight_delay, "CLOSE_DELAY": close_delay, "LIVE_TURNS": False,
                               **(config or {})},
                              model=self.model, places=self.places, hotels=self.hotels, geo=self.geo, fx=self.fx,
                              images=self.images)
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

    def setup(self, people, trip=None, title="테스트 여행", food_count=None):
        """방을 만들고 참여자를 넣는다. 첫 사람이 방장. food_count: 정할 음식점 수 (안 주면 1곳)"""
        room, host_key = self.open({"title": title, "origin": "서울", "trip": trip,
                                    **({"foodCount": food_count} if food_count is not None else {})})
        people = [{"name": person} if isinstance(person, str) else person for person in people]
        parts = [self.join(room, {"name": person["name"], "password": "1234",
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

    def start(self, room, parts, stage, said, levels=None, default="flex"):
        """모두 조건을 내고(said: 사람 순서대로), 처음이면 입장을 마감하고 대리인을 설정한다 → 조사와 토론이 시작된다"""
        for part, words in zip(parts, said):
            self.answer(room, part, stage, words, levels, default)
        if not room["closed"]:
            self.act(room, parts[0], "close")
        for part in parts:
            if not part["persona"]["set"]:
                self.act(room, part, "persona", intensity=5, tone=5)

    def review(self, room, timeout=10):
        """심판이 후보를 낼 때까지 기다린다 (HITL ②)"""
        self.until(lambda: self.phase(room) == "review" or self.cur(room)["error"] or room["failed"], timeout)
        return self.cur(room)["review"]

    def vote(self, room, part, approve=True, reason="", reasons=None):
        """approve: True(모두 승인) · False(모두 거부) · 승인할 후보 id 목록

        reason: 거부한 후보 모두에 같은 이유를 적는다 · reasons: {후보 id: 이유}를 그대로 보낸다
        """
        cands = self.cur(room)["review"]["cands"]
        votes = {ident: (approve if isinstance(approve, bool) else ident in approve) for ident in cands}
        if reasons is None:
            reasons = {ident: reason for ident in cands if reason and not votes[ident]}
        self.act(room, part, "vote", votes=votes, reasons=reasons)

    def decide(self, room, parts, stage, said, levels=None, default="flex"):
        """한 항목을 끝까지: 조건 → 조사 → 토론 → 심판 → 모두 1순위를 승인"""
        self.start(room, parts, stage, said, levels, default)
        review = self.review(room)
        assert review, self.cur(room)["error"]
        for part in parts:
            self.vote(room, part, [review["cands"][0]])
        self.until(lambda: room["results"].get(stage))
        return room["results"][stage]


def soon(days=20):
    """오늘(UTC)에서 days일 뒤의 날짜"""
    return (datetime.now(timezone.utc).date() + timedelta(days=days)).isoformat()


class FlowCase:
    """unittest.TestCase와 함께 쓴다: use()로 만든 앱은 테스트가 끝나면 닫는다."""

    def use(self, **options):
        ctx = Context(**options)
        self.addCleanup(ctx.close)
        return ctx
