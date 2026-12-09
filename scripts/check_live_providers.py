"""실제 키로 연결을 점검한다.  실행: python scripts/check_live_providers.py

Claude의 질문 설계, 웹 장소 검색, 조건 검증 및 AI 판사와 OpenStreetMap, 숙박 요금 조회(SerpApi)를 실제로 호출한다.
"""

import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from travel_app import create_app
from travel_app.domain import grouped, half_up
from travel_app.geo import in_area
from travel_app.hotels import add_days
from travel_app.places import distance_km

failed = False


def step(name, check):
    global failed
    started = time.time()
    try:
        result = check()
    except Exception as error:
        failed = True
        print(f"✗ {name}\n  {error}\n")
        return False
    print(f"✓ {name} ({time.time() - started:.1f}초)\n  {result}\n")
    return True


def won(amount):
    return f"{grouped(amount)}원"


def main():
    global failed
    sys.stdout.reconfigure(errors="replace")
    app = create_app({"START_WORKER": False})
    actions, agents, flow = (app.extensions[key] for key in ("travel_actions", "travel_agents", "travel_workflow"))
    places, hotels, geo, fx = flow.places, flow.hotels, flow.geo, flow.fx
    setup = actions.setup_status()
    print(f'AI:          {setup["aiText"]}')
    print(f'장소 데이터: {setup["placesText"]}')
    print(f'숙박 요금:   {setup["hotelsText"]}\n')
    found = {"dest": None, "cands": []}

    if setup["ai"]:
        def questions():
            made = agents.design_questions(stage="dest", origin="서울")
            return "\n  ".join(f'{q["q"]} [{" / ".join(q["options"])}]' for q in made)
        step("질문 설계 Agent — 여행지 질문지 만들기", questions)
    else:
        failed = True
        print("✗ AI 키가 없어 AI 점검을 건너뜁니다.\n")

    # 여행지의 위치는 OpenStreetMap에서 찾는다 (키 없음).
    def locate():
        dest = geo.find_place("강원특별자치도 강릉시")
        if not dest:
            raise RuntimeError("결과가 없어요.")
        found["dest"] = dest
        return f'{dest["name"]} · {dest["address"]} · ({dest["location"]["lat"]:.3f}, {dest["location"]["lng"]:.3f})'
    step("OpenStreetMap — 여행지 찾기 (강릉)", locate)
    dest = found["dest"]

    if setup["places"]:
        if dest:
            def restaurants():
                found["cands"] = places.search_places("food", ["강릉 맛집"], dest["location"], 20000, 3)
                if not found["cands"]:
                    raise RuntimeError("결과가 없어요.")

                def price(cand):
                    if cand["priceRange"]:
                        end = "" if cand["priceRange"]["end"] is None else cand["priceRange"]["end"]
                        return f'{cand["priceRange"]["start"]}~{end} {cand["priceRange"]["currency"]}'
                    return cand["priceLevel"] or "가격 정보 없음"
                return "\n  ".join(
                    f'{c["name"]} · ★{c["rating"] if c["rating"] is not None else "-"} · {price(c)}'
                    for c in found["cands"])
            step("Claude 웹 검색 — 음식점 찾기 (강릉 맛집)", restaurants)
    else:
        failed = True
        print("✗ ANTHROPIC_API_KEY가 없어 장소 점검을 건너뜁니다.\n")

    if setup["ai"] and found["cands"]:
        def verify():
            conds = [
                {"key": "a", "label": "1인 식사 예산 2만 원 이하", "type": "limit",
                 "limit": {"name": "1인 식사 예산", "value": 20000, "unit": "원", "dir": "max"}},
                {"key": "b", "label": "해산물 제외", "type": "avoid", "limit": None},
            ]
            matrix = agents.verify(stage="food", origin="서울", dest="강릉", cands=found["cands"], conds=conds)
            found["matrix"], found["conditions"] = matrix, conds

            def cell(cand, cond):
                judged = matrix[cand["id"]][cond["key"]]
                value = f' ({judged["value"]})' if judged["value"] is not None else ""
                return f'{cond["label"]} → {judged["status"]}{value} · {judged["basis"]}'
            return "\n  ".join(f'{c["name"]}: {" | ".join(cell(c, k) for k in conds)}' for c in found["cands"])
        step("필수조건 검증 — 실제 장소 데이터로 조건 판정", verify)
        if found.get("matrix"):
            def judge():
                from travel_app.judge import case_for, goal_check
                from travel_app.store import new_debate, new_stage
                conds = [{**c, "vkey": c["key"], "id": c["key"], "pid": "p1", "level": "must"}
                         for c in found["conditions"]]
                stage = {**new_stage("food"), "pool": found["cands"], "matrix": found["matrix"], "debate": new_debate()}
                room = {"stageIdx": 2, "origin": "서울", "picked": {"dest": dest}, "reflections": [],
                        "stages": {"food": stage},
                        "parts": [{"id": "p1", "name": "연결 점검", "st": {"food": {"conds": conds}}}]}
                case = case_for(room)
                result = agents.judge(case)
                goal = goal_check(result, case) if result["action"] == "recommend" else None
                return (f'{result["action"]} ({result["method"]}): {result["rationale"]}'
                        + (f' / Goal 점검: G2={goal["G2"]} G3={goal["G3"]}' if goal else ""))
            step("심판 에이전트 — 검증표를 근거로 후보 3곳과 근거 내기", judge)

    # 숙소: Google 호텔에서 2주 뒤 1박 요금을 받아, 여행지 안에 있는 곳을 고른다.
    if setup["hotels"]:
        check_in = add_days(datetime.now(timezone.utc).date().isoformat(), 14)

        def rates():
            props = hotels.search_hotels("강릉 호텔", check_in, 1, 2)
            if not props:
                raise RuntimeError("결과가 없어요.")
            priced = [prop for prop in props if prop["perNight"]]
            if not priced:
                raise RuntimeError(f"숙소 {len(props)}곳을 받았지만 요금이 하나도 없어요.")
            return "\n  ".join([f"숙소 {len(props)}곳 중 {len(priced)}곳에 요금",
                                *(f'{prop["name"]} · 1박 {won(prop["perNight"])}' for prop in priced[:4])])
        step(f"숙박 요금 — Google 호텔 조회 (강릉 호텔, {check_in} 1박, 성인 2명)", rates)
        if dest:
            def inside():
                # 위 조회와 같은 요청이라 다시 과금되지 않는다
                stays = hotels.search_stays(["강릉 호텔"], check_in, 1, 2)
                within = [s for s in stays if (in_area(dest["area"], s["location"]) if dest["area"]
                                               else distance_km(dest["location"], s["location"]) <= 12)]
                if len(within) < 3:
                    raise RuntimeError(f"요금이 있는 숙소 {len(stays)}곳 중 강릉 안에 있는 곳이 {len(within)}곳뿐이에요.")
                how = "행정 구역 경계로 확인" if dest["area"] else "중심에서 12km 안"
                return "\n  ".join([f"요금이 있는 숙소 {len(stays)}곳 중 {len(within)}곳이 강릉 안 ({how})",
                                    *(f'{s["name"]} · 1박 {won(s["stayPrice"]["perNight"])}' for s in within[:4])])
            step("숙소 후보 — Google 호텔의 숙소 중 강릉 안에 있는 곳 고르기", inside)
    else:
        print("– 숙박 요금 키(SERPAPI_API_KEY)가 없어 요금 점검을 건너뜁니다. 숙소 요금 조건은 미확인으로 남아요.\n")

    # 환율: 해외 여행지의 음식점 가격대(현지 통화)를 원화로 환산할 때 쓴다. 키가 필요 없고, 못 받아도 국내 여행에는 영향이 없다
    yen, dollar = fx.rate_of("JPY"), fx.rate_of("USD")
    if yen and dollar:
        print(f'✓ 환율 — ExchangeRate-API ({yen["date"]} 기준)\n'
              f'  100엔 = {won(half_up(yen["rate"] * 100))} · 1달러 = {won(half_up(dollar["rate"]))}\n')
    else:
        print("– 환율을 받지 못했어요. 해외 여행지에서 현지 통화로 된 가격대의 예산 조건은 미확인으로 남아요.\n")

    print("점검에 실패한 항목이 있어요. 위 메시지를 확인해 주세요." if failed
          else "모두 정상이에요. python -m travel_app으로 실행하세요.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
