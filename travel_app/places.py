"""Google Places API (New) — 실제 장소 데이터.

숙소와 음식점을 Text Search로 가져온다. 여행지의 위치는 OpenStreetMap에 묻고(geo.py), 거기서 못 찾았을 때만 여기서 찾는다.
문서: https://developers.google.com/maps/documentation/places/web-service/text-search
"""

import json
import logging
import math
import re
import threading
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .domain import grouped, half_up, number, plain_number

log = logging.getLogger(__name__)

URL_SEARCH = "https://places.googleapis.com/v1/places:searchText"
TTL = 60 * 60  # 같은 검색을 되풀이하지 않는다 (서버 메모리, 1시간)

# 필드 마스크. 요청한 필드에 따라 과금 등급이 달라진다 (기본 정보 < 평점·가격 < 리뷰·편의 정보)
BASIC = ["id", "displayName", "formattedAddress", "location", "types", "primaryType", "primaryTypeDisplayName",
         "googleMapsUri", "businessStatus"]
RATED = [*BASIC, "rating", "userRatingCount", "priceLevel", "priceRange", "websiteUri"]
# reviews는 요청해도 내려오지 않는 키가 있다(실제 호출로 확인). 내려오면 검증 근거로 쓰고, 없으면 나머지 필드로 판정한다
RICH = [*RATED, "editorialSummary", "reviews", "parkingOptions", "accessibilityOptions", "regularOpeningHours",
        "goodForGroups", "goodForChildren", "menuForChildren", "allowsDogs", "reservable", "outdoorSeating", "restroom",
        "liveMusic", "dineIn", "takeout", "delivery", "servesBreakfast", "servesBrunch", "servesLunch", "servesDinner",
        "servesVegetarianFood", "servesBeer", "servesWine", "servesCocktails", "servesDessert", "servesCoffee"]

PRICE_LEVEL = {"PRICE_LEVEL_FREE": "무료", "PRICE_LEVEL_INEXPENSIVE": "저렴한 편", "PRICE_LEVEL_MODERATE": "보통",
               "PRICE_LEVEL_EXPENSIVE": "비싼 편", "PRICE_LEVEL_VERY_EXPENSIVE": "매우 비싼 편"}


class PlacesError(Exception):
    pass


def mask(fields):
    return ",".join(f"places.{name}" for name in fields)


def _money(value):
    if not isinstance(value, dict) or value.get("units") is None:
        return None
    amount = number(value["units"])
    return None if amount is None else {"amount": amount, "currency": value.get("currencyCode") or ""}


def _yes(value, label):
    return label if value is True else f"{label} 없음" if value is False else None


def _text(value):
    return value.get("text") or "" if isinstance(value, dict) else ""


def to_cand(place, stage):
    """장소 → 후보"""
    price = place.get("priceRange") if isinstance(place.get("priceRange"), dict) else {}
    start, end = _money(price.get("startPrice")), _money(price.get("endPrice"))
    park = place.get("parkingOptions") if isinstance(place.get("parkingOptions"), dict) else {}
    parking = "주차 가능" if any(v is True for v in park.values()) else "주차 정보상 불가" if park else None
    location = place.get("location")
    access = place.get("accessibilityOptions") if isinstance(place.get("accessibilityOptions"), dict) else {}
    drinks = [place.get(key) for key in ("servesBeer", "servesWine", "servesCocktails")]
    alcohol = ("주류 판매" if any(v is True for v in drinks)
               else "주류 판매 없음" if drinks[0] is False and drinks[1] is False else None)
    hours = place.get("regularOpeningHours") if isinstance(place.get("regularOpeningHours"), dict) else {}
    reviews = [re.sub(r"\s+", " ", _text(review.get("text")))[:280]
               for review in place.get("reviews") or [] if isinstance(review, dict)]
    return {
        "id": place.get("id"), "stage": stage,
        "name": _text(place.get("displayName")) or "(이름 없음)",
        "address": place.get("formattedAddress") or "",
        "location": {"lat": location["latitude"], "lng": location["longitude"]} if location else None,
        "type": _text(place.get("primaryTypeDisplayName")),
        "types": place.get("types") or [],
        "rating": place.get("rating"),
        "ratingCount": place.get("userRatingCount"),
        "priceLevel": PRICE_LEVEL.get(place.get("priceLevel")),
        "priceRange": {"start": start["amount"], "end": end["amount"] if end else None,
                       "currency": start["currency"]} if start else None,
        "summary": _text(place.get("editorialSummary")),
        "mapsUri": place.get("googleMapsUri") or "",
        "website": place.get("websiteUri") or "",
        # 조건 검증에 쓰는 편의 정보. Google에 값이 있는 것만 남긴다
        "amenities": [item for item in (
            parking, _yes(place.get("goodForGroups"), "단체 이용 적합"), _yes(place.get("goodForChildren"), "아이 동반 적합"),
            _yes(place.get("allowsDogs"), "반려견 동반"), _yes(place.get("servesBreakfast"), "아침 식사 제공"),
            _yes(place.get("servesVegetarianFood"), "채식 메뉴"), _yes(place.get("reservable"), "예약"),
            _yes(place.get("outdoorSeating"), "야외 좌석"), _yes(place.get("menuForChildren"), "어린이 메뉴"),
            _yes(access.get("wheelchairAccessibleEntrance"), "휠체어 출입"), _yes(place.get("restroom"), "화장실"),
            _yes(place.get("liveMusic"), "라이브 음악"), _yes(place.get("takeout"), "포장"), _yes(place.get("delivery"), "배달"),
            _yes(place.get("servesBrunch"), "브런치"), _yes(place.get("servesLunch"), "점심 영업"),
            _yes(place.get("servesDinner"), "저녁 영업"), alcohol,
            _yes(place.get("servesDessert"), "디저트"), _yes(place.get("servesCoffee"), "커피")) if item],
        "hours": hours.get("weekdayDescriptions") or [],
        # 리뷰는 조건 검증의 근거로만 쓰고 화면에 그대로 싣지 않는다 (키에 따라 Google이 리뷰를 주지 않으면 빈 목록)
        "reviews": [review for review in reviews if review][:5],
    }


