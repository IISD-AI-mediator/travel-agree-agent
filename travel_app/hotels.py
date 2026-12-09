"""숙박 요금 — SerpApi의 Google Hotels API

Google 호텔에서 여행 날짜로 조회해 1박 최저가를 가져온다.
지도 검색으로 찾은 숙소와 이름 · 좌표가 일치하면 요금을 붙인다.
문서: https://serpapi.com/google-hotels-api
"""

import json
import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from .domain import half_up, is_number, number, tidy
from .geo import maps_search

log = logging.getLogger(__name__)

URL_SEARCH = "https://serpapi.com/search"
TTL = 60 * 60  # 같은 조회를 되풀이하지 않는다 (서버 메모리, 1시간)

# Google 호텔의 시설 이름은 hl=ko로 요청해도 영어로 내려온다(실제 호출로 확인). 자주 나오는 것만 우리말로 옮기고, 모르는 것은 그대로 둔다
AMENITY = {
    "wi-fi": "와이파이", "parking": "주차", "breakfast": "조식", "pool": "수영장", "pools": "수영장",
    "outdoor pool": "야외 수영장", "indoor pool": "실내 수영장", "hot tub": "온수 욕조", "air conditioning": "에어컨",
    "restaurant": "레스토랑", "bar": "바", "fitness center": "피트니스", "spa": "스파", "beach access": "해변 인접",
    "kid-friendly": "아이 동반 적합", "child-friendly": "아이 동반 적합", "pet-friendly": "반려동물 동반",
    "pets allowed": "반려동물 동반", "kitchen": "주방", "kitchen in some rooms": "일부 객실 주방",
    "smoke-free property": "전 객실 금연", "room service": "룸서비스", "airport shuttle": "공항 셔틀",
    "full-service laundry": "세탁 서비스", "laundry": "세탁", "washer": "세탁기", "accessible": "휠체어 이용 가능",
    "business center": "비즈니스 센터", "golf": "골프", "ev charger": "전기차 충전", "elevator": "엘리베이터",
    "balcony": "발코니", "heating": "난방", "outdoor grill": "바비큐 그릴", "patio": "테라스", "fireplace": "벽난로",
    "microwave": "전자레인지", "cable tv": "TV", "tv": "TV", "crib": "아기 침대", "ironing board": "다리미",
    "oven stove": "조리대", "dishwasher": "식기세척기", "sauna": "사우나", "private bathroom": "전용 욕실",
    "shared bathroom": "공용 욕실",
    # 해외 숙소에서 자주 나오는 것. Public bath는 대욕장이지 온천이라는 뜻은 아니다
    "public bath": "대욕장", "hot spring": "온천", "transfer": "픽업 서비스", "private beach": "전용 해변",
    "casino": "카지노", "water park": "워터파크", "all-inclusive available": "올인클루시브 가능",
    "breakfast buffet": "조식 뷔페", "garden": "정원", "ocean view": "오션뷰", "terrace": "테라스",
}
RIDE = {"public transport": "대중교통", "taxi": "택시", "walking": "도보", "driving": "차"}
KIND = {"hotel": "호텔", "vacation rental": "숙소 (독채 · 렌털)"}


class HotelsError(Exception):
    pass


def amenity_ko(text):
    original = str(text).strip()
    name = re.sub(r"\s*\(\$\)\s*$", "", original)
    paid = name != original
    stripped = re.sub(r"^free\s+", "", name, flags=re.I)
    free = stripped != name
    korean = AMENITY.get(stripped.lower())
    if not korean:
        return original
    return f'{"무료 " if free else ""}{korean}{" (유료)" if paid else ""}'


def add_days(day, n):
    """'YYYY-MM-DD' + n일"""
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


def _positive(value):
    return tidy(value) if is_number(value) and value > 0 else None


def _unique(items, limit):
    return list(dict.fromkeys(items))[:limit]


