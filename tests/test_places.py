"""Claude 웹 검색으로 받은 장소 후보와 출처를 확인한다."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from travel_app.places import Places, PlacesError


def block(kind, **fields):
    return SimpleNamespace(type=kind, **fields)


class PlaceSearchTests(unittest.TestCase):
    def test_uses_claude_web_search_and_keeps_candidates_with_real_search_urls(self):
        places = Places("test-claude-key")
        url = "https://example.com/gangneung/restaurant"
        fake_url = "https://example.com/not-a-search-result"
        payload = {"places": [
            {"name": "강릉 식당", "sourceUrl": url, "address": "강릉 중앙로 1",
             "lat": 37.75, "lng": 128.9, "rating": 4.5,
             "priceRange": {"start": 10000, "end": 20000, "currency": "KRW"}},
            {"name": "출처 없는 식당", "sourceUrl": fake_url},
        ]}
        reply = SimpleNamespace(stop_reason="end_turn", content=[
            block("text", text="I will look this up."),
            block("web_search_tool_result", content=[
                block("web_search_result", url=url, title="가게 안내"),
            ]),
            block("text", text=json.dumps(payload)),
        ])
        with patch.object(places.claude, "_reply", return_value=reply) as request:
            found = places.search_places("food", ["강릉 식당"], {"lat": 37.75, "lng": 128.9}, 8000)

        self.assertEqual([candidate["name"] for candidate in found], ["강릉 식당"])
        self.assertEqual(found[0]["webSource"], {"url": url, "title": "가게 안내"})
        self.assertEqual(found[0]["priceRange"], {"start": 10000, "end": 20000, "currency": "KRW"})
        self.assertIn("google.com/maps/search", found[0]["mapsUri"])
        body = request.call_args.args[0]
        self.assertEqual(body["model"], "claude-opus-5-5")
        self.assertEqual(body["tools"][0]["type"], "web_search_20250305")
        self.assertEqual(json.loads(body["messages"][0]["content"])["center"],
                         {"latitude": 37.75, "longitude": 128.9})

    def test_resumes_paused_search_with_its_sources(self):
        places = Places("test-claude-key")
        url = "https://example.com/jeonju"
        paused = SimpleNamespace(stop_reason="pause_turn", content=[
            block("web_search_tool_result", content=[block("web_search_result", url=url, title="전주 안내")]),
        ])
        completed = SimpleNamespace(stop_reason="end_turn", content=[
            block("text", text=json.dumps({"places": [{"name": "전주", "sourceUrl": url}]})),
        ])
        with patch.object(places.claude, "_reply", side_effect=[paused, completed]) as request:
            found = places.find_place("전주")

        self.assertEqual(found["webSource"]["url"], url)
        self.assertIsNone(found["location"])
        self.assertEqual(request.call_count, 2)
        continued = request.call_args.args[0]["messages"][-1]
        self.assertEqual(continued, {"role": "assistant", "content": paused.content})

    def test_reports_search_rate_limit_instead_of_using_unverified_text(self):
        places = Places("test-claude-key")
        reply = SimpleNamespace(stop_reason="end_turn", content=[
            block("web_search_tool_result", content=SimpleNamespace(error_code="too_many_requests")),
            block("text", text='{"places": []}'),
        ])
        with patch.object(places.claude, "_reply", return_value=reply):
            with self.assertRaisesRegex(PlacesError, "웹 검색 한도"):
                places.find_place("서울")
