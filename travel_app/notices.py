"""조율 Agent의 안내문과, 대리인 Agent에게 주는 발언 지시

· notice(): 후보 탈락, 결론처럼 엔진이 정한 사실을 그대로 알리는 시스템 안내. 사실 전달이라 고정 문장으로 둔다.
· direction(): 대리인이 이번 수에 "무엇을 하는지"만 적은 지시. 실제 발언은 AI가 주장 강도 · 말투에 맞춰 쓴다.
"""

from .domain import STAGE_LABEL, josa


def _q(label):
    return f"‘{label}’"


def _list(items):
    return ", ".join(items)


def _qlist(labels):
    return ", ".join(_q(label) for label in labels)


def _frac(move):
    return f'{move["s"]}/{move["t"]}'


def _particle(word, pair):
    return josa(word, pair)[len(str(word)):]


def _passed(m):
    if m["none"]:
        return "꼭 지켜요 조건을 위반한 후보는 없어요. 이제 양보 가능한 조건으로 좁혀 볼게요."
    if len(m["names"]) == 1:
        return f'꼭 지켜요 조건을 통과한 후보는 {m["names"][0]} 한 곳뿐이에요.'
    return f'꼭 지켜요 조건을 통과한 후보는 {len(m["names"])}곳이에요: {_list(m["names"])}. 이제 양보 가능한 조건으로 좁혀 볼게요.'


def _final(m):
    unknown = (f' 다만 {josa(_qlist(m["unknown"]), "은/는")} 데이터로 확인하지 못했어요. 직접 확인해 주세요.'
               if m.get("unknown") else "")
    return f'결론이 나왔어요: {m["cand"]}. 꼭 지켜요 조건을 위반하지 않았고, 조건 일치도가 가장 높아요 ({_frac(m)}).{unknown}'


def _recheck(m):
    revived = f' {josa(_list(m["revived"]), "이/가")} 다시 후보에 올랐어요.' if m["revived"] else ""
    return f'조건이 바뀌어 후보를 다시 확인했어요.{revived} 남은 후보: {_list(m["names"])}.'


def _persona(m):
    tone = f'“{m["style"]}”' if m["style"] else m["tone"]
    return f'{m["owner"]} 님의 대리인 설정이 바뀌었어요 (주장 강도 {m["intensity"]} · 말투 {tone}).'


NOTICE = {
    "searching": lambda m: f'{STAGE_LABEL[m["stage"]]} 후보를 찾고 있어요. 실제 장소 데이터를 가져오는 중이에요.',
    "verifying": lambda m: f'후보 {m["n"]}곳을 찾았어요. 각 조건을 충족하는지 검증하고 있어요.',
    "start": lambda m: (f'{josa(STAGE_LABEL[m["stage"]], "을/를")} 정할게요. 후보는 {len(m["names"])}곳이에요: '
                        f'{_list(m["names"])}. 대리인들은 입장을 말해 주세요.'),
    "outMust": lambda m: f'필수조건 검증 · {_list(m["cands"])} 탈락 — {m["owner"]} 님의 꼭 지켜요 조건 {_q(m["cond"])} 위반',
    "passed": _passed,
    "outFlex": lambda m: f'{m["cand"]} 제외 — 조건 일치도가 {_frac(m)}{_particle(m["t"], "으로/로")} 남은 후보 중 가장 낮아요',
    "final": _final,
    "tie": lambda m: f'{josa(_list(m["names"]), "이/가")} 조건 일치도 동률이에요 ({_frac(m)}). 직접 대화하기와 무작위 고르기 중 투표로 정해 주세요.',
    "empty": lambda m: "모든 참여자의 꼭 지켜요 조건을 통과하는 후보가 없어요. 풀 수 있는 조건이 있는지 여쭤볼게요.",
    "recheck": _recheck,
    "safeguard": lambda m: "같은 주장이 되풀이되어 더 좁혀지지 않아요. 조건 일치도가 가장 높은 후보로 정리할게요.",
    "persona": _persona,
}


def notice(move):
    return NOTICE[move["type"]](move)


def _basis(m):
    return f' 근거: {" / ".join(m["notes"])}.' if m.get("notes") else ""


