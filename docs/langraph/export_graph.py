"""Draw the live, compiled travel graphs without model calls.  실행: python docs/langraph/export_graph.py

그림은 손으로 배치하지만 노드와 edge는 컴파일된 그래프에서 읽어 대조한다. 그래프가 바뀌었는데 그림을 고치지 않으면 실패한다.
"""

import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from travel_app.agents import build_verifier
from travel_app.graph import Workflow

WIDTH, HEIGHT = 1500, 1180
START, END = "__start__", "__end__"
INK, MUTED, RULE, PAPER = "#1c2b33", "#52646b", "#b4c0c4", "#f7f7f3"
KINDS = {"llm": ("#1f5fa8", "#e8f0fa", "AI 호출"), "rule": ("#4b5a60", "#eef0f0", "규칙 계산"),
         "api": ("#1f7a4d", "#e6f3ec", "장소 데이터 API")}
BOX_W, BOX_H = 250, 92

# 노드: (x, y, 종류, 하는 일, 설명)
NODES = {
    "design_questions": (330, 150, "llm", "질문지 만들기", "질문 설계 Agent"),
    "plan_search": (330, 300, "llm", "무엇을 찾을지 정하기", "후보 탐색 Agent: 여행지 제안 · 검색어"),
    "fetch_places": (640, 300, "api", "실제 장소 가져오기", "OpenStreetMap · Google 호텔 · Places"),
    "verify_conditions": (950, 300, "llm", "후보 × 조건 검증", "충족 · 위반 · 미확인과 근거"),
    "compare": (330, 470, "rule", "조율 회차 열기", "일반 모드: 회차를 알리고 잠시 기다림"),
    "recommend": (640, 470, "rule", "추천 후보 제시", "AI 판사의 선택 검증 → 참여자 선택"),
    "plan_beat": (330, 640, "rule", "발언 준비", "첫 입장 또는 판사가 정한 화자·질문"),
    "write_lines": (640, 640, "llm", "발언 쓰기", "대리인 Agent: 주장 강도 · 말투"),
    "speak": (950, 640, "rule", "발언 내보내기", "탈락 · 결론 반영, 발언 간격마다 한 번"),
    "supervisor": (640, 860, "llm", "AI 판사", "실제 대화 검토 → 추가 중재 또는 판결"),
    "find_compromise": (640, 990, "api", "실제 절충 후보 찾기", "여행 지역 확인 → 추가 후보 검증"),
}
# 그림에 선으로 그리는 edge: (출발, 도착) → 경로
FLOW = {
    ("plan_search", "fetch_places"): "M580 346 H636",
    ("fetch_places", "verify_conditions"): "M890 346 H946",
    ("verify_conditions", "compare"): "M1075 392 V430 H455 V466",
    ("verify_conditions", "plan_beat"): "M1130 392 V600 H455 V636",
    ("compare", "supervisor"): "M455 562 V906 H636",
    ("supervisor", "recommend"): "M890 906 H1225 V516 H894",
    ("supervisor", "plan_beat"): "M640 928 H390 V736",
    ("supervisor", "speak"): "M840 860 V832 H1075 V736",
    ("supervisor", "find_compromise"): "M710 952 V986",
    ("find_compromise", "supervisor"): "M820 990 V956",
    ("speak", "supervisor"): "M1000 732 V810 H740 V856",
    ("plan_beat", "write_lines"): "M580 686 H636",
    ("write_lines", "speak"): "M890 686 H946",
    ("speak", "speak"): "M1110 732 V770 H1160 V736",
    ("speak", "plan_beat"): "M1010 732 V790 H455 V736",
    ("speak", "design_questions"): "M1200 660 H1216 V196 H584",
}
LABELS = [(770, 424, "일반 모드"), (1172, 520, "파이터 모드"), (1135, 790, "발언이 남음"),
          (730, 812, "장면이 끝나면 다음 장면"), (900, 184, "결론 → 다음 단계의 질문지"), (608, 334, "plan"), (918, 334, "pool")]


def element(parent, tag, attrs=None, content=None):
    child = ET.SubElement(parent, tag, {key: str(value) for key, value in (attrs or {}).items()})
    child.text = content
    return child


def text(parent, x, y, value, size=15, weight=400, color=INK, anchor="start"):
    return element(parent, "text", {"x": x, "y": y, "font-size": size, "font-weight": weight, "fill": color,
                                    "text-anchor": anchor}, value)


def path(parent, route, color=MUTED, dash=None):
    attrs = {"d": route, "fill": "none", "stroke": color, "stroke-width": 2, "stroke-linejoin": "round",
             "marker-end": "url(#arrow)"}
    if dash:
        attrs["stroke-dasharray"] = dash
    return element(parent, "path", attrs)


def topology(compiled):
    graph = compiled.get_graph()
    return set(graph.nodes), {(edge.source, edge.target) for edge in graph.edges}


