"""숙박 요금(Google 호텔)과 숙소가 여행지 안에 있는지 가르기."""

import json
import unittest

from fixtures import FlowCase, geo_fetch, hotels_fetch, soon
from travel_app.domain import Problem, fmt_day, trip_text
from travel_app.geo import Geo, in_area
from travel_app.decisions import stat
from travel_app.hotels import Hotels, add_days
from travel_app.store import RESEARCH_PICKS

TWO = ["가", "나"]


def box(west, south, east, north):
    return [[west, south], [east, south], [east, north], [west, north], [west, south]]


class StayPriceTests(FlowCase, unittest.TestCase):
    def test_prices_come_from_google_hotels_for_the_trip_dates(self):
        hotel_calls, place_calls = [], []
        ctx = self.use(priced=True, hotel_calls=hotel_calls, place_calls=place_calls)
        self.assertTrue(ctx.actions.setup_status()["hotels"])
        with self.assertRaisesRegex(Problem, "여행 날짜"):  # 요금을 조회하려면 날짜가 있어야 한다
            ctx.actions.create_room({"title": "여행"})
        with self.assertRaisesRegex(Problem, "오늘 이후"):
            ctx.actions.create_room({"title": "여행", "trip": {"checkIn": "2020-01-01", "nights": 1}})
        with self.assertRaisesRegex(Problem, "다시 골라"):
            ctx.actions.create_room({"title": "여행", "trip": {"checkIn": "2030-02-31", "nights": 1}})
        check_in = soon()
        room, (a, b) = ctx.setup(TWO, {"checkIn": check_in, "nights": 2})
        self.assertEqual(ctx.view(room, a)["room"]["trip"],
                         f"{fmt_day(check_in)} – {fmt_day(add_days(check_in, 2))} · 2박 3일", "가는 날 – 마지막 날 · 몇 박 며칠")
        self.assertEqual(trip_text({"checkIn": "2026-12-28", "nights": 7}), "12월 28일 – 1월 4일 · 7박 8일", "달과 해를 넘겨도 맞다")
        ctx.decide(room, (a, b), "dest", ["want:바다", "want:바다"])
        self.assertEqual(hotel_calls, [], "여행지 단계에서는 요금을 조회하지 않는다")
        for part in (a, b):
            ctx.act(room, part, "ack", stage="dest")
        ctx.start(room, (a, b), "stay", ["max:1박 요금:100000:원", ""], {"1박": "must"})
        review = ctx.review(room)
        self.assertTrue(review, ctx.cur(room)["error"])

        # 조회: 정해진 여행지의 검색어, 여행 날짜, 참여자 수
        self.assertTrue(hotel_calls)
        call = hotel_calls[0]
        self.assertEqual(call["engine"], "google_hotels")
        self.assertTrue(call["q"].startswith(room["picked"]["dest"]["name"]))
        self.assertEqual([call["check_in_date"], call["check_out_date"], call["adults"], call["currency"]],
                         [check_in, add_days(check_in, 2), "2", "KRW"])

        # 후보: 숙소는 Google 호텔에서만 찾는다. Google Places는 부르지 않는다 (하루 한도를 음식점 검색에 남겨 둔다)
        self.assertEqual(place_calls, [], "여행지 · 숙소 단계에서 Google Places를 부르지 않는다")
        pool = room["stages"]["stay"]["pool"]

        def named(word):
            return next((cand for cand in pool if word in cand["name"]), None)

        self.assertTrue(len(pool) >= 4 and all(
            cand["id"].startswith("gh:") and cand["source"] == "hotels" and cand["stayPrice"] for cand in pool),
            "모든 후보에 요금이 있다")
        self.assertLessEqual(len(pool), RESEARCH_PICKS["stay"], "두 대리인이 같은 곳을 찾으면 한 번만 넣는다")
        self.assertTrue(all(cand["by"] == [a.id, b.id] for cand in pool), "찾은 사람을 모두 적는다")
        self.assertEqual(named("바다호텔")["stayPrice"], {
            "perNight": 130000, "total": 260000, "nights": 2, "adults": 2, "checkIn": check_in,
            "checkOut": add_days(check_in, 2), "currency": "KRW"})
        self.assertIsNone(named("비밀리조트"), "Google 호텔에 없는(요금을 알 수 없는) 숙소는 후보가 아니다")
        self.assertEqual(named("호텔온리")["stayPrice"]["perNight"], 70000)
        self.assertIsNone(named("이웃도시"), "여행지의 경계를 모르면 중심에서 먼 숙소는 후보에 넣지 않는다")
        self.assertIn("조식", named("바다호텔")["hotelAmenities"])

        # 검증: 붙은 요금으로 한도를 판정한다. 꼭 지켜요 한도를 넘는 곳은 심판의 후보 3곳에 들지 못한다
        matrix, limit = ctx.cur(room)["matrix"], a["st"]["stay"]["conds"][0]
        self.assertEqual((limit["label"], limit["level"]), ("1박 요금 10만 원 이하", "must"))
        self.assertEqual(stat(matrix, limit, named("바다호텔")), "violate", "13만 원 > 10만 원")
        shown = [row["cand"] for row in ctx.view(room, a)["cur"]["review"]["ranking"]]
        self.assertEqual(len(shown), 3)
        self.assertFalse(any("바다호텔" in x["name"] or "한옥스테이" in x["name"] for x in shown), "한도를 넘는 곳: 탈락")
        pension = next(x for x in shown if "바다펜션" in x["name"])
        self.assertEqual(pension["checks"][0]["status"], "ok")
        self.assertTrue(any(k == "1박 요금" and "95,000원" in v and "성인 2명" in v for k, v in pension["facts"]))
        self.assertTrue(any(k == "2박 합계" and "190,000원" in v for k, v in pension["facts"]))
        self.assertTrue("1박 95,000원" in pension["sub"] and pension["priceNote"])
        only = next(x for x in shown if "호텔온리" in x["name"])
        self.assertEqual((only["src"], only["checks"][0]["status"]), ("Google 호텔", "ok"))
        self.assertIn("★ 4.1 (80)", only["sub"])

    def test_region_uses_the_openstreetmap_boundary_when_known(self):
        city = {"type": "Polygon", "coordinates": [box(128.8, 37.7, 129.0, 37.9), box(128.88, 37.78, 128.92, 37.82)]}

        def at(lat, lng):
            return {"lat": lat, "lng": lng}

        self.assertTrue(in_area(city, at(37.75, 128.85)), "경계 안")
        self.assertTrue(in_area(city, at(37.75, 129.005)), "경계 바로 밖(약 400m): 바닷가 숙소가 경계선에 걸리므로 안으로 본다")
        self.assertFalse(in_area(city, at(37.75, 129.05)), "경계에서 4km 밖")
        self.assertFalse(in_area(city, at(37.8, 128.9)), "구멍 한가운데(경계에서 2km 넘게 안쪽)")
        islands = {"type": "MultiPolygon", "coordinates": [[box(0, 0, 1, 1)], [box(128.8, 37.7, 129.0, 37.9)]]}
        self.assertTrue(in_area(islands, at(37.75, 128.85)), "섬처럼 여러 조각")
        self.assertFalse(in_area(None, at(37.75, 128.85)))

        # 흐름: 경계가 남북으로 긴 여행지 → 중심에서 22km 떨어진 숙소도 경계 안이면 후보가 된다 (거리만으로는 빠졌을 곳)
        plain = geo_fetch()

        def with_boundary(params):
            return [{**hit, "geojson": {"type": "Polygon", "coordinates": [box(
                float(hit["lon"]) - 0.05, float(hit["lat"]) - 0.05, float(hit["lon"]) + 0.05, float(hit["lat"]) + 0.25)]}}
                for hit in plain(params)]

        # 대리인 한 명이 들고 오는 숙소는 RESEARCH_PICKS곳까지다. 먼 숙소가 그 안에 들도록 가까운 숙소 둘을 목록에서 뺀다
        listed = hotels_fetch()

        def fewer(params):
            return {"properties": [stay for stay in listed(params)["properties"]
                                   if "게스트하우스" not in stay["name"] and "한옥" not in stay["name"]]}

        ctx = self.use(priced=True, geo=Geo(fetch=with_boundary), hotels=Hotels(fetch=fewer))
        room, (a, b) = ctx.setup(TWO, {"checkIn": soon(), "nights": 1})
        ctx.start(room, (a, b), "dest", ["want:바다", "want:바다"])
        review = ctx.review(room)
        self.assertTrue(review, ctx.cur(room)["error"])
        self.assertTrue(room["areas"], "여행지 후보의 경계를 방에 둔다")
        self.assertNotIn("coordinates", json.dumps(ctx.view(room, a)), "경계 모양은 화면으로 보내지 않는다")
        self.assertNotIn("coordinates", json.dumps(ctx.cur(room)["pool"]), "후보에도 경계를 싣지 않는다")
        for part in (a, b):
            ctx.vote(room, part, [review["cands"][0]])
        ctx.until(lambda: room["results"].get("dest"))
        self.assertEqual(list(room["areas"]), [review["cands"][0]], "정해진 여행지의 경계만 남긴다")
        ctx.start(room, (a, b), "stay", ["", ""])
        self.assertTrue(ctx.review(room), ctx.cur(room)["error"])
        self.assertTrue(any("이웃도시" in cand["name"] for cand in room["stages"]["stay"]["pool"]), "경계 안이면 멀어도 후보")
        self.assertNotIn("coordinates", json.dumps(ctx.view(room, a)))

    def test_prices_attach_only_when_name_and_position_match(self):
        def at(latitude, longitude):
            return {"latitude": latitude, "longitude": longitude}

        def rate(amount):
            return {"extracted_lowest": amount}

        hotels = Hotels(fetch=lambda params: {"properties": [
            {"name": "경포 스카이 호텔", "gps_coordinates": at(37.8, 128.9), "rate_per_night": rate(120000)},
            {"name": "Sun Pension", "gps_coordinates": at(37.81, 128.91), "rate_per_night": rate(80000)},
            {"name": "바다 모텔", "gps_coordinates": at(37.9, 128.8), "rate_per_night": rate(50000)},
            {"name": "만실 호텔", "gps_coordinates": at(37.82, 128.92)},
            {"name": "옆집 모텔", "gps_coordinates": at(37.83, 128.93), "rate_per_night": rate(40000)},
            {"name": "Next Door Inn", "gps_coordinates": at(37.8301, 128.9301), "rate_per_night": rate(45000)},
        ]})
        cands = [
            {"name": "경포스카이호텔", "location": {"lat": 37.8003, "lng": 128.9003}},  # 약 40m, 이름 같음 → 같은 곳
            {"name": "썬 펜션", "location": {"lat": 37.81, "lng": 128.91}},            # 표기는 다르지만 좌표가 같고 근처에 다른 숙소가 없음 → 같은 곳
            {"name": "바다 모텔", "location": {"lat": 37.95, "lng": 128.85}},          # 이름은 같지만 멀리 있음 → 다른 곳
            {"name": "만실 호텔", "location": {"lat": 37.82, "lng": 128.92}},          # 그 날짜에 요금이 안 나온 곳
            {"name": "골목 여관", "location": {"lat": 37.83, "lng": 128.93}},          # 표기가 다르고 근처에 숙소가 둘 → 어느 쪽인지 알 수 없음
            {"name": "목록에 없는 곳", "location": {"lat": 37.7, "lng": 128.7}},
        ]
        result = hotels.attach_prices(cands, ["강릉 호텔"], "2030-01-10", 1, 2)
        self.assertEqual([(cand.get("stayPrice") or {}).get("perNight") for cand in cands],
                         [120000, 80000, None, None, None, None])
        self.assertEqual(result["priced"], 2)
        # 어느 후보와도 맞지 않은 숙소 중 요금이 있는 곳은 따로 후보가 된다 (요금 없는 만실 호텔은 빠진다)
        self.assertEqual([(cand["name"], cand["stayPrice"]["perNight"]) for cand in result["extra"]],
                         [("바다 모텔", 50000), ("옆집 모텔", 40000), ("Next Door Inn", 45000)])
        self.assertTrue(all(cand["id"].startswith("gh:") and cand["location"] and cand["mapsUri"] for cand in result["extra"]))


if __name__ == "__main__":
    unittest.main()
