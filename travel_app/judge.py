"""심판 에이전트(judge SubGraph)의 입력 구성, 판단 검증, Goal 점검.

심판은 조율이 되는지 보고(evaluate), 필요하면 절충 후보를 찾게 하고(compromise), 후보와 근거를 낸다(select_top3).
후보 수는 확정할 곳 + 2곳이다: 여행지와 숙소는 3곳, 음식점은 방장이 정한 수(1~3곳)에 따라 3~5곳.
G1(승인 50% 초과)은 사람이 누른 승인 / 거부로만 잰다. 여기서는 G2(실재)와 G3(근거 인용)만 점검한다.
"""

from . import decisions
from .models import ModelError
from .places import for_ai
from .presentation import explanation_text, validate_explanation
from .store import MAX_RETRIES, STAGES, conds_by_pid, conds_of, cur_key, pick_count, shortlist_size

GROUNDED = ("osm", "hotels", "web")  # 후보가 나온 검색 도구


def grounded(cand):
    """G2: 검색 도구의 결과에서 나온 후보인가 (이름과 출처가 있다)"""
    return bool(cand.get("name")) and cand.get("source") in GROUNDED


METHODS = {
    "all_kept": "모두의 ‘꼭 지켜요’를 지키는 곳",
    "tradeoff": "서로 조금씩 내려놓는 절충",
    "compensation": "이번에 양보하고 다음에 돌려받는 절충",
    "new_option": "새로 찾은 절충 후보",
    "agreed": "대리인들이 대화로 합의한 곳",
}


def earlier_concessions(room, sk):
    """앞 항목에서 확정된 곳 때문에 누가 무엇을 내려놓았는가 → 이번 항목에서 먼저 챙길 사람(owed)을 가린다.

    반환 ({pid: [{stage, label, level}]}, owed: [pid])  owed는 남들보다 더 많이 양보한 사람이다.
    """
    gave = {part["id"]: [] for part in room["parts"]}
    for stage_key in STAGES[:STAGES.index(sk)]:
        cand = (room.get("picked") or {}).get(stage_key)
        matrix = (room["stages"].get(stage_key) or {}).get("matrix")
        if not cand or matrix is None:
            continue
        for cond in conds_of(room, stage_key):
            if cond["pid"] in gave and decisions.stat(matrix, cond, cand) == "violate":
                gave[cond["pid"]].append({"stage": stage_key, "label": cond["label"], "level": cond["level"]})
    weight = {pid: sum(2 if item["level"] == "must" else 1 for item in items) for pid, items in gave.items()}
    least = min(weight.values(), default=0)
    return gave, [pid for pid, value in weight.items() if value > least]


def analysis_for(room, sk, eligible):
    """심판이 기대는 계산: 후보마다 사람별 만족도, 공정한 순서, 앞 항목의 양보 내역"""
    stage = room["stages"][sk]
    by_pid = conds_by_pid(room, sk)
    gave, owed = earlier_concessions(room, sk)
    rows = decisions.fairness(stage["matrix"], eligible, by_pid, owed)
    # 대리인들이 토론 끝에 모두 같은 곳을 밀고 있으면 그곳이 사람들이 스스로 이른 합의다
    picks = {stage["debate"]["picks"].get(part["id"]) for part in room["parts"]} if stage.get("debate") else set()
    agreed = next(iter(picks)) if len(picks) == 1 and None not in picks else None
    if agreed not in {cand["id"] for cand in eligible}:
        agreed = None
    return {
        "agreed_in_debate": agreed,
        "how_to_read": "score는 0~1 (꼭 지켜요는 2점, 양보 가능해요는 1점, 미확인은 절반). min_score가 높을수록 가장 아쉬운 사람이 덜 아쉽다.",
        "fair_order": [row["id"] for row in rows],
        "per_candidate": [{
            "id": row["id"], "firm_broken": row["broken"], "min_score": row["min"], "avg_score": row["avg"],
            "gap": row["gap"], "dominated_by": row["dominated_by"],
            "people": [{"participant": pid, "firm_kept": f'{sat["must_ok"]}/{sat["must_total"]}',
                        "soft_kept": f'{sat["flex_ok"]}/{sat["flex_total"]}', "score": sat["score"],
                        "firm_broken": [c["vkey"] for c in sat["broken"]], "soft_lost": [c["vkey"] for c in sat["lost"]]}
                       for pid, sat in row["people"].items()],
        } for row in rows],
        "earlier_concessions": [{"participant": pid, "gave_up": items} for pid, items in gave.items() if items],
        "owed": owed,
        "next_stage": STAGES[STAGES.index(sk) + 1] if STAGES.index(sk) + 1 < len(STAGES) else None,
    }


