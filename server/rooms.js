// 방 상태와 진행 흐름
// 01 방 만들기 → 02 초대·입장 → (03 의견 입력 → 04 내 조건 확인 → 05 후보 탐색·검증·조율 → 06 결과) × 여행지·숙소·음식점
//
// 말하고 듣는 일은 모두 AI Agent(agents.js)가, 장소 데이터는 Google Places(places.js)가, 통과·탈락·결론은 engine.js가 맡는다.

import './env.js';
import crypto from 'node:crypto';
import { STAGES, STAGE_LABEL, limitLabel } from './schema.js';
import * as E from './engine.js';
import * as A from './agents.js';
import * as P from './places.js';
import * as H from './hotels.js';
import * as F from './fx.js';
import * as G from './geo.js';
import { aiReady, aiStatus, AiError } from './ai.js';
import { notice, direction } from './notices.js';
import { buildView } from './view.js';

const FIGHT_DELAY = Number(process.env.FIGHT_DELAY_MS ?? 2400);
const COORD_DELAY = Number(process.env.COORD_DELAY_MS ?? 2000);
const MAX_ROUNDS = 3;      // 일반 모드 조율 횟수
const MAX_BEATS = 40;      // 파이터 모드 안전장치
const PICK_SIZE = 5;       // 일반 모드에서 보여 주는 추천 후보 수
const WANT_PASS = 3;       // 통과 후보가 이보다 적으면 개인에게 되묻는다
const DEST_COUNT = 8;      // 여행지 후보 수
const PLACE_COUNT = 10;    // 숙소 · 음식점 후보 수
const STAY_POOL = 24;      // 숙박 요금을 조회할 때 먼저 모으는 숙소 수 (요금이 확인된 곳을 앞세워 PLACE_COUNT곳으로 줄인다)
const REGION_KM = 12;      // 주소로 여행지 안인지 알 수 없는 숙소는 중심에서 이 거리 안일 때만 받는다
const MAX_ADULTS = 4;     // 숙박 요금을 조회하는 기준 인원의 상한 (객실 1개 기준)

const rooms = new Map();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const token = () => crypto.randomBytes(18).toString('base64url');

export class AppError extends Error {
  constructor(code, message) { super(message); this.code = code; }
}
const fail = (code, message) => { throw new AppError(code, message); };
/** AI · 장소 API 오류를 사용자에게 보일 오류로 바꾼다 */
const outside = (e) => (e instanceof AppError ? e : new AppError(e instanceof AiError ? 'ai' : e instanceof P.PlacesError || e instanceof H.HotelsError || e instanceof G.GeoError ? 'places' : 'server', e.message));

/* ---------- 방 · 참여자 ---------- */

function newRoomId() {
  const abc = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  for (;;) {
    const id = Array.from(crypto.randomBytes(4), (b) => abc[b % abc.length]).join('');
    if (!rooms.has(id)) return id;
  }
}

const newStage = (key) => ({
  key, phase: 'collect',   // collect → search → coord|fight → pick → (relax|tie|nomatch) → done
  questions: null,         // 질문 설계 Agent가 만든 질문지
  pool: [],                // 후보 탐색 Agent가 Google Places에서 가져온 후보
  matrix: new Map(),       // 필수조건 검증 결과: 후보 id → (조건 vkey → { status, value, basis })
  search: null, error: null, busy: false,
  coord: null, fight: null, pick: null, relax: null, tie: null, nomatch: null, ranking: null, result: null,
});

const newPartStage = () => ({
  method: null, answers: {}, chat: [], chatDone: false,
  conds: [], seq: 0, drafted: false, submitted: false, picks: null, ack: false, intervened: false, priv: [],
});

export function setupStatus() {
  const ai = aiStatus();
  return {
    ready: ai.ready && P.placesReady(), ai: ai.ready, aiText: ai.text, places: P.placesReady(), placesText: P.placesStatus(),
    hotels: H.hotelsReady(), hotelsText: H.hotelsStatus(), // 숙박 요금은 선택: 없으면 요금 조건이 미확인으로 남는다
  };
}

/** 여행 날짜: { checkIn:'YYYY-MM-DD', nights } → 확인해서 { checkIn, checkOut, nights } */
function parseTrip(trip) {
  if (!trip || !trip.checkIn) return null;
  const checkIn = String(trip.checkIn);
  const t = Date.parse(`${checkIn}T00:00:00Z`);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(checkIn) || Number.isNaN(t) || H.addDays(checkIn, 0) !== checkIn) fail('bad_trip', '여행 날짜를 다시 골라 주세요.');
  if (t < Date.now() - 36 * 3600 * 1000) fail('bad_trip', '여행 날짜는 오늘 이후로 골라 주세요.');
  const nights = Math.round(Number(trip.nights) || 1);
  if (nights < 1 || nights > 14) fail('bad_trip', '숙박은 1박부터 14박까지 고를 수 있어요.');
  return { checkIn, checkOut: H.addDays(checkIn, nights), nights };
}
/** 숙박 요금을 조회할 기준 인원 */
const adultsOf = (room) => Math.min(MAX_ADULTS, Math.max(1, room.parts.length));

export function createRoom({ title, deadline, origin, trip }) {
  if (!aiReady()) fail('setup', aiStatus().text);
  if (!P.placesReady()) fail('setup', P.placesStatus());
  const t = String(title || '').trim().slice(0, 24);
  if (!t) fail('bad_title', '여행 이름을 입력해 주세요.');
  const when = parseTrip(trip);
  if (H.hotelsReady() && !when) fail('bad_trip', '여행 날짜를 골라 주세요. 숙박 요금을 그 날짜로 조회해요.');
  const room = {
    id: newRoomId(), title: t, deadline: deadline ? String(deadline).slice(0, 40) : null,
    origin: String(origin || '').trim().slice(0, 20) || '서울', originPlace: undefined,
    trip: when,
    hostKey: token(), hostId: null, closed: false, mode: null,
    parts: [], stageIdx: 0, stages: {}, results: {}, picked: {}, cands: new Map(),
    listeners: new Set(), createdAt: Date.now(),
  };
  room.stages.dest = newStage('dest');
  rooms.set(room.id, room);
  prepareStage(room, 'dest');
  return room;
}