def _open(m):
    return " ".join(part for part in (
        "첫 입장을 밝힌다.",
        f'{josa(m["pick"], "을/를")} 추천한다.' if m["pick"] else "",
        f'{josa(_qlist(m["musts"]), "은/는")} 꼭 지켜야 하는 조건이라 바꿀 수 없다고 밝힌다.' if m["musts"] else "",
        f'{josa(_qlist(m["flexes"]), "은/는")} 양보할 수는 있지만 되도록 맞추고 싶은 조건이라고 말한다.' if m["flexes"] else "",
        "따로 조건이 없어 다른 참여자들의 결정에 맞추겠다고 말한다." if not m["musts"] and not m["flexes"] else "",
    ) if part)


def _defend(m):
    if m["n"] >= 2:
        return f'{josa(m["cand"], "을/를")} 빼는 데 한 번 더 반대하며 버틴다. 아직 양보하지 않는다.'
    goods = f' {josa(m["cand"], "은/는")} {_qlist(m["goods"])}에는 맞는다는 점을 든다.' if m["goods"] else ""
    return f'{josa(m["cand"], "을/를")} 빼는 데 반대하며 버틴다.{goods}{_basis(m)} 아직 양보하지 않는다.'


def _rebut(m):
    if m["n"] >= 2:
        return f'{m["cand"]}에 대한 반대를 굽히지 않는다. 조건을 하나씩 대어 봐도 결과가 같다고 다시 말한다.'
    return (f'상대의 옹호에 답한다. {josa(m["cand"], "은/는")} 남은 후보 중 맞는 조건이 가장 적다'
            f'(양보 가능한 조건 {m["t"]}개 중 {m["s"]}개 충족)는 점을 든다.')


def _giveup(m):
    lead = "끝까지 버텼지만 " if m["force"] >= 2 else "상대의 말이 타당하다고 보고 " if m["force"] == 1 else "더 다투지 않고 "
    return f'{lead}{josa(m["cand"], "을/를")} 후보에서 빼는 데 동의하며 물러선다.'


DIRECTION = {
    "open": _open,
    "veto": lambda m: (f'{josa(_list(m["cands"]), "이/가")} 내 꼭 지켜요 조건 {_q(m["cond"])}을 위반하므로 후보에서 빼야 한다고 '
                       f'요구한다. 이 조건은 양보하지 않는다.{_basis(m)}'),
    "protest": lambda m: (f'내가 밀던 {josa(m["cand"], "이/가")} 다른 참여자의 꼭 지켜요 조건 때문에 빠져서 아쉬워한다. '
                          "그래도 꼭 지켜야 하는 조건이므로 받아들인다."),
    "attack": lambda m: (f'{josa(m["cand"], "이/가")} 내 조건 {_qlist(m["conds"])}에 맞지 않는다고 지적하고, '
                         f'이 후보를 빼자고 주장한다.{_basis(m)}'),
    "defend": _defend,
    "rebut": _rebut,
    "giveup": _giveup,
    "okout": lambda m: f'{josa(m["cand"], "을/를")} 후보에서 빼는 데 동의한다.',
    "resist": lambda m: (f'마지막 남은 후보 {josa(m["cand"], "이/가")} 내 조건 {_qlist(m["conds"])}에 맞지 않아 '
                         "이대로 정하기 아쉽다며 버틴다. 아직 양보하지 않는다."),
    "concede": lambda m: (f'{josa(_qlist(m["conds"]), "은/는")} 양보 가능한 조건이므로 '
                          f'{"끝까지 버틴 끝에 " if m["force"] >= 2 else ""}양보하고, '
                          f'{josa(m["cand"], "으로/로")} 정하는 데 동의한다.'),
    "agree": lambda m: f'{josa(m["cand"], "은/는")} 내 조건에 모두 맞으므로 이곳으로 정하는 데 찬성한다.',
    "change": lambda m: f'내 사용자가 방금 조건을 바꿨다고 모두에게 알린다. 바뀐 내용: {", ".join(m["changes"])}.',
}


def direction(move):
    return DIRECTION[move["type"]](move)
