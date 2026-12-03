"""AI 판사에게 줄 사건과, 판결을 적용하기 전의 결정적 검증.

LLM은 허용된 행동과 후보만 선택한다. 필수조건·사용자 동의·참조 무결성은 코드가 검사한다.
"""

from . import decisions
from .models import ModelError
from .store import MAX_DISCUSSION_ROUNDS, MAX_ROUNDS, PICK_SIZE, WANT_PASS, conds_of, cur_key


def case_for(room):
    sk = cur_key(room)
    stage, mode = room["stages"][sk], room["mode"]
    conds = conds_of(room, sk)
    pool = stage["pool"]
    # 토론의 말투나 이전 규칙 엔진의 선호 탈락 기록으로 후보를 제한하지 않는다.
    # 판사는 전체 후보의 필수조건 검증 결과와 실제 공개 대화를 함께 본다.
    passing = decisions.pass_set(stage["matrix"], pool, conds)
    ranked = decisions.rank_by_score(stage["matrix"], passing, conds)
    asks = []
    if mode == "normal" and passing:
        coord = stage["coord"]
        if coord["round"] < MAX_ROUNDS and len(passing) < WANT_PASS:
            asks = decisions.find_asks(stage["matrix"], pool, conds, coord["declined"])
    allowed = (["recommend", *(["ask"] if asks else [])] if mode == "normal" else ["decide"])
    tie_ids = []
    if mode == "fighter" and passing:
        top = max(decisions.score(stage["matrix"], cand, conds)["s"] for cand in passing)
        tie_ids = [cand["id"] for cand in passing if decisions.score(stage["matrix"], cand, conds)["s"] == top]
        if len(tie_ids) > 1:
            allowed.append("tie")
    if not passing:
        allowed = ["relax"]
    rounds = (stage.get("fight") or {}).get("discussionRounds", 0)
    if mode == "fighter" and passing and rounds < MAX_DISCUSSION_ROUNDS:
        allowed.append("discuss")
    candidates = []
    for cand in stage["pool"]:
        candidates.append({
            "id": cand["id"], "name": cand["name"], "eligible": cand in passing,
            "score": decisions.score(stage["matrix"], cand, conds),
            "checks": [{"key": c["vkey"], "owner": c["pid"], "label": c["label"], "level": c["level"],
                        "status": decisions.stat(stage["matrix"], c, cand),
                        "basis": (decisions.cell_of(stage["matrix"], c, cand) or {}).get("basis", ""),
                        "value": (decisions.cell_of(stage["matrix"], c, cand) or {}).get("value")}
                       for c in conds],
        })
    return {"stage": sk, "mode": mode, "allowed_actions": allowed, "candidates": candidates,
            "ranked_ids": [c["id"] for c in ranked], "tie_ids": tie_ids, "max_recommendations": PICK_SIZE,
            "participants": [{"id": p["id"], "name": p["name"]} for p in room["parts"]],
            "discussion_round": rounds, "max_discussion_rounds": MAX_DISCUSSION_ROUNDS,
            "asks": asks,
            "discussion": [{"speaker": m["who"], "text": m["text"]}
                           for m in (stage["fight"]["msgs"][-40:] if mode == "fighter" else [])]}


def validate_verdict(out, case):
    """잘못된 판결은 중단한다. 후보를 조용히 바꾸거나 규칙 판결로 대체하지 않는다."""
    def reject():
        raise ModelError("AI 판사의 판단이 후보·조건 또는 응답 형식과 맞지 않아요. 다시 시도해 주세요.", "bad_output")

    if not isinstance(out, dict) or out.get("action") not in case["allowed_actions"]:
        reject()
    ids, why, evidence = out.get("candidate_ids"), out.get("rationale"), out.get("evidence")
    if (not isinstance(ids, list) or any(not isinstance(i, str) for i in ids)
            or len(ids) != len(set(ids)) or not isinstance(why, str) or not 1 <= len(why.strip()) <= 1000
            or not isinstance(evidence, list) or len(evidence) > 40):
        reject()
    eligible = {c["id"] for c in case["candidates"] if c["eligible"]}
    if not set(ids) <= eligible:
        reject()
    action = out["action"]
    if action == "recommend" and not 1 <= len(ids) <= min(case["max_recommendations"], len(eligible)):
        reject()
    if action == "decide" and len(ids) != 1:
        reject()
    if action == "tie" and (len(ids) < 2 or not set(ids) <= set(case["tie_ids"])):
        reject()
    if action in ("ask", "relax", "discuss") and ids:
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
            "turns": [{"participant": t["participant"], "instruction": t["instruction"].strip()} for t in turns],
            "evidence": [{"candidate": r["candidate"], "condition": r["condition"]} for r in evidence]}