export const getRoom = (id) => rooms.get(String(id || '').toUpperCase());
export const partByToken = (room, t) => room.parts.find((p) => p.token === t);
const curKey = (room) => STAGES[room.stageIdx];
const hash = (salt, pw) => crypto.scryptSync(pw, salt, 32).toString('hex');

export function join(room, { name, password, wantFighter, hostKey }) {
  const n = String(name || '').trim().slice(0, 12);
  const pw = String(password || '');
  if (!n) fail('bad_name', '이름 또는 별명을 입력해 주세요.');
  if (!/^\d{4}$/.test(pw)) fail('bad_password', '비밀번호는 숫자 4자리로 입력해 주세요.');
  const old = room.parts.find((p) => p.name === n);
  if (old) {
    if (hash(old.salt, pw) !== old.hash) fail('wrong_password', '비밀번호가 맞지 않아요.');
    return old;
  }
  if (room.closed) fail('closed', '입장이 마감된 방이에요.');
  if (typeof wantFighter !== 'boolean') fail('need_mode', '파이터 모드를 원하는지 골라 주세요.');
  const salt = token();
  const p = {
    id: `p${room.parts.length + 1}`, name: n, salt, hash: hash(salt, pw), token: token(),
    isHost: !room.hostId && hostKey === room.hostKey,
    wantFighter, persona: { intensity: 5, tone: 5, style: '', set: false }, modeAck: false,
    st: Object.fromEntries(STAGES.map((k) => [k, newPartStage()])),
  };
  if (p.isHost) room.hostId = p.id;
  room.parts.push(p);
  emit(room);
  return p;
}

/* ---------- 실시간 전달 ---------- */

export function subscribe(room, pid, send) {
  const l = { pid, send };
  room.listeners.add(l);
  return () => room.listeners.delete(l);
}

export function emit(room) {
  for (const l of room.listeners) {
    try { l.send(buildView(room, l.pid)); } catch { /* 끊긴 연결은 close 이벤트에서 정리된다 */ }
  }
}

export const viewFor = (room, pid) => buildView(room, pid);

/* ---------- 질문 설계 Agent ---------- */

const context = (room, sk) => (sk === 'dest' ? `출발지는 ${room.origin}입니다.`
  : sk === 'stay' ? `여행지는 ${room.picked.dest.name}로 정해졌습니다.`
    : `여행지는 ${room.picked.dest.name}${room.picked.stay ? `, 숙소는 ${room.picked.stay.name}` : ''}로 정해졌습니다.`);

async function prepareStage(room, sk) {
  const st = room.stages[sk];
  if (st.busy || st.questions) return;
  st.busy = true; st.error = null;
  emit(room);
  try {
    const priced = sk === 'stay' && H.hotelsReady() && room.trip;
    st.questions = await A.designQuestions({
      stage: sk, origin: room.origin, dest: room.picked.dest?.name, stay: room.picked.stay?.name,
      trip: room.trip ? `${room.trip.checkIn} 체크인, ${room.trip.nights}박` : null,
      priceBasis: priced ? `객실 1개 · 성인 ${adultsOf(room)}명 기준 1박 최저가` : null,
    });
  } catch (e) {
    st.error = { step: 'questions', message: e.message };
  } finally {
    st.busy = false;
    emit(room);
  }
}

/* ---------- 03 의견 입력 ---------- */

const condsOf = (room, sk) => room.parts.flatMap((p) => p.st[sk].conds.filter((c) => c.level));

function inputStage(room, p, stage) {
  const sk = curKey(room);
  if (stage !== sk) fail('stage', '지금 정하는 단계가 아니에요.');
  const st = room.stages[sk];
  const ps = p.st[sk];
  if (ps.submitted) fail('submitted', '이미 조건을 보냈어요.');
  if (!st.questions) fail('preparing', 'Agent가 질문을 준비하고 있어요. 잠시만 기다려 주세요.');
  return { sk, ps, st };
}

function setAnswer(room, p, { stage, key, values, none, custom }) {
  const { ps, st } = inputStage(room, p, stage);
  const q = st.questions.find((x) => x.key === key);
  if (!q) fail('bad_key', '없는 질문이에요.');
  const prev = ps.answers[key];
  const text = String(custom ?? '').trim().slice(0, 60);
  if (text) {
    // 직접 입력: 해석은 조건을 정리할 때 대리인 Agent가 한다
    ps.answers[key] = q.multi && prev && !prev.none ? { values: prev.values || [], customs: [...new Set([...(prev.customs || []), text])] } : { values: [], customs: [text] };
  } else if (none) {
    ps.answers[key] = { none: true };
  } else {
    const ok = (Array.isArray(values) ? values : []).filter((v) => q.options.includes(v));
    if (!ok.length) fail('bad_value', '선택지를 골라 주세요.');
    ps.answers[key] = { values: q.multi ? ok : [ok[0]], customs: q.multi ? (prev?.customs || []) : [] };
  }
  ps.drafted = false;
}

async function agentTurn(room, p, sk) {
  const ps = p.st[sk];
  const r = await A.chatReply({
    name: p.name, stage: sk, context: context(room, sk),
    questions: room.stages[sk].questions, answered: Object.keys(ps.answers), chat: ps.chat,
  });
  ps.chat.push({ role: 'agent', text: String(r.reply).trim() });
  ps.chatDone = !!r.done;
}

