"""One short transaction per room update. SQLite and PostgreSQL persist the same room state.

방(room)이 LangGraph의 State다. 방 코드가 thread_id이고, 이 저장소가 Checkpointer 역할을 한다.
항목(여행지 → 숙소 → 음식점)마다 아래 순서로 돈다 (docs/langraph):

  planner → [HITL ① 조건 입력] → personal_agent × N (조사) → supervisor ⇄ personal_agent (토론)
          → judge → [HITL ② 승인 / 거부] → advance | reflect

음식점만 방장이 정한 수(foodCount, 1~3곳)만큼 확정한다. 심판은 항목마다 확정할 곳 + 2곳의 후보를 낸다.
토론은 음식점을 여러 곳 정할 때도 한 곳(가장 먼저 정할 곳)을 두고 하고, 나머지 자리는 심판이 채운다.
State 이름과의 대응: stageIdx = item_index, stage.attempt = retry_count, debate.round = debate_round,
part.st[항목].conds = conditions, stage.pool = pool, debate.msgs = debate_log, stage.judge = final_candidates,
review.votes = votes, room.reflections = reflections, room.picked = confirmed.
"""

import copy
import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from . import decisions
from .domain import STAGES, STAGE_LABEL, Problem, half_up, josa, limit_label, number
from .hotels import add_days

MAX_ROUNDS = 3         # 토론 라운드의 상한 (debate_round == max_rounds면 토론을 끝낸다)
MAX_RETRIES = 3        # 한 항목을 시도하는 횟수의 상한 (retry_count == max_retries면 확정하지 않고 끝낸다)
PICK_EXTRA = 2         # 심판은 확정할 곳보다 이만큼 많은 후보를 낸다 (한 곳을 정하면 3곳, 음식점 3곳을 정하면 5곳)
MAX_FOOD_PICKS = 3     # 방장이 방을 만들 때 정하는 음식점 수의 상한
DEST_COUNT = 8         # 여행지 후보 수
PLACE_COUNT = 10       # 숙소 · 음식점 후보 수
RESEARCH_PICKS = {"dest": 4, "stay": 5, "food": 5}  # 대리인 한 명이 조사해서 토론에 들고 오는 후보 수
STAY_POOL = 24         # 숙박 요금을 조회할 때 먼저 모으는 숙소 수
REGION_KM = 12         # 주소로 여행지 안인지 알 수 없는 숙소는 중심에서 이 거리 안일 때만 받는다
MAX_ADULTS = 4         # 숙박 요금을 조회하는 기준 인원의 상한 (객실 1개 기준)
MAX_SESSIONS = 8       # 한 참여자가 다시 입장해 받을 수 있는 접속 수
MAX_INTERVENTIONS = 3  # 한 항목에서 토론에 끼어들 수 있는 횟수
HOLD_SECONDS = 8       # 사용자가 글을 쓰는 동안 대화를 멈춰 두는 시간 (화면이 주기적으로 다시 알린다)
HOLD_LIMIT = 90        # 한 번에 멈춰 둘 수 있는 가장 긴 시간
HOLD_COOLDOWN = 30     # 그 시간을 다 쓴 사람이 다시 멈출 수 있을 때까지의 시간

ROOM_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def token():
    return secrets.token_urlsafe(18)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(salt, password):
    return hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1, dklen=32).hex()


def new_stage(key):
    return {
        "key": key,
        "phase": "collect",   # collect → research → debate → judge → review → advance → done  (· reflect → collect)
        "attempt": 0,         # retry_count
        "questions": None,    # planner가 만든 공통 질문
        "pool": [],           # 대리인들이 조사한 후보를 supervisor가 합친 목록
        "matrix": {},         # 조건 검증표: 후보 id → {조건 vkey → {status, value, basis}}
        "research": None,     # {status: 'run' | 'verify' | 'done'}
        "reverify": False,    # 토론 중 조건이 바뀌어 검증표에 빈칸이 생겼다
        "debate": None,       # 토론 기록과 진행 상태 (new_debate)
        "judge": None,        # 심판의 판단: 후보(확정할 곳 + 2)와 근거
        "compromise": None,   # 심판이 요청한 절충 후보 검색
        "review": None,       # HITL ②: {cands, votes: {pid: {후보 id: bool}}, reasons: {pid: {거부한 후보 id: 글}}}
        "reflect": None,      # 다시 계획해야 하는 이유: {why: 'goal' | 'vote', ...}
        "winners": [],        # 승인 집계로 정해진 후보들 (advance가 확정한다. 음식점만 여러 곳일 수 있다)
        "error": None, "result": None,
    }


