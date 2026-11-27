// AI 연결: Claude · OpenAI · Gemini 중 키가 있는 것을 쓴다.
// 모든 Agent 호출은 aiJson() 하나로 지나간다: 지시문 + 대화 + JSON 스키마 → 스키마를 따르는 객체.
// 규칙 기반 대체 동작은 없다. 호출이 실패하면 AiError를 던지고, 화면에 "다시 시도"가 나온다.

import './env.js';
import Anthropic from '@anthropic-ai/sdk';

const env = process.env;
const KEYS = {
  claude: env.ANTHROPIC_API_KEY || env.ANTHROPIC_AUTH_TOKEN || '',
  openai: env.OPENAI_API_KEY || '',
  gemini: env.GEMINI_API_KEY || '',
};
const MODELS = {
  claude: env.CLAUDE_MODEL || 'claude-opus-5-5',
  openai: env.OPENAI_MODEL || 'gpt-6.2-sol',
  gemini: env.GEMINI_MODEL || 'gemini-4-hydrogen',
};
const NAMES = { claude: 'Claude', openai: 'OpenAI', gemini: 'Gemini' };
const KEY_NAMES = { claude: 'ANTHROPIC_API_KEY', openai: 'OPENAI_API_KEY', gemini: 'GEMINI_API_KEY' };

// AI_PROVIDER로 고를 수 있다. 없으면 키가 있는 것 중 claude → openai → gemini 순으로 쓴다.
const wanted = (env.AI_PROVIDER || '').toLowerCase();
const PROVIDER = KEYS[wanted] ? wanted : ['claude', 'openai', 'gemini'].find((p) => KEYS[p]) || null;

let mock = null;
/** 테스트용: 실제 호출 대신 fn(task, payload)의 결과를 쓴다 */
export function setAiMock(fn) { mock = fn; }

export const aiReady = () => !!mock || !!PROVIDER;
export function aiStatus() {
  if (mock) return { ready: true, provider: 'mock', text: '테스트용 가짜 AI' };
  if (!PROVIDER) {
    const why = wanted && !KEYS[wanted] ? `AI_PROVIDER=${wanted}인데 ${KEY_NAMES[wanted] || '해당 키'}가 비어 있어요` : 'AI 키가 없어요';
    return { ready: false, provider: null, text: `${why}. .env에 ANTHROPIC_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY 중 하나를 넣어 주세요.` };
  }
  return { ready: true, provider: PROVIDER, text: `${NAMES[PROVIDER]} (${MODELS[PROVIDER]})` };
}

export class AiError extends Error {
  constructor(kind, message) { super(message); this.kind = kind; }
}
const who = () => NAMES[PROVIDER] || 'AI';

/* ---------- 스키마: 한 가지로 쓰고 제공사 형식으로 바꾼다 ---------- */
// 중립 형식: { type:'object', properties } · { type:'array', items } · { type:'string'|'number'|'integer'|'boolean', enum?, nullable? }
// 객체의 모든 속성은 필수다. 없을 수 있는 값은 nullable로 표시한다.

function compile(s, p) {
  const T = (t) => (p === 'gemini' ? t.toUpperCase() : t);
  if (s.type === 'object') {
    const out = { type: T('object'), properties: {}, required: Object.keys(s.properties) };
    for (const [k, v] of Object.entries(s.properties)) out.properties[k] = compile(v, p);
    if (p === 'gemini') out.propertyOrdering = Object.keys(s.properties); else out.additionalProperties = false;
    return out;
  }
  if (s.type === 'array') return { type: T('array'), items: compile(s.items, p) };
  const { nullable, ...rest } = s;
  if (!nullable) return { ...rest, type: T(rest.type) };
  if (p === 'gemini') return { ...rest, type: T(rest.type), nullable: true };
  if (p === 'openai') return { ...rest, type: [rest.type, 'null'] };
  return { anyOf: [rest, { type: 'null' }] }; // claude
}