def case_for(room):
    sk = cur_key(room)
    stage = room["stages"][sk]
    conds = conds_of(room, sk)
    pool, matrix, debate = stage["pool"], stage["matrix"], stage["debate"]
    names = {part["id"]: part["name"] for part in room["parts"]}
    by_id = {cand["id"]: cand for cand in pool}
    eligible = [cand for cand in pool if grounded(cand)]
    analysis = analysis_for(room, sk, eligible)
    compromise = stage["compromise"]
    picked = room.get("picked") or {}
    ranked = decisions.rank_by_score(matrix, eligible, conds)
    candidates = []
    for cand in pool:
        candidates.append({
            "id": cand["id"], "name": cand["name"], "eligible": cand in eligible,
            "researched_by": [names.get(pid, "심판") for pid in cand.get("by") or []],
            "passes_must": not decisions.must_violations(matrix, cand, conds), "facts": for_ai(cand),
            "checks": [{"key": c["vkey"], "owner": c["pid"], "label": c["label"], "level": c["level"],
                        "status": decisions.stat(matrix, c, cand),
                        "basis": (decisions.cell_of(matrix, c, cand) or {}).get("basis", ""),
                        "value": (decisions.cell_of(matrix, c, cand) or {}).get("value")}
                       for c in conds],
        })
    issues = decisions.find_issues(matrix, by_id, conds_by_pid(room, sk), debate["picks"])
    return {
        "stage": sk, "attempt": stage["attempt"] + 1, "max_attempts": MAX_RETRIES,
        # 심판의 분기: 대리인들이 대화로 합의했으면 정리만 하고(summarize), 맞선 채 끝났으면 절충안을 낸다(mediate)
        "mode": "summarize" if analysis["agreed_in_debate"] else "mediate",
        "allowed_actions": ["recommend", *([] if compromise or analysis["agreed_in_debate"] else ["search_compromise"])],
        "candidates": candidates,
        "region": {"origin": room.get("origin"), "dest": (picked.get("dest") or {}).get("name"),
                   "stay": (picked.get("stay") or {}).get("name")},
        "compromise_search": compromise["status"] if compromise else None,
        "ranked_ids": [c["id"] for c in ranked],
        # places_to_pick: 이 항목에서 확정할 곳의 수. 후보는 그보다 2곳 많이 낸다 (앞의 places_to_pick곳이 제안, 나머지는 대안)
        "places_to_pick": pick_count(room, sk), "max_recommendations": min(shortlist_size(room, sk), len(eligible)),
        "conditions": [{"owner": c["pid"], "label": c["label"], "level": c["level"], "type": c["type"],
                        "limit": c.get("limit")} for c in conds],
        "participants": [{"id": p["id"], "name": p["name"]} for p in room["parts"]],
        # 토론이 끝났을 때 대리인마다 밀던 후보와, 대화로 풀리지 않은 쟁점
        "final_picks": [{"participant": pid, "candidate": pick} for pid, pick in debate["picks"].items() if pick],
        "unresolved_issues": [{"candidate": issue["cand"], "against": issue["against"],
                               "conditions": issue["conds"]} for issue in issues],
        # 지난 시도에서 얻은 교훈 (Reflexion)
        "lessons": [item["text"] for item in room["reflections"] if item["stage"] == sk],
        # move: 대리인이 그 말로 한 일 (attack 공격 · persuade 설득 · propose 제안 · concede 양보 · ask 질문 · hold 버팀)
        "discussion": [{"speaker": m["who"], "text": m["text"], **({"move": m["move"]} if m.get("move") else {})}
                       for m in debate["msgs"][-80:] if m["kind"] in ("agent", "change")],
        "analysis": analysis,
    }