def distance_km(a, b):
    if not a or not b:
        return None
    d_lat, d_lng = math.radians(b["lat"] - a["lat"]), math.radians(b["lng"] - a["lng"])
    h = (math.sin(d_lat / 2) ** 2
         + math.cos(math.radians(a["lat"])) * math.cos(math.radians(b["lat"])) * math.sin(d_lng / 2) ** 2)
    return half_up(2 * 6371 * math.asin(math.sqrt(h)))


def _is_open(place):
    return not place.get("businessStatus") or place["businessStatus"] == "OPERATIONAL"


def _tail(value):
    return "" if value is None else plain_number(value)


def for_ai(cand):
    """AI에게 넘길 후보 요약. 화면에 싣지 않는 리뷰도 여기에는 들어간다"""
    out = {"이름": cand["name"]}
    if cand.get("address"):
        out["주소"] = cand["address"]
    if cand.get("type"):
        out["유형"] = cand["type"]
    if cand.get("rating") is not None:
        out["평점"] = f'{plain_number(cand["rating"])} (리뷰 {cand.get("ratingCount") or 0}개)'
    price = cand.get("priceRange")
    if price:
        out["가격대"] = f'{plain_number(price["start"])}~{_tail(price["end"])} {price["currency"]}'
        # 현지 통화 가격대를 실제 환율로 환산한 값 (fx.py). 환율을 못 받았으면 없다
        home = cand.get("priceHome")
        if home:
            unit = "원" if home["currency"] == "KRW" else home["currency"]
            out["가격대_환산"] = f'약 {plain_number(home["start"])}~{_tail(home["end"])} {unit} ({home["date"]} 환율로 환산)'
    elif cand.get("priceLevel"):
        out["가격수준"] = cand["priceLevel"]
    if cand.get("summary"):
        out["소개"] = cand["summary"]
    if cand.get("amenities"):
        out["편의정보"] = cand["amenities"]
    if cand.get("hours"):
        out["영업시간"] = cand["hours"]
    # 숙박 요금 · 등급 · 시설은 Google 호텔에서 여행 날짜로 조회한 값이다 (hotels.py)
    stay = cand.get("stayPrice")
    if stay:
        unit = "원" if stay["currency"] == "KRW" else f' {stay["currency"]}'
        out["1박_요금"] = (f'{grouped(stay["perNight"])}{unit} (객실 1개 · 성인 {stay["adults"]}명 · '
                         f'{stay["checkIn"]} 체크인 {stay["nights"]}박 기준 최저가, 출처 Google 호텔)')
    if cand.get("hotelClass"):
        out["호텔등급"] = f'{plain_number(cand["hotelClass"])}성급'
    if cand.get("hotelAmenities"):
        out["숙소시설"] = cand["hotelAmenities"]
    info = cand.get("hotelInfo")
    if info:
        if info.get("missing"):
            out["없는_시설"] = info["missing"]
        if info.get("locationRating"):
            out["위치_평점"] = f'{plain_number(info["locationRating"])} / 5'
        # Google 호텔이 손님 리뷰를 주제별로 센 것
        if info.get("topics"):
            out["리뷰_주제"] = [f'{t["name"]}: 언급 {t["total"]}건 (긍정 {t["pos"]}, 부정 {t["neg"]})' for t in info["topics"]]
        if info.get("nearby"):
            out["주변"] = info["nearby"]
        if info.get("checkIn") or info.get("checkOut"):
            out["체크인_체크아웃"] = ", ".join(part for part in (
                info.get("checkIn") and f'체크인 {info["checkIn"]}',
                info.get("checkOut") and f'체크아웃 {info["checkOut"]}') if part)
    if cand.get("distanceKm") is not None:
        out["출발지에서_직선거리_km"] = cand["distanceKm"]
    if cand.get("reviews"):
        out["리뷰발췌"] = cand["reviews"]
    return out