def export(output):
    workflow = Workflow(None, None, None, None, None, None)
    nodes, edges = topology(workflow.compiled)
    root = ET.Element("svg", {"xmlns": "http://www.w3.org/2000/svg", "viewBox": f"0 0 {WIDTH} {HEIGHT}",
                              "width": str(WIDTH), "height": str(HEIGHT), "role": "img",
                              "font-family": "Malgun Gothic, Apple SD Gothic Neo, Noto Sans CJK KR, sans-serif"})
    element(root, "title", content="여행 의견 조율 Agent의 LangGraph")
    marker = element(element(root, "defs"), "marker", {"id": "arrow", "viewBox": "0 0 8 8", "refX": 7, "refY": 4,
                                                       "markerWidth": 6, "markerHeight": 6, "orient": "auto"})
    element(marker, "path", {"d": "M0 0L8 4L0 8Z", "fill": MUTED})
    element(root, "rect", {"width": WIDTH, "height": HEIGHT, "fill": PAPER})
    text(root, 40, 52, "여행 의견 조율 Agent · LangGraph", 30, 700)
    text(root, 40, 84, f"방 하나의 흐름 ({workflow.compiled.name}). 사람의 입력을 기다리는 곳에서 끝나고, 방에 저장된 단계에서 다시 시작한다.",
         16, 400, MUTED)
    for index, (color, fill, label) in enumerate(KINDS.values()):
        element(root, "rect", {"x": 960 + index * 170, "y": 36, "width": 18, "height": 18, "rx": 4, "fill": fill,
                               "stroke": color, "stroke-width": 1.5})
        text(root, 986 + index * 170, 51, label, 15, 600, color)
    element(root, "path", {"d": "M40 108 H1460", "stroke": RULE, "stroke-width": 1.5})

    # resume: 저장된 단계를 읽어 그 노드로 들어간다
    drawn = {START, END, "resume"}
    element(root, "circle", {"cx": 70, "cy": 196, "r": 6, "fill": INK})
    text(root, 70, 226, "시작", 14, 600, MUTED, "middle")
    path(root, "M78 196 H112")
    element(root, "rect", {"x": 116, "y": 150, "width": 150, "height": BOX_H, "rx": 10, "fill": "white", "stroke": INK,
                           "stroke-width": 1.5})
    text(root, 191, 190, "resume", 18, 700, INK, "middle")
    text(root, 191, 214, "저장된 단계 확인", 14, 400, MUTED, "middle")
    accounted = {(START, "resume"), ("resume", END)}
    for name, (x, y, kind, action, detail) in NODES.items():
        color, fill, _ = KINDS[kind]
        element(root, "rect", {"x": x, "y": y, "width": BOX_W, "height": BOX_H, "rx": 10, "fill": fill, "stroke": color,
                               "stroke-width": 1.5})
        text(root, x + 14, y + 26, name, 14, 600, color)
        text(root, x + 14, y + 54, action, 19, 700)
        text(root, x + 14, y + 77, detail, 13, 400, MUTED)
        drawn.add(name)
        accounted |= {("resume", name), (name, END)}  # 어느 단계로든 재진입하고, 어느 단계에서든 호출이 끝날 수 있다
    for y in (196, 346, 516, 686):
        path(root, f"M266 {min(y, 232)} H298 V{y} H326" if y != 196 else "M266 196 H326", dash="6 5")
    for edge, route in FLOW.items():
        path(root, route, dash="6 5")
        accounted.add(edge)
    for x, y, label in LABELS:
        text(root, x, y, label, 13, 600, MUTED, "middle")
    if drawn != nodes or accounted != edges:
        raise ValueError(f"그래프가 바뀌었다. 그림을 고쳐야 한다: 노드 {nodes ^ drawn}, edge {edges ^ accounted}")

    # 필수조건 검증의 병렬 실행 (Send)
    verifier = build_verifier(None)
    sub_nodes, sub_edges = topology(verifier)
    if sub_nodes != {START, "verify_chunk", END} or sub_edges != {(START, "verify_chunk"), ("verify_chunk", END)}:
        raise ValueError("검증 서브그래프가 바뀌었다. 그림을 고쳐야 한다")
    element(root, "rect", {"x": 1246, "y": 240, "width": 230, "height": 130, "rx": 10, "fill": "white",
                           "stroke": KINDS["llm"][0], "stroke-width": 1.5, "stroke-dasharray": "3 4"})
    text(root, 1260, 266, verifier.name, 14, 600, KINDS["llm"][0])
    text(root, 1260, 296, "Send × 후보 4곳씩", 17, 700)
    text(root, 1260, 320, "verify_chunk를 동시에 실행하고", 13, 400, MUTED)
    text(root, 1260, 340, "answers 리듀서로 모은다", 13, 400, MUTED)
    path(root, "M1200 320 H1242", KINDS["llm"][0], "2 5")

    path(root, "M266 232 H298 V906 H636", dash="6 5")
    text(root, 40, 1142, "점선: 조건부 edge. resume은 어느 노드로든 진입한다. 판사는 추천·토론·절충 후보 탐색 중 다음 단계를 고른다.",
         14, 400, MUTED)
    output.mkdir(parents=True, exist_ok=True)
    target = output / "travel-graph.svg"
    ET.indent(root)
    ET.ElementTree(root).write(target, encoding="utf-8", xml_declaration=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "docs/langraph")
    print(export(parser.parse_args().output))
