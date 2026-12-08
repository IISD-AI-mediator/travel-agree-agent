"""참여자 한 명에게 보여 줄 화면 상태를 만든다.

일반 모드에서는 다른 사람의 조건·대화·사유를 절대 넣지 않는다. 파이터 모드에서는 싸움에 나온 조건이 모두에게 보인다.
장소 카드에 검색 출처를 함께 표시한다. 리뷰 원문은 조건 검증에 사용한다.
"""

from . import decisions
from .domain import STAGES, STAGE_LABEL, fmt_day, grouped, half_up, limit_label, plain_number, trip_text
from .presentation import display_names, explanation_view
from .store import conds_of, stage_mode, step_of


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
        bits = [cand.get("address"), f'{room["origin"]}에서 약 {distance}km' if distance is not None else None]
        facts.append(["위치", cand.get("address")])
        if distance is not None:
            facts.append(["거리", f'{room["origin"]}에서 직선거리 약 {distance}km'])
    else:
        bits = [cand.get("type"), _stars(cand), _night(cand) or _home_price(cand) or _price(cand)]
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
    return {
        "id": cand["id"], "name": cand["name"], "sub": " · ".join(bit for bit in bits if bit),
        "blurb": cand.get("summary") or None, "facts": facts, "mapsUri": cand.get("mapsUri") or None,
        "mapsTitle": cand.get("mapsTitle"), "webSource": cand.get("webSource"),
        "src": {"hotels": "Google 호텔", "osm": "© OpenStreetMap", "web": "웹 검색"}.get(cand.get("source"), "Google Maps"),
        "priceNote": ("요금 · Google 호텔, 조회 시점 최저가" if cand.get("stayPrice")
                      else f'원화 환산 · {fmt_day(home["date"])} 환율 (ExchangeRate-API)' if home else None),
        "checks": [{"label": cond["label"], "status": decisions.stat(stage["matrix"], cond, cand),
                    "basis": (decisions.cell_of(stage["matrix"], cond, cand) or {}).get("basis") or ""}
                   for cond in check_conds],
    }


def _mine(part, sk):
    return [cond for cond in part["st"][sk]["conds"] if cond["level"]]


def result_view(room, sk, me):
    result = room["results"].get(sk)
    if not result:
        return None
    total = len(room["parts"])
    index = STAGES.index(sk)
    mine = _mine(me, sk) if me else []
    mode = stage_mode(room, sk)
    visible = conds_of(room, sk) if me and mode == "fighter" else mine
    unknown = [item["label"] for item in result["unknown"]
               if me and (mode == "fighter" or item["pid"] == me["id"])]
    verdict = result.get("judge") or {}
    recommendations = []
    if result["how"] == "fight" and verdict.get("action") == "recommend":
        matrix = room["stages"][sk]["matrix"]
        for ident in verdict["candidate_ids"]:
            cand = room["cands"][ident]
            recommendations.append({
                "cand": cand_view(room, sk, ident, visible),
                "violated": list(dict.fromkeys(c["label"] for c in decisions.must_violations(matrix, cand, visible))),
                "unknown": list(dict.fromkeys(c["label"] for c in decisions.must_unknowns(matrix, cand, visible))),
            })
    return {
        "key": sk, "label": STAGE_LABEL[sk], "mode": mode, "how": result["how"],
        "rankOnly": mode == "normal" and sk == "food",  # 일반 모드 음식점은 순위만 보여 준다
        "cand": cand_view(room, sk, result["candId"], mine),
        "score": result["score"], "unknown": list(dict.fromkeys(unknown)),
        "recommendations": recommendations,
        "aiOrder": (room["stages"][sk]["pick"] or {}).get("aiOrder", False),
        "judge": judge_view(room, sk, me, result.get("judge")),
        "ranking": [{"rank": i + 1, "cand": cand_view(room, sk, row["id"], mine), "picks": row["picks"], "total": total,
                     "level": decisions.score_label(row)} for i, row in enumerate(result["ranking"])]
        if result["ranking"] else None,
        "tied": [room["cands"][ident]["name"] for ident in result["tied"]] if result["tied"] else None,
        "next": STAGE_LABEL[STAGES[index + 1]] if index < len(STAGES) - 1 else None,
    }