function parseJson(text) {
  const t = String(text || '').trim().replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '');
  try { return JSON.parse(t); } catch { throw new AiError('bad_output', `${who()}의 응답을 읽지 못했어요.`); }
}

/* ---------- 제공사별 호출 ---------- */

let anthropic = null;
// 안전 분류기가 요청을 거절했을 때 서버 쪽에서 다른 모델로 다시 실행하는 기능을 지원하는 모델
const CLAUDE_FALLBACK = new Set(['claude-fable-5-2', 'claude-fable-5-1', 'claude-opus-5-5', 'claude-opus-5', 'claude-sonnet-5-5']);

async function callClaude({ system, messages, schema, maxTokens, timeout }) {
  anthropic ||= new Anthropic();
  const body = {
    model: MODELS.claude, max_tokens: maxTokens, system, messages,
    output_config: { effort: 'low', format: { type: 'json_schema', schema: compile(schema, 'claude') } },
  };
  try {
    const res = CLAUDE_FALLBACK.has(MODELS.claude)
      ? await anthropic.beta.messages.create({ ...body, betas: ['server-side-fallback-2026-07-01'], fallbacks: 'default' }, { timeout, maxRetries: 0 })
      : await anthropic.messages.create(body, { timeout, maxRetries: 0 });
    if (res.stop_reason === 'refusal') throw new AiError('refusal', 'Claude가 이 요청에는 답하지 않았어요.');
    if (res.stop_reason === 'max_tokens') throw new AiError('bad_output', 'Claude의 응답이 중간에 끊겼어요.');
    return parseJson(res.content.filter((b) => b.type === 'text').map((b) => b.text).join(''));
  } catch (e) {
    if (e instanceof AiError) throw e;
    if (e instanceof Anthropic.AuthenticationError || e instanceof Anthropic.PermissionDeniedError) throw new AiError('auth', 'Claude 키가 올바르지 않아요. .env의 ANTHROPIC_API_KEY를 확인해 주세요.');
    if (e instanceof Anthropic.RateLimitError) throw new AiError('rate', 'Claude 사용 한도에 걸렸어요. 잠시 뒤에 다시 시도해 주세요.');
    if (e instanceof Anthropic.APIConnectionError) throw new AiError('network', 'Claude에 연결하지 못했어요.');
    if (e instanceof Anthropic.APIError) throw new AiError(e.status >= 500 ? 'server' : 'api', `Claude 오류 (${e.status}): ${e.message}`);
    throw new AiError('network', `Claude 호출 실패: ${e.message}`);
  }
}

async function post(url, headers, body, timeout) {
  let res;
  try {
    res = await fetch(url, { method: 'POST', headers: { 'content-type': 'application/json', ...headers }, body: JSON.stringify(body), signal: AbortSignal.timeout(timeout) });
  } catch (e) {
    throw new AiError('network', e.name === 'TimeoutError' ? `${who()}의 응답이 너무 늦어요.` : `${who()}에 연결하지 못했어요.`);
  }
  const data = await res.json().catch(() => ({}));
  if (res.ok) return data;
  const msg = data?.error?.message || `HTTP ${res.status}`;
  const reason = data?.error?.details?.map?.((d) => d.reason).join(' ') || '';
  if (res.status === 401 || res.status === 403 || /API_KEY_INVALID|API key not valid/i.test(`${reason} ${msg}`)) {
    throw new AiError('auth', `${who()} 키가 올바르지 않아요. .env의 ${KEY_NAMES[PROVIDER]}를 확인해 주세요.`);
  }
  if (res.status === 429 || res.status === 402) throw new AiError('rate', `${who()} 사용 한도에 걸렸어요. 잠시 뒤에 다시 시도해 주세요. (${msg})`);
  throw new AiError(res.status >= 500 ? 'server' : 'api', `${who()} 오류 (${res.status}): ${msg}`);
}

