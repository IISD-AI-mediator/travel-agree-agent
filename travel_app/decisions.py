"""검증표의 숫자 비교, 조건 일치도, 쟁점 추출, 승인 집계 (AI를 부르지 않는다).

후보를 고르는 판단은 심판(graph.judge)이, 확정은 참여자의 승인(hitl_review)이 한다.
여기에는 그 둘이 기대는 계산만 둔다: supervisor가 쓰는 쟁점 추출과 G1(승인 50% 초과) 집계.
"""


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
    # 숫자 한도는 후보의 값이 알려져 있으면 그 값과 지금 한도를 직접 비교한다 (한도를 바꿔도 다시 검증할 필요가 없다)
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


def rank_by_score(matrix, cands, conds):
    """꼭 지켜요 위반이 적은 순, 일치도 높은 순, 확인 못 한 꼭 지켜요 조건이 적은 순, 그다음 원래 순서"""
    return sorted(cands, key=lambda c: (len(must_violations(matrix, c, conds)), -score(matrix, c, conds)["s"],
                                        len(must_unknowns(matrix, c, conds))))


def satisfaction(matrix, cand, conds):
    """한 사람의 조건을 이 후보가 얼마나 채우는가. 꼭 지켜요는 양보 가능해요의 두 배로 세고, 미확인은 절반만 센다.

    반환 {must_ok, must_total, flex_ok, flex_total, broken: [꼭 지켜요 위반 조건], lost: [양보 가능해요 위반 조건], score: 0~1}
    """
    got = total = 0.0
    row = {"must_ok": 0, "must_total": 0, "flex_ok": 0, "flex_total": 0, "broken": [], "lost": []}
    for cond in conds:
        kind = "must" if cond["level"] == "must" else "flex"
        weight = 2.0 if kind == "must" else 1.0
        status = stat(matrix, cond, cand)
        row[f"{kind}_total"] += 1
        total += weight
        if status == "ok":
            row[f"{kind}_ok"] += 1
            got += weight
        elif status == "unknown":
            got += weight / 2
        else:
            row["broken" if kind == "must" else "lost"].append(cond)
    row["score"] = round(got / total, 3) if total else 1.0
    return row


def fairness(matrix, cands, conds_by_pid, owed=()):
    """후보마다 사람별 만족도를 재고, 공정한 순서를 매긴다 (심판이 절충안을 낼 때 기대는 계산).

    순서: 꼭 지켜요를 깨는 수가 적은 곳 → 이미 양보한 사람(owed)의 조건을 또 깨지 않는 곳
          → 가장 덜 만족하는 사람의 만족도가 높은 곳(최소 만족 최대화) → 평균 만족도가 높은 곳.
    반환 [{id, people: {pid: satisfaction}, broken, broken_owed, min, avg, gap, dominated_by}]  (공정한 순서대로)
    """
    rows = []
    for cand in cands:
        people = {pid: satisfaction(matrix, cand, conds) for pid, conds in conds_by_pid.items()}
        scores = [row["score"] for row in people.values()] or [1.0]
        rows.append({
            "id": cand["id"], "people": people,
            "broken": sum(len(row["broken"]) for row in people.values()),
            "broken_owed": sum(len(people[pid]["broken"]) + len(people[pid]["lost"]) for pid in owed if pid in people),
            "min": min(scores), "avg": round(sum(scores) / len(scores), 3), "gap": round(max(scores) - min(scores), 3),
            "dominated_by": None,
        })
    for row in rows:  # 모든 사람에게 같거나 더 좋고 누군가에게는 확실히 더 좋은 후보가 있으면 고를 이유가 없다
        for other in rows:
            if other is row:
                continue
            pairs = [(other["people"][pid]["score"], row["people"][pid]["score"]) for pid in row["people"]]
            if pairs and all(a >= b for a, b in pairs) and any(a > b for a, b in pairs) and other["broken"] <= row["broken"]:
                row["dominated_by"] = other["id"]
                break
    rows.sort(key=lambda row: (row["broken"], row["broken_owed"], -row["min"], -row["avg"]))
    return rows


def favorite_of(matrix, conds, pool, prefer=()):
    """한 참여자의 조건에 가장 잘 맞는 후보. 같으면 그 참여자의 대리인이 직접 조사한 후보(prefer)를 앞세운다"""
    if not pool:
        return None

    def key(cand):
        return (len(must_violations(matrix, cand, conds)),
                -sum(1 for c in conds if stat(matrix, c, cand) == "ok"),
                0 if cand["id"] in prefer else 1)

    return min(pool, key=key)


def find_issues(matrix, cands, conds_by_pid, picks):
    """쟁점: 누군가 미는 후보가 다른 참여자의 조건을 위반하는 곳. supervisor가 다음 발언자를 정하는 데 쓴다.

    반환 [{cand, supporters: [pid], against: pid, conds: [{label, level}], must: bool}]
    """
    issues = []
    for cand_id in dict.fromkeys(pick for pick in picks.values() if pick):
        cand = cands.get(cand_id)
        if not cand:
            continue
        supporters = [pid for pid, pick in picks.items() if pick == cand_id]
        for pid, conds in conds_by_pid.items():
            if pid in supporters:
                continue
            hit = [c for c in conds if stat(matrix, c, cand) == "violate"]
            if hit:
                hit.sort(key=lambda c: c["level"] != "must")
                issues.append({"cand": cand_id, "supporters": supporters, "against": pid,
                               "conds": [{"label": c["label"], "level": c["level"]} for c in hit[:3]],
                               "must": any(c["level"] == "must" for c in hit)})
    return issues


def agreed(picks, pids):
    """모든 대리인이 같은 후보를 밀고 있는가"""
    chosen = [picks.get(pid) for pid in pids]
    return bool(chosen) and all(chosen) and len(set(chosen)) == 1


def reject_reasons(review, pid):
    """한 사람이 거부한 후보마다 적은 이유 {후보 id: 글}.

    예전에 저장된 방에는 이유가 사람마다 글 하나로 남아 있다: 그 사람이 거부한 후보 모두에 붙인다.
    """
    saved = review["reasons"].get(pid) or {}
    ballot = review["votes"].get(pid) or {}
    if isinstance(saved, str):
        saved = {ident: saved for ident in review["cands"]}
    return {ident: saved[ident] for ident in review["cands"] if saved.get(ident) and ballot.get(ident) is False}


def tally(votes, cand_ids, total, count=1):
    """G1 집계. 참여 인원의 50%를 초과해 승인한 후보만 통과한다 (정확히 50%는 통과하지 못한다).

    votes: {pid: {후보 id: 승인 여부}}, cand_ids: 심판이 정한 순서, count: 확정할 곳의 수
    반환 {counts: {후보 id: 승인 수}, passed: [후보 id], winners: [후보 id] (count곳까지), winner: 첫 곳 또는 None}
    승인 수가 많은 후보부터 확정되고, 같으면 심판의 순위가 앞선 후보다.
    """
    counts = {ident: sum(1 for ballot in votes.values() if ballot.get(ident) is True) for ident in cand_ids}
    passed = [ident for ident in cand_ids if counts[ident] * 2 > total]
    winners = sorted(passed, key=lambda ident: (-counts[ident], cand_ids.index(ident)))[:count]
    return {"counts": counts, "passed": passed, "winners": winners, "winner": winners[0] if winners else None}
