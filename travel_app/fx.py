"""환율 — 해외 여행지에서는 Google 지도의 음식점 가격대가 현지 통화(엔, 달러 등)로 내려온다.

참여자의 예산 조건은 원화이므로, 실제 환율로 환산한 금액을 후보에 붙여 둔다. AI가 환율을 짐작하게 두지 않는다.
환율을 받지 못하면 환산 금액을 비워 두고(지어내지 않는다), 그 예산 조건은 “미확인”이 된다.
출처: ExchangeRate-API의 공개 환율(키 없음, 하루 한 번 갱신)  https://www.exchangerate-api.com/docs/free
"""

import json
import logging
import threading
import time
from datetime import datetime, timezone
from urllib.request import urlopen

from .domain import half_up, is_number

log = logging.getLogger(__name__)

TTL = 12 * 60 * 60
RETRY = 5 * 60  # 실패하면 5분 동안은 다시 묻지 않는다


class Fx:
    """fetch()를 주면 실제 호출 대신 그 함수가 돌려주는 {rates, date}를 쓴다 (테스트용)."""

    def __init__(self, home="KRW", *, fetch=None, timeout=8):
        # 참여자가 조건을 말하는 통화. 숙박 요금을 조회하는 통화와 같다
        self.home = (home or "KRW").upper()
        self.fetch, self.timeout = fetch, timeout
        self.table, self.failed_at, self.guard = None, 0, threading.Lock()

    def load(self):
        with self.guard:
            now = time.time()
            if self.table and now - self.table["at"] < TTL:
                return self.table
            if not self.fetch and now - self.failed_at < RETRY:
                return None
            try:
                if self.fetch:
                    self.table = {"at": now, **self.fetch()}
                    return self.table
                with urlopen(f"https://open.er-api.com/v6/latest/{self.home}", timeout=self.timeout) as response:
                    data = json.load(response)
                if not isinstance(data, dict) or data.get("result") != "success" or not data.get("rates"):
                    raise ValueError(data.get("error-type") if isinstance(data, dict) else "응답을 읽지 못했어요")
                updated = data.get("time_last_update_unix")
                stamp = updated if is_number(updated) and updated > 0 else now
                self.table = {"at": now, "rates": data["rates"],
                              "date": datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()}
                return self.table
            except Exception as error:
                self.failed_at = time.time()
                log.warning("[fx] 환율을 받지 못했어요: %s", error)
                return None

    def rate_of(self, currency):
        """currency 1단위가 home으로 얼마인지. 반환 {rate, date} 또는 None"""
        code = str(currency or "").upper()
        if not code or code == self.home:
            return None
        table = self.load()
        per = table["rates"].get(code) if table and isinstance(table.get("rates"), dict) else None
        return {"rate": 1 / per, "date": table["date"]} if is_number(per) and per > 0 else None

    def tidy(self, amount):
        # 환산한 금액은 어림값이므로 원화는 100원 단위로 맞춘다
        return half_up(amount / 100) * 100 if self.home in ("KRW", "JPY") else half_up(amount * 100) / 100

    def attach_home(self, cands):
        """가격대가 다른 통화인 후보에 환산 금액을 붙인다: cand['priceHome'] = {start, end, currency, from, rate, date}

        환율을 못 받았거나 모르는 통화이면 아무것도 붙이지 않는다.
        """
        count = 0
        for cand in cands:
            price = cand.get("priceRange")
            if not price or not price.get("currency") or price["currency"].upper() == self.home:
                continue
            fx = self.rate_of(price["currency"])
            if not fx:
                continue
            cand["priceHome"] = {
                "start": self.tidy(price["start"] * fx["rate"]),
                "end": self.tidy(price["end"] * fx["rate"]) if price.get("end") is not None else None,
                "currency": self.home, "from": price["currency"].upper(), "rate": fx["rate"], "date": fx["date"]}
            count += 1
        return count