def new_part_stage():
    return {"method": None, "answers": {}, "chat": [], "chatDone": False, "conds": [], "kept": [], "seq": 0,
            "drafted": False, "submitted": False, "ack": False, "interventions": 0, "priv": [],
            "research": {"status": "wait", "log": [], "cands": []}}


def new_debate():
    return {
        "seq": 0, "msgs": [],
        "round": 0,          # debate_round
        "turns": [],         # 다음에 말할 대리인 (첫 라운드는 전원이 차례로, 그 뒤로는 한 명씩 그때그때 정한다)
        "left": 0,           # 이번 라운드에 더 주고받을 수 있는 차례 수
        "parties": [],       # 이번 라운드에 맞붙는 대리인
        "last": None,        # 방금 말한 차례 {who, to, move}: 지목받은 사람이 바로 받아친다
        "holds": 0,          # 새로 할 말 없이 버티기만 한 차례가 몇 번 이어졌는가
        "queue": [],         # 쓴 말풍선 중 아직 대화방에 나가지 않은 것
        "picks": {},         # 대리인마다 지금 미는 후보
        "prev": None,        # 지난 라운드가 끝났을 때의 picks (입장 변화가 없으면 토론을 끝낸다)
        "issues": [],        # supervisor가 뽑은 쟁점
        "closing": False,    # 마무리 안내를 냈다: 끼어들 시간을 둔 뒤 심판에게 넘긴다
        "notes": {},         # 사용자가 자기 대리인에게 남긴 부탁
    }


def parse_trip(trip):
    """여행 날짜: {checkIn: 'YYYY-MM-DD', nights} → 확인해서 {checkIn, checkOut, nights}"""
    if not isinstance(trip, dict) or not trip.get("checkIn"):
        return None
    check_in = str(trip["checkIn"])
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", check_in):
            raise ValueError
        day = date.fromisoformat(check_in)
    except ValueError:
        raise Problem("여행 날짜를 다시 골라 주세요.", code="bad_trip") from None
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()
    if start < time.time() - 36 * 3600:
        raise Problem("여행 날짜는 오늘 이후로 골라 주세요.", code="bad_trip")
    nights = half_up(number(trip.get("nights")) or 1)
    if not 1 <= nights <= 14:
        raise Problem("숙박은 1박부터 14박까지 고를 수 있어요.", code="bad_trip")
    return {"checkIn": check_in, "checkOut": add_days(check_in, nights), "nights": nights}


def adults_of(room):
    """숙박 요금을 조회할 기준 인원"""
    return min(MAX_ADULTS, max(1, len(room["parts"])))


def cur_key(room):
    return STAGES[room["stageIdx"]]


def pick_count(room, sk):
    """이 항목에서 확정할 곳의 수. 음식점만 방장이 방을 만들 때 정하고(1~3곳), 여행지와 숙소는 한 곳이다"""
    return (room.get("foodCount") or 1) if sk == "food" else 1


def shortlist_size(room, sk):
    """심판이 내는 후보 수: 확정할 곳 + 2"""
    return pick_count(room, sk) + PICK_EXTRA


def part_by_token(room, value):
    hashed = digest(value) if isinstance(value, str) and value else ""
    for part in room["parts"]:
        if any(secrets.compare_digest(session, hashed) for session in part["sessions"]):
            return part
    return None


def part_of(room, pid):
    part = next((part for part in room["parts"] if part["id"] == pid), None)
    if not part:
        raise Problem("다시 입장해 주세요.", 401, "auth")
    return part


def leveled(part_stage):
    return [cond for cond in part_stage["conds"] if cond["level"]]


def conds_of(room, sk):
    return [cond for part in room["parts"] for cond in leveled(part["st"][sk])]


def conds_by_pid(room, sk):
    return {part["id"]: leveled(part["st"][sk]) for part in room["parts"]}


def clean_style(value):
    """글로 직접 정한 말투: 한 줄, 30자까지"""
    return " ".join(str(value if value is not None else "").split())[:30]


