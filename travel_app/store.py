"""One short transaction per room update. SQLite and PostgreSQL persist the same room state.

01 방 만들기 → 02 초대·입장 → (03 의견 입력 → 04 내 조건 확인 → 05 후보 탐색·검증·조율 → 06 결과) × 여행지·숙소·음식점
말하고 듣는 일과 판정은 AI Agent가, 장소 데이터는 장소 API가, 필수조건과 허용 후보 검증은 코드가 맡는다.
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
from .domain import STAGES, Problem, half_up, limit_label, number
from .hotels import add_days
from .notices import notice

MAX_ROUNDS = 3     # 일반 모드 조율 횟수
MAX_BEATS = 40     # 파이터 모드 안전장치
MAX_DISCUSSION_ROUNDS = 6  # 판사가 추가 대화를 요청할 수 있는 횟수
PICK_SIZE = 5      # 일반 모드에서 보여 주는 추천 후보 수
FIGHT_PICK_SIZE = 3
DEST_COUNT = 8     # 여행지 후보 수
PLACE_COUNT = 10   # 숙소 · 음식점 후보 수
STAY_POOL = 24     # 숙박 요금을 조회할 때 먼저 모으는 숙소 수 (요금이 확인된 곳을 앞세워 PLACE_COUNT곳으로 줄인다)
REGION_KM = 12     # 주소로 여행지 안인지 알 수 없는 숙소는 중심에서 이 거리 안일 때만 받는다
MAX_ADULTS = 4     # 숙박 요금을 조회하는 기준 인원의 상한 (객실 1개 기준)
MAX_SESSIONS = 8   # 한 참여자가 다시 입장해 받을 수 있는 접속 수

ROOM_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def token():
    return secrets.token_urlsafe(18)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(salt, password):
    return hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1, dklen=32).hex()


def new_stage(key):
    return {
        "key": key, "phase": "collect",  # collect → search → coord|fight → pick → (relax|tie|nomatch) → done
        "questions": None,               # 질문 설계 Agent가 만든 질문지
        "pool": [],                      # 후보 탐색 Agent가 장소 API에서 가져온 후보
        "matrix": {},                    # 필수조건 검증 결과: 후보 id → {조건 vkey → {status, value, basis}}
        "search": None, "error": None,
        "coord": None, "fight": None, "pick": None, "relax": None, "tie": None, "nomatch": None,
        "ranking": None, "result": None, "judge": None, "judgePending": False,
    }


def new_part_stage():
    return {"method": None, "answers": {}, "chat": [], "chatDone": False, "conds": [], "seq": 0, "drafted": False,
            "submitted": False, "picks": None, "ack": False, "intervened": False, "priv": []}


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


def stage_mode(room, sk):
    return "fighter" if room["stages"][sk].get("autoFight") else room["mode"]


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


def conds_of(room, sk):
    return [cond for part in room["parts"] for cond in part["st"][sk]["conds"] if cond["level"]]


def musts_of(part_stage):
    return [cond for cond in part_stage["conds"] if cond["level"] == "must"]


def clean_style(value):
    """글로 직접 정한 말투: 한 줄, 30자까지"""
    return " ".join(str(value if value is not None else "").split())[:30]


def clamp(value):
    return max(0, min(10, half_up(value)))


def say(room, sk, move):
    fight = room["stages"][sk]["fight"]
    if not fight:
        return
    fight["seq"] += 1
    fight["msgs"].append({
        "id": fight["seq"], "who": move["who"],
        "kind": move.get("kind") or ("coord" if move["who"] == "coord" else "agent"),
        "text": move["text"] if move.get("text") is not None else notice(move),
        **({"explanation": move["explanation"]} if move.get("kind") == "judge" and move.get("explanation") else {})})
    if move["who"] != "coord":
        fight["spoke"][move["who"]] = fight["spoke"].get(move["who"], 0) + 1


def announce_search(room, sk):
    """탐색 · 검증을 시작한다고(다시 시도할 때는 다시) 알린다."""
    stage = room["stages"][sk]
    if stage["pool"]:
        stage["search"] = {"step": "verify"}
        say(room, sk, {"who": "coord", "type": "verifying", "n": len(stage["pool"])})
    else:
        stage["search"] = {"step": "find"}
        say(room, sk, {"who": "coord", "type": "searching", "stage": sk})


def begin_fight(room, sk):
    """조건 충돌 시 해당 단계에서만 대리인 토론을 시작한다."""
    stage = room["stages"][sk]
    if stage["fight"] is None:
        stage["fight"] = {**decisions.new_fight(), "seq": 0, "prefix": [], "draft": None}
    stage["phase"] = "fight"
    stage["judge"], stage["judgePending"] = None, False
    stage["fight"]["alive"] = [cand["id"] for cand in stage["pool"]]
    stage["fight"]["out"] = {}
    if room["mode"] != "fighter" and not stage.get("autoFight"):
        stage["autoFight"] = True
        say(room, sk, {"who": "coord",
                       "text": "조건이 부딪혀 이 단계는 파이터 모드로 전환해요. 대리인들이 타협안을 논의합니다."})
    room["next_at"] = 0


def maybe_start(room):
    """모드 결정 뒤, 전원이 조건을 보냈으면 후보 탐색으로 넘어간다. 같은 트랜잭션에서 첫 실행 단계가 정해진다"""
    sk = cur_key(room)
    stage = room["stages"][sk]
    if stage["phase"] != "collect" or not room["closed"]:
        return
    if not all(part["st"][sk]["submitted"] for part in room["parts"]):
        return
    if room["mode"] == "fighter" and not all(part["persona"]["set"] for part in room["parts"]):
        return
    stage["phase"] = "search"
    if room["mode"] == "fighter":
        stage["fight"] = {**decisions.new_fight(), "seq": 0, "prefix": [], "draft": None}
    else:
        stage["coord"] = {"round": 0, "status": "search", "open": False, "asks": {}, "declined": []}
    announce_search(room, sk)
    room["next_at"] = 0


def loosen(room, sk, cond, value):
    """숫자 한도를 푼다. 값을 아는 후보는 바로 다시 판정되고, 값 없이 위반으로 판정됐던 칸은 미확인이 된다"""
    key = f'{cond["vkey"]}#{cond["id"]}'  # 같은 조건을 낸 다른 사람의 판정은 건드리지 않는다
    for row in room["stages"][sk]["matrix"].values():
        cell = row.get(cond["vkey"])
        if not cell:
            continue
        row[key] = ({"status": "unknown", "value": None, "basis": "한도가 바뀌어 다시 확인이 필요해요"}
                    if cell["value"] is None and cell["status"] == "violate" else dict(cell))
    cond["vkey"] = key
    cond["limit"] = {**cond["limit"], "value": value}
    cond["label"] = limit_label(cond["limit"])


def start_tie(room, sk, ids, score):
    """동률 (3.1)"""
    stage = room["stages"][sk]
    stage["phase"] = "tie"
    stage["tie"] = {"cands": ids, "votes": {}, "method": None, "score": score}


def refight(room, sk, head):
    """조건이나 설정이 바뀌었을 때: 계획해 둔 발언을 버리고 후보를 다시 확인한다. head는 다음 장면 맨 앞에 넣을 수"""
    # 입력 뒤에도 노드 이름이 같을 수 있다. 이미 계산 중이던 장면/판결은 버리도록 버전을 올린다.
    room["revision"] += 1
    stage = room["stages"][sk]
    stage["judge"], stage["judgePending"] = None, False
    if (stage.get("compromiseSearch") or {}).get("status") == "pending":
        stage["compromiseSearch"] = None
    fight = stage["fight"]
    fight["epoch"] += 1
    fight["queue"], fight["draft"] = [], None
    alive = set(fight["alive"])
    fight["alive"] = [cand["id"] for cand in stage["pool"]]
    fight["out"] = {}
    revived = [ident for ident in fight["alive"] if ident not in alive]
    if fight["phase"] != "open":
        fight["phase"] = "must"
    fight["rechecked"] = True
    fight["beats"] = 0
    fight["nextTurns"], fight["discussionRounds"] = [], 0

    def names(ids):
        return [room["cands"][ident]["name"] for ident in ids]

    # 앞선 개입의 안내가 아직 대화방에 나가지 않았으면 함께 내보낸다 (두 사람이 연달아 개입한 경우)
    waiting = [move for move in fight["prefix"] if move["type"] != "recheck"]
    fight["prefix"] = [*waiting, *head,
                       {"who": "coord", "type": "recheck", "revived": names(revived), "names": names(fight["alive"])}]
    room["next_at"] = 0


def finish(room, sk, cand_id, how, score):
    """단계 마무리: 결과를 저장하고 다음 단계를 연다. 다음 질문지는 정해진 곳에 맞춰 만든다."""
    stage = room["stages"][sk]
    stage["phase"] = "done"
    cand = room["cands"][cand_id]
    conds = conds_of(room, sk)
    stage["result"] = {
        "candId": cand_id, "how": how, "score": score or None, "ranking": stage["ranking"],
        "judge": stage.get("judge"),
        "tied": stage["tie"]["cands"] if stage["tie"] else None,
        # 꼭 지켜요 조건 중 데이터로 확인하지 못한 것: 직접 확인하도록 알린다
        "unknown": [{"pid": cond["pid"], "label": cond["label"]}
                    for cond in decisions.must_unknowns(stage["matrix"], cand, conds)],
    }
    room["results"][sk] = stage["result"]
    room["picked"][sk] = cand
    if sk == "dest":  # 숙소가 여행지 안인지 가릴 경계는 정해진 여행지의 것만 남긴다
        room["areas"] = {cand_id: room["areas"][cand_id]} if cand_id in room["areas"] else {}
    if room["stageIdx"] < len(STAGES) - 1:
        room["stageIdx"] += 1
        following = STAGES[room["stageIdx"]]
        room["stages"][following] = new_stage(following)
    room["next_at"] = 0


def step_of(room):
    """방 상태만 보고 실행기가 지금 할 일을 정한다. 사람의 입력을 기다리는 중이면 None"""
    stage = room["stages"][cur_key(room)]
    if stage["error"]:
        return None
    if not stage["questions"]:
        return "design_questions"
    if stage.get("judgePending"):
        if stage["phase"] == "fight" and (stage.get("compromiseSearch") or {}).get("status") == "pending":
            return "find_compromise"
        return "supervisor"
    if stage["phase"] == "search":
        if stage["pool"]:
            return "verify_conditions"
        return "fetch_places" if (stage["search"] or {}).get("plan") else "plan_search"
    if stage["phase"] == "coord":
        if stage["coord"]["status"] == "ask":
            return None
        if stage["coord"]["open"]:
            return "recommend" if (stage.get("judge") or {}).get("action") == "recommend" else "supervisor"
        return "compare"
    if stage["phase"] == "fight":
        fight = stage["fight"]
        return "speak" if fight["queue"] else "write_lines" if fight["draft"] else "plan_beat"
    return None


def wakeup(room):
    if step_of(room) is None:
        return None
    return max(room["next_at"], room["lease"]["until"] if room["lease"] else 0)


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
        host_key, now = token(), time.time()
        room = {
            "title": title, "deadline": str(data["deadline"])[:40] if data.get("deadline") else None,
            "origin": str(data.get("origin") or "").strip()[:20] or "서울",
            "trip": when, "hostHash": digest(host_key), "hostId": None, "closed": False, "mode": None,
            "parts": [], "stageIdx": 0, "stages": {"dest": new_stage("dest")}, "results": {}, "picked": {},
            "cands": {}, "areas": {}, "stayPriced": False, "createdAt": now,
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
            if type(data.get("wantFighter")) is not bool:
                raise Problem("파이터 모드를 원하는지 골라 주세요.", code="need_mode")
            host_key = data.get("hostKey")
            part = {
                "id": f'p{len(room["parts"]) + 1}', "name": name, "salt": salt, "hash": hashed,
                "sessions": [digest(session)],
                "isHost": bool(not room["hostId"] and isinstance(host_key, str)
                               and secrets.compare_digest(digest(host_key), room["hostHash"])),
                "wantFighter": data["wantFighter"],
                "persona": {"intensity": 5, "tone": 5, "style": "", "set": False}, "modeAck": False,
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