async function setMethod(room, p, { stage, method }) {
  const { sk, ps } = inputStage(room, p, stage);
  if (method !== 'chat') { ps.method = 'quick'; return; }
  if (!ps.chat.length) await agentTurn(room, p, sk).catch((e) => { throw outside(e); });
  ps.method = 'chat';
}

async function chat(room, p, { stage, text }) {
  const { sk, ps } = inputStage(room, p, stage);
  const t = String(text || '').trim().slice(0, 300);
  if (!t) fail('empty', '내용을 입력해 주세요.');
  ps.chat.push({ role: 'user', text: t });
  ps.drafted = false; ps.chatDone = false;
  try { await agentTurn(room, p, sk); } catch (e) {
    ps.chat.pop(); // 답을 받지 못한 말은 되돌려, 다시 보낼 수 있게 한다
    throw outside(e);
  }
}

async function more(room, p, { stage }) {
  const { sk, ps } = inputStage(room, p, stage);
  ps.chat.push({ role: 'user', text: '더 할 얘기가 있어요.' });
  ps.drafted = false; ps.chatDone = false;
  try { await agentTurn(room, p, sk); } catch (e) { ps.chat.pop(); throw outside(e); }
  ps.method = 'chat';
}

/** 04 Agent가 정리한 내 조건: 질문지 답변과 대화를 대리인 Agent가 조건 목록으로 정리한다 */
async function summarize(room, p, { stage }) {
  const { sk, ps, st } = inputStage(room, p, stage);
  // 질문지에서 고른 답을 하나씩 넘긴다. "상관없어요"로 답한 질문은 조건이 아니므로 넘기지 않는다
  const recap = st.questions.flatMap((q) => {
    const a = ps.answers[q.key];
    return !a || a.none ? [] : [...(a.values || []), ...(a.customs || [])].filter(Boolean).map((v) => ({ q: q.q, a: v }));
  });
  let found;
  try { found = await A.extractConditions({ name: p.name, stage: sk, context: context(room, sk), recap, chat: ps.chat }); } catch (e) { throw outside(e); }
  // 질문지에서 고른 답은 내 조건에 반드시 나와야 한다. AI가 정리하면서 빠뜨린 답은 고른 말 그대로 조건으로 넣는다
  // (AI가 "당연한 답"이라며 빼는 일이 있었다. 넣을지 말지는 AI가 아니라 사용자가 고른 것으로 정한다)
  const flat = (s) => String(s || '').replace(/s+/g, '');
  const covers = (f, i) => {
    const text = flat(recap[i].a);
    const label = flat(f.limit ? limitLabel(f.limit) : f.label);
    return f.from === i || (label.length >= 2 && (text.includes(label) || label.includes(text)));
  };
  const ordered = [];
  recap.forEach((r, i) => {
    const mine = found.filter((f) => f.from === i);
    if (mine.length) ordered.push(...mine);
    else if (!found.some((f) => covers(f, i))) ordered.push({ label: r.a.slice(0, 40), type: 'want', limit: null });
  });
  ordered.push(...found.filter((f) => !(f.from >= 0 && f.from < recap.length)));
  const old = new Map(ps.conds.map((c) => [c.label, c]));
  const seen = new Set();
  ps.conds = [];
  for (const f of ordered) {
    const label = f.limit ? limitLabel(f.limit) : f.label;
    if (seen.has(label)) continue;
    seen.add(label);
    const prev = old.get(label);
    ps.seq += 1;
    ps.conds.push({
      id: prev?.id || `${p.id}.${sk}.${ps.seq}`, pid: p.id, stage: sk, label, vkey: label,
      // 꼭 지켜요 / 양보 가능해요는 사용자가 직접 고른다. Agent가 미리 골라 두지 않는다
      type: f.type, limit: f.limit, level: prev ? prev.level : null,
    });
  }
  ps.drafted = true;
}

function setLevel(room, p, { stage, condId, level }) {
  const { ps } = inputStage(room, p, stage);
  const c = ps.conds.find((x) => x.id === condId);
  if (!c || !['must', 'flex'].includes(level)) fail('bad_cond', '조건을 찾을 수 없어요.');
  c.level = level;
}

function submit(room, p, { stage }) {
  const { ps } = inputStage(room, p, stage);
  if (!ps.drafted) fail('not_ready', '조건을 먼저 정리해 주세요.');
  if (ps.conds.some((c) => !c.level)) fail('need_level', '조건마다 하나씩 골라 주세요.');
  ps.submitted = true;
  maybeStart(room);
}

/* ---------- 모드 결정 · 조율 시작 ---------- */

function close(room, p) {
  if (!p.isHost) fail('host_only', '방을 만든 사람만 입장을 마감할 수 있어요.');
  if (room.closed) return;
  if (room.parts.length < 2) fail('too_few', '두 명 이상 들어와야 마감할 수 있어요.');
  room.closed = true;
  // 참여자 모두가 원할 때만 파이터 모드. 한 명이라도 원하지 않으면 일반 모드
  room.mode = room.parts.every((x) => x.wantFighter) ? 'fighter' : 'normal';
  maybeStart(room);
}

/** 글로 직접 정한 말투: 한 줄, 30자까지 */
const cleanStyle = (v) => String(v ?? '').split(/\s+/).join(' ').trim().slice(0, 30);

function setPersona(room, p, { intensity, tone, style }) {
  const st = room.stages[curKey(room)];
  if (st.phase !== 'collect') fail('fighting', '조율이 시작된 뒤에는 대리인에게 말을 걸어 바꿀 수 있어요.');
  if (![intensity, tone].every((v) => Number.isFinite(Number(v)))) fail('bad_persona', '0~10 사이로 골라 주세요.');
  const clamp = (v) => Math.max(0, Math.min(10, Math.round(Number(v))));
  p.persona = { intensity: clamp(intensity), tone: clamp(tone), style: cleanStyle(style), set: true };
  maybeStart(room);
}