def clamp(value):
    return max(0, min(10, half_up(value)))


def say(room, sk, move):
    """대화방에 한마디를 낸다. move = {who: pid | 'coord' | 'judge', text, kind?, card?, source?, explanation?}"""
    debate = room["stages"][sk]["debate"]
    debate["seq"] += 1
    who = move["who"]
    message = {"id": debate["seq"], "who": who, "round": debate["round"], "text": move["text"],
               "kind": move.get("kind") or ("agent" if who not in ("coord", "judge") else who)}
    for key in ("card", "source", "explanation", "re", "move"):
        if move.get(key):
            message[key] = move[key]
    debate["msgs"].append(message)


def maybe_start(room):
    """HITL ①이 끝났는가: 입장을 마감했고 전원이 조건을 보냈으면 대리인들의 조사를 시작한다"""
    sk = cur_key(room)
    stage = room["stages"][sk]
    if stage["phase"] != "collect" or not room["closed"] or not stage["questions"]:
        return
    if not all(part["st"][sk]["submitted"] and part["persona"]["set"] for part in room["parts"]):
        return
    stage["phase"] = "research"
    stage["research"] = {"status": "run"}
    for part in room["parts"]:
        part["st"][sk]["research"] = {"status": "run", "log": [], "cands": []}
    room["next_at"] = 0


def change_limit(room, sk, cond, value):
    """숫자 한도를 바꾼다. 값을 아는 후보는 바로 다시 판정되고, 값 없이 판정됐던 칸은 미확인이 된다"""
    key = f'{cond["vkey"]}#{cond["id"]}'  # 같은 조건을 낸 다른 사람의 판정은 건드리지 않는다
    for row in room["stages"][sk]["matrix"].values():
        cell = row.get(cond["vkey"])
        if not cell:
            continue
        row[key] = (dict(cell) if cell["value"] is not None
                    else {"status": "unknown", "value": None, "basis": "한도가 바뀌어 다시 확인이 필요해요"})
    cond["vkey"] = key
    cond["limit"] = {**cond["limit"], "value": value}
    cond["label"] = limit_label(cond["limit"])


def reopen_debate(room, sk, pid, changes):
    """토론 · 심판 · 승인 중에 사용자가 끼어들었다: 진행하던 판단을 버리고 바뀐 내용으로 토론을 다시 연다.

    입력 뒤에도 노드 이름이 같을 수 있으므로 revision을 올려, 이미 계산 중이던 발언과 판단은 저장되지 않게 한다.
    """
    room["revision"] += 1
    stage = room["stages"][sk]
    debate = stage["debate"]
    stage["phase"] = "debate"
    stage["judge"], stage["compromise"], stage["review"], stage["winners"] = None, None, None, []
    debate["queue"], debate["closing"], debate["prev"] = [], False, None
    name = part_of(room, pid)["name"]
    if changes:
        say(room, sk, {"who": "coord", "kind": "change",
                       "text": f'{name} 님이 조건을 바꿨어요: {", ".join(changes)}'})
    else:
        say(room, sk, {"who": "coord", "kind": "change", "text": f"{name} 님이 대리인에게 새로 부탁했어요."})
    # 끼어든 사람의 대리인이 먼저 말하고, 나머지가 한 번씩 답한다. 그 한 라운드는 상한과 상관없이 보장한다
    debate["round"] = min(debate["round"], MAX_ROUNDS - 1)
    debate["turns"] = [pid, *(part["id"] for part in room["parts"] if part["id"] != pid)]
    debate["left"], debate["last"], debate["holds"] = 0, None, 0
    debate["reopened"] = pid
    room["hold"] = None
    room["next_at"] = 0