class Places:
    """fetch(body, mask)를 주면 실제 호출 대신 그 함수가 돌려주는 places 목록을 쓴다 (테스트용)."""

    def __init__(self, key="", *, language="ko", fetch=None, timeout=20):
        self.key, self.language, self.fetch, self.timeout = key or "", language or "ko", fetch, timeout
        self.cache, self.guard = {}, threading.Lock()

    @property
    def ready(self):
        return bool(self.fetch or self.key)

    def status(self):
        if self.fetch:
            return "테스트용 가짜 데이터"
        return "Google Places API" if self.key else "GOOGLE_MAPS_API_KEY가 없어요. .env에 Google Places API 키를 넣어 주세요."

    def search_text(self, body, fields):
        field_mask = mask(fields)
        full = {"languageCode": self.language, **body}
        if self.fetch:
            return self.fetch(full, field_mask)
        if not self.key:
            raise PlacesError(self.status())
        cache_key = json.dumps([full, field_mask], ensure_ascii=False, sort_keys=True)
        with self.guard:
            hit = self.cache.get(cache_key)
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
        request = Request(URL_SEARCH, data=json.dumps(full).encode(), method="POST", headers={
            "Content-Type": "application/json", "X-Goog-Api-Key": self.key, "X-Goog-FieldMask": field_mask})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                data = _read_json(response)
        except HTTPError as error:
            self.refuse(error.code, _read_json(error))
        except TimeoutError:
            raise PlacesError("Google Places의 응답이 너무 늦어요.") from None
        except (URLError, OSError, HTTPException) as error:
            slow = isinstance(getattr(error, "reason", None), TimeoutError)
            raise PlacesError("Google Places의 응답이 너무 늦어요." if slow else "Google Places에 연결하지 못했어요.") from None
        places = data.get("places") or []
        with self.guard:
            self.cache[cache_key] = (time.time(), places)
        return places

    @staticmethod
    def refuse(status, data):
        detail = data.get("error") if isinstance(data.get("error"), dict) else {}
        message = detail.get("message") or f"HTTP {status}"
        log.warning("[places] %s %s: %s", status, detail.get("status") or "", message)
        if status == 400 and re.search(r"API key", message, re.I):
            raise PlacesError("Google Places 키가 올바르지 않아요. .env의 GOOGLE_MAPS_API_KEY를 확인해 주세요.") from None
        if status == 403:
            raise PlacesError("Google Places를 쓸 수 없어요. 키가 올바른지, Google Cloud에서 “Places API (New)”를 켰는지 "
                              f"확인해 주세요. ({message})") from None
        if status == 429 and re.search(r"per day", message, re.I):
            raise PlacesError("Google Places의 하루 사용 한도를 다 썼어요. 한도는 하루 뒤(미국 태평양 시간 자정)에 풀리고, "
                              "Google Cloud 콘솔의 할당량에서 올릴 수 있어요.") from None
        if status == 429:
            raise PlacesError("Google Places 사용 한도에 걸렸어요. 잠시 뒤에 다시 시도해 주세요.") from None
        raise PlacesError(f"Google Places 오류 ({status}): {message}") from None

    def find_place(self, query):
        """이름으로 장소 한 곳을 찾는다 (출발지 · 여행지를 OpenStreetMap에서 못 찾았을 때)"""
        places = self.search_text({"textQuery": query, "pageSize": 1}, BASIC)
        return to_cand(places[0], "dest") if places else None

    def search_places(self, stage, queries, center, radius, limit=10):
        """숙소 · 음식점 후보를 찾는다. 검색어 여러 개의 결과를 합치고, 평점과 리뷰 수로 추려 limit곳을 돌려준다.

        center: 검색 중심 (정해진 여행지 또는 숙소), radius: m (최대 50000)
        """
        seen = {}
        for query in queries:
            body = {"textQuery": query, "pageSize": 12, "includedType": "lodging" if stage == "stay" else "restaurant"}
            if center:
                body["locationBias"] = {"circle": {"center": {"latitude": center["lat"], "longitude": center["lng"]},
                                                   "radius": min(50000, radius)}}
            for order, place in enumerate(p for p in self.search_text(body, RICH) if _is_open(p)):
                if place.get("id") in seen:
                    seen[place["id"]]["hits"] += 1
                else:
                    seen[place.get("id")] = {"cand": to_cand(place, stage), "order": order, "hits": 1}
        found = list(seen.values())
        # 너무 먼 곳은 뺀다 (검색 중심은 "선호"일 뿐이라 다른 지역 결과가 섞일 수 있다)
        if center:
            reach = max(10, radius / 1000 * 1.5)
            found = [x for x in found if not x["cand"]["location"] or distance_km(center, x["cand"]["location"]) <= reach]

        # 여러 검색어에 걸린 곳, 검색 순위가 높은 곳, 리뷰가 충분한 곳을 앞에 둔다
        def score(x):
            cand = x["cand"]
            rated = (cand["rating"] or 0) if (cand["ratingCount"] or 0) >= 20 else 0
            return x["hits"] * 3 - x["order"] * 0.25 + rated

        return [x["cand"] for x in sorted(found, key=score, reverse=True)[:limit]]


def _read_json(response):
    try:
        data = json.load(response)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