def summary_view(room):
    """공유 링크로 보는 여행 계획 요약"""
    done = all(room["results"].get(key) for key in STAGES)
    return {"id": room["id"], "title": room["title"], "mode": room["mode"], "done": done, "people": len(room["parts"]),
            "trip": trip_text(room["trip"]),
            "results": {key: result_view(room, key, None) for key in STAGES} if done else None}


def public_view(room):
    return {"id": room["id"], "title": room["title"], "deadline": room["deadline"], "origin": room["origin"],
            "trip": trip_text(room["trip"]), "closed": room["closed"], "people": len(room["parts"])}


def judge_view(room, sk, me, verdict):
    if not verdict or not me:
        return None
    if stage_mode(room, sk) != "fighter":
        # LLM의 자유서술에는 다른 참여자의 비공개 조건이 섞일 수 있어 일반 모드에는 보내지 않는다.
        return {"action": verdict["action"], "rationale": "AI 판사가 검증 결과를 검토해 추천 후보를 정리했어요.",
                "evidence": []}
    stage = room["stages"][sk]
    conds = {c["vkey"]: c for p in room["parts"] for c in _mine(p, sk)}
    evidence = []
    for ref in verdict["evidence"]:
        cand, cond = room["cands"].get(ref["candidate"]), conds.get(ref["condition"])
        if cand and cond:
            evidence.append({"candidate": cand["name"], "condition": cond["label"],
                             "status": decisions.stat(stage["matrix"], cond, cand),
                             "basis": display_names((decisions.cell_of(stage["matrix"], cond, cand) or {}).get("basis", ""), room["parts"])})
    first = next((room["cands"].get(ident) for ident in verdict.get("candidate_ids", []) if ident in room["cands"]), None)
    summary = f'1순위는 {first["name"]}입니다.' if first and verdict["action"] == "recommend" else None
    return {"action": verdict["action"], "rationale": display_names(verdict["rationale"], room["parts"]),
            "explanation": explanation_view(verdict["rationale"], room["parts"], verdict.get("explanation"), summary),
            "evidence": evidence}


def fight_view(room, me, sk):
    """싸움 기록. 파이터 모드에서는 대리인들의 발언과 조건이 모든 참여자에게 그대로 보인다"""
    stage = room["stages"][sk]
    fight = stage["fight"]
    mine = me["st"][sk]
    names = {part["id"]: part["name"] for part in room["parts"]}
    return {
        "msgs": [{"id": m["id"], "who": m["who"], "kind": m["kind"], "text": display_names(m["text"], room["parts"]),
                  **({"explanation": explanation_view(m["text"], room["parts"], m.get("explanation"))}
                     if m["kind"] == "judge" else {}),
                  "name": None if m["who"] == "coord" else names.get(m["who"]), "mine": m["who"] == me["id"]}
                 for m in fight["msgs"]],
        "priv": list(mine["priv"]),  # 내 개입에 대한 답은 나에게만 보인다
        "cands": [{"id": cand["id"], "name": cand["name"], "alive": cand["id"] in fight["alive"]} for cand in stage["pool"]],
        "board": [{"name": part["name"], "me": part["id"] == me["id"], "intensity": part["persona"]["intensity"],
                   "tone": part["persona"]["tone"], "style": part["persona"]["style"] or "",
                   "conds": [{"label": cond["label"], "level": cond["level"]} for cond in _mine(part, sk)]}
                  for part in room["parts"]],
        "canIntervene": stage["phase"] == "fight" and not mine["intervened"] and not stage["error"],
        "judging": bool(stage.get("judgePending")),
    }


