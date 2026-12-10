"""참여자 한 명에게 보여 줄 화면 상태를 만든다.

대리인들의 토론은 단체 대화방에서 열리므로 토론에 나온 조건과 발언은 모든 참여자에게 보인다.
조건을 입력하는 동안의 1:1 대화, 내 대리인의 조사 과정, 끼어들기에 대한 답은 본인에게만 보인다.
장소 카드에는 검색 출처를 함께 표시한다. 사진은 참고용이고 조건 검증의 근거가 아니다.
"""

import time

from . import decisions
from .domain import STAGES, STAGE_LABEL, fmt_day, grouped, half_up, plain_number, trip_text
from .judge import METHODS
from .presentation import display_names, explanation_view
from .store import MAX_INTERVENTIONS, MAX_RETRIES, MAX_ROUNDS, conds_of, cur_key, leveled, pick_count, step_of

SOURCE = {"hotels": "Google 호텔", "osm": "© OpenStreetMap", "web": "웹 검색"}


def _stars(cand):
    if cand.get("rating") is None:
        return None
    count = f' ({grouped(cand["ratingCount"])})' if cand.get("ratingCount") is not None else ""
    return f'★ {plain_number(cand["rating"])}{count}'


def _range(price):
    return f'{grouped(price["start"])}{"~" + grouped(price["end"]) if price.get("end") is not None else "~"}'


def _price(cand):
    price = cand.get("priceRange")
    if not price:
        return cand.get("priceLevel")
    return f'{_range(price)} {"원" if price["currency"] == "KRW" else price["currency"]}'


def _won(amount, currency):
    return f'{grouped(half_up(amount))}{"원" if currency == "KRW" else f" {currency}"}'


def _home_price(cand):
    """해외 음식점: 현지 통화 가격대를 실제 환율로 환산한 값 (fx.py). 환율을 못 받았으면 없다"""
    home = cand.get("priceHome")
    if not home:
        return None
    return f'약 {_range(home)}{"원" if home["currency"] == "KRW" else " " + home["currency"]}'


def _night(cand):
    """숙박 요금: Google 호텔에서 여행 날짜로 조회한 1박 최저가 (hotels.py)"""
    stay = cand.get("stayPrice")
    return f'1박 {_won(stay["perNight"], stay["currency"])}~' if stay else None


def cand_line(cand, origin=None):
    """후보를 한 줄로: 유형 · 평점 · 가격 (여행지는 주소 · 거리)"""
    if cand.get("stage") == "dest":
        distance = cand.get("distanceKm")
        bits = [cand["name"], cand.get("address"),
                f'{origin + "에서 " if origin else ""}약 {distance}km' if distance is not None else None]
    else:
        bits = [cand["name"], cand.get("type"), _stars(cand), _night(cand) or _home_price(cand) or _price(cand)]
    return " · ".join(bit for bit in bits if bit)


def card_view(room, cand_id):
    """대화방에 붙는 장소 카드: 이름, 한 줄 정보, 사진, 지도 미리보기"""
    cand = room["cands"].get(cand_id)
    if not cand:
        return None
    names = {part["id"]: part["name"] for part in room["parts"]}
    location = cand.get("location")
    return {
        "id": cand["id"], "stage": cand.get("stage"), "name": cand["name"], "sub": cand_line(cand, room["origin"]).partition(" · ")[2],
        "image": cand.get("image"), "location": location if location else None,
        "mapsUri": cand.get("mapsUri") or None, "src": SOURCE.get(cand.get("source"), "Google Maps"),
        "by": [names[pid] for pid in cand.get("by") or [] if pid in names],
    }