async function preview(room, p, { intensity, tone, style }) {
  const clamp = (v) => Math.max(0, Math.min(10, Math.round(Number(v) || 0)));
  try { return { text: await A.previewLine({ intensity: clamp(intensity), tone: clamp(tone), style: cleanStyle(style) }) }; } catch (e) { throw outside(e); }
}

function maybeStart(room) {
  const sk = curKey(room);
  const st = room.stages[sk];
  if (st.phase !== 'collect' || !room.closed) return;
  if (!room.parts.every((p) => p.st[sk].submitted)) return;
  if (room.mode === 'fighter' && !room.parts.every((p) => p.persona.set)) return;
  st.phase = 'search';
  if (room.mode === 'fighter') st.fight = { ...E.newFight(), seq: 0, busy: false, prefix: [] };
  else st.coord = { round: 0, status: 'search', asks: {}, declined: new Set(), busy: false };
  runSearch(room, sk);
}

/* ---------- 05 후보 탐색 Agent · 필수조건 검증 ---------- */

async function findCandidates(room, sk, conds) {
  if (sk === 'dest') {
    // 지명의 위치는 OpenStreetMap에 묻는다 (geo.js). 여행지 단계에는 평점 · 가격이 필요 없으므로
    // Google Places의 하루 한도는 숙소 · 음식점 검색에 남겨 둔다. OpenStreetMap에서 못 찾았을 때만 Google Places에 묻는다
    const errors = [];
    const locate = async (query, opts) => {
      try { const hit = await G.findPlace(query, opts); if (hit) return hit; } catch (e) { errors.push(e); }
      try { return await P.findPlace(query); } catch (e) { errors.push(e); return null; }
    };
    const origin = room.originPlace === undefined ? locate(room.origin, { any: true }) : null; // AI가 여행지를 고르는 동안 함께 찾는다
    const proposed = await A.proposeDestinations({ origin: room.origin, conds, count: DEST_COUNT });
    if (origin) {
      const o = await origin;
      if (o || !errors.length) room.originPlace = o; // 오류로 못 찾았으면 다음에 다시 찾는다
    }
    const from = room.originPlace?.location;
    // AI가 제안한 여행지가 실제로 있는 곳인지 지도에서 확인하고 위치를 붙인다
    const found = await Promise.all(proposed.map(async (d) => {
      const place = await locate(d.query);
      if (!place?.location) return null;
      return { ...place, name: String(d.name).trim().slice(0, 20), stage: 'dest', distanceKm: P.distanceKm(from, place.location) };
    }));
    const uniq = new Map();
    for (const c of found) if (c && !uniq.has(c.id) && c.id !== room.originPlace?.id) uniq.set(c.id, c);
    // 지도가 응답하지 않아 한 곳도 확인하지 못했으면, 후보가 없다고 하지 않고 그 오류를 알린다
    if (!uniq.size && errors.length) throw errors[0];
    return [...uniq.values()].slice(0, DEST_COUNT);
  }
  const dest = room.picked.dest;
  const stay = sk === 'food' ? room.picked.stay : null;
  const queries = await A.planSearch({ stage: sk, dest: dest.name, stay: stay?.name, conds });
  // 음식점은 정해진 숙소 근처에서, 숙소는 여행지 전체에서 찾는다
  const center = stay?.location || dest.location;
  let priced = sk === 'stay' && H.hotelsReady() && !!room.trip;
  // 여행지 안인가: 여행지의 행정 구역 경계(OpenStreetMap)를 알면 그 안인지로, 모르면 중심에서의 거리로 가른다
  const inDest = (c, km = REGION_KM) => (dest.area ? G.inArea(dest.area, c.location) : P.distanceKm(center, c.location) <= km);
  if (priced) {
    // 숙소는 Google 호텔에서만 찾는다. 이름 · 좌표 · 요금 · 평점 · 시설이 모두 거기에 있어서 Google Places를 부를 필요가 없다
    // (Google Places의 하루 한도는 음식점 검색에 남겨 둔다)
    const trip = { checkIn: room.trip.checkIn, nights: room.trip.nights, adults: adultsOf(room) };
    try {
      const stays = (await H.searchStays({ queries, ...trip })).filter((c) => inDest(c));
      if (stays.length >= 3) { room.stayPriced = true; return stays.slice(0, PLACE_COUNT); }
    } catch (e) {
      if (!(e instanceof H.HotelsError)) throw e;
      // Google 호텔을 못 쓰면(월 한도 등) 지도 검색으로 대신한다. 요금은 없으므로 요금 조건은 미확인이 된다
      console.warn(`[stay] Google 호텔을 쓰지 못해 Google Places로 숙소를 찾아요: ${e.message}`);
      priced = false;
    }
    // 여행지 안의 숙소가 3곳이 안 되면 아래에서 지도 검색 결과와 합친다
  }
  const pool = await P.searchPlaces(sk, queries, center, stay?.location ? 8000 : 25000, priced ? STAY_POOL : sk === 'stay' ? PLACE_COUNT + 6 : PLACE_COUNT);
  // 해외에서는 가격대가 현지 통화로 내려온다. 실제 환율로 환산한 금액을 붙여 원화 예산 조건과 대조할 수 있게 한다
  await F.attachHome(pool);
  if (sk !== 'stay') return pool;
  // 숙소는 정해진 여행지 안이어야 한다. 직선거리만으로는 이웃 지역(강릉 ↔ 평창)이 섞이므로 주소로 확인하고,
  // 주소로 알 수 없으면 중심에서 가까운 곳만 받는다.
  // 해외는 주소가 현지 표기(예: "Chuo Ward, Fukuoka")라 여행지 이름이 들어 있지 않아 주소로 가를 수 없다.
  // 그때는 지도 검색 결과가 퍼져 있는 범위까지를 여행지로 본다 (섬이나 넓은 휴양지는 숙소가 중심에서 멀다)
  const named = pool.some((c) => c.address && c.address.includes(dest.name));
  const reach = named ? REGION_KM : Math.max(REGION_KM, ...pool.map((c) => P.distanceKm(center, c.location) ?? 0));
  const inRegion = (c) => (c.address && c.address.includes(dest.name)) || inDest(c, reach);
  const settle = (list, all) => (list.length >= 3 ? list : all).slice(0, PLACE_COUNT); // 너무 적게 남으면 걸러 내지 않는다
  if (!priced) return settle(pool.filter(inRegion), pool);

  // 숙박 요금: 같은 검색어를 Google 호텔에서 여행 날짜로 조회해 후보에 붙인다
  const { extra } = await H.attachPrices(pool, { queries, checkIn: room.trip.checkIn, nights: room.trip.nights, adults: adultsOf(room) });
  room.stayPriced = true;
  const both = pool.filter((c) => c.stayPrice && inRegion(c));
  // Google 호텔에만 있는 숙소는 주소가 없으므로 중심에서 가까운 곳만 받는다
  // (지도에서 하나씩 다시 찾으면 주소를 붙일 수 있지만, Google Places 하루 사용 한도를 아끼려고 하지 않는다)
  const only = extra.filter(inRegion);
  // 순서: 양쪽에 다 있고 요금이 확인된 곳 → Google 호텔에만 있는 요금 확인된 곳 → 요금을 못 찾은 곳
  const ordered = [...both, ...only, ...pool.filter((c) => !c.stayPrice && inRegion(c))];
  return settle(ordered, [...ordered, ...pool.filter((c) => !inRegion(c))]);
}

