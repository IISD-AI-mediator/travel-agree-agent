"""Agent들: 모두 AI가 답한다. 조건 검증은 LangGraph fan-out으로 후보를 나눠 동시에 묻는다.

 · planner           design_questions   — 항목별 공통 질문을 만든다 (지난 시도의 교훈을 반영한다)
 · personal_agent    chat_reply         — 참여자와 1:1로 대화한다 (HITL ①)
                     extract_conditions — 답변과 대화에서 조건을 정리한다
                     propose_destinations / plan_search — 내 사용자의 조건으로 무엇을 찾을지 정한다 (조사)
                     debate_turn        — 토론에서 짧은 말풍선으로 말한다 (필요하면 그 자리에서 검색한다)
                     parse_intervention — 토론 중 사용자의 말을 요청으로 옮긴다
 · 조건 검증         verify             — 후보 × 조건을 실제 데이터에 근거해 충족 · 위반 · 미확인으로 판정한다
 · judge             judge              — 후보(확정할 곳 + 2곳)와 근거를 낸다
 · reflect           reflect            — 승인받지 못한 이유를 교훈 한 줄로 남긴다
 · 토론 요약         recap_debate       — 늦게 들어온 참여자가 따라잡도록 지금까지의 토론을 요약한다
"""

import operator
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from . import prompts
from .domain import STAGE_LABEL, is_number, limit_tail, number, tidy
from .models import BOOL, INT, INT_OR_NULL, NUM_OR_NULL, STR, STR_OR_NULL, ModelError, arr, obj, one_of
from .places import for_ai
from .prompts import dumps

CHUNK = 4  # 한 번에 검증을 맡기는 후보 수

QUESTIONS_SCHEMA = obj({"questions": arr(obj({
    "question": STR, "hint": STR, "multi": BOOL, "options": arr(STR), "none": STR, "other": STR}))})
CHAT_SCHEMA = obj({"reply": STR, "done": BOOL})
CONDITIONS_SCHEMA = obj({"conditions": arr(obj({
    "label": STR, "type": one_of("limit", "want", "avoid"),
    "limit_name": STR, "limit_value": NUM_OR_NULL, "limit_unit": STR, "limit_dir": one_of("max", "min", "none"),
    "limit_strict": BOOL,
    "hint": one_of("must", "flex", "none"), "from": INT})),
    "conflicts": arr(obj({"answer_indexes": arr(INT), "chat_indexes": arr(INT),
                          "reason": STR, "question": STR})),
    "superseded_answers": arr(INT)})
DESTINATIONS_SCHEMA = obj({"destinations": arr(obj({"name": STR, "query": STR}))})
QUERIES_SCHEMA = obj({"queries": arr(STR)})
VERIFY_SCHEMA = obj({"rows": arr(obj({"cand": INT, "checks": arr(obj({
    "cond": INT, "status": one_of("ok", "violate", "unknown"), "value": NUM_OR_NULL, "basis": STR}))}))})
LINES_SCHEMA = obj({"lines": arr(obj({"i": INT, "text": STR}))})
OPS_SCHEMA = obj({"ops": arr(obj({
    "op": one_of("set_limit", "to_flex", "to_must", "add", "drop", "intensity", "tone", "style", "say"),
    "cond": INT, "value": NUM_OR_NULL, "level": INT_OR_NULL, "text": STR_OR_NULL}))})
LESSON_SCHEMA = obj({"lesson": STR})

BUBBLE = 90       # 말풍선 하나의 길이 (두세 줄)
MAX_BUBBLES = 3   # 한 차례에 보내는 말풍선 수
RECAP_FLOW = 5    # 토론 요약에 싣는 장면의 수
RECAP_OPEN = 3    # 토론 요약에 싣는 남은 쟁점의 수
RECAP_LINE = 200  # 요약 한 줄을 저장하는 길이의 상한 (지시문은 더 짧게 쓰라고 한다. 여기서는 넘치는 것만 막는다)


# 토론에서 한 차례의 말이 하는 일: 공격 · 설득 · 제안 · 양보 · 질문 · 버팀
MOVES = ("attack", "persuade", "propose", "concede", "ask", "hold")

class VerifyState(TypedDict, total=False):
    jobs: list[dict]
    answers: Annotated[list[dict], operator.add]