def build_view(room, pid, provider):
    me = next(part for part in room["parts"] if part["id"] == pid)
    sk = STAGES[room["stageIdx"]]
    stage = room["stages"][sk]
    ps = me["st"][sk]
    mode = stage_mode(room, sk)
    fighter = mode == "fighter"
    all_conds = [cond for part in room["parts"] for cond in _mine(part, sk)]
    mine = _mine(me, sk)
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

    cur = {
        "key": sk, "label": STAGE_LABEL[sk], "phase": stage["phase"],
        "autoFight": bool(stage.get("autoFight")),
        "dest": picked["dest"]["name"] if picked.get("dest") else None,
        "stay": picked["stay"]["name"] if picked.get("stay") else None,
        "preparing": not stage["questions"],      # 질문 설계 Agent가 질문지를 만드는 중
        "error": stage["error"],                  # AI나 장소 API 호출이 실패했을 때: {step, message}
        "judging": step_of(room) in ("supervisor", "find_compromise"),
        "search": (stage["search"] or {}).get("step"),  # find → verify → done
        "questions": [] if ps["submitted"] or not stage["questions"] else stage["questions"],
        "my": {
            "method": ps["method"], "answers": dict(ps["answers"]), "chatDone": ps["chatDone"],
            "chat": [{"role": m["role"], "text": m["text"]} for m in ps["chat"]], "inputConflict": input_conflict,
            "conds": [{"id": cond["id"], "label": cond["label"], "level": cond["level"]} for cond in ps["conds"]],
            "drafted": ps["drafted"], "submitted": ps["submitted"], "picks": ps["picks"], "intervened": ps["intervened"],
        },
        "counts": {"total": total, "submitted": sum(1 for part in room["parts"] if part["st"][sk]["submitted"]),
                   "cands": len(stage["pool"])},
    }

    if stage["coord"]:
        ask = stage["coord"]["asks"].get(pid)
        cur["coord"] = {
            "round": max(1, stage["coord"]["round"]), "max": 3, "status": stage["coord"]["status"],
            # 질문은 본인에게만 보인다
            "ask": {key: ask[key] for key in ("title", "desc", "keep", "accept")} if ask else None,
        }

    if stage["pick"]:
        cur["pick"] = {
            "cands": [{**cand_view(room, sk, ident, mine),
                       "level": decisions.score_label(decisions.score(stage["matrix"], room["cands"][ident], all_conds))}
                      for ident in stage["pick"]["cands"]],
            "picked": sum(1 for part in room["parts"] if part["st"][sk]["picks"]), "total": total,
        }

    if stage["fight"]:
        cur["fight"] = fight_view(room, me, sk)

    if stage["phase"] == "relax":
        relax = []
        for cond in ps["conds"]:
            if cond["level"] != "must":
                continue
            value = decisions.relax_value(stage["matrix"], stage["pool"], all_conds, cond)
            relax.append({"id": cond["id"], "label": cond["label"],
                          "loosen": limit_label({**cond["limit"], "value": value}) if value is not None else None})
        cur["relax"] = {"round": stage["relax"]["round"], "answered": pid in stage["relax"]["answers"],
                        "count": len(stage["relax"]["answers"]), "total": total, "mine": relax}

    if stage["phase"] == "tie":
        tie = stage["tie"]
        cur["tie"] = {"cands": [cand_view(room, sk, ident, mine) for ident in tie["cands"]], "score": tie["score"],
                      "myVote": tie["votes"].get(pid), "voted": len(tie["votes"]), "total": total,
                      "method": tie["method"], "ranked": bool(stage["ranking"])}

    if stage["phase"] == "nomatch":
        cur["nomatch"] = {"near": [{"cand": cand_view(room, sk, near["id"], mine), "violated": near["violated"]}
                                   for near in stage["nomatch"]["near"]]}

    pending = next((key for key in STAGES if room["results"].get(key) and not me["st"][key]["ack"]), None)
    return {
        "ai": provider, "stamp": room["stamp"],  # stamp: 방이 바뀔 때마다 커진다. 화면은 더 오래된 응답을 버린다
        "room": {
            "id": room["id"], "title": room["title"], "deadline": room["deadline"], "origin": room["origin"],
            "trip": trip_text(room["trip"]), "closed": room["closed"], "mode": mode, "stageIdx": room["stageIdx"],
            "parts": [{"id": part["id"], "name": part["name"], "isHost": part["isHost"], "me": part["id"] == pid,
                       "submitted": part["st"][sk]["submitted"],
                       "ready": not fighter or stage.get("autoFight") or part["persona"]["set"]}
                      for part in room["parts"]],
        },
        "me": {"id": me["id"], "name": me["name"], "isHost": me["isHost"], "wantFighter": me["wantFighter"],
               "persona": dict(me["persona"]), "modeAck": me["modeAck"]},
        "cur": cur, "pending": pending,
        "finished": all(room["results"].get(key) and me["st"][key]["ack"] for key in STAGES),
        # 방금 끝난 싸움: 결론을 확인하기 전까지 기록을 계속 볼 수 있다
        "lastFight": fight_view(room, me, pending) if pending and room["stages"][pending]["fight"] else None,
        "results": {key: result_view(room, key, me) for key in STAGES if room["results"].get(key)},
    }