function say(room, sk, mv) {
  const f = room.stages[sk].fight;
  if (!f) return;
  f.seq += 1;
  f.msgs.push({ id: f.seq, who: mv.who, kind: mv.kind || (mv.who === 'coord' ? 'coord' : 'agent'), text: mv.text ?? notice(mv) });
  if (mv.who !== 'coord') f.spoke[mv.who] = (f.spoke[mv.who] || 0) + 1;
}

async function runSearch(room, sk) {
  const st = room.stages[sk];
  if (st.busy || st.phase !== 'search') return;
  st.busy = true; st.error = null;
  let ok = false;
  try {
    const conds = condsOf(room, sk);
    if (!st.pool.length) {
      st.search = { step: 'find' };
      say(room, sk, { who: 'coord', type: 'searching', stage: sk });
      emit(room);
      const pool = await findCandidates(room, sk, conds);
      if (pool.length < 2) fail('no_cands', `${STAGE_LABEL[sk]} 후보를 충분히 찾지 못했어요. 다시 시도해 주세요.`);
      st.pool = pool;
      for (const c of pool) room.cands.set(c.id, c);
    }
    st.search = { step: 'verify' };
    say(room, sk, { who: 'coord', type: 'verifying', n: st.pool.length });
    emit(room);
    // 같은 조건을 여러 사람이 냈으면 한 번만 검증한다
    const uniq = [...new Map(conds.map((c) => [c.vkey, { key: c.vkey, label: c.label, type: c.type, limit: c.limit }])).values()];
    st.matrix = await A.verify({ stage: sk, origin: room.origin, dest: room.picked.dest?.name, cands: st.pool, conds: uniq });
    st.search = { step: 'done' };
    ok = true;
  } catch (e) {
    st.error = { step: 'search', message: e.message };
  } finally {
    st.busy = false;
  }
  if (!ok) { emit(room); return; }
  if (room.mode === 'fighter') {
    st.phase = 'fight';
    st.fight.alive = st.pool.map((c) => c.id);
    runFight(room, sk);
  } else {
    st.phase = 'coord';
    runCoord(room, sk);
  }
}

/** 숫자 한도를 푼다. 값을 아는 후보는 바로 다시 판정되고, 값 없이 위반으로 판정됐던 칸은 미확인이 된다 */
function loosen(room, sk, c, value) {
  const st = room.stages[sk];
  const key = `${c.vkey}#${c.id}`; // 같은 조건을 낸 다른 사람의 판정은 건드리지 않는다
  for (const row of st.matrix.values()) {
    const cell = row.get(c.vkey);
    if (!cell) continue;
    row.set(key, cell.value == null && cell.status === 'violate' ? { status: 'unknown', value: null, basis: '한도가 바뀌어 다시 확인이 필요해요' } : { ...cell });
  }
  c.vkey = key;
  c.limit = { ...c.limit, value };
  c.label = limitLabel(c.limit);
}

/* ---------- 05 일반 모드 조율 ---------- */

async function runCoord(room, sk) {
  const st = room.stages[sk];
  const co = st.coord;
  if (co.busy) return;
  co.busy = true;
  try {
    while (st.phase === 'coord') {
      co.round = Math.min(co.round + 1, MAX_ROUNDS);
      co.status = 'compare';
      emit(room);
      await sleep(COORD_DELAY);
      const conds = condsOf(room, sk);
      const pass = E.passSet(st.matrix, st.pool, conds);
      if (!pass.length) { startRelax(room, sk); return; }  // 갈림길: 통과 후보 없음
      if (co.round < MAX_ROUNDS && pass.length < WANT_PASS) {
        const asks = E.findAsks(st.matrix, st.pool, conds, co.declined);
        if (asks.length) {                                 // 갈림길: 개인에게만 되묻기
          co.asks = Object.fromEntries(asks.map((a) => [a.pid, a]));
          co.status = 'ask';
          emit(room);
          return;
        }
      }
      // 갈림길: 추천 진행
      st.pick = { cands: E.rankByScore(st.matrix, pass, conds).slice(0, PICK_SIZE).map((c) => c.id) };
      st.phase = 'pick';
      emit(room);
      return;
    }
  } finally {
    co.busy = false;
  }
}