async function callOpenAI({ system, messages, schema, maxTokens, timeout }) {
  const data = await post('https://api.openai.com/v1/chat/completions', { authorization: `Bearer ${KEYS.openai}` }, {
    model: MODELS.openai,
    messages: [{ role: 'developer', content: system }, ...messages],
    response_format: { type: 'json_schema', json_schema: { name: 'result', strict: true, schema: compile(schema, 'openai') } },
    max_completion_tokens: maxTokens,
    reasoning_effort: env.OPENAI_REASONING_EFFORT || 'low',
  }, timeout);
  const ch = data.choices?.[0];
  if (ch?.message?.refusal || ch?.finish_reason === 'content_filter') throw new AiError('refusal', 'OpenAI가 이 요청에는 답하지 않았어요.');
  if (ch?.finish_reason === 'length') throw new AiError('bad_output', 'OpenAI의 응답이 중간에 끊겼어요.');
  return parseJson(ch?.message?.content);
}

async function callGemini({ system, messages, schema, maxTokens, timeout }) {
  const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(MODELS.gemini)}:generateContent`;
  const data = await post(url, { 'x-goog-api-key': KEYS.gemini }, {
    systemInstruction: { parts: [{ text: system }] },
    contents: messages.map((m) => ({ role: m.role === 'assistant' ? 'model' : 'user', parts: [{ text: m.content }] })),
    generationConfig: { responseMimeType: 'application/json', responseSchema: compile(schema, 'gemini'), maxOutputTokens: maxTokens },
  }, timeout);
  if (data.promptFeedback?.blockReason) throw new AiError('refusal', 'Gemini가 이 요청에는 답하지 않았어요.');
  const c = data.candidates?.[0];
  if (['SAFETY', 'PROHIBITED_CONTENT', 'BLOCKLIST', 'RECITATION', 'SPII'].includes(c?.finishReason)) throw new AiError('refusal', 'Gemini가 이 요청에는 답하지 않았어요.');
  if (c?.finishReason === 'MAX_TOKENS') throw new AiError('bad_output', 'Gemini의 응답이 중간에 끊겼어요.');
  return parseJson((c?.content?.parts || []).filter((p) => !p.thought && p.text).map((p) => p.text).join(''));
}

const CALL = { claude: callClaude, openai: callOpenAI, gemini: callGemini };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/**
 * AI에게 묻고 JSON으로 답을 받는다.
 * task: 어떤 Agent의 일인지 (로그 · 테스트용), payload: 테스트용 가짜 AI에게 넘길 구조화된 입력
 * check(result): 결과가 쓸 수 있는 모양인지 확인한다. false면 한 번 더 묻는다.
 */
export async function aiJson(task, { system, messages, schema, maxTokens = 8000, timeout = 60000, payload, check }) {
  if (mock) return mock(task, payload);
  if (!PROVIDER) throw new AiError('no_key', aiStatus().text);
  let last;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      // 생각(추론)에 쓰는 토큰도 이 한도에 들어가므로 넉넉하게 잡는다
      const out = await CALL[PROVIDER]({ system, messages, schema, maxTokens: Math.max(maxTokens, 6000), timeout });
      if (check && !check(out)) throw new AiError('bad_output', `${who()}의 응답이 요청한 형식과 달라요.`);
      return out;
    } catch (e) {
      last = e instanceof AiError ? e : new AiError('network', `${who()} 호출 실패: ${e.message}`);
      console.warn(`[ai:${task}] ${last.kind}: ${last.message}`);
      if (['auth', 'no_key', 'api', 'refusal'].includes(last.kind)) break; // 다시 해도 같은 결과
      await sleep(last.kind === 'rate' ? 4000 : 800);
    }
  }
  throw last;
}

/** 스키마를 짧게 쓰기 위한 도우미 */
export const S = {
  obj: (properties) => ({ type: 'object', properties }),
  arr: (items) => ({ type: 'array', items }),
  str: { type: 'string' },
  num: { type: 'number' },
  int: { type: 'integer' },
  bool: { type: 'boolean' },
  numOrNull: { type: 'number', nullable: true },
  strOrNull: { type: 'string', nullable: true },
  oneOf: (...values) => ({ type: 'string', enum: values }),
};