def finish(room, sk, cand_ids):
    """advance: 확정 저장 · item_index + 1. 다음 항목의 질문은 정해진 곳에 맞춰 만든다.

    cand_ids: 확정할 후보들 (승인이 많은 순서). 여행지와 숙소는 한 곳, 음식점은 방장이 정한 수까지다.
    """
    stage = room["stages"][sk]
    stage["phase"] = "done"
    cand_ids = list(cand_ids)
    cand_id = cand_ids[0]
    conds = conds_of(room, sk)
    review = stage["review"] or {"votes": {}, "cands": cand_ids}
    counted = decisions.tally(review["votes"], review["cands"], len(room["parts"]))
    stage["result"] = {
        "candId": cand_id, "candIds": cand_ids, "wanted": pick_count(room, sk),
        "attempt": stage["attempt"], "judge": stage["judge"],
        "counts": counted["counts"], "total": len(room["parts"]),
        # 꼭 지켜요 조건 중 데이터로 확인하지 못한 것: 직접 확인하도록 알린다
        "unknown": [{"pid": cond["pid"], "label": cond["label"], "candId": ident} for ident in cand_ids
                    for cond in decisions.must_unknowns(stage["matrix"], room["cands"][ident], conds)],
    }
    room["results"][sk] = stage["result"]
    room["picked"][sk] = room["cands"][cand_id]  # 음식점이 여러 곳이어도 뒤 항목이 없어 첫 곳만 둔다 (전부는 result.candIds)
    if sk == "dest":  # 숙소가 여행지 안인지 가릴 경계는 정해진 여행지의 것만 남긴다
        room["areas"] = {cand_id: room["areas"][cand_id]} if cand_id in room["areas"] else {}
    if room["stageIdx"] < len(STAGES) - 1:
        room["stageIdx"] += 1
        following = STAGES[room["stageIdx"]]
        room["stages"][following] = new_stage(following)
    room["hold"] = None
    room["next_at"] = 0


def replan(room, sk):
    """reflect 뒤: 같은 항목을 처음(planner)부터 다시 한다. 낸 조건은 남겨 두고 고칠 수 있게 한다"""
    old = room["stages"][sk]
    fresh = new_stage(sk)
    fresh["attempt"] = old["attempt"]
    room["stages"][sk] = fresh
    for part in room["parts"]:
        mine = part["st"][sk]
        kept = [{"id": cond["id"], "label": cond["label"], "type": cond["type"], "limit": cond["limit"],
                 "level": cond["level"]} for cond in mine["conds"] if cond["level"]]
        # 끼어든 횟수는 이어 간다: 다시 계획해도 한 항목에 MAX_INTERVENTIONS번이다
        part["st"][sk] = {**new_part_stage(), "kept": kept, "seq": mine["seq"], "interventions": mine["interventions"]}
    room["hold"] = None
    room["next_at"] = 0


def give_up(room, sk, reason, voted=True):
    """retry_count == max_retries: 확정하지 않고 끝낸다. 미합의 사유를 방장에게 보고한다"""
    room["failed"] = {"stage": sk, "label": STAGE_LABEL[sk], "reason": reason, "at": time.time(),
                      "text": f'{josa(STAGE_LABEL[sk], "을/를")} {MAX_RETRIES}번 시도했지만 '
                              + ("참여자의 절반을 넘는 승인을 받은 후보가 없었어요." if voted
                                 else "조건에 맞고 근거가 확인된 후보를 찾지 못했어요.")}
    room["hold"] = None


def step_of(room):
    """방 상태만 보고 실행기가 지금 돌릴 노드를 정한다. 사람의 입력을 기다리는 중(HITL)이면 None"""
    if room.get("failed"):
        return None
    stage = room["stages"][cur_key(room)]
    if stage["error"]:
        return None
    if not stage["questions"]:
        return "planner"
    phase = stage["phase"]
    if phase == "research":
        status = stage["research"]["status"]
        return "research" if status == "run" else "verify" if status == "verify" else "supervisor"
    if phase == "debate":
        if stage["reverify"]:
            return "verify"
        debate = stage["debate"]
        return "speak" if debate["queue"] else "personal_agent" if debate["turns"] else "supervisor"
    if phase == "judge":
        if stage["reverify"]:
            return "verify"
        return "find_compromise" if (stage["compromise"] or {}).get("status") == "pending" else "judge"
    if phase in ("reflect", "advance"):
        return phase
    return None  # collect(HITL ①) · review(HITL ②) · done


def holding(room):
    """사용자가 끼어들 말을 쓰는 동안은 대화를 멈춰 둔다"""
    hold = room.get("hold")
    if not hold or room["stages"][cur_key(room)]["phase"] not in ("debate", "judge"):
        return 0
    return hold["until"]


def wakeup(room):
    if step_of(room) is None:
        return None
    return max(room["next_at"], room["lease"]["until"] if room["lease"] else 0, holding(room))