function askAnswer(room, p, { accept }) {
  const sk = curKey(room);
  const st = room.stages[sk];
  const ask = st.phase === 'coord' && st.coord.asks[p.id];
  if (!ask) fail('no_ask', '답할 질문이 없어요.');
  const c = p.st[sk].conds.find((x) => x.id === ask.condId);
  if (accept && c) {
    if (ask.action === 'loosen') loosen(room, sk, c, ask.value); else c.level = 'flex';
  } else {
    st.coord.declined.add(ask.condId);
  }
  delete st.coord.asks[p.id];
  if (!Object.keys(st.coord.asks).length) runCoord(room, sk);
}

/* ---------- 06 후보 선택 · 추천 순위 ---------- */

function picks(room, p, { ids }) {
  const sk = curKey(room);
  const st = room.stages[sk];
  if (st.phase !== 'pick') fail('phase', '지금은 후보를 고르는 단계가 아니에요.');
  const ok = [...new Set(Array.isArray(ids) ? ids : [])].filter((id) => st.pick.cands.includes(id));
  if (!ok.length) fail('need_pick', '괜찮은 곳을 한 곳 이상 골라 주세요.');
  p.st[sk].picks = ok;
  if (!room.parts.every((x) => x.st[sk].picks)) return;

  const conds = condsOf(room, sk);
  const ranking = st.pick.cands
    .map((id, i) => ({ id, i, picks: room.parts.filter((x) => x.st[sk].picks.includes(id)).length, ...E.score(st.matrix, room.cands.get(id), conds) }))
    .sort((a, b) => b.picks - a.picks || b.s - a.s || a.i - b.i)   // 선택 수가 먼저, 같으면 조건 일치도
    .map(({ i, ...r }) => r);
  st.ranking = ranking;
  const top = ranking.filter((r) => r.picks === ranking[0].picks && r.s === ranking[0].s);
  if (sk === 'food' || top.length === 1) {
    // 음식점은 마지막 단계라 넘길 것이 없으므로 동률이어도 순위만 보여 준다
    finish(room, sk, { candId: ranking[0].id, how: 'rank', score: { s: ranking[0].s, t: ranking[0].t } });
  } else {
    startTie(room, sk, top.map((r) => r.id), { s: top[0].s, t: top[0].t });
  }
}

/* ---------- 동률 (3.1) ---------- */

function startTie(room, sk, ids, score) {
  const st = room.stages[sk];
  st.phase = 'tie';
  st.tie = { cands: ids, votes: {}, method: null, score };
}

function tieVote(room, p, { method }) {
  const sk = curKey(room);
  const st = room.stages[sk];
  if (st.phase !== 'tie' || st.tie.method) fail('phase', '지금은 투표할 수 없어요.');
  if (!['talk', 'random'].includes(method)) fail('bad_vote', '방법을 골라 주세요.');
  st.tie.votes[p.id] = method;
  if (Object.keys(st.tie.votes).length < room.parts.length) return;
  const n = Object.values(st.tie.votes).filter((v) => v === 'random').length;
  if (n > room.parts.length - n) {
    const id = st.tie.cands[crypto.randomInt(st.tie.cands.length)];
    finish(room, sk, { candId: id, how: 'random', score: st.tie.score });
  } else {
    st.tie.method = 'talk'; // 투표도 동률이면 직접 대화하기
  }
}

function hostPick(room, p, { candId }) {
  if (!p.isHost) fail('host_only', '방을 만든 사람이 정해진 곳을 입력해요.');
  const sk = curKey(room);
  const st = room.stages[sk];
  const allowed = st.phase === 'tie' && st.tie.method === 'talk' ? st.tie.cands
    : st.phase === 'nomatch' ? st.nomatch.near.map((n) => n.id) : null;
  if (!allowed) fail('phase', '지금은 입력할 수 없어요.');
  if (!allowed.includes(candId)) fail('bad_cand', '보이는 후보 중에서 골라 주세요.');
  finish(room, sk, { candId, how: st.phase === 'tie' ? 'talk' : 'nomatch', score: E.score(st.matrix, room.cands.get(candId), condsOf(room, sk)) });
}

/* ---------- 통과하는 후보가 없을 때 (4.4) ---------- */

const mustsOf = (ps) => ps.conds.filter((c) => c.level === 'must');

function startRelax(room, sk) {
  const st = room.stages[sk];
  st.phase = 'relax';
  st.relax = { round: (st.relax?.round || 0) + 1, answers: {} };
  for (const p of room.parts) if (!mustsOf(p.st[sk]).length) st.relax.answers[p.id] = { changed: false }; // 풀 조건이 없는 사람에게는 묻지 않는다
  emit(room);
}

