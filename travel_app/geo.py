"""지명 → 위치 — OpenStreetMap(Nominatim)

여행지 단계에서는 AI가 제안한 도시가 실제로 있는지와 좌표만 알면 된다. 평점 · 가격이 필요 없으므로
Google Places를 쓰지 않고 OpenStreetMap에 묻는다 (키 없음, 무료, 해외 포함). Google Places의 하루 한도를 숙소 · 음식점 검색에 남겨 두려는 것이다.
이용 정책: 1초에 한 번만 요청, 앱을 알리는 User-Agent, 결과 캐시.  https://operations.osmfoundation.org/policies/nominatim/
"""

import json
import logging
import math
import re
import threading
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .domain import number

log = logging.getLogger(__name__)

GAP = 1.1             # 요청 사이 간격 (초)
TTL = 24 * 60 * 60    # 도시는 움직이지 않는다
# 경계 모양도 함께 받는다. 점이 너무 많지 않게 약 300m 단위로 단순화한 것
SHAPE = {"polygon_geojson": "1", "polygon_threshold": "0.003"}
# 행정 구역(시 · 군 · 도)이나 지명(도시 · 섬). 역 · 건물 · 가게 같은 시설이 아닌 것
REGION = ("boundary", "place")


class GeoError(Exception):
    pass


def _point(hit):
    return {"lat": number(hit.get("lat")), "lng": number(hit.get("lon"))}


def _located(hit):
    return isinstance(hit, dict) and all(hit.get(key) is not None and number(hit[key]) is not None for key in ("lat", "lon"))