def _text(value):
    return str(value if value is not None else "").strip()


def _line(value):
    """한 줄로: 줄바꿈과 겹친 공백을 없앤다"""
    return " ".join(value.split()) if isinstance(value, str) else ""


def _unique(items):
    return list(dict.fromkeys(items))


def _items(out, key):
    return [item for item in out[key] if isinstance(item, dict)] if isinstance(out.get(key), list) else []


def bubbles(messages):
    """대리인이 쓴 말을 카톡처럼 짧은 말풍선으로 나눈다. 긴 말은 문장 끝에서 자른다"""
    out = []
    for raw in messages if isinstance(messages, list) else []:
        text = " ".join(str(raw or "").split())
        while len(text) > BUBBLE:
            cut = max(text.rfind(mark, 0, BUBBLE) for mark in (". ", "! ", "? ", "~ ", "요 ", ", "))
            cut = cut + 1 if cut >= 20 else text.rfind(" ", 0, BUBBLE)
            if cut < 20:
                cut = BUBBLE
            out.append(text[:cut].strip())
            text = text[cut:].strip()
        if text:
            out.append(text)
    return out[:MAX_BUBBLES + 1]


def build_verifier(model):
    """후보를 몇 곳씩 나눈 묶음마다 검증 노드를 하나씩 띄운다."""

    def verify_chunk(job):
        try:
            out = model.generate(
                "verify", system=job["system"], messages=[{"role": "user", "content": job["content"]}],
                schema=VERIFY_SCHEMA, max_tokens=12000, timeout=120, payload=job["payload"],
                check=lambda o: isinstance(o.get("rows"), list) and len(o["rows"]) > 0)
        except ModelError as error:
            if error.kind in ("auth", "no_key"):
                raise
            # 다른 묶음은 계속 검증한다. 이 묶음은 verify에서 미확인으로 채운다.
            out = {"rows": []}
        return {"answers": [{"start": job["start"], "rows": out["rows"]}]}

    def fan_out(state):
        return [Send("verify_chunk", job) for job in state["jobs"]]

    panel = StateGraph(VerifyState)
    panel.add_node("verify_chunk", verify_chunk)
    panel.add_conditional_edges(START, fan_out, ["verify_chunk"])
    panel.add_edge("verify_chunk", END)
    return panel.compile(name="verify_conditions")


