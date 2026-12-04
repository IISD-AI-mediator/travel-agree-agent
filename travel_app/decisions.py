"""검증표의 숫자 비교와 조건 일치도를 계산한다.

후보 추천과 공개 토론 중재는 graph.supervisor가 수행한다.
"""

from .domain import limit_label, nice_ceil, nice_floor


def force_of(persona):
    """0 약 · 1 중 · 2 강"""
    return 0 if persona["intensity"] <= 3 else 1 if persona["intensity"] <= 7 else 2


def musts(conds):
    return [c for c in conds if c["level"] == "must"]


def flexes(conds):
    return [c for c in conds if c["level"] == "flex"]


def cell_of(matrix, cond, cand):
    return matrix.get(cand["id"], {}).get(cond["vkey"])


def stat(matrix, cond, cand):
    """조건 하나에 대한 후보의 판정: 'ok' | 'violate' | 'unknown'"""
    cell = cell_of(matrix, cond, cand)
    if not cell:
        return "unknown"
    # 숫자 한도는 후보의 값이 알려져 있으면 그 값과 지금 한도를 직접 비교한다 (한도를 풀어도 다시 검증할 필요가 없다)
    limit = cond.get("limit")
    if limit and cell["value"] is not None:
        value, boundary = cell["value"], limit["value"]
        if value == boundary:
            passed = not limit.get("strict")
        else:
            passed = value > boundary if limit["dir"] == "min" else value < boundary
        return "ok" if passed else "violate"
    return cell["status"]


def must_violations(matrix, cand, conds):
    """후보가 위반하는 꼭 지켜요 조건. 미확인은 위반으로 보지 않는다"""
    return [c for c in musts(conds) if stat(matrix, c, cand) == "violate"]


def must_unknowns(matrix, cand, conds):
    """꼭 지켜요 조건 중 데이터로 확인하지 못한 것"""
    return [c for c in musts(conds) if stat(matrix, c, cand) == "unknown"]


def pass_set(matrix, pool, conds):
    return [cand for cand in pool if not must_violations(matrix, cand, conds)]


def conflicting_limits(conds):
    """같은 항목의 필수 상한과 하한에 공통으로 가능한 값이 있는지 확인한다."""
    groups = {}
    for cond in musts(conds):
        limit = cond.get("limit")
        if limit:
            key = ("".join(limit["name"].split()).casefold(), limit["unit"].strip().casefold())
            bounds = groups.setdefault(key, {"min": [], "max": []})
            bounds[limit["dir"]].append((limit["value"], bool(limit.get("strict"))))
    for bounds in groups.values():
        if bounds["min"] and bounds["max"]:
            low, low_strict = max(bounds["min"])
            high, high_inclusive = min((value, not strict) for value, strict in bounds["max"])
            if low > high or low == high and (low_strict or not high_inclusive):
                return True
    return False


def score(matrix, cand, conds):
    """조건 일치도: 양보 가능한 조건 중 충족이 확인된 개수"""
    flexible = flexes(conds)
    return {"s": sum(1 for c in flexible if stat(matrix, c, cand) == "ok"), "t": len(flexible)}


def score_label(value):
    if value["t"] == 0:
        return "높음"
    ratio = value["s"] / value["t"]
    return "높음" if ratio >= 0.75 else "보통" if ratio >= 0.5 else "낮음"


def rank_by_score(matrix, cands, conds):
    """일치도 높은 순. 같으면 확인 못 한 꼭 지켜요 조건이 적은 순, 그다음 원래 순서"""
    return sorted(cands, key=lambda c: (-score(matrix, c, conds)["s"], len(must_unknowns(matrix, c, conds))))


def nearest(matrix, pool, conds, n=3):
    """조건에 가장 가까운 후보: 위반한 꼭 지켜요 조건이 적은 순"""
    rows = [{"cand": cand, "violated": must_violations(matrix, cand, conds)} for cand in pool]
    return sorted(rows, key=lambda row: (len(row["violated"]), -score(matrix, row["cand"], conds)["s"]))[:n]