def validate_verdict(out, case):
    """형식이 틀린 판단은 받지 않는다. 후보를 조용히 바꾸거나 규칙으로 대신 고르지 않는다."""
    def reject():
        raise ModelError("심판의 판단이 후보 · 조건 또는 응답 형식과 맞지 않아요. 다시 시도해 주세요.", "bad_output")

    if not isinstance(out, dict) or out.get("action") not in case["allowed_actions"]:
        reject()
    action, ids, why = out["action"], out.get("candidate_ids"), out.get("rationale")
    if isinstance(why, dict):
        explanation = validate_explanation(why)
    elif isinstance(out.get("explanation"), dict):  # 저장해 둔 판단을 다시 확인할 때
        explanation = validate_explanation(out["explanation"])
    else:
        reject()
    if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids) or len(ids) != len(set(ids)):
        reject()
    eligible = {c["id"] for c in case["candidates"] if c["eligible"]}
    if not set(ids) <= eligible:
        reject()

    searches = out.get("searches") or []
    if not isinstance(searches, list):
        reject()
    if action == "search_compromise":
        if ids or not 1 <= len(searches) <= 2:
            reject()
        queries = set()
        for search in searches:
            if (not isinstance(search, dict) or not isinstance(search.get("query"), str)
                    or not 1 <= len(search["query"].strip()) <= 160 or not isinstance(search.get("name"), str)
                    or len(search["name"].strip()) > 40 or (case["stage"] == "dest" and not search["name"].strip())):
                reject()
            normalized = " ".join(search["query"].casefold().split())
            if normalized in queries:
                reject()
            queries.add(normalized)
    else:
        searches = []
        # 후보가 충분하면 반드시 확정할 곳 + 2곳을 고른다
        if len(ids) != case["max_recommendations"] or not ids:
            reject()

    # 후보별 근거: 이유 한 줄, 반영한 조건, 절충한 조건. State에 없는 조건을 가리키는 인용은 버린다 (G3는 goal_check가 잰다)
    checks = {c["id"]: {check["key"]: check for check in c["checks"]} for c in case["candidates"]}
    rows = {}
    for row in out.get("ranking") or []:
        if not isinstance(row, dict) or row.get("candidate") not in ids or row["candidate"] in rows:
            continue
        reason = row.get("why")
        if not isinstance(reason, str) or not reason.strip():
            reject()
        known = checks[row["candidate"]]
        reflected = list(dict.fromkeys(
            key for key in row.get("reflected") or [] if isinstance(key, str) and key in known))
        conceded, seen = [], set()
        for item in row.get("conceded") or []:
            key = item.get("condition") if isinstance(item, dict) else None
            if key in known and key not in seen and key not in reflected:
                seen.add(key)
                conceded.append({"condition": key, "how": " ".join(str(item.get("how") or "").split())[:120]})
        rows[row["candidate"]] = {"id": row["candidate"], "why": " ".join(reason.split())[:160],
                                  "reflected": reflected, "conceded": conceded}
    if action == "recommend" and set(rows) != set(ids):
        reject()
    # 절충 방식과 맞교환: 누가 무엇을 내려놓고 대신 무엇을 얻는가. 모르는 사람 · 조건을 가리키면 버린다
    method = out.get("method") if out.get("method") in METHODS else None
    people = {p["id"] for p in case["participants"]}
    top = checks.get(ids[0], {}) if ids else {}
    deals = []
    for item in out.get("deals") or []:
        if (isinstance(item, dict) and item.get("who") in people and item.get("gives") in top
                and top[item["gives"]]["status"] != "ok" and top[item["gives"]]["owner"] == item["who"] and isinstance(item.get("gets"), str) and item["gets"].strip()):
            deal = {"who": item["who"], "gives": item["gives"], "gets": " ".join(item["gets"].split())[:100]}
            if (deal["who"], deal["gives"]) not in {(d["who"], d["gives"]) for d in deals}:
                deals.append(deal)
    if action == "recommend" and not method:
        broken = next((row["firm_broken"] for row in case["analysis"]["per_candidate"] if row["id"] == ids[0]), 0)
        method = "all_kept" if not broken else "compensation" if deals else "tradeoff"
    return {"action": action, "candidate_ids": ids, "rationale": explanation_text(explanation),
            "explanation": explanation, "ranking": [rows[ident] for ident in ids],
            "method": method, "deals": deals[:4],
            "searches": [{"name": item["name"].strip(), "query": item["query"].strip()} for item in searches]}


