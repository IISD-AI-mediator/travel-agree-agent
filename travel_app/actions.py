"""사람의 입력: 의견 입력, 조건 표시, 마감, 설정, 후보 선택, 투표, 조건 풀기, 개입.

방 상태는 방 단위 트랜잭션(store.update) 안에서만 바꾼다. AI를 기다리는 동안에는 트랜잭션을 잡고 있지 않는다:
읽고 → AI를 부르고 → 다시 확인한 뒤 적는다. 바꾼 뒤에는 실행기를 깨워 이어질 흐름(graph.py)을 돌린다.
"""

import functools
import re
import secrets

from . import decisions
from .domain import STAGES, Problem, is_number, limit_label, number
from .geo import GeoError
from .hotels import HotelsError
from .models import ModelError
from .places import PlacesError
from .prompts import stage_context
from .store import (announce_search, begin_fight, clamp, clean_style, conds_of, cur_key, finish, loosen, maybe_start,
                    musts_of, part_of, refight, stage_mode, start_tie)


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
            "persona": self.set_persona, "preview": self.preview, "ackMode": self.ack_mode,
            "close": self.close, "askAnswer": self.ask_answer, "picks": self.picks, "intervene": self.intervene,
            "relax": self.relax, "tieVote": self.tie_vote, "hostPick": self.host_pick, "ack": self.ack,
            "retry": self.retry,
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

    # ---------- 03 의견 입력 ----------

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
        recap = []
        for question in current["questions"]:
            answer = mine["answers"].get(question["key"])
            if not answer or answer.get("none"):
                continue
            recap.extend({"key": question["key"], "q": question["q"], "a": value}
                         for value in [*(answer.get("values") or []), *(answer.get("customs") or [])] if value)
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
                ordered.extend(own)
            elif index not in superseded and not any(covers(cond, index) for cond in found):
                ordered.append({"label": answer["a"][:40], "type": "want", "limit": None})
        ordered.extend(cond for cond in found if not 0 <= cond["from"] < len(recap))

        def write(room):
            mine = current_input(room)
            old = {cond["label"]: cond for cond in mine["conds"]}
            seen, mine["conds"] = set(), []
            for cond in ordered:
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
                    "type": cond["type"], "limit": cond["limit"], "level": previous["level"] if previous else None})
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

    # ---------- 모드 결정 · 조율 시작 ----------

    @transaction
    def close(self, room, part, body):
        if not part["isHost"]:
            raise Problem("방을 만든 사람만 입장을 마감할 수 있어요.", 403, "host_only")
        if room["closed"]:
            return
        if len(room["parts"]) < 2:
            raise Problem("두 명 이상 들어와야 마감할 수 있어요.", code="too_few")
        room["closed"] = True
        # 참여자 모두가 원할 때만 파이터 모드. 한 명이라도 원하지 않으면 일반 모드
        room["mode"] = "fighter" if all(p["wantFighter"] for p in room["parts"]) else "normal"
        maybe_start(room)

    @transaction
    def set_persona(self, room, part, body):
        if room["stages"][cur_key(room)]["phase"] != "collect":
            raise Problem("조율이 시작된 뒤에는 대리인에게 말을 걸어 바꿀 수 있어요.", code="fighting")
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

    @transaction
    def ack_mode(self, room, part, body):
        part["modeAck"] = True

    # ---------- 05 일반 모드 조율 ----------

    @transaction
    def ask_answer(self, room, part, body):
        sk = cur_key(room)
        current = room["stages"][sk]
        ask = current["coord"]["asks"].get(part["id"]) if current["phase"] == "coord" else None
        if not ask:
            raise Problem("답할 질문이 없어요.", code="no_ask")
        cond = next((c for c in part["st"][sk]["conds"] if c["id"] == ask["condId"]), None)
        if body.get("accept") and cond:
            if ask["action"] == "loosen":
                loosen(room, sk, cond, ask["value"])
            else:
                cond["level"] = "flex"
        elif ask["condId"] not in current["coord"]["declined"]:
            current["coord"]["declined"].append(ask["condId"])
        del current["coord"]["asks"][part["id"]]
        if not current["coord"]["asks"]:
            current["coord"]["status"] = "compare"  # 모두 답했으면 다음 회차로 넘어간다
            room["next_at"] = 0

    # ---------- 06 후보 선택 · 추천 순위 ----------

    @transaction
    def picks(self, room, part, body):
        sk = cur_key(room)
        current = room["stages"][sk]
        if current["phase"] != "pick":
            raise Problem("지금은 후보를 고르는 단계가 아니에요.", code="phase")
        ids = body.get("ids") if isinstance(body.get("ids"), list) else []
        chosen = [ident for ident in dict.fromkeys(i for i in ids if isinstance(i, str))
                  if ident in current["pick"]["cands"]]
        if not chosen:
            raise Problem("괜찮은 곳을 한 곳 이상 골라 주세요.", code="need_pick")
        part["st"][sk]["picks"] = chosen
        if not all(p["st"][sk]["picks"] for p in room["parts"]):
            return

        conds = conds_of(room, sk)
        rows = [{"id": ident, "picks": sum(1 for p in room["parts"] if ident in p["st"][sk]["picks"]),
                 **decisions.score(current["matrix"], room["cands"][ident], conds)}
                for ident in current["pick"]["cands"]]
        if current["pick"].get("aiOrder"):
            # 선택 수가 같으면 판사가 정한 순서를 쓴다.
            ranking = sorted(rows, key=lambda row: -row["picks"])
            current["ranking"] = ranking
            winner = ranking[0]
            finish(room, sk, winner["id"], "rank", {"s": winner["s"], "t": winner["t"]})
            return
        ranking = sorted(rows, key=lambda row: (-row["picks"], -row["s"]))  # 선택 수가 먼저, 같으면 조건 일치도
        current["ranking"] = ranking
        top = [row for row in ranking if row["picks"] == ranking[0]["picks"] and row["s"] == ranking[0]["s"]]
        if sk == "food" or len(top) == 1:
            # 음식점은 마지막 단계라 넘길 것이 없으므로 동률이어도 순위만 보여 준다
            finish(room, sk, ranking[0]["id"], "rank", {"s": ranking[0]["s"], "t": ranking[0]["t"]})
        else:
            start_tie(room, sk, [row["id"] for row in top], {"s": top[0]["s"], "t": top[0]["t"]})

    # ---------- 동률 (3.1) ----------

    @transaction
    def tie_vote(self, room, part, body):
        sk = cur_key(room)
        current = room["stages"][sk]
        if current["phase"] != "tie" or current["tie"]["method"]:
            raise Problem("지금은 투표할 수 없어요.", code="phase")
        if body.get("method") not in ("talk", "random"):
            raise Problem("방법을 골라 주세요.", code="bad_vote")
        tie = current["tie"]
        tie["votes"][part["id"]] = body["method"]
        if len(tie["votes"]) < len(room["parts"]):
            return
        random_votes = sum(1 for vote in tie["votes"].values() if vote == "random")
        if random_votes > len(room["parts"]) - random_votes:
            finish(room, sk, secrets.choice(tie["cands"]), "random", tie["score"])
        else:
            tie["method"] = "talk"  # 투표도 동률이면 직접 대화하기

    @transaction
    def host_pick(self, room, part, body):
        if not part["isHost"]:
            raise Problem("방을 만든 사람이 정해진 곳을 입력해요.", 403, "host_only")
        sk = cur_key(room)
        current = room["stages"][sk]
        if current["phase"] == "tie" and current["tie"]["method"] == "talk":
            allowed, how = current["tie"]["cands"], "talk"
        elif current["phase"] == "nomatch":
            allowed, how = [near["id"] for near in current["nomatch"]["near"]], "nomatch"
        else:
            raise Problem("지금은 입력할 수 없어요.", code="phase")
        cand_id = body.get("candId")
        if cand_id not in allowed:
            raise Problem("보이는 후보 중에서 골라 주세요.", code="bad_cand")
        finish(room, sk, cand_id, how, decisions.score(current["matrix"], room["cands"][cand_id], conds_of(room, sk)))

    # ---------- 통과하는 후보가 없을 때 (4.4) ----------

    @transaction
    def relax(self, room, part, body):
        sk = cur_key(room)
        current = room["stages"][sk]
        if current["phase"] != "relax" or part["id"] in current["relax"]["answers"]:
            raise Problem("지금은 조건을 풀 수 없어요.", code="phase")
        changed = False
        for change in body.get("changes") if isinstance(body.get("changes"), list) else []:
            if not isinstance(change, dict):
                continue
            cond = next((c for c in musts_of(part["st"][sk]) if c["id"] == change.get("condId")), None)
            if not cond:
                continue
            if change.get("action") == "flex":
                cond["level"] = "flex"
                changed = True
            elif change.get("action") == "loosen" and cond.get("limit"):
                value = decisions.relax_value(current["matrix"], current["pool"], conds_of(room, sk), cond)
                loosen(room, sk, cond, value)
                changed = True
        current["relax"]["answers"][part["id"]] = {"changed": changed}
        if len(current["relax"]["answers"]) < len(room["parts"]):
            return

        passing = decisions.pass_set(current["matrix"], current["pool"], conds_of(room, sk))
        if stage_mode(room, sk) == "fighter" or not passing:
            begin_fight(room, sk)
        else:
            current["phase"] = "coord"
            current["coord"]["status"], current["coord"]["open"] = "compare", False
            room["next_at"] = 0

    # ---------- 05 파이터 모드: 개입 ----------

    def intervene(self, room_id, pid, body):
        text = str(body.get("text") or "").strip()[:200]
        if not text:
            raise Problem("내용을 입력해 주세요.", code="empty")

        def mine_in(room):
            sk = cur_key(room)
            part = part_of(room, pid)
            mine = part["st"][sk]
            if stage_mode(room, sk) != "fighter" or room["stages"][sk]["phase"] != "fight":
                raise Problem("지금은 개입할 수 없어요.", code="phase")
            if mine["intervened"]:
                raise Problem("이번 단계의 개입을 이미 썼어요.", code="used")
            return sk, part, mine, [cond for cond in mine["conds"] if cond["level"]]

        _, part, _, conds = mine_in(self.store.read(room_id))
        try:
            parsed = self.agents.parse_intervention(text=text, conds=conds, persona=part["persona"])
        except Exception as error:
            raise outside(error) from None

        def apply(room):
            sk, part, mine, conds = mine_in(room)  # 해석을 기다리는 사이 싸움이 끝났을 수 있다
            current, persona = room["stages"][sk], part["persona"]
            # 대리인 Agent는 요청을 옮기기만 한다. 받아들일지는 여기서 규칙으로 정한다 (4.3):
            # 내 조건을 풀어 주는 것과 주장 강도·말투를 바꾸는 것만 된다.
            applied, denied, changes, persona_changed = [], [], [], False
            for op in parsed.get("ops") or []:
                index, kind = op.get("cond"), op.get("op")
                cond = conds[index] if type(index) is int and 0 <= index < len(conds) else None
                if kind == "loosen":
                    value = op.get("value")
                    if not cond or not cond.get("limit") or not is_number(value) or value <= 0:
                        denied.append("바꿀 숫자 조건을 찾지 못했어요")
                        continue
                    limit = cond["limit"]
                    if not (value < limit["value"] if limit["dir"] == "min" else value > limit["value"]):
                        denied.append(f'‘{cond["label"]}’을 더 세게 바꿀 수는 없어요')
                        continue
                    old = cond["label"]
                    loosen(room, sk, cond, value)
                    changes.append(f'‘{old}’ → ‘{cond["label"]}’')
                    applied.append(f'‘{old}’ → ‘{cond["label"]}’')
                elif kind == "to_flex":
                    if not cond:
                        denied.append("바꿀 조건을 찾지 못했어요")
                    elif cond["level"] == "flex":
                        denied.append(f'‘{cond["label"]}’은 이미 양보 가능해요로 되어 있어요')
                    else:
                        cond["level"] = "flex"
                        changes.append(f'‘{cond["label"]}’ 조건을 꼭 지켜요에서 양보 가능해요로')
                        applied.append(f'‘{cond["label"]}’ → 양보 가능해요')
                elif kind == "to_must":
                    denied.append("양보 가능해요를 꼭 지켜요로 바꿀 수는 없어요")
                elif kind == "add":
                    denied.append("새 조건은 추가할 수 없어요")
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

            denied = list(dict.fromkeys(denied))
            if not applied:
                # 반영되지 않은 요청은 개입 횟수로 세지 않는다
                why = f' ({", ".join(denied)})' if denied else ""
                mine["priv"].append({
                    "after": current["fight"]["seq"], "mine": text, "ok": False,
                    "reply": f"그건 지금 바꿀 수 없어요.{why} 조건을 풀어 주는 것과 주장 강도·말투를 바꾸는 것만 할 수 있어요."})
                return
            mine["intervened"] = True
            head = []
            if changes:
                head.append({"who": pid, "type": "change", "changes": changes})
            if persona_changed:
                head.append({"who": "coord", "type": "persona", "owner": part["name"], "intensity": persona["intensity"],
                             "tone": persona["tone"], "style": persona["style"]})
            note = f' 다만 {", ".join(denied)}.' if denied else ""
            mine["priv"].append({"after": current["fight"]["seq"], "mine": text, "ok": True,
                                 "reply": f'반영했어요: {", ".join(applied)}.{note}'})
            refight(room, sk, head)
            if current["error"] and current["error"]["step"] in ("fight", "judge"):
                current["error"] = None  # 바뀐 조건으로 싸움을 다시 이어 간다
        self.store.update(room_id, apply)

    # ---------- 단계 마무리 · 다시 시도 ----------

    @transaction
    def ack(self, room, part, body):
        stage = body.get("stage")
        if stage not in STAGES or not room["results"].get(stage):
            raise Problem("아직 결과가 없어요.", code="no_result")
        part["st"][stage]["ack"] = True

    @transaction
    def retry(self, room, part, body):
        """오류를 지운다. 실행기가 저장된 단계(질문지 · 탐색 · 검증 · 싸움)부터 이어 간다"""
        sk = cur_key(room)
        current = room["stages"][sk]
        if not current["error"]:
            return
        current["error"] = None
        if current["phase"] == "search":
            announce_search(room, sk)
        room["next_at"] = 0