def cand_view(room, sk, cand_id, check_conds=()):
    """후보 한 곳의 공개 정보.

    check_conds를 주면 그 조건들에 대한 검증 결과(충족·위반·미확인과 근거)를 함께 싣는다.
    """
    cand = room["cands"].get(cand_id)
    if not cand:
        return None
    stage = room["stages"][sk]
    distance = cand.get("distanceKm")
    facts = []
    if sk == "dest":
        facts.append(["위치", cand.get("address")])
        if distance is not None:
            facts.append(["거리", f'{room["origin"]}에서 직선거리 약 {distance}km'])
    else:
        if cand.get("type"):
            facts.append(["유형", cand["type"]])
        if cand.get("address"):
            facts.append(["주소", cand["address"]])
        if _stars(cand):
            facts.append(["평점", _stars(cand)])
        stay = cand.get("stayPrice")
        if stay:
            facts.append(["1박 요금", f'{_won(stay["perNight"], stay["currency"])}부터 · {fmt_day(stay["checkIn"])} 체크인 · '
                                   f'성인 {stay["adults"]}명 · 객실 1개'])
            if stay["nights"] > 1:
                facts.append([f'{stay["nights"]}박 합계', f'{_won(stay["total"], stay["currency"])}부터'])
        elif sk == "stay" and room.get("stayPriced"):
            facts.append(["1박 요금", "이 날짜의 요금을 찾지 못했어요"])
        if _price(cand):
            facts.append(["가격대", f"{_price(cand)} ({_home_price(cand)})" if _home_price(cand) else _price(cand)])
        amenities = list(dict.fromkeys([*(cand.get("amenities") or []), *(cand.get("hotelAmenities") or [])]))[:10]
        if amenities:
            facts.append(["편의", " · ".join(amenities)])
        info = cand.get("hotelInfo") or {}
        if info.get("locationRating"):
            facts.append(["위치 평점", f'{plain_number(info["locationRating"])} / 5'])
        if info.get("topics"):
            facts.append(["리뷰에서", ", ".join(f'{t["name"]} 긍정 {t["pos"]} · 부정 {t["neg"]}' for t in info["topics"][:4])])
        if info.get("nearby"):
            facts.append(["주변", ", ".join(info["nearby"][:3])])
        if info.get("checkIn") or info.get("checkOut"):
            facts.append(["체크인", " · ".join(part for part in (
                info.get("checkIn"), info.get("checkOut") and f'체크아웃 {info["checkOut"]}') if part)])
    home = cand.get("priceHome")
    card = card_view(room, cand_id)
    return {
        **card, "blurb": cand.get("summary") or None, "facts": [fact for fact in facts if fact[1]],
        "mapsTitle": cand.get("mapsTitle"), "webSource": cand.get("webSource"),
        "priceNote": ("요금 · Google 호텔, 조회 시점 최저가" if cand.get("stayPrice")
                      else f'원화 환산 · {fmt_day(home["date"])} 환율 (ExchangeRate-API)' if home else None),
        "checks": [{"label": cond["label"], "level": cond["level"], "status": decisions.stat(stage["matrix"], cond, cand),
                    "basis": display_names((decisions.cell_of(stage["matrix"], cond, cand) or {}).get("basis") or "",
                                           room["parts"])}
                   for cond in check_conds],
    }


def ranking_view(room, sk, verdict, mine=(), counts=None):
    """심판이 낸 후보와 근거: 왜 이 순위인지, 어떤 조건을 반영했는지, 어디서 절충했는지"""
    if not verdict or verdict.get("action") != "recommend":
        return []
    stage = room["stages"][sk]
    names = {part["id"]: part["name"] for part in room["parts"]}
    owners = {}
    for cond in conds_of(room, sk):
        owners.setdefault(cond["vkey"], []).append(cond)
    rows = []
    count = pick_count(room, sk)
    for index, row in enumerate(verdict["ranking"]):
        cand = room["cands"].get(row["id"])
        if not cand:
            continue

        def cite(key, how=None):
            conds = owners.get(key) or []
            if not conds:
                return None
            cond = conds[0]
            return {"label": cond["label"], "owners": list(dict.fromkeys(names[c["pid"]] for c in conds)),
                    "level": "must" if any(c["level"] == "must" for c in conds) else "flex",
                    "status": decisions.stat(stage["matrix"], cond, cand),
                    "basis": display_names((decisions.cell_of(stage["matrix"], cond, cand) or {}).get("basis") or "",
                                           room["parts"]),
                    **({"how": display_names(how, room["parts"])} if how is not None else {})}

        people = []
        for part in room["parts"]:  # 사람별 만족도: 이 후보가 각자의 조건을 얼마나 지키는가
            sat = decisions.satisfaction(stage["matrix"], cand, leveled(part["st"][sk]))
            people.append({"name": part["name"], "must": [sat["must_ok"], sat["must_total"]],
                           "flex": [sat["flex_ok"], sat["flex_total"]], "score": round(sat["score"] * 100),
                           "broken": [cond["label"] for cond in sat["broken"]]})
        rows.append({
            "rank": index + 1, "cand": cand_view(room, sk, row["id"], mine), "people": people,
            "alt": index >= count,  # 심판이 제안한 곳(확정할 수만큼) 뒤에 붙인 대안인가
            "why": display_names(row["why"], room["parts"]),
            "reflected": [item for item in (cite(key) for key in row["reflected"]) if item],
            "conceded": [item for item in (cite(item["condition"], item["how"]) for item in row["conceded"]) if item],
            **({"approvals": counts.get(row["id"], 0)} if counts is not None else {}),
        })
    return rows