def loosen_target(matrix, pool, conds, cond):
    """숫자 한도를 어디까지 풀면 후보가 더 통과하는지 계산한다.

    이 조건 때문에만 막힌 후보들의 실제 값 중 한도에 가장 가까운 값. 값을 아는 후보가 없으면 None
    """
    limit = cond.get("limit")
    if not limit:
        return None
    others = [c for c in conds if c is not cond]
    values = [cell_of(matrix, cond, cand)["value"] for cand in pool
              if stat(matrix, cond, cand) == "violate" and not must_violations(matrix, cand, others)
              and (cell_of(matrix, cond, cand) or {}).get("value") is not None]
    if not values:
        return None
    return nice_floor(max(values), limit["unit"]) if limit["dir"] == "min" else nice_ceil(min(values), limit["unit"])


def relax_value(matrix, pool, conds, cond):
    """조건을 풀 때 제안할 한도: 후보가 더 통과하는 값. 값을 아는 후보가 없으면 20%만큼 푼다"""
    limit = cond.get("limit")
    if not limit:
        return None
    target = loosen_target(matrix, pool, conds, cond)
    if target is not None:
        return target
    if limit["dir"] == "min":
        return nice_floor(limit["value"] * 0.8, limit["unit"])
    return nice_ceil(limit["value"] * 1.2, limit["unit"])


# ---------- 일반 모드: 개인에게만 되묻기 ----------


def find_asks(matrix, pool, conds, declined):
    """통과 후보가 적을 때, 조건을 풀면 후보가 늘어나는 참여자를 찾아 한 사람에 하나씩 질문을 만든다"""
    base = len(pass_set(matrix, pool, conds))
    best = {}
    for cond in musts(conds):
        if cond["id"] in declined:
            continue
        target = loosen_target(matrix, pool, conds, cond)
        if target is not None:
            limit = {**cond["limit"], "value": target}
            changed = {**cond, "limit": limit}
            more = "낮추면" if limit["dir"] == "min" else "늘리면"
            ask = {"condId": cond["id"], "pid": cond["pid"], "action": "loosen", "value": target,
                   "title": f'{limit["name"]} 조정 요청', "desc": f'{limit["name"]}의 한도를 {more} 후보를 더 찾을 수 있어요.',
                   "keep": cond["label"], "accept": limit_label(limit)}
        else:
            changed = {**cond, "level": "flex"}
            ask = {"condId": cond["id"], "pid": cond["pid"], "action": "flex", "title": "조건 조정 요청",
                   "desc": "이 조건을 양보 가능해요로 바꾸면 후보를 더 찾을 수 있어요.",
                   "keep": f'{cond["label"]} · 꼭 지켜요', "accept": f'{cond["label"]} · 양보 가능해요'}
        trial = [changed if c is cond else c for c in conds]
        gain = len(pass_set(matrix, pool, trial)) - base
        if gain <= 0:
            continue
        current = best.get(cond["pid"])
        if not current or gain > current["gain"]:
            best[cond["pid"]] = {**ask, "gain": gain}
    return list(best.values())


# ---------- 파이터 모드 ----------


def new_fight():
    return {
        "phase": "open",   # open → must → flex → final | tie | empty
        "alive": [],
        "out": {},         # 후보 id → 'must' | 'flex'
        "queue": [],
        "msgs": [],
        "epoch": 0,        # 개입 · 조건 변경이 생기면 올린다. 계획해 둔 발언은 버린다
        "beats": 0,
        "nextTurns": [],       # AI 판사가 지정한 다음 화자와 질문
        "discussionRounds": 0,
        "spoke": {},
        "favorite": {},
        "rechecked": False,
    }


def _own_fit(matrix, cand, conds):
    return sum(1 for c in conds if stat(matrix, c, cand) == "ok")


def _why(matrix, cond, cand):
    return (cell_of(matrix, cond, cand) or {}).get("basis") or ""


def _favorite_of(matrix, part, pool):
    passing = [cand for cand in pool if not must_violations(matrix, cand, part["conds"])]
    if not passing or not part["conds"]:
        return None
    return max(passing, key=lambda cand: _own_fit(matrix, cand, part["conds"]))


