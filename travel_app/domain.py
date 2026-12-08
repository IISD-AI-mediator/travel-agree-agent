"""Stage names, the condition format, and Korean text helpers shared by every module.

조건(cond) = {id, pid, stage, label, vkey, type: 'limit'|'want'|'avoid',
              limit: {name, value, unit, dir}|None, level: 'must'|'flex'|None}
- 조건의 내용은 대리인 Agent(AI)가 대화에서 뽑는다. 정해진 질문 은행은 없다.
- 숫자 한도(limit)가 있는 조건은 이름을 서버가 조합한다. 그래야 한도를 풀었을 때 이름을 다시 만들 수 있다.
"""

import math
from datetime import date, timedelta

STAGES = ("dest", "stay", "food")
STAGE_LABEL = {"dest": "여행지", "stay": "숙소", "food": "음식점"}


class Problem(Exception):
    """A request the server understood and refused. Sent as {"error": code, "message": message}."""

    def __init__(self, message, status=400, code="bad_request"):
        super().__init__(message)
        self.status, self.code = status, code


def tidy(value):
    """Keep whole numbers as int so that 2.0 hours is shown and sent as 2."""
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return value


def number(value):
    """Read a JSON value as a finite number. None when it is not one."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return tidy(value) if math.isfinite(value) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        try:
            parsed = float(text)
        except ValueError:
            return None
        return tidy(parsed) if math.isfinite(parsed) else None
    return None


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def half_up(value):
    """Round halves upward. Python's round() sends 2.5 to 2."""
    return math.floor(value + 0.5)


def plain_number(value):
    """A number as people write it: 2, 2.5."""
    return str(tidy(value))


def grouped(value):
    """A number with thousands separators: 95,000."""
    value = tidy(value)
    if isinstance(value, int):
        return f"{value:,}"
    return f"{value:,.3f}".rstrip("0").rstrip(".")


def fmt_won(n):
    if n >= 10000 and n % 10000 == 0:
        return f"{plain_number(n / 10000)}만 원"
    if n >= 10000 and n % 1000 == 0:
        return f"{math.floor(n / 10000)}만 {plain_number((n % 10000) / 1000)}천 원"
    if n < 10000 and n % 1000 == 0:
        return f"{plain_number(n / 1000)}천 원"
    return f"{grouped(half_up(n))}원"


def fmt_hours(h):
    if float(h).is_integer():
        return f"{plain_number(h)}시간"
    if h % 1 == 0.5:
        return f"{math.floor(h)}시간 30분"
    return f"{plain_number(h)}시간"


def fmt_value(value, unit):
    if unit == "원":
        return fmt_won(value)
    if unit == "시간":
        return fmt_hours(value)
    return f"{grouped(value)}{unit or ''}"


def limit_tail(limit):
    if limit["dir"] == "min":
        return "초과" if limit.get("strict") else "이상"
    if limit.get("strict"):
        return "미만"
    return "이내" if limit["unit"] in ("시간", "분", "km") else "이하"


def limit_label(limit):
    """숫자 조건의 이름. 예: {name:'1박 요금', value:100000, unit:'원', dir:'max'} → '1박 요금 10만 원 이하'"""
    return f'{limit["name"]} {fmt_value(limit["value"], limit["unit"])} {limit_tail(limit)}'


def _step(value):
    return 1000 if value < 50000 else 5000 if value < 200000 else 10000


def nice_ceil(value, unit):
    """한도를 풀 때 쓸 깔끔한 값: value 이상이면서 읽기 좋은 수"""
    if unit == "원":
        step = _step(value)
        return math.ceil(value / step) * step
    if unit == "시간":
        return tidy(math.ceil(value * 2) / 2)
    return math.ceil(value)


def nice_floor(value, unit):
    if unit == "원":
        step = _step(value)
        return math.floor(value / step) * step
    if unit == "시간":
        return tidy(math.floor(value * 2) / 2)
    return math.floor(value)


def josa(word, pair):
    """조사 붙이기. josa('강릉', '은/는') → '강릉은'"""
    with_batchim, without = pair.split("/")
    word = str(word)
    last = next((ch for ch in reversed(word) if "가" <= ch <= "힣" or ch in "0123456789"), None)
    if last is None:
        return word + without
    if last in "0123456789":
        batchim, rieul = last in "013678", last in "178"
    else:
        jong = (ord(last) - 0xAC00) % 28
        batchim, rieul = jong != 0, jong == 8
    if pair == "으로/로":
        return word + ("으로" if batchim and not rieul else "로")
    return word + (with_batchim if batchim else without)


def fmt_day(day):
    """'YYYY-MM-DD' → '12월 5일'"""
    return f"{int(day[5:7])}월 {int(day[8:10])}일"


def trip_text(trip):
    """여행 날짜 {checkIn, nights} → '12월 5일 – 12월 6일 · 1박 2일' (가는 날 – 마지막 날)"""
    if not trip:
        return None
    nights = trip["nights"]
    last = (date.fromisoformat(trip["checkIn"]) + timedelta(days=nights)).isoformat()
    return f'{fmt_day(trip["checkIn"])} – {fmt_day(last)} · {nights}박 {nights + 1}일'