def judge_view(room, verdict, sk=None):
    if not verdict or verdict.get("action") != "recommend" or not verdict.get("explanation"):
        return None
    out = explanation_view(verdict["rationale"], room["parts"], verdict["explanation"])
    names = {part["id"]: part["name"] for part in room["parts"]}
    labels = {cond["vkey"]: cond["label"] for cond in conds_of(room, sk)} if sk else {}
    # 절충 방식과 맞교환: 누가 무엇을 내려놓고 대신 무엇을 얻는가
    out["method"] = METHODS.get(verdict.get("method"))
    out["deals"] = [{"who": names[deal["who"]], "gives": labels[deal["gives"]],
                     "gets": display_names(deal["gets"], room["parts"])}
                    for deal in verdict.get("deals") or [] if deal["who"] in names and deal["gives"] in labels]
    return out


def result_view(room, sk, me):
    result = room["results"].get(sk)
    if not result:
        return None
    index = STAGES.index(sk)
    mine = leveled(me["st"][sk]) if me else []
    verdict = result.get("judge")
    # 확정된 곳들: 여행지와 숙소는 한 곳, 음식점은 방장이 정한 수까지 (승인이 많은 순서)
    ids = result.get("candIds") or [result["candId"]]
    picks = [{"cand": cand_view(room, sk, ident, mine), "approvals": result["counts"].get(ident, 0),
              "unknown": list(dict.fromkeys(item["label"] for item in result["unknown"]
                                            if item.get("candId", ids[0]) == ident))} for ident in ids]
    return {
        "key": sk, "label": STAGE_LABEL[sk], "cand": picks[0]["cand"],
        "approvals": picks[0]["approvals"], "total": result["total"],
        "picks": picks, "wanted": result.get("wanted", len(ids)),
        "attempt": result["attempt"] + 1,
        "unknown": list(dict.fromkeys(item["label"] for item in result["unknown"])),
        "ranking": ranking_view(room, sk, verdict, mine, result["counts"]),
        "judge": judge_view(room, verdict, sk),
        "next": STAGE_LABEL[STAGES[index + 1]] if index < len(STAGES) - 1 else None,
    }


def failed_view(room):
    failed = room.get("failed")
    if not failed:
        return None
    return {"stage": failed["stage"], "label": failed["label"], "text": failed["text"],
            "reason": display_names(failed["reason"], room["parts"]),
            "lessons": [display_names(item["text"], room["parts"]) for item in room["reflections"]
                        if item["stage"] == failed["stage"]]}


def summary_view(room):
    """공유 링크로 보는 여행 계획 요약"""
    done = all(room["results"].get(key) for key in STAGES)
    return {"id": room["id"], "title": room["title"], "done": done, "people": len(room["parts"]),
            "trip": trip_text(room["trip"]), "failed": failed_view(room),
            "results": {key: result_view(room, key, None) for key in STAGES} if done else None}


def public_view(room):
    return {"id": room["id"], "title": room["title"], "deadline": room["deadline"], "origin": room["origin"],
            "trip": trip_text(room["trip"]), "foodCount": pick_count(room, "food"), "closed": room["closed"],
            "people": len(room["parts"])}


