"""대화방의 장소 카드에 붙일 사진 한 장을 찾는다 (간단한 이미지 검색).

장소는 이미 정해져 있으므로 이름으로 한 번만 찾고, 못 찾으면 사진 없이 지도 미리보기만 보여 준다.
 · 숙소: Google 호텔 응답에 들어 있는 사진을 먼저 쓴다 (hotels.py가 후보에 붙여 둔다).
 · SerpApi 키가 있으면 Google 이미지 검색의 첫 결과를 쓴다.
 · 여행지(도시 · 지역)는 위키백과 문서의 대표 사진을 쓴다 (키 없음).
사진은 참고용이다. 조건 검증의 근거로 쓰지 않는다.
"""

import json
import logging
import threading
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)

TTL = 24 * 60 * 60
WIKI = "https://{lang}.wikipedia.org/w/api.php"
SERP = "https://serpapi.com/search"


def _https(url):
    """화면에 그대로 넣을 수 있는 주소만 받는다"""
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    return url if parsed.scheme == "https" and parsed.hostname and not parsed.username else None


class Images:
    """fetch(kind, query)를 주면 실제 호출 대신 그 함수가 돌려주는 주소를 쓴다 (테스트용)."""

    def __init__(self, serp_key="", *, language="ko", user_agent=None, fetch=None, timeout=8):
        self.serp_key, self.language, self.fetch, self.timeout = serp_key or "", language or "ko", fetch, timeout
        self.user_agent = user_agent or "trip-planner-server/1.0"
        self.cache, self.guard = {}, threading.Lock()

    def find(self, cand, dest=None):
        """후보의 사진 주소. 없으면 None. 실패해도 흐름을 멈추지 않는다"""
        if cand.get("image"):
            return cand["image"]
        key = cand["id"]
        with self.guard:
            hit = self.cache.get(key)
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
        place = cand["stage"] != "dest"
        query = f'{dest} {cand["name"]}' if place and dest and dest not in cand["name"] else cand["name"]
        try:
            if self.fetch:
                url = self.fetch("place" if place else "dest", query)
            elif place:
                url = self.google(query) if self.serp_key else None
            else:
                url = self.wikipedia(cand["name"]) or (self.google(f"{query} 여행") if self.serp_key else None)
        except Exception as error:  # 사진은 없어도 된다
            log.warning("[images] %s: %s", query, error)
            return None
        url = _https(url)
        with self.guard:
            self.cache[key] = (time.time(), url)
        return url

    def get(self, url, params):
        request = Request(f"{url}?{urlencode(params)}", headers={"User-Agent": self.user_agent})
        with urlopen(request, timeout=self.timeout) as response:
            data = json.load(response)
        return data if isinstance(data, dict) else {}

    def wikipedia(self, name):
        """문서 제목이 이름과 같은 곳의 대표 사진. 없으면 검색 첫 결과의 사진"""
        base = {"action": "query", "format": "json", "prop": "pageimages", "piprop": "thumbnail",
                "pithumbsize": "640", "redirects": "1"}
        for extra in ({"titles": name}, {"generator": "search", "gsrsearch": name, "gsrlimit": "1"}):
            data = self.get(WIKI.format(lang=self.language), {**base, **extra})
            pages = (data.get("query") or {}).get("pages") or {}
            for page in pages.values():
                source = (page.get("thumbnail") or {}).get("source") if isinstance(page, dict) else None
                if source:
                    return source
        return None

    def google(self, query):
        data = self.get(SERP, {"engine": "google_images", "q": query, "hl": self.language, "api_key": self.serp_key})
        for item in data.get("images_results") or []:
            if isinstance(item, dict) and _https(item.get("thumbnail")):
                return item["thumbnail"]
        return None
