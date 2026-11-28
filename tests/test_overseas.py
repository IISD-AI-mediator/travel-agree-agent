"""해외 여행지: 현지 통화 가격대의 환산, Google 호텔을 쓸 수 없을 때의 숙소 찾기."""

import unittest

from fixtures import FlowCase, places_fetch, soon
from travel_app.fx import Fx
from travel_app.hotels import Hotels, HotelsError
from travel_app.places import Places, for_ai

TWO = [{"name": "가", "fighter": False}, {"name": "나", "fighter": False}]


def priced(start, end, currency):
    return {"name": "식당", "priceRange": {"start": start, "end": end, "currency": currency}}


def broken():
    raise OSError("연결 실패")


class OverseasTests(FlowCase, unittest.TestCase):
    def test_local_prices_use_the_real_rate_and_are_never_made_up(self):
        fx = Fx(fetch=lambda: {"rates": {"JPY": 0.1068, "USD": 0.000744}, "date": "2026-11-27"})  # 1원 = 0.1068엔
        cands = [priced(2000, 3000, "JPY"), priced(10000, 20000, "KRW"), priced(15, None, "USD"),
                 priced(100, 200, "XXX"), {"name": "가격 없음"}]
        self.assertEqual(fx.attach_home(cands), 2)
        home = cands[0]["priceHome"]
        self.assertEqual([home["start"], home["end"], home["currency"], home["from"], home["date"]],
                         [18700, 28100, "KRW", "JPY", "2026-11-27"])
        self.assertNotIn("priceHome", cands[1], "원화는 그대로")
        self.assertEqual([cands[2]["priceHome"]["start"], cands[2]["priceHome"]["end"]], [20200, None])
        self.assertNotIn("priceHome", cands[3], "환율표에 없는 통화")
        self.assertRegex(for_ai(cands[0])["가격대_환산"], r"18700~28100 원 \(2026-11-27 환율")
        self.assertNotIn("가격대_환산", for_ai(cands[1]))

        again = [priced(2000, 3000, "JPY")]
        self.assertEqual(Fx(fetch=broken).attach_home(again), 0)
        self.assertNotIn("priceHome", again[0])
        self.assertNotIn("가격대_환산", for_ai(again[0]))

    def test_without_google_hotels_stays_come_from_the_map_and_food_prices_are_converted(self):
        def over_limit(params):  # 월 한도를 다 쓴 상황
            raise HotelsError("SerpApi 사용 한도에 걸렸어요.")

        # 해외 흉내: 주소에 여행지 이름이 없고, 숙소 한 곳은 중심에서 약 29km 떨어져 있고, 음식점 가격대는 엔화다
        plain = places_fetch()

        def abroad(body, mask=None):
            found = []
            for place in plain(body):
                if place["id"].startswith("s-"):
                    place = {**place, "formattedAddress": "1-chome Somewhere, Chuo Ward"}
                    if place["id"].endswith("-4"):
                        place["location"] = {"latitude": place["location"]["latitude"] + 0.25,
                                             "longitude": place["location"]["longitude"]}
                elif place["id"].startswith("f-"):
                    place = {**place, "formattedAddress": "2-chome Somewhere", "priceRange": {
                        "startPrice": {"units": "2000", "currencyCode": "JPY"},
                        "endPrice": {"units": "3000", "currencyCode": "JPY"}}}
                found.append(place)
            return found

        ctx = self.use(priced=True, hotels=Hotels(fetch=over_limit), places=Places(fetch=abroad),
                       fx=Fx(fetch=lambda: {"rates": {"JPY": 0.1068}, "date": "2026-11-27"}))
        room, (a, b) = ctx.setup(TWO, {"checkIn": soon(), "nights": 1})
        ctx.act(room, a, "close")
        for part in (a, b):
            ctx.answer(room, part, "dest", "want:바다")
        ctx.until(lambda: ctx.phase(room) == "pick")
        dest = ctx.view(room, a)["cur"]["pick"]["cands"][0]["id"]
        for part in (a, b):
            ctx.act(room, part, "picks", ids=[dest])
        for part in (a, b):
            ctx.act(room, part, "ack", stage="dest")

        for part in (a, b):
            ctx.answer(room, part, "stay", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        pool = room["stages"]["stay"]["pool"]
        hotel = next((cand for cand in pool if "바다호텔" in cand["name"]), None)
        self.assertTrue(hotel and not hotel.get("stayPrice") and not room["stayPriced"],
                        "Google 호텔이 실패해도 숙소 후보는 나오고, 요금은 지어내지 않는다")
        self.assertTrue(any(cand["id"] == f's-{room["picked"]["dest"]["name"]}-4' for cand in pool),
                        "주소로 가를 수 없으면 지도 검색 결과가 퍼진 범위까지를 여행지로 본다")
        stay = ctx.view(room, a)["cur"]["pick"]["cands"][0]["id"]
        for part in (a, b):
            ctx.act(room, part, "picks", ids=[stay])
        for part in (a, b):
            ctx.act(room, part, "ack", stage="stay")

        for part in (a, b):
            ctx.answer(room, part, "food", "")
        ctx.until(lambda: ctx.phase(room) == "pick")
        food = ctx.view(room, a)["cur"]["pick"]["cands"][0]
        self.assertIn("약 18,700~28,100원", food["sub"])
        self.assertIn(["가격대", "2,000~3,000 JPY (약 18,700~28,100원)"], food["facts"])
        self.assertRegex(food["priceNote"], "11월 27일 환율")


if __name__ == "__main__":
    unittest.main()