def _km(a, b):
    h = (math.sin(math.radians(b["lat"] - a["lat"]) / 2) ** 2 + math.cos(math.radians(a["lat"]))
         * math.cos(math.radians(b["lat"])) * math.sin(math.radians(b["lng"] - a["lng"]) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(h))


def _address(display):
    """'강릉시, 강원특별자치도, 25440, 대한민국' → '대한민국 강원특별자치도 강릉시' (우편번호는 뺀다)"""
    parts = [part.strip() for part in str(display or "").split(",")]
    return " ".join(reversed([part for part in parts if part and not re.fullmatch(r"[\d\s-]+", part)]))


def maps_search(query):
    return "https://www.google.com/maps/search/?api=1&query=" + quote(query, safe="-_.!~*'()")


def to_place(hit, query):
    """후보(Google Places 후보와 같은 모양)로 바꾼다"""
    area = hit.get("geojson")
    ident = hit.get("osm_id") if hit.get("osm_id") is not None else hit.get("place_id")
    return {
        "id": f'osm:{hit.get("osm_type") or ""}{ident}', "stage": "dest", "source": "osm",
        "name": hit.get("name") or query, "address": _address(hit.get("display_name")), "location": _point(hit),
        "type": "", "types": [], "rating": None, "ratingCount": None, "priceLevel": None, "priceRange": None,
        "summary": "", "website": "", "mapsUri": maps_search(query), "amenities": [], "reviews": [], "hours": [],
        # 행정 구역의 경계(GeoJSON). 숙소가 이 여행지 안에 있는지 가릴 때 쓴다. 화면이나 AI에게는 보내지 않는다
        "area": area if isinstance(area, dict) and area.get("type") in ("Polygon", "MultiPolygon") else None,
    }


def _rings(area):
    """→ [[바깥 고리, 구멍…], …]"""
    return [area["coordinates"]] if area["type"] == "Polygon" else area["coordinates"]


def _in_ring(ring, lng, lat):
    inside = False
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[i - 1][0], ring[i - 1][1]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
    return inside


def _edge_km(ring, lng, lat):
    """점에서 고리의 변까지 가장 가까운 거리(km). 좁은 범위라 평면으로 어림한다"""
    kx, ky = 111.32 * math.cos(math.radians(lat)), 110.57
    best = math.inf
    for i in range(len(ring)):
        ax, ay = (ring[i - 1][0] - lng) * kx, (ring[i - 1][1] - lat) * ky
        bx, by = (ring[i][0] - lng) * kx, (ring[i][1] - lat) * ky
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        t = max(0, min(1, -(ax * dx + ay * dy) / length)) if length else 0
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def in_area(area, loc, near_km=1):
    """위치가 지역의 경계 안에 있는가.

    경계가 단순화되어 있고 바닷가 숙소가 경계선에 걸리므로, 경계에서 near_km 안쪽이면 안으로 본다.
    """
    if not area or not loc:
        return False
    near = False
    for poly in _rings(area):
        if not poly:
            continue
        if _in_ring(poly[0], loc["lng"], loc["lat"]) and not any(_in_ring(hole, loc["lng"], loc["lat"]) for hole in poly[1:]):
            return True
        if not near and any(_edge_km(ring, loc["lng"], loc["lat"]) <= near_km for ring in poly):
            near = True
    return near


class Geo:
    """fetch(params)를 주면 실제 호출 대신 그 함수가 돌려주는 결과 목록을 쓴다 (테스트용)."""

    def __init__(self, *, url=None, language="ko", user_agent=None, fetch=None, timeout=12):
        self.url = url or "https://nominatim.openstreetmap.org/search"
        self.language, self.user_agent = language or "ko", user_agent or "trip-planner-server/1.0"
        self.fetch, self.timeout = fetch, timeout
        self.cache, self.guard = {}, threading.Lock()
        self.turn, self.last_at = threading.Lock(), 0  # 요청을 한 줄로 세워 1초에 한 번만 나가게 한다

    def cached(self, key):
        with self.guard:
            hit = self.cache.get(key)
        return hit[1] if hit and time.time() - hit[0] < TTL else None

    def request(self, params):
        if self.fetch:
            return self.fetch(params)
        key = json.dumps(params, ensure_ascii=False, sort_keys=True)
        found = self.cached(key)
        if found is not None:
            return found
        with self.turn:
            found = self.cached(key)  # 줄 서 있는 동안 같은 요청이 끝났을 수 있다
            if found is not None:
                return found
            wait = self.last_at + GAP - time.time()
            if wait > 0:
                time.sleep(wait)
            self.last_at = time.time()  # 요청을 보낸 때부터 잰다
            found = self.search(params)
        with self.guard:
            self.cache[key] = (time.time(), found)
        return found

    def search(self, params):
        query = urlencode({"format": "jsonv2", "accept-language": self.language, **params})
        request = Request(f"{self.url}?{query}", headers={"User-Agent": self.user_agent})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                try:
                    data = json.load(response)
                except ValueError:
                    data = []
        except HTTPError as error:
            log.warning("[geo] %s", error.code)
            raise GeoError("지도(OpenStreetMap) 요청이 너무 잦아요. 잠시 뒤에 다시 시도해 주세요." if error.code == 429
                           else f"지도(OpenStreetMap) 오류 ({error.code})") from None
        except TimeoutError:
            raise GeoError("지도(OpenStreetMap)의 응답이 너무 늦어요.") from None
        except (URLError, OSError, HTTPException) as error:
            slow = isinstance(getattr(error, "reason", None), TimeoutError)
            raise GeoError("지도(OpenStreetMap)의 응답이 너무 늦어요." if slow
                           else "지도(OpenStreetMap)에 연결하지 못했어요.") from None
        return data if isinstance(data, list) else []

    def find_place(self, query, *, any_kind=False):
        """이름으로 지역 한 곳을 찾는다. 못 찾으면 None.

        any_kind: True이면 역이나 건물 같은 시설도 받는다 (출발지는 "서울역"처럼 적을 수 있다)
        """
        q = str(query or "").strip()
        if not q:
            return None
        first = [hit for hit in self.request({"q": q, "limit": "5", **SHAPE}) if _located(hit)]
        hit = next((h for h in first if h.get("category") in REGION), None) or (first[0] if any_kind and first else None)
        if not hit:
            # 도 이름이 지도의 표기와 다르면 시설만 나오거나 아무것도 안 나온다. 마지막 낱말(시 · 군 이름)만으로 지역을 다시 찾는다.
            # 같은 이름의 작은 마을이 걸리지 않게 잘 알려진 곳만 받고, 첫 검색 결과가 있으면 그 근처여야 한다
            last = q.split()[-1]
            if len(last) >= 2:
                second = [h for h in self.request({"q": last, "limit": "5", "featureType": "settlement", **SHAPE})
                          if _located(h)]
                known = [h for h in second if (number(h.get("importance")) or 0) >= 0.3
                         and (not first or _km(_point(first[0]), _point(h)) <= 100)]
                hit = max(known, key=lambda h: number(h.get("importance")) or 0, default=None)
        return to_place(hit, q) if hit else None