def _extra_info(prop):
    """평점 외에 조건 검증에 쓸 수 있는 정보: 위치 평점, 리뷰를 주제별로 센 것, 주변 명소까지의 이동 시간, 체크인 시간, 없는 시설"""
    breakdown = prop.get("reviews_breakdown") if isinstance(prop.get("reviews_breakdown"), list) else []
    topics = [{"name": str(t["name"]), "total": number(t.get("total_mentioned")),
               "pos": number(t.get("positive")) or 0, "neg": number(t.get("negative")) or 0}
              for t in breakdown
              if isinstance(t, dict) and t.get("name") and (number(t.get("total_mentioned")) or 0) >= 5][:8]
    nearby = []
    places = prop.get("nearby_places") if isinstance(prop.get("nearby_places"), list) else []
    for place in [p for p in places if isinstance(p, dict) and p.get("name")][:4]:
        rides = place.get("transportations")
        ride = rides[0] if isinstance(rides, list) and rides and isinstance(rides[0], dict) else None
        if ride and ride.get("duration"):
            how = RIDE.get(str(ride.get("type") or "").lower()) or ride.get("type") or "이동"
            nearby.append(f'{place["name"]} ({how} {ride["duration"]})')
        else:
            nearby.append(str(place["name"]))
    rating = prop.get("location_rating")
    excluded = prop.get("excluded_amenities")
    info = {
        "locationRating": half_up(rating * 10) / 10 if is_number(rating) and rating > 0 else None,
        "topics": topics, "nearby": nearby,
        "checkIn": prop["check_in_time"] if isinstance(prop.get("check_in_time"), str) else "",
        "checkOut": prop["check_out_time"] if isinstance(prop.get("check_out_time"), str) else "",
        "missing": _unique(map(amenity_ko, excluded), 10) if isinstance(excluded, list) else [],
    }
    return info if info["locationRating"] or topics or nearby or info["checkIn"] or info["missing"] else None


def _lowest(value):
    return _positive(value.get("extracted_lowest")) if isinstance(value, dict) else None


def _image(prop):
    """Google 호텔이 주는 숙소 사진 한 장 (대화방의 장소 카드에 쓴다)"""
    for item in prop.get("images") if isinstance(prop.get("images"), list) else []:
        url = item.get("thumbnail") if isinstance(item, dict) else None
        if isinstance(url, str) and url.startswith("https://"):
            return url
    return None


def to_prop(prop):
    gps = prop.get("gps_coordinates")
    located = isinstance(gps, dict) and is_number(gps.get("latitude")) and is_number(gps.get("longitude"))
    rating, amenities = prop.get("overall_rating"), prop.get("amenities")
    return {
        "info": _extra_info(prop),
        "name": str(prop.get("name") or ""),
        "location": {"lat": gps["latitude"], "lng": gps["longitude"]} if located else None,
        "perNight": _lowest(prop.get("rate_per_night")),
        "total": _lowest(prop.get("total_rate")),
        "kind": prop.get("type") or "",
        "hotelClass": _positive(prop.get("extracted_hotel_class")),
        "amenities": _unique(map(amenity_ko, amenities), 14) if isinstance(amenities, list) else [],
        "link": prop.get("link") or "",
        "token": prop.get("property_token") or "",
        "rating": half_up(rating * 10) / 10 if is_number(rating) else None,
        "ratingCount": prop["reviews"] if is_number(prop.get("reviews")) else None,
        "description": prop["description"] if isinstance(prop.get("description"), str) else "",
        "image": _image(prop),
    }


def norm(text):
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


def _bigrams(text):
    return [text[i:i + 2] for i in range(len(text) - 1)]


def name_sim(a, b):
    """이름이 얼마나 같은지 0~1"""
    x, y = norm(a), norm(b)
    if not x or not y:
        return 0
    if x == y:
        return 1
    if len(x) >= 3 and len(y) >= 3 and (y in x or x in y):
        return 0.9
    left, right = _bigrams(x), _bigrams(y)
    if not left or not right:
        return 0
    total, hit = len(left) + len(right), 0
    for gram in left:
        if gram in right:
            right.remove(gram)
            hit += 1
    return 2 * hit / total


def _meters(a, b):
    if not a or not b:
        return None
    x = math.radians(b["lng"] - a["lng"]) * math.cos(math.radians((a["lat"] + b["lat"]) / 2))
    y = math.radians(b["lat"] - a["lat"])
    return math.sqrt(x * x + y * y) * 6371000


def _same_score(cand, prop, props):
    """같은 곳이라고 볼 수 있으면 점수(클수록 확실), 아니면 0"""
    sim = name_sim(cand["name"], prop["name"])
    d = _meters(cand.get("location"), prop["location"])
    if d is None:
        return 1 if sim == 1 else 0  # 좌표가 없으면 이름이 완전히 같을 때만
    if (d <= 150 and sim >= 0.5) or (d <= 400 and sim >= 0.9):
        return sim + 1 - d / 1000
    # 이름 표기가 다른 경우(한글/영문): 좌표가 사실상 같고, 근처에 다른 숙소가 없을 때만 같은 곳으로 본다
    if d <= 10:
        around = [_meters(cand.get("location"), other["location"]) for other in props]
        if sum(1 for gap in around if gap is not None and gap <= 60) == 1:
            return 0.5
    return 0