class Agents:
    def __init__(self, model):
        self.model = model
        self.verifier = build_verifier(model)

    def judge(self, case):
        """심판: 후보(확정할 곳 + 2곳)와 근거, 또는 절충 후보 검색 요청"""
        from .judge import validate_verdict

        def valid(out):
            validate_verdict(out, case)
            return True

        eligible = [cand["id"] for cand in case["candidates"] if cand["eligible"]]
        schema = obj({"action": one_of(*case["allowed_actions"]),
                      "candidate_ids": arr(one_of(*eligible) if eligible else STR),
                      "rationale": obj({"summary": STR, "reasons": arr(STR), "checks": arr(STR)}),
                      "ranking": arr(obj({"candidate": STR, "why": STR, "reflected": arr(STR),
                                          "conceded": arr(obj({"condition": STR, "how": STR}))})),
                      "method": one_of("all_kept", "tradeoff", "compensation", "new_option", "agreed"),
                      "deals": arr(obj({"who": STR, "gives": STR, "gets": STR})),
                      "searches": arr(obj({"name": STR, "query": STR}))})
        out = self.model.generate(
            "judge", system=prompts.judge_prompt(case.get("places_to_pick", 1)),
            messages=[{"role": "user", "content": dumps(case)}], schema=schema,
            max_tokens=6000, timeout=90, payload=case, check=valid)
        return validate_verdict(out, case)

    def reflect(self, case):
        """Reflexion: 이번 시도가 왜 통과하지 못했는지 다음 계획에 쓸 교훈 한 줄로 남긴다"""
        out = self.model.generate(
            "reflect", system=prompts.reflect_prompt(),
            messages=[{"role": "user", "content": dumps(case)}], schema=LESSON_SCHEMA,
            max_tokens=2000, timeout=45, payload=case,
            check=lambda o: isinstance(o.get("lesson"), str) and bool(o["lesson"].strip()))
        return " ".join(out["lesson"].split())[:200]

    def recap_debate(self, case):
        """토론 요약: 늦게 들어온 참여자가 지금까지의 토론을 처음부터 읽지 않고도 따라잡게 한다.

        반환 {headline, flow: [장면], stances: [{who: 참여자 id, text}], open: [남은 쟁점]}
        """
        pids = [person["id"] for person in case["participants"]]
        schema = obj({"headline": STR, "flow": arr(STR),
                      "stances": arr(obj({"who": one_of(*pids), "text": STR})), "open": arr(STR)})

        def valid(out):
            return (bool(_line(out.get("headline"))) and isinstance(out.get("flow"), list)
                    and any(_line(scene) for scene in out["flow"])
                    and isinstance(out.get("stances"), list) and isinstance(out.get("open"), list))

        out = self.model.generate(
            "recapDebate", system=prompts.recap_prompt(case["stage"]),
            messages=[{"role": "user", "content": dumps(case)}], schema=schema,
            max_tokens=3000, timeout=60, payload=case, check=valid)
        stances = {}
        for stance in _items(out, "stances"):
            if stance.get("who") in pids and _line(stance.get("text")):
                stances.setdefault(stance["who"], _line(stance["text"])[:RECAP_LINE])
        return {"headline": _line(out["headline"])[:RECAP_LINE],
                "flow": [scene for scene in (_line(item)[:RECAP_LINE] for item in out["flow"]) if scene][:RECAP_FLOW],
                "stances": [{"who": pid, "text": stances[pid]} for pid in pids if pid in stances],
                "open": [issue for issue in (_line(item)[:RECAP_LINE] for item in out["open"]) if issue][:RECAP_OPEN]}

    # ---------- 질문 설계 Agent ----------

    def design_questions(self, *, stage, origin, dest=None, stay=None, trip=None, price_basis=None, lessons=()):
        """반환 [{key, q, hint, multi, options: [label], none, other}]"""
        out = self.model.generate(
            "designQuestions",
            system=prompts.design_questions_prompt(stage, origin, dest, stay, trip, price_basis, lessons),
            messages=[{"role": "user", "content": f"{STAGE_LABEL[stage]} 단계의 질문지를 만들어 주세요."}],
            schema=QUESTIONS_SCHEMA, max_tokens=4000, timeout=45,
            payload={"stage": stage, "origin": origin, "dest": dest, "stay": stay, "trip": trip, "priceBasis": price_basis,
                     "lessons": list(lessons)},
            check=lambda o: len(_items(o, "questions")) >= 2 and all(
                q.get("question") and isinstance(q.get("options"), list) and len(q["options"]) >= 2
                for q in _items(o, "questions")))
        return [{"key": f"q{i + 1}", "q": _text(q["question"]), "hint": _text(q.get("hint")) or None,
                 "multi": bool(q.get("multi")),
                 "options": _unique(option for option in map(_text, q["options"]) if option)[:6],
                 "none": _text(q.get("none") or "상관없어요"), "other": _text(q.get("other") or "직접 입력")}
                for i, q in enumerate(_items(out, "questions")[:5])]

    # ---------- 대리인 Agent: 1:1 대화 ----------

    def chat_reply(self, *, name, stage, context, questions, answered, chat):
        """반환 {reply, done}"""
        messages = [{"role": "user", "content": "(대화를 시작합니다)"}]
        for message in chat:
            role = "assistant" if message["role"] == "agent" else "user"
            if messages[-1]["role"] == role:
                messages[-1]["content"] += f'\n{message["text"]}'
            else:
                messages.append({"role": role, "content": message["text"]})
        if messages[-1]["role"] != "user":
            messages.append({"role": "user", "content": "(계속해 주세요)"})
        return self.model.generate(
            "chatReply", system=prompts.chat_reply_prompt(name, stage, context, questions, answered),
            messages=messages, schema=CHAT_SCHEMA, max_tokens=3000, timeout=40,
            payload={"name": name, "stage": stage, "questions": questions, "answered": answered, "chat": chat},
            check=lambda o: isinstance(o.get("reply"), str) and bool(o["reply"].strip()))

    # ---------- 대리인 Agent: 조건 정리 ----------

    def extract_conditions(self, *, name, stage, context, recap, chat):
        """현재 입력에서 모순 한 건을 찾거나 제출할 조건을 정리한다."""
        parts = []
        if recap:
            parts.append("질문지 답변(answer_indexes):\n" + "\n".join(
                f'{i}. {r["q"]} → {r["a"]}' for i, r in enumerate(recap)))
        if chat:
            parts.append("대화(chat_indexes):\n" + "\n".join(
                f'{i}. {"Agent" if m["role"] == "agent" else "사용자"}: {m["text"]}' for i, m in enumerate(chat)))
        # 대화에서 다시 답한 사람이 실제로 수정할 수 있었던 질문지 답만 건너뛸 수 있다.
        corrections = []
        for i, message in enumerate(chat):
            scope = message.get("clarification")
            if message["role"] != "user" or not scope:
                continue
            scoped_answers = [(a["key"], a["a"]) for a in scope["answers"]]
            corrections.append({"reply_index": i, "question": scope["question"],
                                "chat_indexes": scope["chat_indexes"],
                                "answer_indexes": [index for index, answer in enumerate(recap)
                                                   if (answer["key"], answer["a"]) in scoped_answers]})
        if corrections:
            parts.append("모순에 대한 사용자 재답변의 범위:\n" + dumps(corrections))
        answer_indexes = set(range(len(recap)))
        chat_indexes = {i for i, message in enumerate(chat) if message["role"] == "user" and message["text"].strip()}
        correctable = {i for correction in corrections for i in correction["answer_indexes"]}

        def indexes(values, allowed):
            return (isinstance(values, list) and all(type(i) is int and i in allowed for i in values)
                    and len(set(values)) == len(values))

        def valid(out):
            if not isinstance(out, dict):
                return False
            conflicts = out.get("conflicts", [])
            if (not isinstance(out.get("conditions"), list) or not isinstance(conflicts, list) or len(conflicts) > 1
                    or not indexes(out.get("superseded_answers", []), correctable)):
                return False
            if not conflicts:
                return True
            issue = conflicts[0]
            return (isinstance(issue, dict) and indexes(issue.get("answer_indexes"), answer_indexes)
                    and indexes(issue.get("chat_indexes"), chat_indexes)
                    and bool(issue["answer_indexes"] or issue["chat_indexes"])
                    and isinstance(issue.get("reason"), str) and 1 <= len(issue["reason"].strip()) <= 400
                    and isinstance(issue.get("question"), str) and 1 <= len(issue["question"].strip()) <= 300)

        out = self.model.generate(
            "extractConditions", system=prompts.extract_conditions_prompt(name, stage, context),
            messages=[{"role": "user", "content": "\n\n".join(parts) or "(답변 없음)"}],
            schema=CONDITIONS_SCHEMA, max_tokens=6000, timeout=60,
            payload={"name": name, "stage": stage, "recap": recap, "chat": chat, "corrections": corrections},
            check=valid)
        if not valid(out):
            raise ModelError("개인 Agent가 답변을 제대로 확인하지 못했어요. 다시 시도해 주세요.", "bad_output")
        if out.get("conflicts"):
            issue = out["conflicts"][0]
            return {"conflict": {**issue, "reason": issue["reason"].strip(), "question": issue["question"].strip()}}
        superseded = set(out.get("superseded_answers", []))
        found = []
        for c in _items(out, "conditions")[:12]:
            value = c.get("limit_value")
            limited = bool(c.get("type") == "limit" and c.get("limit_name") and is_number(value) and value > 0
                           and c.get("limit_dir") in ("max", "min"))
            origin = tidy(c.get("from"))
            cond = {
                "label": _text(c.get("label"))[:40],
                "type": "limit" if limited else "avoid" if c.get("type") == "avoid" else "want",
                "limit": {"name": _text(c["limit_name"])[:20], "value": tidy(value), "unit": _text(c.get("limit_unit"))[:6],
                          "dir": c["limit_dir"]} if limited else None,
                "hint": None if c.get("hint") == "none" else c.get("hint"),
                "from": origin if type(origin) is int else -1,
            }
            if limited and c.get("limit_strict") is True:
                cond["limit"]["strict"] = True
            if cond["limit"] or cond["label"]:
                found.append(cond)
        return {"conditions": found, "superseded": superseded}

    # ---------- 후보 탐색 Agent ----------

    def propose_destinations(self, *, origin, conds, count):
        """여행지 후보를 제안한다. 실제로 있는 곳인지는 지도에서 확인한다. 반환 [{name, query}]"""
        out = self.model.generate(
            "proposeDestinations", system=prompts.propose_destinations_prompt(origin, count),
            messages=[{"role": "user", "content": f"참여자들의 조건:\n{prompts.cond_lines(conds)}"}],
            schema=DESTINATIONS_SCHEMA, max_tokens=4000, timeout=60,
            payload={"origin": origin, "conds": conds, "count": count},
            check=lambda o: len(_items(o, "destinations")) >= 2)
        return [d for d in _items(out, "destinations") if d.get("name") and d.get("query")][:count + 2]

    def plan_search(self, *, stage, dest, stay, conds):
        """숙소 · 음식점을 찾을 지도 검색어를 정한다. 반환 [검색어]"""
        out = self.model.generate(
            "planSearch", system=prompts.plan_search_prompt(stage, dest, stay),
            messages=[{"role": "user", "content": f"참여자들의 조건:\n{prompts.cond_lines(conds)}"}],
            schema=QUERIES_SCHEMA, max_tokens=2000, timeout=40,
            payload={"stage": stage, "dest": dest, "stay": stay, "conds": conds},
            check=lambda o: isinstance(o.get("queries"), list) and any(_text(q) for q in o["queries"]))
        return _unique(query for query in map(_text, out["queries"]) if query)[:3]

    # ---------- 필수조건 검증 ----------

    def verify(self, *, stage, origin, dest, cands, conds):
        """후보 × 조건을 판정한다. 후보를 몇 곳씩 나눠 동시에 묻는다.

        conds: 서로 다른 조건만 (같은 조건을 여러 사람이 냈으면 한 번만 검증한다)
        반환 {후보 id: {조건 key: {status: 'ok'|'violate'|'unknown', value: number|None, basis}}}
        """
        result = {cand["id"]: {} for cand in cands}
        if not conds:
            return result
        system = prompts.verify_prompt(stage, origin, dest)
        cond_list = [{"번호": i, "조건": c["label"],
                      "종류": "피하고 싶은 것" if c["type"] == "avoid" else "숫자 한도" if c["type"] == "limit" else "원하는 것",
                      **({"한도": f'{c["limit"]["value"]} {c["limit"]["unit"]} {limit_tail(c["limit"])}'}
                         if c.get("limit") else {})} for i, c in enumerate(conds)]
        jobs = []
        for start in range(0, len(cands), CHUNK):
            part = cands[start:start + CHUNK]
            listed = [{"번호": i, **for_ai(cand)} for i, cand in enumerate(part)]
            jobs.append({"start": start, "system": system,
                         "content": f"조건:\n{dumps(cond_list)}\n\n후보:\n{dumps(listed)}",
                         "payload": {"stage": stage, "cands": part, "conds": conds}})
        answer = self.verifier.invoke({"jobs": jobs, "answers": []}, {"max_concurrency": 8})
        for chunk in answer["answers"]:
            part = cands[chunk["start"]:chunk["start"] + CHUNK]
            for row in chunk["rows"]:
                index = tidy(row.get("cand")) if isinstance(row, dict) else None
                if type(index) is not int or not 0 <= index < len(part):
                    continue
                for check in _items(row, "checks"):
                    index_cond = tidy(check.get("cond")) if isinstance(check, dict) else None
                    if type(index_cond) is not int or not 0 <= index_cond < len(conds):
                        continue
                    cond, value = conds[index_cond], check.get("value")
                    result[part[index]["id"]][cond["key"]] = {
                        "status": check.get("status") if check.get("status") in ("ok", "violate", "unknown") else "unknown",
                        "value": tidy(value) if cond.get("limit") and is_number(value) else None,
                        "basis": _text(check.get("basis"))[:80]}
        # AI가 빠뜨린 칸은 미확인으로 둔다
        for cand in cands:
            for cond in conds:
                result[cand["id"]].setdefault(cond["key"], {"status": "unknown", "value": None, "basis": "판정 없음"})
        return result

    # ---------- 대리인 Agent: 토론 ----------

    def debate_turn(self, turn):
        """토론에서 한 차례 말한다. 반환 {messages: [말풍선], to, move, pick, card, lookup}

        to: 누구의 말에 답하는가 (닉네임, 모두에게면 None), move: 이 말로 한 일 (MOVES)

        pick: 지금 미는 후보 id, card: 사진 · 지도를 붙여 보여 줄 후보 id, lookup: 말하기 전에 검색해 볼 질문 (없으면 빈 값)
        """
        ids = [cand["id"] for cand in turn["candidates"]]
        friends = [other["name"] for other in turn["others"]]
        schema = obj({"messages": arr(STR), "to": one_of(*friends, "all"), "move": one_of(*MOVES),
                      "pick": one_of(*ids, "none"), "card": one_of(*ids, "none"), "lookup": STR})

        def valid(out):
            said = bool(bubbles(out.get("messages")))  # 검색하고 온 뒤에는 반드시 말을 해야 한다
            return (said or (not turn.get("looked_up") and bool(_text(out.get("lookup"))))) and out.get("pick") in (*ids, "none")

        out = self.model.generate(
            "debateTurn", system=prompts.debate_prompt(turn["stage"], turn.get("places_to_pick", 1)),
            messages=[{"role": "user", "content": dumps(turn)}], schema=schema,
            max_tokens=3000, timeout=60, payload=turn, check=valid)
        return {"messages": bubbles(out.get("messages")),
                "to": out["to"] if out.get("to") in friends else None,
                "move": out["move"] if out.get("move") in MOVES else "hold",
                "pick": out["pick"] if out.get("pick") in ids else None,
                "card": out["card"] if out.get("card") in ids else None,
                "lookup": "" if turn.get("looked_up") else _text(out.get("lookup"))[:80]}

    # ---------- 대리인 Agent: 미리 듣기 ----------

    def write_lines(self, *, stage, lines, recent):
        """한 장면의 대리인 발언을 쓴다.

        lines: [{i, speaker, intensity, tone, style, direction}], recent: 직전 대화
        (style: 사용자가 글로 직접 정한 말투, 없으면 빈 값)  반환 {i: 발언}
        """
        speeches = [{"i": line["i"], "화자": f'{line["speaker"]}의 대리인', "주장_강도": line["intensity"],
                     "말투": line["tone"], **({"직접_정한_말투": line["style"]} if line.get("style") else {}),
                     "지시": line["direction"],
                     **({"내_확인조건": line["conditions"], "후보_검증표": line["candidates"]}
                        if "conditions" in line else {})} for line in lines]

        def complete(out):
            written = {tidy(item.get("i")) for item in _items(out, "lines") if _text(item.get("text"))}
            return all(line["i"] in written for line in lines)

        out = self.model.generate(
            "writeLines", system=prompts.write_lines_prompt(stage),
            messages=[{"role": "user", "content": dumps({"직전_대화": recent, "발언": speeches})}],
            schema=LINES_SCHEMA, max_tokens=4000, timeout=45,
            payload={"stage": stage, "lines": lines, "recent": recent}, check=complete)
        return {tidy(item.get("i")): _text(item.get("text"))[:400] for item in _items(out, "lines")}

    def preview_line(self, *, intensity, tone, style):
        """대리인 설정 화면의 미리 듣기"""
        written = self.write_lines(stage="stay", recent=[], lines=[{
            "i": 0, "speaker": "나", "intensity": intensity, "tone": tone, "style": style,
            "direction": prompts.PREVIEW_DIRECTION}])
        return written.get(0)

    # ---------- 대리인 Agent: 개입 해석 ----------

    def parse_intervention(self, *, text, conds, persona):
        """토론 중 사용자가 자기 대리인에게 한 말을 요청 목록으로 옮긴다.

        받아들일지는 여기서 정하지 않는다. actions.py가 요청마다 규칙으로 검사한다.
        반환 {ops: [{op, cond, value, level, text}]}
        """
        out = self.model.generate(
            "parseIntervention", system=prompts.parse_intervention_prompt(conds, persona),
            messages=[{"role": "user", "content": text}], schema=OPS_SCHEMA, max_tokens=2000, timeout=30,
            payload={"text": text, "conds": conds, "persona": persona},
            check=lambda o: isinstance(o.get("ops"), list))
        return {"ops": [{**op, "value": number(op.get("value")) if op.get("value") is not None else None}
                        for op in _items(out, "ops")]}