def typing_of(room, sk):
    """지금 누가 쓰고 있는가 (카톡의 '입력 중'). 저장된 상태에서 바로 알 수 있다: 다음에 나올 말의 주인"""
    stage = room["stages"][sk]
    if stage["error"] or room.get("failed") or not stage["debate"] or sk != cur_key(room):
        return None
    names = {part["id"]: part["name"] for part in room["parts"]}
    hold = room.get("hold")
    if hold and hold["until"] > time.time() and stage["phase"] in ("debate", "judge"):
        return {"who": hold["by"], "kind": "user", "name": names.get(hold["by"]),
                "text": f'{names.get(hold["by"], "참여자")} 님이 대리인에게 말하는 중'}
    step = step_of(room)
    debate = stage["debate"]
    if step == "speak":
        head = debate["queue"][0]
        if head.get("kind") == "search":
            return {"who": head["who"], "kind": "search", "name": names.get(head["who"]),
                    "text": f'{names.get(head["who"], "")}의 대리인이 검색하는 중'}
        return {"who": head["who"], "kind": "agent", "name": names.get(head["who"]),
                "text": f'{names.get(head["who"], "")}의 대리인이 입력 중'}
    if step == "personal_agent":
        who = debate["turns"][0]
        return {"who": who, "kind": "agent", "name": names.get(who), "text": f'{names.get(who, "")}의 대리인이 입력 중'}
    if step == "verify":
        return {"who": "coord", "kind": "coord", "name": None, "text": "바뀐 조건으로 후보를 다시 확인하는 중"}
    if step == "supervisor":
        return {"who": "coord", "kind": "coord", "name": None,
                "text": "곧 심판에게 넘겨요" if debate["closing"] else "진행자가 정리하는 중"}
    if step == "find_compromise":
        return {"who": "judge", "kind": "judge", "name": None, "text": "심판이 절충 후보를 찾는 중"}
    if step == "judge":
        return {"who": "judge", "kind": "judge", "name": None, "text": "심판이 후보를 고르는 중"}
    if step == "reflect":
        return {"who": "coord", "kind": "coord", "name": None, "text": "이번 시도를 돌아보는 중"}
    return None


def debate_view(room, me, sk):
    """대리인들의 단체 대화방. 발언과 조건이 모든 참여자에게 그대로 보인다.

    me가 None이면 구경하는 사람에게 보여 줄 대화방이다: 내 것 표시와 끼어들기가 없다
    """
    stage = room["stages"][sk]
    debate = stage["debate"]
    mine = me["st"][sk] if me else None
    me_id = me["id"] if me else None
    names = {part["id"]: part["name"] for part in room["parts"]}
    msgs = []
    latest = judge_view(room, stage.get("judge"), sk)  # 지금 판단에는 절충 방식과 맞교환도 붙인다
    for m in debate["msgs"]:
        msgs.append({
            "id": m["id"], "who": m["who"], "kind": m["kind"], "round": m["round"],
            "text": display_names(m["text"], room["parts"]),
            "name": None if m["who"] in ("coord", "judge") else names.get(m["who"]), "mine": m["who"] == me_id,
            **({"card": card_view(room, m["card"])} if m.get("card") else {}),
            **({"re": {"name": names.get(m["re"]["who"], "?"), "mine": m["re"]["who"] == me_id, "text": m["re"]["text"]}}
               if m.get("re") else {}),
            **({"source": m["source"]} if m.get("source") else {}),
            **({"explanation": (latest if latest and m["text"] == stage["judge"]["rationale"]
                                else explanation_view(m["text"], room["parts"], m.get("explanation")))}
               if m["kind"] == "judge" else {}),
        })
    left = MAX_INTERVENTIONS - mine["interventions"] if mine else 0
    live = stage["phase"] in ("debate", "judge", "review")
    return {
        # id: 어느 토론인가 (항목 · 몇 번째 시도). 구경 화면이 다른 토론으로 바뀌었는지를 이 이름으로 안다
        "id": f'{sk}:{stage["attempt"] + 1}', "stage": sk,
        "msgs": msgs,
        "priv": list(mine["priv"]) if mine else [],  # 내 끼어들기에 대한 답은 나에게만 보인다
        "typing": typing_of(room, sk),
        "round": debate["round"], "maxRounds": MAX_ROUNDS, "closing": debate["closing"],
        "picks": [{"name": part["name"], "me": part["id"] == me_id,
                   "cand": (room["cands"].get(debate["picks"].get(part["id"])) or {}).get("name")}
                  for part in room["parts"]],
        "board": [{"name": part["name"], "me": part["id"] == me_id, "intensity": part["persona"]["intensity"],
                   "tone": part["persona"]["tone"], "style": part["persona"]["style"] or "",
                   "conds": [{"label": cond["label"], "level": cond["level"]} for cond in leveled(part["st"][sk])]}
                  for part in room["parts"]],
        "canIntervene": live and left > 0 and not stage["error"] and not room.get("failed"),
        "left": max(0, left), "maxInterventions": MAX_INTERVENTIONS,
    }