def recompute_alive(matrix, fight, pool, conds):
    """조건이 바뀐 뒤 살아 있는 후보를 다시 계산한다. 되살아난 후보 id를 돌려준다"""
    passing = pass_set(matrix, pool, conds)
    before = list(fight["alive"])
    alive = [cand["id"] for cand in passing if fight["out"].get(cand["id"]) != "flex"]
    top = max([-1, *(score(matrix, cand, conds)["s"] for cand in passing if cand["id"] in alive)])
    # 일치도가 낮아 빠졌던 후보라도, 바뀐 조건에서 최고 일치도 이상이면 다시 올린다
    for cand in passing:
        if fight["out"].get(cand["id"]) == "flex" and score(matrix, cand, conds)["s"] >= top:
            alive.append(cand["id"])
    fight["alive"] = [cand["id"] for cand in pool if cand["id"] in alive]
    for ident in fight["alive"]:
        fight["out"].pop(ident, None)
    for ident in before:
        if ident not in fight["alive"] and not fight["out"].get(ident):
            fight["out"][ident] = "must"
    return [ident for ident in fight["alive"] if ident not in before]


def plan_beat(ctx):
    """다음 장면의 수를 계획한다. 누가 무엇을 하는지만 정하고, 말은 대리인 Agent(AI)가 쓴다.

    ctx = {stage, m, pool, parts: [{id, name, persona, conds}], f, maxBeats}
    반환: 수 목록. 각 수 = {who: 'coord'|pid, type, ...재료, effect?} — effect는 화면에 보일 때 적용된다
    """
    stage, matrix, pool, parts, fight = ctx["stage"], ctx["m"], ctx["pool"], ctx["parts"], ctx["f"]
    conds = [cond for part in parts for cond in part["conds"]]
    by_id = {cand["id"]: cand for cand in pool}
    moves = []
    fight["beats"] += 1

    def alive():
        return [by_id[ident] for ident in fight["alive"]]

    def spoke(part):
        return fight["spoke"].get(part["id"], 0)

    if fight["phase"] == "open":
        moves.append({"who": "coord", "type": "start", "stage": stage, "names": [cand["name"] for cand in pool]})
        for part in parts:
            favorite = _favorite_of(matrix, part, pool)
            fight["favorite"][part["id"]] = favorite["id"] if favorite else None
            moves.append({"who": part["id"], "type": "open", "pick": favorite["name"] if favorite else None,
                          "musts": [c["label"] for c in musts(part["conds"])],
                          "flexes": [c["label"] for c in flexes(part["conds"])]})
        fight["phase"] = "must"
        return moves

    if fight["phase"] == "must":
        claimed, lost = [], {}
        for part in parts:
            for cond in musts(part["conds"]):
                hit = [cand for cand in alive() if cand["id"] not in claimed and stat(matrix, cond, cand) == "violate"]
                if not hit:
                    continue
                claimed.extend(cand["id"] for cand in hit)
                names = [cand["name"] for cand in hit]
                notes = [f'{cand["name"]}: {_why(matrix, cond, cand)}' for cand in hit[:3]]
                moves.append({"who": part["id"], "type": "veto", "cands": names, "cond": cond["label"],
                              "notes": [note for note in notes if not note.endswith(": ")]})
                moves.append({"who": "coord", "kind": "verify", "type": "outMust", "cands": names, "owner": part["name"],
                              "cond": cond["label"], "effect": {"out": [cand["id"] for cand in hit], "why": "must"}})
                for other in parts:
                    favorite = fight["favorite"].get(other["id"])
                    if other["id"] != part["id"] and other["id"] not in lost and any(cand["id"] == favorite for cand in hit):
                        lost[other["id"]] = by_id[favorite]["name"]
        for pid, name in lost.items():
            moves.append({"who": pid, "type": "protest", "cand": name})
        left = [ident for ident in fight["alive"] if ident not in claimed]
        if not left:
            moves.append({"who": "coord", "type": "empty", "effect": {"pending": {"type": "empty"}}})
            fight["phase"] = "empty"
            return moves
        fight["phase"] = "flex"
        if not claimed and fight.get("rechecked"):
            fight["rechecked"] = False
            fight["beats"] -= 1
            return plan_beat(ctx)
        fight["rechecked"] = False
        moves.append({"who": "coord", "type": "passed", "names": [by_id[ident]["name"] for ident in left],
                      "none": not claimed})
        return moves

    if fight["phase"] == "flex":
        remaining = alive()
        scored = [{"c": cand, **score(matrix, cand, conds)} for cand in remaining]
        top = max(x["s"] for x in scored)
        low_score = min(x["s"] for x in scored)

        # 안전장치: 더 좁혀지지 않으면 조건 일치도가 가장 높은 후보로 정리한다
        if fight["beats"] > ctx["maxBeats"] and len(remaining) > 1:
            drop = [x["c"]["id"] for x in scored if x["s"] < top]
            move = {"who": "coord", "type": "safeguard"}
            if drop:
                move["effect"] = {"out": drop, "why": "flex"}
            moves.append(move)
            fight["beats"] = 0
            if drop:
                return moves

        if len(remaining) == 1:
            winner = remaining[0]
            total = score(matrix, winner, conds)
            agreed = 0
            for part in parts:
                missed = [c["label"] for c in flexes(part["conds"]) if stat(matrix, c, winner) != "ok"]
                if missed:
                    # 강도는 양보하기 전에 얼마나 버티는지만 바꾼다. 양보 가능한 조건은 결국 양보한다
                    if force_of(part["persona"]) >= 1:
                        moves.append({"who": part["id"], "type": "resist", "cand": winner["name"], "conds": missed})
                    moves.append({"who": part["id"], "type": "concede", "cand": winner["name"], "conds": missed,
                                  "force": force_of(part["persona"])})
                elif agreed < 2:
                    agreed += 1
                    moves.append({"who": part["id"], "type": "agree", "cand": winner["name"]})
            unknown = list(dict.fromkeys(c["label"] for c in must_unknowns(matrix, winner, conds)))
            moves.append({"who": "coord", "kind": "final", "type": "final", "cand": winner["name"], **total,
                          "unknown": unknown,
                          "effect": {"pending": {"type": "result", "id": winner["id"], "score": total}}})
            fight["phase"] = "final"
            return moves

        if top == low_score:
            total = {"s": top, "t": scored[0]["t"]}
            ids = [cand["id"] for cand in remaining]
            moves.append({"who": "coord", "kind": "final", "type": "tie", "names": [cand["name"] for cand in remaining],
                          **total, "effect": {"pending": {"type": "tie", "ids": ids, "score": total}}})
            fight["phase"] = "tie"
            return moves

        # 일치도가 가장 낮은 후보를 두고 싸운다
        def fans(ident):
            return sum(1 for part in parts if fight["favorite"].get(part["id"]) == ident)

        low = min((x for x in scored if x["s"] == low_score), key=lambda x: fans(x["c"]["id"]))
        target = low["c"]
        hits = [{"p": part, "lost": [c for c in flexes(part["conds"]) if stat(matrix, c, target) != "ok"]}
                for part in parts]
        hits = sorted((x for x in hits if x["lost"]), key=lambda x: (-len(x["lost"]), spoke(x["p"])))
        attacker = hits[0]["p"]
        moves.append({"who": attacker["id"], "type": "attack", "cand": target["name"],
                      "conds": [c["label"] for c in hits[0]["lost"]],
                      "notes": [note for note in (_why(matrix, c, target) for c in hits[0]["lost"][:2]) if note]})

        others = [{"p": part, "fit": _own_fit(matrix, target, part["conds"]),
                   "fav": 1 if fight["favorite"].get(part["id"]) == target["id"] else 0}
                  for part in parts if part["id"] != attacker["id"]]
        others.sort(key=lambda x: (-x["fav"], -x["fit"], spoke(x["p"])))
        defender = others[0] if others else None
        if defender and (defender["fav"] or defender["fit"] > 0):
            good = [c for c in defender["p"]["conds"] if stat(matrix, c, target) == "ok"][:2]
            # 주장 강도가 높을수록 오래 버틴다. 결과는 같다
            rounds = force_of(defender["p"]["persona"])
            for n in range(1, rounds + 1):
                moves.append({"who": defender["p"]["id"], "type": "defend", "cand": target["name"],
                              "goods": [c["label"] for c in good],
                              "notes": [note for note in (_why(matrix, c, target) for c in good) if note], "n": n})
                moves.append({"who": attacker["id"], "type": "rebut", "cand": target["name"],
                              "s": low["s"], "t": low["t"], "n": n})
            moves.append({"who": defender["p"]["id"], "type": "giveup", "cand": target["name"], "force": rounds})
        elif defender:
            moves.append({"who": defender["p"]["id"], "type": "okout", "cand": target["name"]})
        moves.append({"who": "coord", "kind": "verify", "type": "outFlex", "cand": target["name"],
                      "s": low["s"], "t": low["t"], "effect": {"out": [target["id"]], "why": "flex"}})
        return moves

    return moves  # final · tie · empty: 더 할 일이 없다
