"""AI 판사의 조율 입력과 판결 검증."""

from . import decisions
from .models import ModelError
from .places import for_ai
from .presentation import explanation_text, validate_explanation
from .store import FIGHT_PICK_SIZE, MAX_DISCUSSION_ROUNDS, PICK_SIZE, conds_of, cur_key, stage_mode


def case_for(room):
    sk = cur_key(room)
    stage, mode = room["stages"][sk], stage_mode(room, sk)
    conds = conds_of(room, sk)
    pool = stage["pool"]
    passing = decisions.pass_set(stage["matrix"], pool, conds)
    rounds = (stage.get("fight") or {}).get("discussionRounds", 0)
    compromise = stage.get("compromiseSearch")
    picked = room.get("picked") or {}
    if mode == "fighter":
        eligible = pool
        allowed = ["recommend", *(["discuss"] if rounds < MAX_DISCUSSION_ROUNDS else [])]
        if not compromise:
            allowed.append("search_compromise")
        size = min(FIGHT_PICK_SIZE, len(pool))
    else:
        eligible = passing
        allowed = ["recommend", "fight"] if passing and not decisions.conflicting_limits(conds) else ["fight"]
        size = min(PICK_SIZE, len(eligible))
    ranked = decisions.rank_by_score(stage["matrix"], passing, conds)
    if mode == "fighter":
        alternatives = [cand for cand in eligible if cand not in passing]
        ranked.extend(decisions.rank_by_score(stage["matrix"], alternatives, conds))
    candidates = []
    for cand in stage["pool"]:
        candidates.append({
            "id": cand["id"], "name": cand["name"], "eligible": cand in eligible,
            "passes_must": cand in passing, "facts": for_ai(cand),
            "score": decisions.score(stage["matrix"], cand, conds),
            "checks": [{"key": c["vkey"], "owner": c["pid"], "label": c["label"], "level": c["level"],
                        "status": decisions.stat(stage["matrix"], c, cand),
                        "basis": (decisions.cell_of(stage["matrix"], c, cand) or {}).get("basis", ""),
                        "value": (decisions.cell_of(stage["matrix"], c, cand) or {}).get("value")}
                       for c in conds],
        })
    return {"stage": sk, "mode": mode, "allowed_actions": allowed, "candidates": candidates,
            "region": {"origin": room.get("origin"), "dest": (picked.get("dest") or {}).get("name"),
                       "stay": (picked.get("stay") or {}).get("name")},
            "compromise_search": compromise["status"] if compromise else None,
            "ranked_ids": [c["id"] for c in ranked], "max_recommendations": size,
            "conditions": [{"owner": c["pid"], "label": c["label"], "level": c["level"], "type": c["type"],
                            "limit": c.get("limit")}
                           for c in conds],
            "participants": [{"id": p["id"], "name": p["name"]} for p in room["parts"]],
            "discussion_round": rounds, "max_discussion_rounds": MAX_DISCUSSION_ROUNDS,
            "discussion": [{"speaker": m["who"], "text": m["text"]}
                           for m in (stage["fight"]["msgs"][-40:] if mode == "fighter" else [])]}


def validate_verdict(out, case):
    """잘못된 판결은 중단한다. 후보를 조용히 바꾸거나 규칙 판결로 대체하지 않는다."""
    def reject():
        raise ModelError("AI 판사의 판단이 후보·조건 또는 응답 형식과 맞지 않아요. 다시 시도해 주세요.", "bad_output")

    if not isinstance(out, dict) or out.get("action") not in case["allowed_actions"]:
        reject()
    ids, why, evidence = out.get("candidate_ids"), out.get("rationale"), out.get("evidence")
    explanation = None
    if isinstance(why, dict):
        explanation = validate_explanation(why)
        why = explanation_text(explanation)
    elif "explanation" in out:
        # Agents.judge → graph.supervisor 적용 직전의 두 번째 검증에서도 같은 설명을 보존한다.
        explanation = validate_explanation(out["explanation"])
        if why != explanation_text(explanation):
            reject()
    if (not isinstance(ids, list) or any(not isinstance(i, str) for i in ids)
            or len(ids) != len(set(ids)) or not isinstance(why, str) or not 1 <= len(why.strip()) <= 1000
            or not isinstance(evidence, list) or len(evidence) > 40):
        reject()
    eligible = {c["id"] for c in case["candidates"] if c["eligible"]}
    if not set(ids) <= eligible:
        reject()
    action = out["action"]
    if action == "recommend":
        count = min(case["max_recommendations"], len(eligible))
        if not 1 <= len(ids) <= count or case.get("mode") == "fighter" and len(ids) != count:
            reject()
    if action == "decide" and len(ids) != 1:
        reject()
    if action == "tie" and (len(ids) < 2 or not set(ids) <= set(case["tie_ids"])):
        reject()
    if action in ("ask", "relax", "discuss", "fight", "search_compromise") and ids:
        reject()
    turns = out.get("turns", [])
    if not isinstance(turns, list):
        reject()
    if action == "discuss":
        participants = {p["id"] for p in case["participants"]}
        if not 1 <= len(turns) <= len(participants):
            reject()
        seen = set()
        for turn in turns:
            if (not isinstance(turn, dict) or not isinstance(turn.get("participant"), str)
                    or turn["participant"] not in participants or turn["participant"] in seen
                    or not isinstance(turn.get("instruction"), str)
                    or not 1 <= len(turn["instruction"].strip()) <= 600):
                reject()
            seen.add(turn["participant"])
    elif turns:
        reject()
    searches = out.get("searches", [])
    if not isinstance(searches, list):
        reject()
    if action == "search_compromise":
        if not 1 <= len(searches) <= 2:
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
    elif searches:
        reject()
    refs = {(c["id"], check["key"]) for c in case["candidates"] for check in c["checks"]}
    for ref in evidence:
        if (not isinstance(ref, dict) or not isinstance(ref.get("candidate"), str)
                or not isinstance(ref.get("condition"), str)
                or (ref["candidate"], ref["condition"]) not in refs):
            reject()
    if refs and not evidence:
        reject()
    if ids and any(c["checks"] for c in case["candidates"] if c["id"] in ids):
        if not any(ref["candidate"] in ids for ref in evidence):
            reject()
    return {"action": action, "candidate_ids": ids, "rationale": why.strip(),
            **({"explanation": explanation} if explanation else {}),
            "turns": [{"participant": t["participant"], "instruction": t["instruction"].strip()} for t in turns],
            "searches": [{"name": item["name"].strip(), "query": item["query"].strip()} for item in searches],
            "evidence": [{"candidate": r["candidate"], "condition": r["condition"]} for r in evidence]}