def recap_view(room, recap):
    """토론 요약: 늦게 들어온 참여자가 따라잡을 때 본다. 토론 기록처럼 모든 참여자에게 같은 내용이다.

    upto: 몇 번째 말까지 요약했는가. 화면은 그 뒤에 올라온 말이 있으면 요약을 새로 받을 수 있게 한다
    """
    names = {part["id"]: part["name"] for part in room["parts"]}

    def shown(text):
        return display_names(text, room["parts"])

    return {"upto": recap["upto"], "headline": shown(recap["headline"]), "flow": [shown(scene) for scene in recap["flow"]],
            "stances": [{"id": stance["who"], "name": names[stance["who"]], "text": shown(stance["text"])}
                        for stance in recap["stances"] if stance["who"] in names],
            "open": [shown(issue) for issue in recap["open"]]}


def watch_view(room, sk=None):
    """구경하는 사람(방에 들어오지 않은 사람)에게 보여 줄 상태. 열쇠 없이 방 코드만으로 읽는다.

    대리인들의 토론과 정해진 결과처럼 참여자 모두가 보는 것만 담는다. 조건을 입력하는 1:1 대화, 대리인의 조사 기록,
    끼어들기에 대한 답, 누가 무엇을 승인 / 거부했는지는 넣지 않는다. 구경하는 사람은 아무것도 바꿀 수 없다.
    sk: 대화를 볼 항목. 안 주거나 아직 차례가 오지 않은 항목이면 지금 항목, 지금 항목에 토론이 없으면 가장 최근에 토론한 항목이다.
    대화 기록은 고른 항목 하나만 싣는다 (showing).
    """
    held = [key for key in STAGES if (room["stages"].get(key) or {}).get("debate")]
    if sk not in room["stages"]:
        sk = cur_key(room) if cur_key(room) in held or not held else held[-1]
    stages = []
    for key in STAGES:
        stage = room["stages"].get(key)
        if not stage:  # 아직 차례가 오지 않은 항목
            stages.append({"key": key, "label": STAGE_LABEL[key], "phase": None})
            continue
        result = room["results"].get(key)
        ids = (result.get("candIds") or [result["candId"]]) if result else []
        stages.append({
            "key": key, "label": STAGE_LABEL[key], "phase": stage["phase"],
            "attempt": min(stage["attempt"] + 1, MAX_RETRIES), "stopped": bool(stage["error"]),
            "submitted": sum(1 for part in room["parts"] if part["st"][key]["submitted"]),
            "voted": len(stage["review"]["votes"]) if stage["review"] else 0,
            "hasDebate": key in held,
            "debate": debate_view(room, None, key) if key == sk and key in held else None,
            "result": {"total": result["total"],
                       "picks": [{"name": room["cands"][ident]["name"], "approvals": result["counts"].get(ident, 0)}
                                 for ident in ids if ident in room["cands"]]} if result else None,
        })
    return {"stamp": room["stamp"], "id": room["id"], "title": room["title"], "trip": trip_text(room["trip"]),
            "people": len(room["parts"]), "closed": room["closed"], "showing": sk, "failed": failed_view(room),
            "done": all(room["results"].get(key) for key in STAGES), "stages": stages}


def review_view(room, me, sk):
    """HITL ②: 심판이 낸 후보마다 승인 / 거부를 누른다"""
    stage = room["stages"][sk]
    review = stage["review"]
    if not review:
        return None
    ballot = review["votes"].get(me["id"])
    return {
        "ranking": ranking_view(room, sk, stage["judge"], leveled(me["st"][sk])),
        "judge": judge_view(room, stage["judge"], sk),
        "myVotes": dict(ballot) if ballot else None, "myReasons": decisions.reject_reasons(review, me["id"]),
        "voted": [part["name"] for part in room["parts"] if part["id"] in review["votes"]],
        "waiting": [part["name"] for part in room["parts"] if part["id"] not in review["votes"]],
        "people": [{"name": part["name"], "me": part["id"] == me["id"], "voted": part["id"] in review["votes"]}
                   for part in room["parts"]],
        "total": len(room["parts"]), "need": len(room["parts"]) // 2 + 1,
        # pick: 이번에 확정할 곳의 수 (후보가 모자라면 후보 수까지). last: 마지막 시도라 승인받은 곳만이라도 확정하는가
        "pick": min(pick_count(room, sk), len(review["cands"])), "last": stage["attempt"] + 1 >= MAX_RETRIES,
    }


