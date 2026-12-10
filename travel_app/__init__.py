"""여행 의견 조율 Agent — Flask 앱.  실행: python -m travel_app"""

import logging
import os
import random
import re
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from .actions import Actions
from .agents import Agents
from .config import ROOT, environment, seconds
from .domain import Problem
from .fx import Fx
from .geo import Geo
from .graph import Workflow
from .hotels import Hotels
from .images import Images
from .models import build_model
from .places import Places
from .runner import Runner
from .store import Store, part_by_token
from .view import build_view, public_view, summary_view, watch_view

log = logging.getLogger(__name__)

API_ERRORS = {400: ("bad_json", "요청 형식이 올바르지 않아요."), 413: ("too_large", "요청이 너무 커요."),
              404: ("not_found", "없는 주소예요."), 405: ("not_found", "없는 주소예요.")}


def create_app(config=None, *, model=None, places=None, hotels=None, geo=None, fx=None, images=None):
    env = environment()
    app = Flask(__name__)
    app.config.update(
        MAX_CONTENT_LENGTH=20000,
        DATABASE_URL=env.get("DATABASE_URL") or env.get("TRAVEL_DB_PATH") or str(Path(app.instance_path) / "travel.sqlite3"),
        ROOM_LIMIT=int(env.get("ROOM_LIMIT") or "200"), ROOM_DAYS=float(env.get("ROOM_DAYS") or "7"),
        FIGHT_DELAY=seconds(env, "FIGHT_DELAY_MS", 2.4),   # 토론에서 말풍선 사이의 기본 간격
        CLOSE_DELAY=seconds(env, "CLOSE_DELAY_MS", 10.0),  # 토론을 끝내기 전에 끼어들 수 있게 두는 시간
        WORKERS=4, START_WORKER=True,
        LIVE_TURNS=True)  # 토론에서 다음에 누가 말할지를 그때그때 뽑는다 (시험에서는 꺼서 순서를 고정한다)
    if config:
        app.config.update(config)
    app.json.ensure_ascii = False
    c = app.config
    language = env.get("PLACES_LANGUAGE") or "ko"
    currency = env.get("HOTELS_CURRENCY") or "KRW"
    model = model or build_model(env)
    places = places or Places(env.get("ANTHROPIC_API_KEY"), model=env.get("CLAUDE_MODEL"),
                              auth_token=env.get("ANTHROPIC_AUTH_TOKEN"))
    hotels = hotels or Hotels(env.get("SERPAPI_API_KEY") or env.get("SERPAPI_KEY") or "", currency=currency,
                              country=env.get("HOTELS_COUNTRY") or "kr", language=language)
    geo = geo or Geo(url=env.get("GEO_URL"), language=language, user_agent=env.get("GEO_USER_AGENT"))
    fx = fx or Fx(currency)
    images = images or Images(env.get("SERPAPI_API_KEY") or env.get("SERPAPI_KEY") or "", language=language,
                              user_agent=env.get("GEO_USER_AGENT"))

    try:
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip() or "development"
    except FileNotFoundError:
        version = "development"
    release = {"status": "ok", "version": version}
    revision = os.environ.get("RENDER_GIT_COMMIT", "")
    if re.fullmatch(r"[0-9a-fA-F]{7,64}", revision):
        release["revision"] = revision
    store = Store(c["DATABASE_URL"], room_limit=c["ROOM_LIMIT"], room_days=c["ROOM_DAYS"])
    agents = Agents(model)
    flow = Workflow(store, agents, places, hotels, geo, fx, images, fight_delay=c["FIGHT_DELAY"],
                    close_delay=c["CLOSE_DELAY"], rng=random.Random() if c["LIVE_TURNS"] else None)
    runner = Runner(store, flow.compiled, workers=c["WORKERS"])
    actions = Actions(store, agents, model, places, hotels, runner.wake.set)
    app.extensions.update(travel_store=store, travel_workflow=flow, travel_runner=runner, travel_actions=actions,
                          travel_agents=agents)
    if c["START_WORKER"]:
        runner.thread.start()

    @app.before_request
    def protect():
        origin = request.headers.get("Origin")
        if request.method == "POST" and origin and urlsplit(origin).netloc.casefold() != request.host.casefold():
            raise Problem("이 여행 방에서 연 화면을 이용해 주세요.", 403, "origin")

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else "no-cache"
        return response

    @app.errorhandler(Problem)
    def known_error(error):
        return jsonify(error=error.code, message=str(error)), error.status

    @app.errorhandler(HTTPException)
    def http_error(error):
        if request.path.startswith("/api/"):
            code, message = API_ERRORS.get(error.code, ("server", "서버에서 문제가 생겼어요."))
            return jsonify(error=code, message=message), error.code
        return error

    @app.errorhandler(Exception)
    def unexpected(error):
        log.exception("Request failed: %s %s", request.method, request.path)
        return jsonify(error="server", message="서버에서 문제가 생겼어요."), 500

    def data():
        if not request.get_data():
            return {}
        body = request.get_json(force=True, silent=True)
        if body is None:
            raise Problem("요청 형식이 올바르지 않아요.", code="bad_json")
        return body if isinstance(body, dict) else {}

    def member(room):
        part = part_by_token(room, request.headers.get("X-Token") or request.args.get("token"))
        if not part:
            raise Problem("다시 입장해 주세요.", 401, "auth")
        return part

    def view_for(room_id, pid):
        return build_view(store.read(room_id), pid, model.status()["provider"])

    @app.get("/healthz")
    def health():
        with store.connection() as db:
            db.execute("SELECT 1").fetchone()
        return jsonify(release)

    @app.get("/")
    @app.get("/r/<room_id>")
    @app.get("/s/<room_id>")
    @app.get("/w/<room_id>")
    def index(room_id=None):
        if room_id and not re.fullmatch(r"[A-Za-z0-9]+", room_id):
            abort(404)
        return render_template("index.html")

    @app.get("/api/status")
    def status():
        return jsonify(actions.setup_status())

    @app.post("/api/rooms")
    def create():
        return jsonify(actions.create_room(data()))

    @app.get("/api/rooms/<room_id>")
    def room_info(room_id):
        return jsonify(public_view(store.read(room_id)))

    @app.get("/api/rooms/<room_id>/summary")
    def summary(room_id):
        return jsonify(summary_view(store.read(room_id)))

    @app.get("/api/rooms/<room_id>/watch")
    def watch(room_id):
        """구경하는 사람의 화면 상태: 방에 들어오지 않아도 토론과 결과를 본다. 열쇠가 필요 없고 아무것도 바꾸지 못한다"""
        return jsonify(watch_view(store.read(room_id), request.args.get("stage")))

    @app.post("/api/rooms/<room_id>/watch/recap")
    def watch_recap(room_id):
        """구경하는 사람도 토론 요약을 받는다. 같은 곳까지의 요약은 참여자와 함께 쓰므로 AI를 다시 부르지 않는다"""
        return jsonify(ok=True, data=actions.recap(room_id, None, data()))

    @app.post("/api/rooms/<room_id>/join")
    def join(room_id):
        return jsonify(token=store.join(room_id, data())["token"])

    @app.get("/api/rooms/<room_id>/state")
    def state(room_id):
        """참여자의 화면 상태. 화면은 짧은 주기로 이 주소를 다시 읽는다"""
        room = store.read(room_id)
        return jsonify(build_view(room, member(room)["id"], model.status()["provider"]))

    @app.post("/api/rooms/<room_id>/act")
    def act(room_id):
        pid = member(store.read(room_id))["id"]
        body = data()
        result = actions.act(room_id, pid, body.get("type"), body)
        return jsonify(ok=True, data=result, view=view_for(room_id, pid))

    return app
