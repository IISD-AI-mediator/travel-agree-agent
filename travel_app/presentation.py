"""화면용 닉네임과 판사 설명. 내부 ID와 저장된 원문은 변경하지 않는다."""

import re

from .domain import josa
from .models import ModelError


def display_names(text, participants):
    names = {p["id"].casefold(): p["name"] for p in participants}
    if not names or not text:
        return text
    ids = "|".join(re.escape(pid) for pid in sorted(names, key=len, reverse=True))
    # 한글 조사는 ID 바로 뒤에 붙지만 p1을 p10이나 단어 안에서 치환하면 안 된다.
    pattern = re.compile(
        rf"(?<![\w/])(?P<id>{ids})(?P<honorific>님)?"
        r"(?P<particle>에게는|한테는|께서는|으로|부터|까지|보다|처럼|에게|한테|께서|의|은|는|이|가|을|를|과|와|도|만|로)?"
        r"(?=$|[^\w])", re.IGNORECASE)
    pairs = {part: pair for pair in ("은/는", "이/가", "을/를", "과/와", "으로/로")
             for part in pair.split("/")}

    def replace(match):
        name = names[match["id"].casefold()] + (match["honorific"] or "")
        particle = match["particle"] or ""
        return josa(name, pairs[particle]) if particle in pairs else name + particle

    return pattern.sub(replace, text)


def validate_explanation(value):
    """결론 한 줄 + 짧은 근거/확인 목록만 허용한다. 잘라서 의미를 바꾸지 않는다."""
    def reject():
        raise ModelError("AI 판사의 설명 형식이 맞지 않아요. 다시 시도해 주세요.", "bad_output")

    if not isinstance(value, dict) or set(value) != {"summary", "reasons", "checks"}:
        reject()
    summary = value["summary"]
    if not isinstance(summary, str) or not 1 <= len(summary.strip()) <= 100 or "\n" in summary:
        reject()
    result = {"summary": summary.strip()}
    for key, minimum in (("reasons", 1), ("checks", 0)):
        items = value[key]
        if not isinstance(items, list) or not minimum <= len(items) <= 3:
            reject()
        if any(not isinstance(item, str) or not 1 <= len(item.strip()) <= 140 or "\n" in item for item in items):
            reject()
        result[key] = [item.strip() for item in items]
    return result


def explanation_text(explanation):
    """대리인의 다음 대화에도 같은 결론과 근거가 전달되도록 평문을 유지한다."""
    parts = [explanation["summary"], "핵심 이유\n" + "\n".join(f"• {s}" for s in explanation["reasons"])]
    if explanation["checks"]:
        parts.append("확인할 점\n" + "\n".join(f"• {s}" for s in explanation["checks"]))
    return "\n\n".join(parts)


def explanation_view(text, participants, explanation=None, fallback_summary=None):
    if explanation:
        return {key: ([display_names(item, participants) for item in value] if isinstance(value, list)
                      else display_names(value, participants)) for key, value in explanation.items()}
    # 이전에 저장된 긴 판결도 내용은 보존하되 접어서 보여 준다. 재생성/API 호출은 하지 않는다.
    text = display_names(text, participants)
    paragraphs = [s.strip() for s in re.split(r"\n+|(?<=[.!?])\s+", text) if s.strip()]
    lead = paragraphs[0] if paragraphs and len(paragraphs[0]) <= 140 else "판사의 중재 의견을 확인해 주세요."
    summary = fallback_summary or lead
    details = paragraphs[1:] if summary == lead and paragraphs and lead == paragraphs[0] else paragraphs
    return {"summary": display_names(summary, participants), "reasons": [], "checks": [], "details": details}
