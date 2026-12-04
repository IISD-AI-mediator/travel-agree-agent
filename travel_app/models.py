"""Server-side AI adapters: Claude, OpenAI, and Gemini behind one generate() call.

모든 Agent 호출은 generate() 하나로 지나간다: 지시문 + 대화 + JSON 스키마 → 스키마를 따르는 dict.
규칙 기반 대체 동작은 없다. 호출이 실패하면 ModelError를 던지고, 화면에 "다시 시도"가 나온다.
"""

import json
import logging
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)

NAMES = {"claude": "Claude", "openai": "OpenAI", "gemini": "Gemini"}
KEY_NAMES = {"claude": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}
DEFAULT_MODELS = {"claude": "claude-opus-5-5", "openai": "gpt-6.2-sol", "gemini": "gemini-4-hydrogen"}
# 안전 분류기가 요청을 거절했을 때 서버 쪽에서 다른 모델로 다시 실행하는 기능을 지원하는 모델
CLAUDE_FALLBACK = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
FINAL_KINDS = ("auth", "no_key", "api", "refusal")  # 다시 해도 같은 결과


class ModelError(Exception):
    def __init__(self, message, kind="network"):
        super().__init__(message)
        self.kind = kind
        self.transient = kind not in FINAL_KINDS


# ---------- 스키마: 한 가지로 쓰고 제공사 형식으로 바꾼다 ----------
# 중립 형식: {type:'object', properties} · {type:'array', items} · {type:'string'|'number'|'integer'|'boolean', enum?, nullable?}
# 객체의 모든 속성은 필수다. 없을 수 있는 값은 nullable로 표시한다.

STR = {"type": "string"}
NUM = {"type": "number"}
INT = {"type": "integer"}
BOOL = {"type": "boolean"}
NUM_OR_NULL = {"type": "number", "nullable": True}
INT_OR_NULL = {"type": "integer", "nullable": True}
STR_OR_NULL = {"type": "string", "nullable": True}


def obj(properties):
    return {"type": "object", "properties": properties}


def arr(items):
    return {"type": "array", "items": items}


def one_of(*values):
    return {"type": "string", "enum": list(values)}


def compile_schema(schema, provider):
    def kind(name):
        return name.upper() if provider == "gemini" else name

    if schema["type"] == "object":
        names = list(schema["properties"])
        out = {"type": kind("object"), "required": names,
               "properties": {key: compile_schema(value, provider) for key, value in schema["properties"].items()}}
        if provider == "gemini":
            out["propertyOrdering"] = names
        else:
            out["additionalProperties"] = False
        return out
    if schema["type"] == "array":
        return {"type": kind("array"), "items": compile_schema(schema["items"], provider)}
    rest = {key: value for key, value in schema.items() if key != "nullable"}
    if not schema.get("nullable"):
        return {**rest, "type": kind(rest["type"])}
    if provider == "gemini":
        return {**rest, "type": kind(rest["type"]), "nullable": True}
    if provider == "openai":
        return {**rest, "type": [rest["type"], "null"]}
    return {"anyOf": [rest, {"type": "null"}]}  # claude


def parse_json(text, label):
    raw = re.sub(r"\s*```$", "", re.sub(r"^```(?:json)?\s*", "", str(text or "").strip(), flags=re.I))
    try:
        return json.loads(raw)
    except ValueError:
        raise ModelError(f"{label}의 응답을 읽지 못했어요.", "bad_output") from None


def _read_json(response):
    try:
        data = json.load(response)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


# ---------- 제공사별 호출 ----------