function relax(room, p, { changes }) {
  const sk = curKey(room);
  const st = room.stages[sk];
  if (st.phase !== 'relax' || st.relax.answers[p.id]) fail('phase', '지금은 조건을 풀 수 없어요.');
  let changed = false;
  for (const ch of Array.isArray(changes) ? changes : []) {
    const c = mustsOf(p.st[sk]).find((x) => x.id === ch.condId);
    if (!c) continue;
    if (ch.action === 'flex') { c.level = 'flex'; changed = true; }
    if (ch.action === 'loosen' && c.limit) { loosen(room, sk, c, E.relaxValue(st.matrix, st.pool, condsOf(room, sk), c)); changed = true; }
  }
  st.relax.answers[p.id] = { changed };
  if (Object.keys(st.relax.answers).length < room.parts.length) return;

  const conds = condsOf(room, sk);
  const any = Object.values(st.relax.answers).some((a) => a.changed);
  if (E.passSet(st.matrix, st.pool, conds).length) {
    if (room.mode === 'fighter') {
      st.phase = 'fight';
      refight(room, sk, []);
      runFight(room, sk);
    } else {
      st.phase = 'coord';
      runCoord(room, sk);
    }
  } else if (any) {
    startRelax(room, sk);   // 풀었는데도 없으면 다시 묻는다
  } else {
    st.phase = 'nomatch';   // 아무도 풀지 않으면 더 묻지 않는다
    st.nomatch = { near: E.nearest(st.matrix, st.pool, conds).map((n) => ({ id: n.cand.id, violated: n.violated.map((c) => c.label) })) };
  }
}

/* ---------- 05 파이터 모드 ---------- */

const fightCtx = (room, sk) => ({
  stage: sk, m: room.stages[sk].matrix, pool: room.stages[sk].pool, f: room.stages[sk].fight, maxBeats: MAX_BEATS,
  parts: room.parts.map((p) => ({ id: p.id, name: p.name, persona: p.persona, conds: p.st[sk].conds.filter((c) => c.level) })),
});

/** 한 장면의 발언을 만든다. 조율 Agent의 안내는 사실 그대로, 대리인의 말은 AI가 각자의 설정에 맞춰 쓴다 */
async function renderBeat(room, sk, moves) {
  const f = room.stages[sk].fight;
  const by = new Map(room.parts.map((p) => [p.id, p]));
  const lines = [];
  moves.forEach((mv, i) => {
    if (mv.who === 'coord') { mv.text = notice(mv); return; }
    const p = by.get(mv.who);
    lines.push({ i, speaker: p.name, intensity: p.persona.intensity, tone: p.persona.tone, style: p.persona.style, direction: direction(mv) });
  });
  if (!lines.length) return;
  const recent = f.msgs.slice(-6).map((m) => `${m.who === 'coord' ? '조율 Agent' : `${by.get(m.who).name}의 대리인`}: ${m.text}`);
  const out = await A.writeLines({ stage: sk, lines, recent });
  for (const l of lines) moves[l.i].text = out.get(l.i);
}

async function runFight(room, sk) {
  const st = room.stages[sk];
  const f = st.fight;
  if (f.busy) return;
  f.busy = true; st.error = null;
  try {
    while (st.phase === 'fight') {
      if (!f.queue.length) {
        const epoch = f.epoch;
        const snap = { phase: f.phase, beats: f.beats, rechecked: f.rechecked, favorite: { ...f.favorite } };
        const moves = [...f.prefix, ...E.planBeat(fightCtx(room, sk))];
        if (!moves.length) break;
        try { await renderBeat(room, sk, moves); } catch (e) {
          // AI가 답하지 못했다: 계획을 되돌리고 멈춘다. 화면에서 "다시 시도"를 누르면 같은 장면부터 이어 간다
          if (f.epoch === epoch) Object.assign(f, snap);
          st.error = { step: 'fight', message: e.message };
          emit(room);
          return;
        }
        if (f.epoch !== epoch) continue;   // 그 사이 조건이 바뀌었으면 계획을 버린다
        f.prefix = [];
        f.queue = moves;
      }
      const epoch = f.epoch;
      await sleep(FIGHT_DELAY);
      if (f.epoch !== epoch || st.phase !== 'fight') continue;
      const mv = f.queue.shift();
      say(room, sk, mv);
      const e = mv.effect;
      if (e?.out) {
        for (const id of e.out) f.out[id] = e.why;
        f.alive = f.alive.filter((id) => !e.out.includes(id));
      }
      if (e?.pending?.type === 'result') finish(room, sk, { candId: e.pending.id, how: 'fight', score: e.pending.score });
      else if (e?.pending?.type === 'tie') startTie(room, sk, e.pending.ids, e.pending.score);
      else if (e?.pending?.type === 'empty') { startRelax(room, sk); continue; }
      emit(room);
    }
  } finally {
    f.busy = false;
  }
}

/** 조건이나 설정이 바뀌었을 때: 계획해 둔 발언을 버리고 후보를 다시 확인한다. head는 다음 장면 맨 앞에 넣을 수 */
function refight(room, sk, head) {
  const st = room.stages[sk];
  const f = st.fight;
  f.epoch += 1;
  f.queue = [];
  const revived = E.recomputeAlive(st.matrix, f, st.pool, condsOf(room, sk));
  if (f.phase !== 'open') f.phase = 'must';
  f.rechecked = true;
  f.beats = 0;
  const name = (id) => room.cands.get(id).name;
  // 앞선 개입의 안내가 아직 대화방에 나가지 않았으면 함께 내보낸다 (두 사람이 연달아 개입한 경우)
  const waiting = f.prefix.filter((m) => m.type !== 'recheck');
  f.prefix = [...waiting, ...head, { who: 'coord', type: 'recheck', revived: revived.map(name), names: f.alive.map(name) }];
}

