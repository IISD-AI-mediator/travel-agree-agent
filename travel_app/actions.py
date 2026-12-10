"""사람의 입력: 조건 입력(HITL ①), 마감, 대리인 설정, 토론 중 끼어들기, 승인 / 거부(HITL ②).

방 상태는 방 단위 트랜잭션(store.update) 안에서만 바꾼다. AI를 기다리는 동안에는 트랜잭션을 잡고 있지 않는다:
읽고 → AI를 부르고 → 다시 확인한 뒤 적는다. 바꾼 뒤에는 실행기를 깨워 이어질 흐름(graph.py)을 돌린다.
"""

import functools
import re
import secrets
import time

from . import decisions
from .domain import STAGES, STAGE_LABEL, Problem, is_number, josa, limit_label, number
from .geo import GeoError
from .hotels import HotelsError
from .models import ModelError
from .places import PlacesError
from .presentation import display_names
from .prompts import stage_context
from .store import (HOLD_COOLDOWN, HOLD_LIMIT, HOLD_SECONDS, MAX_INTERVENTIONS, MAX_RETRIES, MAX_ROUNDS, change_limit, clamp,
                    clean_style, cur_key, leveled, maybe_start, part_of, pick_count, reopen_debate, say)
from .view import recap_view

LIVE = ("debate", "judge", "review")  # 끼어들 수 있는 동안
FIRM = ("꼭", "반드시", "무조건", "필수", "절대")
# 토론 요약에 알려 주는 진행 상태 (prompts.recap_prompt의 status)
RECAP_STATUS = {"debate": "debating", "judge": "judging", "review": "voting", "reflect": "replanning",
                "advance": "decided", "done": "decided"}
RECAP_MSGS = 150  # 요약에 넘기는 말의 수 (가장 최근 것부터)


def outside(error):
    """AI · 장소 API 오류를 사용자에게 보일 오류로 바꾼다"""
    if isinstance(error, Problem):
        return error
    if isinstance(error, ModelError):
        return Problem(str(error), 502, "ai")
    if isinstance(error, (PlacesError, HotelsError, GeoError)):
        return Problem(str(error), 502, "places")
    return Problem(str(error), 500, "server")


def transaction(handler):
    """방을 읽어 바꾸고 저장하는 일을 한 트랜잭션으로 묶는다."""
    @functools.wraps(handler)
    def run(self, room_id, pid, body):
        return self.store.update(room_id, lambda room: handler(self, room, part_of(room, pid), body))
    return run


def context(room, sk):
    picked = room["picked"]
    return stage_context(sk, room["origin"], (picked.get("dest") or {}).get("name"), (picked.get("stay") or {}).get("name"))


def recap_status(stage):
    return RECAP_STATUS.get(stage["phase"], "debating")


def recap_case(room, sk):
    """토론 요약 Agent에게 넘길 입력: 대화방에 올라온 말과 참여자들의 조건.

    토론에서 모두에게 공개된 것만 넣는다. 끼어들기에 대한 답이나 조사 기록처럼 본인만 보는 것은 넣지 않는다:
    요약은 참여자 모두가 함께 본다.
    """
    stage = room["stages"][sk]
    debate = stage["debate"]
    names = {part["id"]: part["name"] for part in room["parts"]}
    cands = room["cands"]

    def line(message):
        who = message["who"]
        row = {"n": message["id"], "round": message["round"], "kind": message["kind"],
               "speaker": "진행자" if who == "coord" else "심판" if who == "judge" else f'{names.get(who, "?")}의 대리인',
               "text": display_names(message["text"], room["parts"])}
        if message.get("move"):
            row["move"] = message["move"]
        if message.get("card") in cands:
            row["shows"] = cands[message["card"]]["name"]  # 말풍선에 붙인 장소 카드
        if message.get("re"):
            row["reply_to"] = names.get(message["re"]["who"])
        return row

    result = stage.get("result")
    return {
        "stage": sk, "item": STAGE_LABEL[sk], "places_to_pick": pick_count(room, sk), "status": recap_status(stage),
        "round": debate["round"], "max_rounds": MAX_ROUNDS,
        "participants": [{"id": part["id"], "name": part["name"],
                          "conditions": [{"label": cond["label"], "level": "꼭 지켜요" if cond["level"] == "must" else "양보 가능해요"}
                                         for cond in leveled(part["st"][sk])],
                          "pick": (cands.get(debate["picks"].get(part["id"])) or {}).get("name")}
                         for part in room["parts"]],
        **({"decided": [cands[ident]["name"] for ident in result.get("candIds") or [result["candId"]] if ident in cands]}
           if result else {}),
        "transcript": [line(message) for message in debate["msgs"][-RECAP_MSGS:]],
    }