class Model:
    provider = None

    def __init__(self, key, model):
        self.key, self.model = key, model
        self.label = NAMES[self.provider]

    def status(self):
        return {"ready": True, "provider": self.provider, "text": f"{self.label} ({self.model})"}

    def generate(self, task, *, system, messages, schema, max_tokens=8000, timeout=60, payload=None, check=None):
        """AI에게 묻고 JSON으로 답을 받는다.

        task: 어떤 Agent의 일인지 (로그 · 테스트용), payload: 테스트용 가짜 AI에게 넘길 구조화된 입력
        check(result): 결과가 쓸 수 있는 모양인지 확인한다. False면 한 번 더 묻는다.
        """
        last = None
        for attempt in range(2):
            try:
                # 생각(추론)에 쓰는 토큰도 이 한도에 들어가므로 넉넉하게 잡는다
                out = self.call(system, messages, schema, max(max_tokens, 6000), timeout)
                if not isinstance(out, dict) or (check and not check(out)):
                    raise ModelError(f"{self.label}의 응답이 요청한 형식과 달라요.", "bad_output")
                return out
            except ModelError as error:
                last = error
            except Exception as error:
                last = ModelError(f"{self.label} 호출 실패: {error}", "network")
            log.warning("[ai:%s] %s: %s", task, last.kind, last)
            if not last.transient or attempt:
                break
            time.sleep(4 if last.kind == "rate" else 0.8)
        raise last from None

    def call(self, system, messages, schema, max_tokens, timeout):
        raise NotImplementedError

    def post(self, url, headers, body, timeout):
        request = Request(url, data=json.dumps(body).encode(), method="POST",
                          headers={"Content-Type": "application/json", **headers})
        try:
            with urlopen(request, timeout=timeout) as response:
                return _read_json(response)
        except HTTPError as error:
            status, data = error.code, _read_json(error)
        except TimeoutError:
            raise ModelError(f"{self.label}의 응답이 너무 늦어요.", "network") from None
        except (URLError, OSError, HTTPException) as error:
            slow = isinstance(getattr(error, "reason", None), TimeoutError)
            raise ModelError(f"{self.label}의 응답이 너무 늦어요." if slow else f"{self.label}에 연결하지 못했어요.",
                             "network") from None
        detail = data.get("error") if isinstance(data.get("error"), dict) else {}
        message = detail.get("message") or f"HTTP {status}"
        details = detail.get("details") if isinstance(detail.get("details"), list) else []
        reason = " ".join(str(item.get("reason")) for item in details if isinstance(item, dict))
        if status in (401, 403) or re.search(r"API_KEY_INVALID|API key not valid", f"{reason} {message}", re.I):
            raise ModelError(f"{self.label} 키가 올바르지 않아요. .env의 {KEY_NAMES[self.provider]}를 확인해 주세요.", "auth")
        if status in (429, 402):
            raise ModelError(f"{self.label} 사용 한도에 걸렸어요. 잠시 뒤에 다시 시도해 주세요. ({message})", "rate")
        raise ModelError(f"{self.label} 오류 ({status}): {message}", "server" if status >= 500 else "api")


class Claude(Model):
    provider = "claude"

    def __init__(self, model, *, api_key=None, auth_token=None):
        super().__init__(api_key or auth_token, model)
        self.api_key, self.auth_token = api_key, auth_token
        self.effort = "medium" if model == DEFAULT_MODELS["claude"] else "low"
        self.client = None

    def call(self, system, messages, schema, max_tokens, timeout):
        body = {"model": self.model, "max_tokens": max_tokens, "system": system, "messages": messages,
                "output_config": {"effort": self.effort,
                                  "format": {"type": "json_schema", "schema": compile_schema(schema, "claude")}}}
        response = self._reply(body, timeout)
        return parse_json("".join(block.text for block in response.content if block.type == "text"), self.label)

    def search_web(self, system, query, timeout):
        body = {
            "model": self.model, "max_tokens": 6000, "system": system,
            "messages": [{"role": "user", "content": query}],
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}],
            "output_config": {"effort": self.effort},
        }
        deadline = time.monotonic() + timeout
        blocks = []
        for _ in range(3):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            response = self._reply(body, remaining)
            blocks.extend(response.content)
            if response.stop_reason != "pause_turn":
                return blocks
            body["messages"].append({"role": "assistant", "content": response.content})
        raise ModelError("Claude 웹 검색이 응답 시간 안에 끝나지 않았어요.", "network")

    def _reply(self, body, timeout):
        import anthropic

        if self.client is None:
            self.client = anthropic.Anthropic(api_key=self.api_key, auth_token=self.auth_token)
        client = self.client.with_options(timeout=timeout, max_retries=0)
        try:
            if self.model in CLAUDE_FALLBACK and "tools" not in body:
                response = client.beta.messages.create(**body, betas=["server-side-fallback-2026-07-01"],
                                                       fallbacks="default")
            else:
                response = client.messages.create(**body)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
            raise ModelError("Claude 키가 올바르지 않아요. .env의 ANTHROPIC_API_KEY를 확인해 주세요.", "auth") from None
        except anthropic.RateLimitError:
            raise ModelError("Claude 사용 한도에 걸렸어요. 잠시 뒤에 다시 시도해 주세요.", "rate") from None
        except anthropic.APIConnectionError:
            raise ModelError("Claude에 연결하지 못했어요.", "network") from None
        except anthropic.APIStatusError as error:
            message = error.message.replace(self.key, "[숨김]") if self.key else error.message
            raise ModelError(f"Claude 오류 ({error.status_code}): {message}",
                             "server" if error.status_code >= 500 else "api") from None
        except anthropic.APIError as error:
            message = error.message.replace(self.key, "[숨김]") if self.key else error.message
            raise ModelError(f"Claude 호출 실패: {message}", "network") from None
        if response.stop_reason == "refusal":
            raise ModelError("Claude가 이 요청에는 답하지 않았어요.", "refusal")
        if response.stop_reason == "max_tokens":
            raise ModelError("Claude의 응답이 중간에 끊겼어요.", "bad_output")
        return response