def second_thought(verdict, case):
    """합리성 점검: 1순위가 누가 봐도 더 나은 후보를 제치고 올라왔으면 심판에게 한 번 더 묻는다. 문제가 없으면 None"""
    if verdict["action"] != "recommend" or not verdict["candidate_ids"]:
        return None
    rows = {row["id"]: row for row in case["analysis"]["per_candidate"]}
    names = {c["id"]: c["name"] for c in case["candidates"]}
    top = rows.get(verdict["candidate_ids"][0])
    best = rows.get(case["analysis"]["fair_order"][0]) if case["analysis"]["fair_order"] else None
    agreed = case["analysis"].get("agreed_in_debate")
    if agreed:  # 합의했으면 심판은 정리만 한다: 1순위는 합의한 곳이어야 한다
        if verdict["candidate_ids"][0] == agreed:
            return None
        return (f'대리인들이 대화로 이미 {names[agreed]}(으)로 합의했다. 심판은 새 절충안을 내지 않고 정리만 한다. '
                f'{names[agreed]}을(를) 1순위로 두고 합의에 이른 이유를 정리한다.')
    if not top or not best or top["id"] == best["id"]:
        return None
    if top["dominated_by"]:
        return (f'{names[top["id"]]}보다 {names[top["dominated_by"]]} 쪽이 모든 참여자에게 같거나 더 낫다. '
                "그래도 이 순서여야 하는 이유가 없으면 순서를 바꾼다.")
    if top["firm_broken"] > best["firm_broken"]:
        return (f'{names[best["id"]]}은(는) 꼭 지켜요를 {best["firm_broken"]}개만 깨는데 1순위 {names[top["id"]]}은(는) '
                f'{top["firm_broken"]}개를 깬다. 그래도 이 순서여야 하는 이유가 없으면 순서를 바꾼다.')
    return None


def settle(verdict, case):
    """합의한 토론(mode = summarize)의 판단을 다듬는다: 합의한 곳이 1순위이고, 절충 방식은 '대화로 합의'다"""
    agreed = case["analysis"].get("agreed_in_debate")
    if not agreed or verdict["action"] != "recommend" or agreed not in verdict["candidate_ids"]:
        return verdict
    ids = [agreed, *(ident for ident in verdict["candidate_ids"] if ident != agreed)]
    moved = ids != verdict["candidate_ids"]
    rows = {row["id"]: row for row in verdict["ranking"]}
    return {**verdict, "candidate_ids": ids, "ranking": [rows[ident] for ident in ids], "method": "agreed",
            "deals": [] if moved else verdict["deals"]}


def goal_check(verdict, case):
    """G2 · G3 점검 → goal_met. 미달이면 reflect로 간다.

    G2: 후보마다 검색 도구의 출처로 이름과 위치를 확인했다.
    G3: 이유마다 State의 조건 검증 결과를 인용한다 (조건이 하나도 없으면 인용할 것이 없으므로 충족으로 본다).
    """
    by_id = {c["id"]: c for c in case["candidates"]}
    g2 = all(by_id[ident]["eligible"] for ident in verdict["candidate_ids"])
    g3 = all(not by_id[row["id"]]["checks"] or row["reflected"] or row["conceded"] for row in verdict["ranking"])
    missing = [by_id[row["id"]]["name"] for row in verdict["ranking"]
               if by_id[row["id"]]["checks"] and not (row["reflected"] or row["conceded"])]
    detail = ("" if g2 and g3 else "출처를 확인하지 못한 후보가 있어요." if not g2
              else f'{", ".join(missing)}의 추천 이유가 조건 검증 결과를 인용하지 않았어요.')
    return {"G2": g2, "G3": g3, "goal_met": g2 and g3, "detail": detail}
