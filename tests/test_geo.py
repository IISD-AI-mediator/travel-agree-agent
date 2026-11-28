"""여행지 위치 찾기 (OpenStreetMap), 못 찾았을 때 Google Places로 넘어가기."""

import unittest
from urllib.parse import quote

from fixtures import FlowCase, geo_fetch
from travel_app.geo import Geo, GeoError
from travel_app.places import Places

TWO = [{"name": "가", "fighter": False}, {"name": "나", "fighter": False}]


def hit(name, category, lat, lon, importance=0.5):
    return {"osm_type": "relation", "osm_id": name, "name": name, "display_name": f"{name}, 강원특별자치도, 25440, 대한민국",
            "lat": str(lat), "lon": str(lon), "category": category, "type": "x", "importance": importance}


class GeoTests(FlowCase, unittest.TestCase):
    def test_picks_a_region_and_retries_with_the_city_name_when_only_facilities_match(self):
        def fetch(params):
            q, settlement = params["q"], params.get("featureType") == "settlement"
            if q == "강원특별자치도 강릉시":
                return [hit("강릉역", "railway", 37.76, 128.9), hit("강릉시", "boundary", 37.75, 128.88)]
            if q == "전라남도 여수시":
                return [hit("여수시공영주차장", "amenity", 34.78, 127.65)]
            if q == "여수시" and settlement:
                return [hit("여수리", "place", 34.65, 126.61, 0.15), hit("여수시", "boundary", 34.75, 127.66, 0.53)]
            if q == "경기도 광주시":
                return [hit("광주시청", "office", 37.43, 127.26)]
            if q == "광주시" and settlement:
                return [hit("광주광역시", "boundary", 35.16, 126.85, 0.6)]
            if q == "서울역" and not params.get("featureType"):
                return [hit("서울역", "railway", 37.55, 126.97)]
            return []

        geo = Geo(fetch=fetch)
        found = geo.find_place("강원특별자치도 강릉시")
        self.assertEqual([found["name"], found["address"], found["id"], found["source"]],
                         ["강릉시", "대한민국 강원특별자치도 강릉시", "osm:relation강릉시", "osm"],
                         "역이 먼저 나와도 지역을 고르고, 주소는 큰 곳부터 적는다")
        self.assertIn(quote("강원특별자치도 강릉시"), found["mapsUri"])
        self.assertEqual(geo.find_place("전라남도 여수시")["name"], "여수시",
                         "시설만 나오면 마지막 낱말로 다시 찾고, 이름만 같은 작은 마을은 받지 않는다")
        self.assertIsNone(geo.find_place("경기도 광주시"), "다시 찾은 곳이 첫 결과와 멀면 다른 곳이므로 받지 않는다")
        self.assertIsNone(geo.find_place("서울역"))
        self.assertEqual(geo.find_place("서울역", any_kind=True)["name"], "서울역", "출발지는 역이나 건물이어도 된다")
        self.assertIsNone(geo.find_place("없는곳"))

    def test_falls_back_to_google_places_and_reports_when_both_fail(self):
        place_calls = []
        plain = geo_fetch()
        ctx = self.use(place_calls=place_calls,  # 부산만 못 찾는다
                       geo=Geo(fetch=lambda params: [h for h in plain(params) if h["name"] != "부산"]))
        room, parts = ctx.setup(TWO)
        ctx.act(room, parts[0], "close")
        for part in parts:
            ctx.answer(room, part, "dest", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        pool = room["stages"]["dest"]["pool"]
        self.assertEqual(next(cand for cand in pool if cand["name"] == "부산")["id"], "d-bs", "부산은 Google Places에서 찾았다")
        self.assertGreaterEqual(len([cand for cand in pool if cand["id"].startswith("osm:")]), 4)
        self.assertEqual([call["textQuery"] for call in place_calls], ["대한민국 부산"], "못 찾은 곳만 Google Places에 묻는다")

        # 지도가 둘 다 응답하지 않으면 "후보가 없다"가 아니라 오류로 멈춘다
        def no_map(params):
            raise GeoError("지도(OpenStreetMap)에 연결하지 못했어요.")

        def no_places(body, mask=None):
            raise RuntimeError("Google Places 오류")

        ctx = self.use(geo=Geo(fetch=no_map), places=Places(fetch=no_places))
        room, parts = ctx.setup(TWO)
        ctx.act(room, parts[0], "close")
        for part in parts:
            ctx.answer(room, part, "dest", "")
        ctx.until(lambda: room["stages"]["dest"]["error"])
        self.assertRegex(room["stages"]["dest"]["error"]["message"], "OpenStreetMap")


if __name__ == "__main__":
    unittest.main()