def input_stage(room, part, stage):
    sk = cur_key(room)
    if stage != sk:
        raise Problem("지금 정하는 단계가 아니에요.", code="stage")
    current, mine = room["stages"][sk], part["st"][sk]
    if mine["submitted"]:
        raise Problem("이미 조건을 보냈어요.", code="submitted")
    if not current["questions"]:
        raise Problem("Agent가 질문을 준비하고 있어요. 잠시만 기다려 주세요.", code="preparing")
    return sk, mine, current


def _flat(text):
    return re.sub(r"\s+", "", str(text or ""))


def require_unconflicted(mine):
    if mine.get("inputConflict"):
        raise Problem("서로 충돌하는 답변부터 다시 골라 주세요.", 409, "input_conflict")


def input_snapshot(mine):
    return (mine["answers"], mine["chat"], mine["method"], mine["drafted"], mine.get("inputConflict"))


def check_input_snapshot(mine, original):
    if input_snapshot(mine) != original:
        raise Problem("확인하는 동안 답변이 바뀌었어요. 다시 시도해 주세요.", 409, "input_changed")


class Actions:
    def __init__(self, store, agents, model, places, hotels, wake):
        self.store, self.agents, self.wake = store, agents, wake
        self.model, self.places, self.hotels = model, places, hotels
        self.handlers = {
            "method": self.set_method, "answer": self.set_answer, "chat": self.chat, "more": self.more,
            "summarize": self.summarize, "resolveInput": self.resolve_input, "level": self.set_level, "submit": self.submit,
            "form": self.form, "persona": self.set_persona, "preview": self.preview,
            "close": self.close, "intervene": self.intervene, "hold": self.hold, "recap": self.recap, "vote": self.vote,
            "ack": self.ack, "retry": self.retry,
        }

    def setup_status(self):
        ai = self.model.status()
        return {
            "ready": ai["ready"] and self.places.ready, "ai": ai["ready"], "aiText": ai["text"],
            "places": self.places.ready, "placesText": self.places.status(),
            # 숙박 요금은 선택: 없으면 요금 조건이 미확인으로 남는다
            "hotels": self.hotels.ready, "hotelsText": self.hotels.status(),
        }

    def create_room(self, data):
        """키가 없으면 안내만 하고 멈춘다. 규칙 기반으로 대신 돌아가지 않는다"""
        ai = self.model.status()
        if not ai["ready"]:
            raise Problem(ai["text"], 503, "setup")
        if not self.places.ready:
            raise Problem(self.places.status(), 503, "setup")
        created = self.store.create(data, priced=self.hotels.ready)
        self.wake()  # 여행지 질문지는 방을 만들자마자 준비한다
        return created

    def act(self, room_id, pid, kind, body=None):
        handler = self.handlers.get(kind) if isinstance(kind, str) else None
        if not handler:
            raise Problem("알 수 없는 요청이에요.", code="bad_action")
        data = handler(room_id, pid, body if isinstance(body, dict) else {})
        self.wake()
        return data

    # ---------- HITL ①: 조건 입력 ----------

    @transaction
    def set_answer(self, room, part, body):
        _, mine, current = input_stage(room, part, body.get("stage"))
        require_unconflicted(mine)
        key = body.get("key")
        question = next((q for q in current["questions"] if q["key"] == key), None)
        if not question:
            raise Problem("없는 질문이에요.", code="bad_key")
        previous = mine["answers"].get(key)
        text = str(body["custom"]).strip()[:60] if body.get("custom") is not None else ""
        if text:
            # 직접 입력: 해석은 조건을 정리할 때 대리인 Agent가 한다
            if question["multi"] and previous and not previous.get("none"):
                mine["answers"][key] = {"values": previous.get("values") or [],
                                        "customs": list(dict.fromkeys([*(previous.get("customs") or []), text]))}
            else:
                mine["answers"][key] = {"values": [], "customs": [text]}
        elif body.get("none"):
            mine["answers"][key] = {"none": True}
        else:
            values = body.get("values") if isinstance(body.get("values"), list) else []
            chosen = [value for value in values if isinstance(value, str) and value in question["options"]]
            if not chosen:
                raise Problem("선택지를 골라 주세요.", code="bad_value")
            mine["answers"][key] = {"values": chosen if question["multi"] else [chosen[0]],
                                    "customs": ((previous or {}).get("customs") or []) if question["multi"] else []}
        mine["drafted"] = False

    def agent_turn(self, room_id, pid, stage, say=None, method=None):
        """사용자 발언과 대리인의 답은 둘 다 준비됐을 때 함께 저장한다."""
        room = self.store.read(room_id)
        part = part_of(room, pid)
        sk, mine, current = input_stage(room, part, stage)
        require_unconflicted(mine)
        if method == "chat" and not say and mine["chat"]:
            return  # 다른 요청에서 첫 대화를 이미 열었다.
        original = input_snapshot(mine)
        user_message = {"role": "user", "text": say} if say else None
        chat = [*mine["chat"], user_message] if user_message else mine["chat"]
        try:
            reply = self.agents.chat_reply(name=part["name"], stage=sk, context=context(room, sk),
                                           questions=current["questions"], answered=list(mine["answers"]), chat=chat)
        except Exception as error:
            raise outside(error) from None

        def finish_turn(room):
            _, mine, _ = input_stage(room, part_of(room, pid), sk)
            if method == "chat" and not say and mine["chat"]:
                # 대화형을 고르는 요청이 겹쳤다(두 번 누름): 먼저 끝난 요청이 첫마디를 이미 적었다. 오류 없이 그것을 쓴다
                mine["method"] = "chat"
                return
            check_input_snapshot(mine, original)
            if user_message:
                mine["chat"].append(user_message)
                mine["drafted"], mine["inputChecked"] = False, False
            mine["chat"].append({"role": "agent", "text": str(reply["reply"]).strip()})
            mine["chatDone"] = bool(reply.get("done"))
            if method:
                mine["method"] = method
        self.store.update(room_id, finish_turn)

    def set_method(self, room_id, pid, body):
        def choose(room):
            _, mine, _ = input_stage(room, part_of(room, pid), body.get("stage"))
            require_unconflicted(mine)
            if body.get("method") != "chat":
                mine["method"] = "quick"
                return False
            if mine["chat"]:
                mine["method"] = "chat"
                return False
            return True  # 대화형을 처음 골랐다: 대리인이 먼저 말을 건다

        if self.store.update(room_id, choose):
            self.agent_turn(room_id, pid, body.get("stage"), method="chat")

    def chat(self, room_id, pid, body):
        room = self.store.read(room_id)
        input_stage(room, part_of(room, pid), body.get("stage"))
        text = str(body.get("text") or "").strip()[:300]
        if not text:
            raise Problem("내용을 입력해 주세요.", code="empty")
        self.agent_turn(room_id, pid, body.get("stage"), say=text)

    def more(self, room_id, pid, body):
        self.agent_turn(room_id, pid, body.get("stage"), say="더 할 얘기가 있어요.", method="chat")

    def summarize(self, room_id, pid, body):
        """04 Agent가 정리한 내 조건: 질문지 답변과 대화를 대리인 Agent가 조건 목록으로 정리한다"""
        room = self.store.read(room_id)
        part = part_of(room, pid)
        sk, mine, current = input_stage(room, part, body.get("stage"))
        if mine.get("inputConflict") and not mine["inputConflict"]["pending"]:
            require_unconflicted(mine)
        original = input_snapshot(mine)
        # 질문지에서 고른 답을 하나씩 넘긴다. "상관없어요"로 답한 질문은 조건이 아니므로 넘기지 않는다
        # 답을 고르면서 함께 표시한 꼭 지켜요 / 양보 가능해요는 그 답에서 나온 조건에 그대로 붙인다
        recap, marks = [], []
        for question in current["questions"]:
            answer = mine["answers"].get(question["key"])
            if not answer or answer.get("none"):
                continue
            for value in [*(answer.get("values") or []), *(answer.get("customs") or [])]:
                if value:
                    recap.append({"key": question["key"], "q": question["q"], "a": value})
                    marks.append((answer.get("levels") or {}).get(value))
        try:
            review = self.agents.extract_conditions(name=part["name"], stage=sk, context=context(room, sk), recap=recap,
                                                    chat=mine["chat"])
        except Exception as error:
            raise outside(error) from None

        def current_input(room):
            _, latest, _ = input_stage(room, part_of(room, pid), sk)
            check_input_snapshot(latest, original)
            return latest

        if issue := review.get("conflict"):
            def request_correction(room):
                latest = current_input(room)
                latest["inputConflict"] = {
                    "id": secrets.token_hex(8), "reason": issue["reason"], "question": issue["question"],
                    "answers": [{"key": recap[i]["key"], "a": recap[i]["a"]} for i in issue["answer_indexes"]],
                    "chatIndexes": issue["chat_indexes"], "pending": False,
                }
                latest["drafted"], latest["inputChecked"] = False, False
            self.store.update(room_id, request_correction)
            return

        found, superseded = review["conditions"], review["superseded"]
        # 질문지에서 고른 답은 내 조건에 반드시 나와야 한다. AI가 정리하면서 빠뜨린 답은 고른 말 그대로 조건으로 넣는다
        # (AI가 "당연한 답"이라며 빼는 일이 있었다. 넣을지 말지는 AI가 아니라 사용자가 고른 것으로 정한다)
        def covers(cond, index):
            text = _flat(recap[index]["a"])
            label = _flat(limit_label(cond["limit"]) if cond["limit"] else cond["label"])
            return cond["from"] == index or (len(label) >= 2 and (label in text or text in label))

        ordered = []
        for index, answer in enumerate(recap):
            own = [cond for cond in found if cond["from"] == index]
            if own:
                ordered.extend({**cond, "mark": marks[index]} for cond in own)
            elif index not in superseded and not any(covers(cond, index) for cond in found):
                ordered.append({"label": answer["a"][:40], "type": "want", "limit": None, "mark": marks[index]})
        ordered.extend({**cond, "mark": None} for cond in found if not 0 <= cond["from"] < len(recap))

        def write(room):
            mine = current_input(room)
            old = {cond["label"]: cond for cond in mine["conds"]}
            seen, mine["conds"] = set(), []
            # 지난 시도에서 남겨 두기로 한 조건을 뒤에 붙인다 (같은 조건을 다시 골랐으면 한 번만 넣는다)
            carried = [{"label": cond["label"], "type": cond["type"], "limit": cond["limit"], "mark": cond["level"]}
                       for cond in mine["kept"]]
            for cond in [*ordered, *carried]:
                label = limit_label(cond["limit"]) if cond["limit"] else cond["label"]
                if label in seen:
                    continue
                seen.add(label)
                previous = old.get(label)
                mine["seq"] += 1
                mine["conds"].append({
                    "id": previous["id"] if previous else f'{pid}.{sk}.{mine["seq"]}', "pid": pid,
                    "stage": sk, "label": label, "vkey": label,
                    # 꼭 지켜요 / 양보 가능해요는 사용자가 직접 고른다. Agent가 미리 골라 두지 않는다
                    "type": cond["type"], "limit": cond["limit"],
                    "level": cond["mark"] or (previous["level"] if previous else None)})
            mine["drafted"], mine["inputChecked"] = True, True
            mine["inputConflict"] = None
        self.store.update(room_id, write)

    @transaction
    def resolve_input(self, room, part, body):
        _, mine, current = input_stage(room, part, body.get("stage"))
        issue = mine.get("inputConflict")
        if not issue or issue["id"] != body.get("conflictId") or issue["pending"]:
            raise Problem("다시 답할 질문이 바뀌었어요. 현재 안내를 확인해 주세요.", 409, "input_changed")
        if "key" in body:
            key = body["key"]
            if not any(answer["key"] == key for answer in issue["answers"]):
                raise Problem("충돌하는 질문만 수정해 주세요.", code="bad_key")
            question = next(q for q in current["questions"] if q["key"] == key)
            values, customs = body.get("values", []), body.get("customs", [])
            if (not isinstance(values, list) or not isinstance(customs, list)
                    or not all(isinstance(value, str) and value in question["options"] for value in values)
                    or len(customs) > 8 or not all(isinstance(value, str) and 1 <= len(value.strip()) <= 60 for value in customs)):
                raise Problem("이 질문의 답변을 확인해 주세요.", code="bad_value")
            choices = list(dict.fromkeys(values))
            written = list(dict.fromkeys(value.strip() for value in customs))
            if body.get("none") is True:
                answer = {"none": True}
            elif 1 <= len(choices) + len(written) and (question["multi"] or len(choices) + len(written) == 1):
                answer = {"values": choices, "customs": written}
            else:
                raise Problem("선택지를 골라 주세요.", code="bad_value")
            mine["answers"][key] = answer
        else:
            text = body.get("text")
            if not issue["chatIndexes"] or not isinstance(text, str) or not text.strip():
                raise Problem("충돌하는 의견에 다시 답해 주세요.", code="bad_value")
            mine["chat"].extend([
                {"role": "agent", "text": issue["question"]},
                {"role": "user", "text": text.strip()[:300], "clarification": {
                    "question": issue["question"], "answers": issue["answers"], "chat_indexes": issue["chatIndexes"],
                }},
            ])
        issue["pending"] = True
        mine["drafted"], mine["inputChecked"] = False, False

    @transaction
    def set_level(self, room, part, body):
        _, mine, _ = input_stage(room, part, body.get("stage"))
        cond = next((c for c in mine["conds"] if c["id"] == body.get("condId")), None)
        if not cond or body.get("level") not in ("must", "flex"):
            raise Problem("조건을 찾을 수 없어요.", code="bad_cond")
        cond["level"] = body["level"]

    def submit(self, room_id, pid, body):
        stage = body.get("stage")
        room = self.store.read(room_id)
        _, mine, _ = input_stage(room, part_of(room, pid), stage)
        require_unconflicted(mine)
        recheck = mine["drafted"] and not mine.get("inputChecked")
        if recheck:
            self.summarize(room_id, pid, body)

        def write(room):
            _, latest, _ = input_stage(room, part_of(room, pid), stage)
            if recheck and latest.get("inputConflict"):
                return  # 이전 버전의 초안에서 찾은 모순을 개인 화면에 전달한다.
            require_unconflicted(latest)
            if not latest["drafted"] or not latest.get("inputChecked"):
                raise Problem("조건을 먼저 정리해 주세요.", code="not_ready")
            if any(not cond["level"] for cond in latest["conds"]):
                raise Problem("조건마다 하나씩 골라 주세요.", code="need_level")
            latest["submitted"] = True
            maybe_start(room)
        self.store.update(room_id, write)

    def form(self, room_id, pid, body):
        """한 화면에서 고른 답과 꼭 지켜요 / 양보 가능해요를 한 번에 받는다.

        answers: {질문 key: {values, customs, none, levels: {답: 'must' | 'flex'}}}
        kept:    지난 시도의 조건 중 남길 것 [{id, level}] (빼려면 넣지 않는다)
        모든 조건에 표시가 끝났으면 바로 보낸다. 대리인이 정리하다 표시가 없는 조건이 생기면 확인 화면에서 마저 고른다.
        """
        stage = body.get("stage")
        answers = body.get("answers") if isinstance(body.get("answers"), dict) else {}
        kept = body.get("kept") if isinstance(body.get("kept"), list) else None

        def save(room):
            _, mine, current = input_stage(room, part_of(room, pid), stage)
            require_unconflicted(mine)
            cleaned = {}
            for question in current["questions"]:
                answer = answers.get(question["key"])
                if not isinstance(answer, dict):
                    continue
                if answer.get("none") is True:
                    cleaned[question["key"]] = {"none": True}
                    continue
                values = [value for value in dict.fromkeys(answer.get("values") or [])
                          if isinstance(value, str) and value in question["options"]]
                customs = [text.strip()[:60] for text in dict.fromkeys(answer.get("customs") or [])
                           if isinstance(text, str) and text.strip()][:8]
                if not question["multi"]:
                    values, customs = (values[:1], []) if values else ([], customs[:1])
                if not values and not customs:
                    continue
                levels = answer.get("levels") if isinstance(answer.get("levels"), dict) else {}
                chosen = {value: levels.get(value) for value in [*values, *customs]}
                if any(level not in ("must", "flex") for level in chosen.values()):
                    raise Problem("고른 답마다 꼭 지켜요 / 양보 가능해요를 골라 주세요.", code="need_level")
                cleaned[question["key"]] = {"values": values, "customs": customs, "levels": chosen}
            missing = [question["q"] for question in current["questions"] if question["key"] not in cleaned]
            if missing:
                raise Problem("아직 답하지 않은 질문이 있어요.", code="need_answer")
            mine["answers"], mine["method"] = cleaned, mine["method"] or "quick"
            if kept is not None:
                wanted = {item.get("id"): item.get("level") for item in kept if isinstance(item, dict)}
                mine["kept"] = [{**cond, "level": wanted[cond["id"]]} for cond in mine["kept"]
                                if wanted.get(cond["id"]) in ("must", "flex")]
            mine["drafted"], mine["inputChecked"] = False, False
        self.store.update(room_id, save)
        self.summarize(room_id, pid, body)

        def send(room):
            _, latest, _ = input_stage(room, part_of(room, pid), stage)
            if latest.get("inputConflict") or not latest["drafted"]:
                return  # 서로 충돌하는 답: 화면에서 다시 고르게 한다
            if all(cond["level"] for cond in latest["conds"]):
                latest["submitted"] = True
                maybe_start(room)
        self.store.update(room_id, send)

    # ---------- 입장 마감 · 대리인 설정 ----------

    @transaction
    def close(self, room, part, body):
        if not part["isHost"]:
            raise Problem("방을 만든 사람만 입장을 마감할 수 있어요.", 403, "host_only")
        if room["closed"]:
            return
        if len(room["parts"]) < 2:
            raise Problem("두 명 이상 들어와야 마감할 수 있어요.", code="too_few")
        room["closed"] = True
        maybe_start(room)

    @transaction
    def set_persona(self, room, part, body):
        if room["stages"][cur_key(room)]["phase"] != "collect":
            raise Problem("토론이 시작된 뒤에는 대리인에게 말을 걸어 바꿀 수 있어요.", code="fighting")
        levels = [number(body[key]) if body.get(key) is not None else None for key in ("intensity", "tone")]
        if None in levels:
            raise Problem("0~10 사이로 골라 주세요.", code="bad_persona")
        part["persona"] = {"intensity": clamp(levels[0]), "tone": clamp(levels[1]),
                           "style": clean_style(body.get("style")), "set": True}
        maybe_start(room)

    def preview(self, room_id, pid, body):
        def level(key):
            return clamp((number(body[key]) if body.get(key) is not None else None) or 0)

        try:
            return {"text": self.agents.preview_line(intensity=level("intensity"), tone=level("tone"),
                                                     style=clean_style(body.get("style")))}
        except Exception as error:
            raise outside(error) from None

    # ---------- 토론 중 끼어들기 (State를 직접 고친다: update_state) ----------

    @transaction
    def hold(self, room, part, body):
        """끼어들 말을 쓰는 동안 대화를 멈춰 둔다. 화면이 쓰는 동안 주기적으로 다시 보낸다"""
        sk = cur_key(room)
        stage = room["stages"][sk]
        now = time.time()
        current = room.get("hold")
        if not body.get("on"):
            if current and current["by"] == part["id"]:
                room["hold"] = None
            return
        if (stage["phase"] not in ("debate", "judge") or stage["error"] or room.get("failed")
                or part["st"][sk]["interventions"] >= MAX_INTERVENTIONS):
            return
        if current and current["until"] > now and current["by"] != part["id"]:
            return  # 다른 사람이 이미 멈춰 두었다
        # 한도를 다 쓴 사람은 잠시 뒤에야 다시 멈출 수 있다: 지우지 않은 글 때문에 대화가 계속 멈추지 않게 한다
        start = (current["start"] if current and current["by"] == part["id"]
                 and now < current["start"] + HOLD_LIMIT + HOLD_COOLDOWN else now)
        room["hold"] = {"by": part["id"], "start": start, "until": min(now + HOLD_SECONDS, start + HOLD_LIMIT)}

    def intervene(self, room_id, pid, body):
        """내 대리인에게 하는 말: 조건을 고치거나, 더하거나, 빼거나, 이렇게 말해 달라고 부탁한다.

        토론 중은 물론이고 심판이 고르는 중이나 승인 / 거부를 기다리는 중에도 받는다. 그때는 진행하던 판단을 버리고 토론을 다시 연다.
        """
        text = str(body.get("text") or "").strip()[:200]
        if not text:
            raise Problem("내용을 입력해 주세요.", code="empty")

        def mine_in(room):
            sk = cur_key(room)
            part = part_of(room, pid)
            mine = part["st"][sk]
            stage = room["stages"][sk]
            if stage["phase"] not in LIVE or room.get("failed"):
                raise Problem("지금은 대리인에게 말할 수 없어요.", code="phase")
            if mine["interventions"] >= MAX_INTERVENTIONS:
                raise Problem(f"이번 항목에서는 {MAX_INTERVENTIONS}번까지 끼어들 수 있어요.", code="used")
            return sk, part, mine, [cond for cond in mine["conds"] if cond["level"]]

        room = self.store.read(room_id)
        sk, part, _, conds = mine_in(room)
        listed = [cond["id"] for cond in conds]
        try:
            parsed = self.agents.parse_intervention(text=text, conds=conds, persona=part["persona"])
            ops = parsed.get("ops") or []
            # 새 조건은 조건 입력 때와 같은 방식으로 정리한다 (숫자 한도를 알아듣게 한다)
            added = {}
            for index, op in enumerate(ops):
                wish = " ".join(str(op.get("text") or "").split())[:60] if op.get("op") == "add" else ""
                if wish:
                    review = self.agents.extract_conditions(
                        name=part["name"], stage=sk, context=context(room, sk),
                        recap=[{"key": "extra", "q": "토론 중에 더한 조건", "a": wish}], chat=[])
                    added[index] = (wish, review.get("conditions") or [])
        except Exception as error:
            raise outside(error) from None

        def apply(room):
            sk, part, mine, conds = mine_in(room)  # 해석을 기다리는 사이 상황이 바뀌었을 수 있다
            if [cond["id"] for cond in conds] != listed:
                raise Problem("그 사이 조건이 바뀌었어요. 다시 말해 주세요.", 409, "input_changed")
            current, persona = room["stages"][sk], part["persona"]
            debate = current["debate"]
            applied, denied, changes, notes, persona_changed = [], [], [], [], False
            for index, op in enumerate(ops):
                number_, kind = op.get("cond"), op.get("op")
                cond = conds[number_] if type(number_) is int and 0 <= number_ < len(conds) else None
                if cond and cond not in mine["conds"]:
                    cond = None  # 같은 말에서 이미 뺀 조건
                if kind == "set_limit":
                    value = op.get("value")
                    if not cond or not cond.get("limit") or not is_number(value) or value <= 0:
                        denied.append("바꿀 숫자 조건을 찾지 못했어요")
                    elif value == cond["limit"]["value"]:
                        denied.append(f'‘{cond["label"]}’은 이미 그 값이에요')
                    else:
                        old = cond["label"]
                        change_limit(room, sk, cond, value)
                        changes.append(f'‘{old}’ → ‘{cond["label"]}’')
                        applied.append(f'‘{old}’ → ‘{cond["label"]}’')
                elif kind in ("to_flex", "to_must"):
                    level = "flex" if kind == "to_flex" else "must"
                    word = "양보 가능해요" if level == "flex" else "꼭 지켜요"
                    if not cond:
                        denied.append("바꿀 조건을 찾지 못했어요")
                    elif cond["level"] == level:
                        denied.append(f'‘{cond["label"]}’은 이미 {word}로 되어 있어요')
                    else:
                        cond["level"] = level
                        changes.append(f'‘{cond["label"]}’ → {word}')
                        applied.append(f'‘{cond["label"]}’ → {word}')
                elif kind == "drop":
                    if not cond:
                        denied.append("뺄 조건을 찾지 못했어요")
                    else:
                        mine["conds"].remove(cond)
                        changes.append(f'‘{cond["label"]}’ 조건을 뺐어요')
                        applied.append(f'‘{cond["label"]}’ 빼기')
                elif kind == "add":
                    wish, found = added.get(index, ("", []))
                    labels = {c["label"] for c in mine["conds"]}
                    fresh = []
                    for item in found[:3]:
                        label = limit_label(item["limit"]) if item["limit"] else item["label"]
                        if label in labels:
                            continue
                        labels.add(label)
                        mine["seq"] += 1
                        level = "must" if any(word in wish for word in FIRM) else "flex"
                        mine["conds"].append({"id": f'{pid}.{sk}.{mine["seq"]}', "pid": pid, "stage": sk, "label": label,
                                              "vkey": label, "type": item["type"], "limit": item["limit"], "level": level})
                        fresh.append(f'‘{label}’({"꼭 지켜요" if level == "must" else "양보 가능해요"})')
                    if fresh:
                        current["reverify"] = True  # 새 조건으로 후보를 다시 확인한 뒤 토론을 잇는다
                        changes.append(f'새 조건 {", ".join(fresh)}')
                        applied.append(f'새 조건 {", ".join(fresh)}')
                    else:
                        denied.append("새 조건으로 알아듣지 못했거나 이미 있는 조건이에요")
                elif kind in ("intensity", "tone"):
                    if not is_number(op.get("level")):
                        continue
                    level = clamp(op["level"])
                    if persona[kind] == level:
                        continue
                    persona[kind] = level
                    if kind == "tone":
                        persona["style"] = ""  # 숫자로 다시 정하면 직접 쓴 말투는 지운다
                    persona_changed = True
                    applied.append(f'{"주장 강도" if kind == "intensity" else "말투"} {level}')
                elif kind == "style":
                    style = clean_style(op.get("text"))
                    if not style or style == persona["style"]:
                        continue
                    persona["style"] = style
                    persona_changed = True
                    applied.append(f"말투 “{style}”")
                elif kind == "say":
                    wish = " ".join(str(op.get("text") or "").split())[:80]
                    if wish:
                        notes.append(wish)
                        applied.append(f"“{wish}”라고 전할게요")

            denied = list(dict.fromkeys(denied))
            after = debate["seq"]
            if not applied:
                # 반영되지 않은 말은 끼어든 횟수로 세지 않는다
                why = f' ({", ".join(denied)})' if denied else ""
                mine["priv"].append({"after": after, "mine": text, "ok": False,
                                     "reply": f"무엇을 바꿀지 알아듣지 못했어요.{why} 조건을 고치거나 더하거나 빼 달라고, "
                                              "또는 토론에서 이렇게 말해 달라고 적어 주세요."})
                return
            mine["interventions"] += 1
            left = MAX_INTERVENTIONS - mine["interventions"]
            note = f' 다만 {", ".join(denied)}.' if denied else ""
            mine["priv"].append({"after": after, "mine": text, "ok": True,
                                 "reply": f'반영했어요: {", ".join(applied)}.{note} (남은 끼어들기 {left}번)'})
            if persona_changed:
                tone = f'“{persona["style"]}”' if persona["style"] else f'말투 {persona["tone"]}'
                say(room, sk, {"who": "coord", "kind": "persona",
                               "text": f'{part["name"]} 님이 대리인 설정을 바꿨어요: 주장 강도 {persona["intensity"]} · {tone}'})
            if changes or notes:
                if notes:
                    debate["notes"].setdefault(pid, []).extend(notes)
                # 조건이나 부탁이 바뀌었다: 심판의 판단과 승인을 버리고, 내 대리인부터 다시 토론한다
                reopen_debate(room, sk, pid, changes)
                if current["error"] and current["error"]["step"] in ("debate", "judge"):
                    current["error"] = None
            room["hold"] = None
        self.store.update(room_id, apply)

    # ---------- 늦게 들어온 참여자: 지금까지의 토론 요약 ----------

    def recap(self, room_id, pid, body):
        """지금까지의 토론을 AI가 요약한다. 늦게 들어온 참여자가 처음부터 읽지 않고도 따라잡게 한다.

        토론은 모든 참여자에게 보이는 기록이므로 요약도 함께 쓴다: 마지막 말까지의 요약이 이미 있으면 다시 만들지 않는다.
        방의 흐름(실행기가 돌리는 노드)은 건드리지 않는다. 진행 중인 토론은 요약을 만드는 동안에도 계속된다.
        pid가 None이면 구경하는 사람(방에 들어오지 않은 사람)의 요청이다. 같은 요약을 본다.
        """
        sk = body.get("stage")

        def target(room):
            if pid is not None:
                part_of(room, pid)
            stage = room["stages"].get(sk) if isinstance(sk, str) else None
            debate = stage["debate"] if stage else None
            if not debate or not any(message["kind"] == "agent" for message in debate["msgs"]):
                raise Problem("아직 요약할 토론이 없어요.", code="no_debate")
            return stage, debate

        room = self.store.read(room_id)
        stage, debate = target(room)
        attempt, upto, status = stage["attempt"], debate["seq"], recap_status(stage)
        saved = debate.get("recap")
        if saved and saved["upto"] == upto and saved["status"] == status:
            return recap_view(room, saved)
        try:
            summary = self.agents.recap_debate(recap_case(room, sk))
        except Exception as error:
            raise outside(error) from None
        recap = {"upto": upto, "status": status, **summary}

        def write(room):
            stage, debate = target(room)
            if stage["attempt"] != attempt or debate["seq"] < upto:
                raise Problem("그 사이 토론이 새로 시작됐어요. 다시 시도해 주세요.", 409, "input_changed")
            latest = debate.get("recap")
            if not latest or latest["upto"] <= upto:  # 그 사이 더 뒤까지 요약한 것이 있으면 그것을 남긴다
                debate["recap"] = recap
        self.store.update(room_id, write)
        return recap_view(room, recap)

    # ---------- HITL ②: 후보마다 승인 / 거부 ----------

    @transaction
    def vote(self, room, part, body):
        sk = cur_key(room)
        current = room["stages"][sk]
        review = current["review"]
        if current["phase"] != "review" or not review:
            raise Problem("지금은 승인 / 거부를 받지 않아요.", code="phase")
        votes = body.get("votes") if isinstance(body.get("votes"), dict) else {}
        if set(votes) != set(review["cands"]) or any(type(value) is not bool for value in votes.values()):
            raise Problem("후보마다 승인 또는 거부를 골라 주세요.", code="bad_vote")
        review["votes"][part["id"]] = {ident: votes[ident] for ident in review["cands"]}
        # 거부한 이유는 후보마다 따로 받는다. 승인한 후보에 딸려 온 글은 버린다
        given = body.get("reasons") if isinstance(body.get("reasons"), dict) else {}
        reasons = {ident: " ".join(str(given.get(ident) or "").split())[:200]
                   for ident in review["cands"] if votes[ident] is False}
        reasons = {ident: text for ident, text in reasons.items() if text}
        if reasons:
            review["reasons"][part["id"]] = reasons
        else:
            review["reasons"].pop(part["id"], None)
        total = len(room["parts"])
        if len(review["votes"]) < total:
            return
        # G1: 참여 인원의 절반을 넘게(초과) 승인한 후보가 있어야 한다. 사람이 누른 값으로만 잰다
        # 음식점을 여러 곳 정할 때는 그 수만큼 절반을 넘게 승인받아야 한다. 모자라면 다시 계획하고,
        # 마지막 시도에서는 승인받은 곳만이라도 확정한다 (한두 곳이 모자라다고 여행 전체를 미합의로 끝내지 않는다)
        need = min(pick_count(room, sk), len(review["cands"]))
        counted = decisions.tally(review["votes"], review["cands"], total, need)
        review["counts"] = counted["counts"]
        winners, passed = counted["winners"], len(counted["passed"])
        last = current["attempt"] + 1 >= MAX_RETRIES
        if len(winners) == need or (winners and last):
            current["winners"], current["phase"] = winners, "advance"
            if need == 1:
                name = room["cands"][winners[0]]["name"]
                text = f'{total}명 중 {counted["counts"][winners[0]]}명이 승인해서 {josa(name, "으로/로")} 정했어요.'
            else:
                names = ", ".join(room["cands"][ident]["name"] for ident in winners)
                text = f'절반을 넘게 승인받은 {len(winners)}곳으로 정했어요: {names}.'
                if len(winners) < need:
                    text += f' {need}곳을 정하려 했지만 마지막 시도라 승인받은 곳까지만 정해요.'
            say(room, sk, {"who": "coord", "text": text})
        else:
            best = max(counted["counts"].values(), default=0)
            if need == 1 or not passed:
                current["reflect"] = {"why": "vote", "detail": f"가장 많이 승인받은 후보도 {total}명 중 {best}명이었어요."}
                text = f"절반을 넘게 승인받은 후보가 없어요 (최다 {best}/{total}). 이유를 돌아보고 다시 계획할게요."
            else:
                current["reflect"] = {"why": "vote", "detail": (
                    f"{need}곳을 정해야 하는데 절반을 넘게 승인받은 후보는 {passed}곳뿐이었어요.")}
                text = f"{need}곳을 정해야 하는데 절반을 넘게 승인받은 후보가 {passed}곳뿐이에요. 이유를 돌아보고 다시 계획할게요."
            current["phase"] = "reflect"
            say(room, sk, {"who": "coord", "text": text})
        room["next_at"] = 0

    # ---------- 단계 마무리 · 다시 시도 ----------

    @transaction
    def ack(self, room, part, body):
        stage = body.get("stage")
        if stage not in STAGES or not room["results"].get(stage):
            raise Problem("아직 결과가 없어요.", code="no_result")
        part["st"][stage]["ack"] = True

    @transaction
    def retry(self, room, part, body):
        """오류를 지운다. 실행기가 저장된 노드(질문 · 조사 · 검증 · 토론 · 심판)부터 이어 간다"""
        current = room["stages"][cur_key(room)]
        if not current["error"]:
            return
        current["error"] = None
        room["next_at"] = 0