class Hotels:
    """fetch(params)를 주면 실제 호출 대신 그 함수가 돌려주는 응답 본문을 쓴다 (테스트용)."""

    def __init__(self, key="", *, currency="KRW", country="kr", language="ko", fetch=None, timeout=30):
        self.key, self.fetch, self.timeout = key or "", fetch, timeout
        self.currency, self.country, self.language = currency or "KRW", country or "kr", language or "ko"
        self.cache, self.guard = {}, threading.Lock()

    @property
    def ready(self):
        return bool(self.fetch or self.key)

    def status(self):
        if self.fetch:
            return "테스트용 가짜 데이터"
        return ("Google 호텔 (SerpApi)" if self.key
                else "SERPAPI_API_KEY가 없어요. 숙박 요금을 가져오지 못해 요금 조건은 “미확인”으로 남아요.")

    def request(self, params):
        if self.fetch:
            return self.fetch(params)
        if not self.key:
            raise HotelsError(self.status())
        cache_key = json.dumps(params, ensure_ascii=False, sort_keys=True)
        with self.guard:
            hit = self.cache.get(cache_key)
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
        status = 200
        try:
            with urlopen(f"{URL_SEARCH}?{urlencode({**params, 'api_key': self.key})}", timeout=self.timeout) as response:
                data = _read_json(response)
        except HTTPError as error:
            status, data = error.code, _read_json(error)
        except TimeoutError:
            raise HotelsError("숙박 요금 조회(SerpApi)의 응답이 너무 늦어요.") from None
        except (URLError, OSError, HTTPException) as error:
            slow = isinstance(getattr(error, "reason", None), TimeoutError)
            raise HotelsError("숙박 요금 조회(SerpApi)의 응답이 너무 늦어요." if slow
                              else "숙박 요금 조회(SerpApi)에 연결하지 못했어요.") from None
        message = data["error"] if isinstance(data.get("error"), str) else ""
        # 결과가 없을 때도 error 문구가 온다. 이것은 실패가 아니다
        if re.search(r"hasn't returned any results|no results", message, re.I):
            return {"properties": []}
        if status >= 400 or message:
            log.warning("[hotels] %s: %s", status, message or "HTTP 오류")
            if status == 401 or re.search(r"invalid api key", message, re.I):
                raise HotelsError("SerpApi 키가 올바르지 않아요. .env의 SERPAPI_API_KEY를 확인해 주세요.")
            if status == 429 or re.search(r"run out of searches", message, re.I):
                raise HotelsError("SerpApi 사용 한도에 걸렸어요. 한도가 풀린 뒤에 다시 시도해 주세요.")
            raise HotelsError(f'숙박 요금 조회 오류 ({status}): {message or "응답을 읽지 못했어요."}')
        with self.guard:
            self.cache[cache_key] = (time.time(), data)
        return data

    def price_of(self, prop, trip):
        nights = trip["nights"]
        per_night = prop["perNight"] if prop["perNight"] is not None else (
            half_up(prop["total"] / nights) if prop["total"] else None)
        if per_night is None:
            return None
        return {"perNight": per_night, "total": prop["total"] if prop["total"] is not None else per_night * nights,
                "nights": nights, "adults": trip["adults"], "checkIn": trip["checkIn"],
                "checkOut": add_days(trip["checkIn"], nights), "currency": self.currency}

    @staticmethod
    def prop_to_cand(prop, stay_price):
        """Google 호텔에만 있는 숙소를 후보로 만든다."""
        # Google 호텔은 펜션 · 모텔 · 게스트하우스도 모두 hotel로 내려 준다. 등급이 있을 때만 호텔이라고 적는다
        kind = (KIND[prop["kind"]] if prop["kind"] == "vacation rental"
                else f'{prop["hotelClass"]}성급 호텔' if prop["hotelClass"] else "숙소")
        return {
            "id": f'gh:{prop["token"] or norm(prop["name"])}', "stage": "stay", "source": "hotels",
            "name": prop["name"], "address": "", "location": prop["location"], "type": kind, "types": [],
            "rating": prop["rating"], "ratingCount": prop["ratingCount"], "priceLevel": None, "priceRange": None,
            "summary": prop["description"], "website": prop["link"], "mapsUri": maps_search(prop["name"]),
            "amenities": [], "reviews": [], "hours": [],
            "hotelAmenities": prop["amenities"], "hotelClass": prop["hotelClass"], "hotelInfo": prop["info"],
            "stayPrice": stay_price, "image": prop["image"],
        }

    def search_hotels(self, query, check_in, nights=1, adults=2):
        """Google 호텔에서 검색어 하나를 조회한다.

        반환 [{name, location, perNight, total, kind, hotelClass, amenities, link}] — 요금은 객실 1개의 1박 최저가
        """
        data = self.request({
            "engine": "google_hotels", "q": query, "check_in_date": check_in, "check_out_date": add_days(check_in, nights),
            "adults": str(adults), "currency": self.currency, "gl": self.country, "hl": self.language})
        data = data if isinstance(data, dict) else {}
        # 검색어가 숙소 한 곳과 딱 맞으면 목록 없이 그 숙소의 상세가 바로 온다
        found = (data["properties"] if isinstance(data.get("properties"), list)
                 else [data] if data.get("name") and data.get("rate_per_night") else [])
        return [prop for prop in (to_prop(item) for item in found if isinstance(item, dict)) if prop["name"]]

    def search_all(self, queries, check_in, nights, adults):
        queries = list(queries)
        if not queries:
            return []
        with ThreadPoolExecutor(max_workers=min(4, len(queries))) as pool:
            return list(pool.map(lambda query: self.search_hotels(query, check_in, nights, adults), queries))

    def search_stays(self, queries, check_in, nights, adults):
        """Google 호텔 응답에서 날짜별 요금이 있는 숙소를 후보로 만든다.

        검색어마다 조회해 합치고, 여러 검색어에 걸린 곳 · 검색 순위가 높은 곳 · 평점이 좋은 곳을 앞에 둔다.
        후보 목록에는 stayPrice가 포함된다.
        """
        trip = {"checkIn": check_in, "nights": nights, "adults": adults}
        seen = {}
        for found in self.search_all(queries, check_in, nights, adults):
            for order, prop in enumerate(found):
                key = prop["token"] or norm(prop["name"])
                if key in seen:
                    seen[key]["hits"] += 1
                    seen[key]["order"] = min(seen[key]["order"], order)
                else:
                    seen[key] = {"prop": prop, "order": order, "hits": 1}

        # 시설 목록이 있는 숙소를 조금 앞세운다. 정보가 거의 없는 숙소는 조건을 확인할 수 없어 "미확인"만 늘린다
        def score(x):
            prop = x["prop"]
            rated = (prop["rating"] or 0) if (prop["ratingCount"] or 0) >= 20 else 0
            return x["hits"] * 3 - x["order"] * 0.25 + rated + (1.5 if len(prop["amenities"]) >= 4 else 0)

        ranked = sorted((x for x in seen.values() if x["prop"]["location"]), key=score, reverse=True)
        priced = [(x["prop"], self.price_of(x["prop"], trip)) for x in ranked]
        return [self.prop_to_cand(prop, price) for prop, price in priced if price]

    def attach_prices(self, cands, queries, check_in, nights, adults):
        """후보(cands)에 숙박 요금을 붙인다. 후보에 stayPrice와 hotelAmenities를 써 넣는다.

        반환 {priced: 요금을 붙인 후보 수, extra: Google 호텔에만 있고 요금이 확인된 숙소(후보 모양, 검색 순위 순)}
        """
        trip = {"checkIn": check_in, "nights": nights, "adults": adults}
        props = []
        for prop in (p for found in self.search_all(queries, check_in, nights, adults) for p in found):
            if not any(o["name"] == prop["name"] and _meters(o["location"], prop["location"]) == 0 for o in props):
                props.append(prop)

        pairs = []
        for c, cand in enumerate(cands):
            for p, prop in enumerate(props):
                score = _same_score(cand, prop, props)
                if score > 0:
                    pairs.append((score, c, p))
        used_cands, used_props, count = set(), set(), 0
        for _, c, p in sorted(pairs, key=lambda pair: pair[0], reverse=True):
            if c in used_cands or p in used_props:
                continue
            used_cands.add(c)
            used_props.add(p)
            cand, prop = cands[c], props[p]
            if prop["amenities"]:
                cand["hotelAmenities"] = prop["amenities"]
            if prop["hotelClass"]:
                cand["hotelClass"] = prop["hotelClass"]
            if prop["info"]:
                cand["hotelInfo"] = prop["info"]
            if prop["image"]:
                cand["image"] = prop["image"]
            price = self.price_of(prop, trip)
            if not price:
                continue  # 그 날짜에 요금이 안 나온 곳 (만실 등)
            cand["stayPrice"] = price
            count += 1
        extra = [(prop, self.price_of(prop, trip)) for p, prop in enumerate(props) if p not in used_props and prop["location"]]
        return {"priced": count, "extra": [self.prop_to_cand(prop, price) for prop, price in extra if price]}


def _read_json(response):
    try:
        data = json.load(response)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