async function intervene(room, p, { text }) {
  const sk = curKey(room);
  const st = room.stages[sk];
  const ps = p.st[sk];
  const t = String(text || '').trim().slice(0, 200);
  if (!t) fail('empty', '내용을 입력해 주세요.');
  const guard = () => {
    if (room.mode !== 'fighter' || st.phase !== 'fight') fail('phase', '지금은 개입할 수 없어요.');
    if (ps.intervened) fail('used', '이번 단계의 개입을 이미 썼어요.');
  };
  guard();
  const conds = ps.conds.filter((c) => c.level);
  let parsed;
  try { parsed = await A.parseIntervention({ text: t, conds, persona: p.persona }); } catch (e) { throw outside(e); }
  guard(); // 해석을 기다리는 사이 싸움이 끝났을 수 있다

  // 대리인 Agent는 요청을 옮기기만 한다. 받아들일지는 여기서 규칙으로 정한다 (4.3):
  // 내 조건을 풀어 주는 것과 주장 강도·말투를 바꾸는 것만 된다.
  const applied = [];
  const denied = [];
  const changes = [];
  let personaChanged = false;
  const clamp = (v) => Math.max(0, Math.min(10, Math.round(v)));
  for (const op of parsed.ops || []) {
    const c = conds[op.cond];
    if (op.op === 'loosen') {
      if (!c || !c.limit || !(op.value > 0)) { denied.push('바꿀 숫자 조건을 찾지 못했어요'); continue; }
      const looser = c.limit.dir === 'min' ? op.value < c.limit.value : op.value > c.limit.value;
      if (!looser) { denied.push(`‘${c.label}’을 더 세게 바꿀 수는 없어요`); continue; }
      const old = c.label;
      loosen(room, sk, c, op.value);
      changes.push(`‘${old}’ → ‘${c.label}’`);
      applied.push(`‘${old}’ → ‘${c.label}’`);
    } else if (op.op === 'to_flex') {
      if (!c) { denied.push('바꿀 조건을 찾지 못했어요'); continue; }
      if (c.level === 'flex') { denied.push(`‘${c.label}’은 이미 양보 가능해요로 되어 있어요`); continue; }
      c.level = 'flex';
      changes.push(`‘${c.label}’ 조건을 꼭 지켜요에서 양보 가능해요로`);
      applied.push(`‘${c.label}’ → 양보 가능해요`);
    } else if (op.op === 'to_must') {
      denied.push('양보 가능해요를 꼭 지켜요로 바꿀 수는 없어요');
    } else if (op.op === 'add') {
      denied.push('새 조건은 추가할 수 없어요');
    } else if (op.op === 'intensity' || op.op === 'tone') {
      if (!Number.isFinite(op.level)) continue;
      const v = clamp(op.level);
      if (p.persona[op.op] === v) continue;
      p.persona[op.op] = v;
      if (op.op === 'tone') p.persona.style = ''; // 숫자로 다시 정하면 직접 쓴 말투는 지운다
      personaChanged = true;
      applied.push(`${op.op === 'intensity' ? '주장 강도' : '말투'} ${v}`);
    } else if (op.op === 'style') {
      const s = cleanStyle(op.text);
      if (!s || s === p.persona.style) continue;
      p.persona.style = s;
      personaChanged = true;
      applied.push(`말투 “${s}”`);
    }
  }

  if (!applied.length) {
    // 반영되지 않은 요청은 개입 횟수로 세지 않는다
    const why = denied.length ? ` (${[...new Set(denied)].join(', ')})` : '';
    ps.priv.push({ after: st.fight.seq, mine: t, reply: `그건 지금 바꿀 수 없어요.${why} 조건을 풀어 주는 것과 주장 강도·말투를 바꾸는 것만 할 수 있어요.`, ok: false });
    return;
  }
  ps.intervened = true;
  const head = [];
  if (changes.length) head.push({ who: p.id, type: 'change', changes });
  if (personaChanged) head.push({ who: 'coord', type: 'persona', owner: p.name, intensity: p.persona.intensity, tone: p.persona.tone, style: p.persona.style });
  const note = denied.length ? ` 다만 ${[...new Set(denied)].join(', ')}.` : '';
  ps.priv.push({ after: st.fight.seq, mine: t, reply: `반영했어요: ${applied.join(', ')}.${note}`, ok: true });
  refight(room, sk, head);
  runFight(room, sk);
}

/* ---------- 단계 마무리 · 다시 시도 ---------- */

function finish(room, sk, { candId, how, score }) {
  const st = room.stages[sk];
  st.phase = 'done';
  const cand = room.cands.get(candId);
  const conds = condsOf(room, sk);
  st.result = {
    candId, how, score: score || null, ranking: st.ranking, tied: st.tie ? st.tie.cands : null,
    // 꼭 지켜요 조건 중 데이터로 확인하지 못한 것: 직접 확인하도록 알린다
    unknown: E.mustUnknowns(st.matrix, cand, conds).map((c) => ({ pid: c.pid, label: c.label })),
  };
  room.results[sk] = st.result;
  room.picked[sk] = cand;
  if (room.stageIdx < STAGES.length - 1) {
    room.stageIdx += 1;
    const next = STAGES[room.stageIdx];
    room.stages[next] = newStage(next);
    prepareStage(room, next); // 정해진 곳에 맞춰 다음 질문지를 만든다
  }
}

function ack(room, p, { stage }) {
  if (!room.results[stage]) fail('no_result', '아직 결과가 없어요.');
  p.st[stage].ack = true;
}

function retry(room) {
  const sk = curKey(room);
  const st = room.stages[sk];
  if (!st.error) return;
  const { step } = st.error;
  st.error = null;
  if (step === 'questions') prepareStage(room, sk);
  else if (step === 'search') runSearch(room, sk);
  else if (step === 'fight') runFight(room, sk);
}

/* ---------- 행동 처리 ---------- */

const ACTIONS = {
  method: setMethod, answer: setAnswer, chat, more, summarize, level: setLevel, submit,
  persona: setPersona, preview,
  ackMode: (room, p) => { p.modeAck = true; },
  close, askAnswer, picks, intervene, relax, tieVote, hostPick, ack, retry,
};

export async function act(room, p, type, body) {
  const fn = ACTIONS[type];
  if (!fn) fail('bad_action', '알 수 없는 요청이에요.');
  const data = await fn(room, p, body || {});
  emit(room);
  return data;
}
