"""HTTP API: 주소, 입출력 형식, 오류 응답, 짧은 주기의 상태 조회."""

import unittest

from fixtures import FlowCase


class HttpTests(FlowCase, unittest.TestCase):
    def setUp(self):
        self.ctx = self.use()
        self.client = self.ctx.app.test_client()

    def enter(self, name, room_id, **extra):
        response = self.client.post(f"/api/rooms/{room_id}/join",
                                    json={"name": name, "password": "1234", **extra})
        self.assertEqual(response.status_code, 200)
        return {"X-Token": response.get_json()["token"]}

    def test_room_api_from_create_to_act(self):
        status = self.client.get("/api/status").get_json()
        self.assertTrue(status["ready"] and status["aiText"] == "테스트용 가짜 AI" and not status["hotels"])
        created = self.client.post("/api/rooms", json={"title": "가을 여행", "origin": "서울"})
        self.assertEqual(created.headers["Cache-Control"], "no-store")
        room_id, host_key = created.get_json()["id"], created.get_json()["hostKey"]
        self.assertRegex(room_id, "^[A-Z2-9]{4}$")
        self.assertEqual(self.client.get(f"/api/rooms/{room_id.lower()}").get_json(), {
            "id": room_id, "title": "가을 여행", "deadline": None, "origin": "서울", "trip": None, "foodCount": 1,
            "closed": False, "people": 0})
        host = self.enter("가", room_id, hostKey=host_key)
        guest = self.enter("나", room_id)
        room = self.ctx.room(room_id)
        self.ctx.until(lambda: room["stages"]["dest"]["questions"])

        view = self.client.get(f"/api/rooms/{room_id}/state", headers=host).get_json()
        self.assertTrue(view["me"]["isHost"] and view["ai"] == "mock" and len(view["cur"]["questions"]) == 3)
        asked = self.client.get(f"/api/rooms/{room_id}/state?token={guest['X-Token']}").get_json()
        self.assertFalse(asked["me"]["isHost"])
        acted = self.client.post(f"/api/rooms/{room_id}/act", json={"type": "close"}, headers=host).get_json()
        self.assertEqual((view["room"]["closed"], view["cur"]["phase"]), (False, "collect"))
        self.assertEqual((acted["ok"], acted["data"], acted["view"]["room"]["closed"]), (True, None, True))
        # 화면은 상태를 짧은 주기로 다시 읽는다. stamp는 방이 바뀔 때마다 커져서, 늦게 온 오래된 응답을 가려낼 수 있다
        self.assertGreater(acted["view"]["stamp"], view["stamp"])
        again = self.client.get(f"/api/rooms/{room_id}/state", headers=guest).get_json()
        self.assertEqual((again["room"]["closed"], again["stamp"] >= acted["view"]["stamp"]), (True, True))
        preview = self.client.post(f"/api/rooms/{room_id}/act", headers=host,
                                   json={"type": "preview", "intensity": 9, "tone": 1, "style": "사극 말투"}).get_json()
        self.assertIn("강도9 말투1 직접:사극 말투", preview["data"]["text"])
        summary = self.client.get(f"/api/rooms/{room_id}/summary").get_json()
        self.assertEqual((summary["done"], summary["people"], summary["results"]), (False, 2, None))

    def test_errors_keep_the_code_and_message_shape(self):
        def failed(response):
            return response.status_code, response.get_json()["error"]

        room_id = self.client.post("/api/rooms", json={"title": "여행"}).get_json()["id"]
        host = self.enter("가", room_id)
        self.assertEqual(failed(self.client.post("/api/rooms", json={"title": " "})), (400, "bad_title"))
        self.assertEqual(failed(self.client.post("/api/rooms", data="{", content_type="application/json")), (400, "bad_json"))
        self.assertEqual(failed(self.client.post("/api/rooms", data="x" * 20001)), (413, "too_large"))
        missing = self.client.get("/api/rooms/ZZZZ")
        self.assertEqual(failed(missing), (404, "no_room"))
        self.assertIn("방을 찾을 수 없어요", missing.get_json()["message"])
        self.assertEqual(failed(self.client.get(f"/api/rooms/{room_id}/state")), (401, "auth"))
        self.assertEqual(failed(self.client.get(f"/api/rooms/{room_id}/state", headers={"X-Token": "x"})), (401, "auth"))
        self.assertEqual(failed(self.client.post(f"/api/rooms/{room_id}/join", json={"name": "가", "password": "9999"})),
                         (403, "wrong_password"))
        self.assertEqual(failed(self.client.post(f"/api/rooms/{room_id}/join", json={"name": "다", "password": "12"})),
                         (400, "bad_password"))
        self.assertEqual(failed(self.client.post(f"/api/rooms/{room_id}/act", json={"type": "close"}, headers=host)),
                         (403, "host_only"))
        self.assertEqual(failed(self.client.post(f"/api/rooms/{room_id}/act", json={"type": "nope"}, headers=host)),
                         (400, "bad_action"))
        self.assertEqual(failed(self.client.get("/api/nowhere")), (404, "not_found"))
        self.assertEqual(failed(self.client.post("/api/rooms", json={"title": "여행"},
                                                 headers={"Origin": "https://other.example"})), (403, "origin"))
        self.assertEqual(self.client.post("/api/rooms", json={"title": "여행"},
                                          headers={"Origin": "http://localhost"}).status_code, 200)

    def test_joining_again_with_the_password_returns_to_the_same_seat(self):
        room_id = self.client.post("/api/rooms", json={"title": "여행"}).get_json()["id"]
        first = self.enter("가", room_id)
        second = self.enter("가", room_id)
        self.assertNotEqual(first, second, "접속마다 열쇠를 새로 준다")
        for headers in (first, second):
            view = self.client.get(f"/api/rooms/{room_id}/state", headers=headers).get_json()
            self.assertEqual((view["me"]["id"], view["me"]["name"]), ("p1", "가"))
        stored = self.ctx.room(room_id).load()
        saved = str(stored)
        self.assertEqual(len(stored["parts"]), 1)
        self.assertTrue(first["X-Token"] not in saved and "1234" not in saved, "열쇠와 비밀번호는 해시로만 저장한다")

    def test_pages_and_static_files(self):
        for path in ("/", "/r/ABCD", "/s/ABCD"):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn("/static/app.js", page.get_data(as_text=True))
        self.assertEqual(self.client.get("/r/a-b").status_code, 404)
        with self.client.get("/static/vendor/htm-preact.js") as bundle:
            self.assertEqual(bundle.status_code, 200)
        with self.client.get("/static/vendor/qrcode.js") as qr:
            self.assertEqual(qr.status_code, 200)
        with self.client.get("/static/app.js") as script:
            source = script.get_data(as_text=True)
            self.assertIn("./vendor/htm-preact.js", source)
            self.assertIn("./vendor/qrcode.js", source)
        self.assertEqual(self.client.get("/healthz").get_json()["status"], "ok")
        self.assertEqual(self.client.post("/").status_code, 405)


if __name__ == "__main__":
    unittest.main()
