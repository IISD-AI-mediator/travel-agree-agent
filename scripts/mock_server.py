"""키 없이 화면을 확인하기 위한 서버: 가짜 AI와 가짜 장소 데이터를 꽂고 띄운다.  실행: python scripts/mock_server.py

실제 서비스와 달리 대리인의 말은 정해진 틀의 문장이 나온다. 화면과 흐름만 볼 때 쓴다.
MOCK_AI_MS: 가짜 AI의 응답 시간(기본 400), MOCK_HOTELS=0: 숙박 요금 조회가 꺼진 서버를 흉내 낸다.
MOCK_STUBBORN=1: 대리인이 끝까지 자기 후보만 민다. 사진은 위키백과에서 실제로 찾는다 (MOCK_IMAGES=0이면 찾지 않는다).
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from fixtures import FakeModel, geo_fetch, hotels_fetch, lookup_answer, places_fetch
from travel_app import create_app
from travel_app.fx import Fx
from travel_app.geo import Geo
from travel_app.hotels import Hotels
from travel_app.images import Images
from travel_app.places import Places


def main():
    priced = os.environ.get("MOCK_HOTELS") != "0"
    app = create_app(
        {"DATABASE_URL": str(ROOT / "instance" / "mock.sqlite3")},  # 실제 방과 섞이지 않게 따로 둔다
        model=FakeModel(priced=priced, delay=float(os.environ.get("MOCK_AI_MS") or 400) / 1000,
                        stubborn=os.environ.get("MOCK_STUBBORN") == "1", patience=1),
        places=Places(fetch=places_fetch(), answer=lookup_answer), geo=Geo(fetch=geo_fetch()),
        images=Images() if os.environ.get("MOCK_IMAGES") != "0" else Images(fetch=lambda kind, query: None),
        hotels=Hotels(fetch=hotels_fetch()) if priced else Hotels(""),
        fx=Fx(fetch=lambda: {"rates": {}, "date": "2026-11-27"}))
    host, port = os.environ.get("HOST") or "127.0.0.1", int(os.environ.get("PORT") or "8000")
    print(f"가짜 데이터 서버 · http://{host}:{port}", flush=True)
    try:
        from waitress import serve
    except ModuleNotFoundError:
        from werkzeug.serving import run_simple

        serving = lambda: run_simple(host, port, app, threaded=True, use_reloader=False)
    else:
        serving = lambda: serve(app, host=host, port=port, threads=8)
    try:
        serving()
    finally:
        app.extensions["travel_runner"].close()


if __name__ == "__main__":
    main()