def build_view(room, pid, provider):
    me = next(part for part in room["parts"] if part["id"] == pid)
    sk = STAGES[room["stageIdx"]]
    stage = room["stages"][sk]
    ps = me["st"][sk]
    total = len(room["parts"])
    picked = room["picked"]
    issue = ps.get("inputConflict")
    input_conflict = None
    if issue:
        input_conflict = {
            "id": issue["id"], "reason": issue["reason"], "question": issue["question"],
            "questionKeys": list(dict.fromkeys(a["key"] for a in issue["answers"])),
            "canChat": bool(issue["chatIndexes"]), "pending": issue["pending"],
        }
    lessons = [display_names(item["text"], room["parts"]) for item in room["reflections"] if item["stage"] == sk]

    cur = {
        "key": sk, "label": STAGE_LABEL[sk], "phase": stage["phase"],
        "pickCount": pick_count(room, sk),         # 이 항목에서 확정할 곳의 수 (음식점만 1~3곳, 나머지는 1곳)
        "attempt": min(stage["attempt"] + 1, MAX_RETRIES), "maxAttempts": MAX_RETRIES, "lessons": lessons,
        "dest": picked["dest"]["name"] if picked.get("dest") else None,
        "stay": picked["stay"]["name"] if picked.get("stay") else None,
        "preparing": not stage["questions"],      # planner가 질문을 만드는 중
        "error": stage["error"],                  # AI나 장소 API 호출이 실패했을 때: {step, message}
        "questions": [] if ps["submitted"] or not stage["questions"] else stage["questions"],
        "my": {
            "method": ps["method"], "answers": dict(ps["answers"]), "chatDone": ps["chatDone"],
            "chat": [{"role": m["role"], "text": m["text"]} for m in ps["chat"]], "inputConflict": input_conflict,
            "conds": [{"id": cond["id"], "label": cond["label"], "level": cond["level"]} for cond in ps["conds"]],
            # 지난 시도에 냈던 조건: 그대로 둘지, 바꿀지, 뺄지 고른다
            "kept": [{"id": cond["id"], "label": cond["label"], "level": cond["level"]} for cond in ps["kept"]],
            "drafted": ps["drafted"], "submitted": ps["submitted"],
        },
        "counts": {"total": total, "submitted": sum(1 for part in room["parts"] if part["st"][sk]["submitted"]),
                   "cands": len(stage["pool"])},
        # 내 대리인이 내 조건으로 조사하는 과정 (나에게만 보인다)
        "research": {
            "status": ps["research"]["status"], "log": list(ps["research"]["log"]),
            "cands": [card_view(room, ident) for ident in ps["research"]["cands"] if ident in room["cands"]],
            "step": (stage["research"] or {}).get("status"),
            "agents": [{"name": part["name"], "me": part["id"] == pid, "status": part["st"][sk]["research"]["status"],
                        "found": len(part["st"][sk]["research"]["cands"])} for part in room["parts"]],
        },
    }
    if stage["debate"]:
        cur["debate"] = debate_view(room, me, sk)
    if stage["phase"] == "review":
        cur["review"] = review_view(room, me, sk)

    pending = next((key for key in STAGES if room["results"].get(key) and not me["st"][key]["ack"]), None)
    return {
        "ai": provider, "stamp": room["stamp"],  # stamp: 방이 바뀔 때마다 커진다. 화면은 더 오래된 응답을 버린다
        "room": {
            "id": room["id"], "title": room["title"], "deadline": room["deadline"], "origin": room["origin"],
            "trip": trip_text(room["trip"]), "foodCount": pick_count(room, "food"),
            "closed": room["closed"], "stageIdx": room["stageIdx"],
            "parts": [{"id": part["id"], "name": part["name"], "isHost": part["isHost"], "me": part["id"] == pid,
                       "submitted": part["st"][sk]["submitted"], "ready": part["persona"]["set"]}
                      for part in room["parts"]],
        },
        "me": {"id": me["id"], "name": me["name"], "isHost": me["isHost"], "persona": dict(me["persona"])},
        "cur": cur, "pending": pending, "failed": failed_view(room),
        "finished": all(room["results"].get(key) and me["st"][key]["ack"] for key in STAGES),
        # 방금 끝난 토론: 결과를 확인하기 전까지 기록을 계속 볼 수 있다
        "lastDebate": debate_view(room, me, pending) if pending and room["stages"][pending]["debate"] else None,
        "results": {key: result_view(room, key, me) for key in STAGES if room["results"].get(key)},
    }