class Store:
    def __init__(self, location, *, room_limit=200, room_days=7, lease_seconds=420):
        self.postgres = location.startswith(("postgresql://", "postgres://"))
        if "://" in location and not self.postgres:
            raise RuntimeError("DATABASE_URL에는 PostgreSQL 연결 주소를 설정해 주세요.")
        self.location = location
        self.room_limit, self.room_days, self.lease_seconds = room_limit, room_days, lease_seconds
        if not self.postgres:
            Path(location).parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            if not self.postgres:
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS trip_rooms (id TEXT PRIMARY KEY, payload TEXT NOT NULL, "
                       "wakeup DOUBLE PRECISION, touched DOUBLE PRECISION NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS trip_due ON trip_rooms(wakeup)")
            db.commit()

    @contextmanager
    def connection(self):
        if self.postgres:
            import psycopg
            db = psycopg.connect(self.location, connect_timeout=10)
        else:
            db = sqlite3.connect(self.location, timeout=15, isolation_level=None)
            db.execute("PRAGMA synchronous=NORMAL")
        try:
            yield db
        finally:
            db.close()

    def execute(self, db, query, args=()):
        return db.execute(query.replace("?", "%s") if self.postgres else query, args)

    @contextmanager
    def transaction(self):
        with self.connection() as db:
            try:
                db.execute("BEGIN" if self.postgres else "BEGIN IMMEDIATE")
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise

    def load(self, db, room_id, *, lock=False):
        suffix = " FOR UPDATE" if lock and self.postgres else ""
        row = self.execute(db, "SELECT payload FROM trip_rooms WHERE id=?" + suffix,
                           (str(room_id or "").upper(),)).fetchone()
        if not row:
            raise Problem("방을 찾을 수 없어요. 링크를 다시 확인해 주세요. 오래 쓰지 않은 방은 지워져요.", 404, "no_room")
        return json.loads(row[0])

    def read(self, room_id):
        with self.connection() as db:
            return self.load(db, room_id)

    def update(self, room_id, change):
        with self.transaction() as db:
            room = self.load(db, room_id, lock=True)
            result = change(room)
            room["stamp"] += 1
            self.execute(db, "UPDATE trip_rooms SET payload=?, wakeup=?, touched=? WHERE id=?",
                         (json.dumps(room, ensure_ascii=False), wakeup(room), time.time(), room["id"]))
            return result

    def create(self, data, *, priced=False):
        """priced: 숙박 요금을 조회하는 서버인가. 그러면 여행 날짜가 있어야 한다"""
        title = str(data.get("title") or "").strip()[:24]
        if not title:
            raise Problem("여행 이름을 입력해 주세요.", code="bad_title")
        when = parse_trip(data.get("trip"))
        if priced and not when:
            raise Problem("여행 날짜를 골라 주세요. 숙박 요금을 그 날짜로 조회해요.", code="bad_trip")
        # 음식점은 몇 곳을 정할지 방장이 고른다. 심판은 그보다 2곳 많은 후보를 낸다
        food_count = number(data["foodCount"]) if data.get("foodCount") is not None else 1
        if type(food_count) is not int or not 1 <= food_count <= MAX_FOOD_PICKS:
            raise Problem(f"음식점은 1곳부터 {MAX_FOOD_PICKS}곳까지 정할 수 있어요.", code="bad_food_count")
        host_key, now = token(), time.time()
        room = {
            "title": title, "deadline": str(data["deadline"])[:40] if data.get("deadline") else None,
            "origin": str(data.get("origin") or "").strip()[:20] or "서울",
            "trip": when, "foodCount": food_count, "hostHash": digest(host_key), "hostId": None, "closed": False,
            "parts": [], "stageIdx": 0, "stages": {"dest": new_stage("dest")}, "results": {}, "picked": {},
            "cands": {}, "areas": {}, "stayPriced": False, "createdAt": now,
            "reflections": [], "failed": None, "hold": None,
            "stamp": 0, "revision": 0, "next_at": 0, "lease": None,
        }
        with self.transaction() as db:
            self.execute(db, "DELETE FROM trip_rooms WHERE touched<?", (now - self.room_days * 86400,))
            if db.execute("SELECT count(*) FROM trip_rooms").fetchone()[0] >= self.room_limit:
                raise Problem("지금은 방을 더 만들 수 없어요. 잠시 뒤에 다시 시도해 주세요.", 429, "room_limit")
            while True:
                room["id"] = "".join(secrets.choice(ROOM_LETTERS) for _ in range(4))
                if not self.execute(db, "SELECT 1 FROM trip_rooms WHERE id=?", (room["id"],)).fetchone():
                    break
            self.execute(db, "INSERT INTO trip_rooms(id,payload,wakeup,touched) VALUES(?,?,?,?)",
                         (room["id"], json.dumps(room, ensure_ascii=False), wakeup(room), now))
        return {"id": room["id"], "hostKey": host_key}

    def join(self, room_id, data):
        """이름과 비밀번호로 입장한다. 같은 이름으로 다시 들어오면 비밀번호를 확인하고 같은 참여자로 돌아온다"""
        name = str(data.get("name") or "").strip()[:12]
        password = data.get("password") if isinstance(data.get("password"), str) else str(data.get("password") or "")
        if not name:
            raise Problem("이름 또는 별명을 입력해 주세요.", code="bad_name")
        if not re.fullmatch(r"[0-9]{4}", password):
            raise Problem("비밀번호는 숫자 4자리로 입력해 주세요.", code="bad_password")

        def named(room):
            return next((part for part in room["parts"] if part["name"] == name), None)

        # 비밀번호 해시는 오래 걸리므로 트랜잭션 밖에서 계산한다
        salt = (named(self.read(room_id)) or {}).get("salt") or token()
        hashed, session = password_hash(salt, password), token()

        def enter(room):
            old = named(room)
            if old:
                given = hashed if old["salt"] == salt else password_hash(old["salt"], password)
                if not secrets.compare_digest(given, old["hash"]):
                    raise Problem("비밀번호가 맞지 않아요.", 403, "wrong_password")
                old["sessions"] = [*old["sessions"], digest(session)][-MAX_SESSIONS:]
                return old["id"]
            if room["closed"]:
                raise Problem("입장이 마감된 방이에요.", 403, "closed")
            host_key = data.get("hostKey")
            part = {
                "id": f'p{len(room["parts"]) + 1}', "name": name, "salt": salt, "hash": hashed,
                "sessions": [digest(session)],
                "isHost": bool(not room["hostId"] and isinstance(host_key, str)
                               and secrets.compare_digest(digest(host_key), room["hostHash"])),
                "persona": {"intensity": 5, "tone": 5, "style": "", "set": False},
                "st": {key: new_part_stage() for key in STAGES},
            }
            if part["isHost"]:
                room["hostId"] = part["id"]
            room["parts"].append(part)
            return part["id"]

        return {"id": self.update(room_id, enter), "token": session}

    # ---------- 실행기 ----------

    def due(self):
        with self.connection() as db:
            return [row[0] for row in self.execute(
                db, "SELECT id FROM trip_rooms WHERE wakeup<=? ORDER BY wakeup LIMIT 12", (time.time(),))]

    def soonest(self):
        """아직 때가 되지 않은 방 중 가장 이른 실행 시각. 없으면 None"""
        with self.connection() as db:
            return self.execute(db, "SELECT min(wakeup) FROM trip_rooms WHERE wakeup>?", (time.time(),)).fetchone()[0]

    def claim(self, room_id, expected=None):
        def acquire(room):
            now, step = time.time(), step_of(room)
            due_at = wakeup(room)
            if due_at is None or due_at > now or (expected is not None and step != expected):
                return None
            room["lease"] = {"id": secrets.token_hex(16), "until": now + self.lease_seconds,
                             "revision": room["revision"], "step": step}
            return copy.deepcopy(room)
        return self.update(room_id, acquire)

    def complete(self, snapshot, apply):
        def commit(room):
            lease = room["lease"]
            if lease != snapshot["lease"] or not lease or lease["until"] <= time.time():
                return False  # 임대가 만료되어 다른 실행이 이어받았다
            room["lease"], room["next_at"] = None, 0
            if room["revision"] != snapshot["revision"] or step_of(room) != lease["step"]:
                return False  # 그 사이 사람의 입력으로 할 일이 바뀌었다: 결과는 버리고 임대만 놓는다
            apply(room)
            room["revision"] += 1
            return True
        return self.update(snapshot["id"], commit)