class OpenAI(Model):
    provider = "openai"

    def __init__(self, key, model, *, reasoning_effort="low"):
        super().__init__(key, model)
        self.reasoning_effort = reasoning_effort

    def call(self, system, messages, schema, max_tokens, timeout):
        data = self.post("https://api.openai.com/v1/chat/completions", {"Authorization": f"Bearer {self.key}"}, {
            "model": self.model,
            "messages": [{"role": "developer", "content": system}, *messages],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "result", "strict": True, "schema": compile_schema(schema, "openai")}},
            "max_completion_tokens": max_tokens,
            "reasoning_effort": self.reasoning_effort,
        }, timeout)
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        if message.get("refusal") or choice.get("finish_reason") == "content_filter":
            raise ModelError("OpenAI가 이 요청에는 답하지 않았어요.", "refusal")
        if choice.get("finish_reason") == "length":
            raise ModelError("OpenAI의 응답이 중간에 끊겼어요.", "bad_output")
        return parse_json(message.get("content"), self.label)


class Gemini(Model):
    provider = "gemini"
    BLOCKED = ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION", "SPII")

    def call(self, system, messages, schema, max_tokens, timeout):
        candidate = self.generate_content({
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                         for m in messages],
            "generationConfig": {"responseMimeType": "application/json",
                                 "responseSchema": compile_schema(schema, "gemini"), "maxOutputTokens": max_tokens},
        }, timeout)
        return parse_json(self.candidate_text(candidate), self.label)

    def generate_content(self, body, timeout):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{quote(self.model, safe='-._')}:generateContent"
        data = self.post(url, {"x-goog-api-key": self.key}, body, timeout)
        feedback = data.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            raise ModelError("Gemini가 이 요청에는 답하지 않았어요.", "refusal")
        candidates = data.get("candidates")
        candidate = candidates[0] if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict) else {}
        if candidate.get("finishReason") in self.BLOCKED:
            raise ModelError("Gemini가 이 요청에는 답하지 않았어요.", "refusal")
        if candidate.get("finishReason") == "MAX_TOKENS":
            raise ModelError("Gemini의 응답이 중간에 끊겼어요.", "bad_output")
        return candidate

    @staticmethod
    def candidate_text(candidate):
        content = candidate.get("content") if isinstance(candidate.get("content"), dict) else {}
        parts = content.get("parts") if isinstance(content.get("parts"), list) else []
        return "".join(p["text"] for p in parts if isinstance(p, dict) and not p.get("thought")
                       and isinstance(p.get("text"), str))


class Unavailable:
    """키가 없을 때의 자리 표시. 안내만 하고 멈춘다 (규칙 기반으로 대신 돌아가지 않는다)."""

    provider = None

    def __init__(self, text):
        self.text = text

    def status(self):
        return {"ready": False, "provider": None, "text": self.text}

    def generate(self, task, **_):
        raise ModelError(self.text, "no_key")


def build_model(env):
    """모든 에이전트가 공유하는 모델. 기본 제공사는 Claude다."""
    keys = {"claude": env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN") or "",
            "openai": env.get("OPENAI_API_KEY") or "", "gemini": env.get("GEMINI_API_KEY") or ""}
    configured = (env.get("AI_PROVIDER") or "").strip().lower()
    provider = configured or "claude"
    if provider not in keys:
        return Unavailable(f"AI_PROVIDER={provider}는 지원하지 않아요. .env의 AI_PROVIDER 값을 확인해 주세요.")
    if not keys[provider]:
        key_name = KEY_NAMES[provider]
        why = f"AI_PROVIDER={provider}인데 {key_name}가 비어 있어요" if configured else "AI 키가 없어요"
        return Unavailable(f"{why}. .env에 {key_name}를 넣어 주세요.")
    if provider == "claude":
        return Claude(env.get("CLAUDE_MODEL") or DEFAULT_MODELS["claude"],
                      api_key=env.get("ANTHROPIC_API_KEY") or None, auth_token=env.get("ANTHROPIC_AUTH_TOKEN") or None)
    if provider == "openai":
        return OpenAI(keys["openai"], env.get("OPENAI_MODEL") or DEFAULT_MODELS["openai"],
                      reasoning_effort=env.get("OPENAI_REASONING_EFFORT") or "low")
    return Gemini(keys["gemini"], env.get("GEMINI_MODEL") or DEFAULT_MODELS["gemini"])
