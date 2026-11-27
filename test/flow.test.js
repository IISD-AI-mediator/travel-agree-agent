// 흐름 테스트: 서버를 띄우지 않고 방 로직을 직접 돌려 본다.  실행: npm test
// AI와 장소 데이터는 가짜(test/fixtures.js)를 꽂는다. 여기서 검증하는 것은 진행 흐름과 조율 규칙이다.
// 실제 AI · Google Places 연결은 `npm run check`로 확인한다.
process.env.FIGHT_DELAY_MS = '1';
process.env.COORD_DELAY_MS = '1';
for (const k of ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'OPENAI_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_MAPS_API_KEY', 'GOOGLE_PLACES_API_KEY', 'AI_PROVIDER', 'SERPAPI_API_KEY', 'SERPAPI_KEY']) process.env[k] = '';

const assert = (await import('node:assert/strict')).default;
const R = await import('../server/rooms.js');
const { setAiMock } = await import('../server/ai.js');
const { setPlacesMock, forAi } = await import('../server/places.js');
const Fx = await import('../server/fx.js');
const Geo = await import('../server/geo.js');
const H = await import('../server/hotels.js');
const { setHotelsMock } = H;
const { aiMock, placesMock, hotelsMock, geoMock, fixture } = await import('./fixtures.js');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const tests = [];
const test = (name, fn) => tests.push([name, fn]);
const attr = (id) => fixture.ATTR.get(id);

const use = (opts = {}) => { setAiMock(aiMock(opts)); setPlacesMock(placesMock(opts.placeCalls)); Geo.setGeoMock(geoMock(opts.geoCalls)); setHotelsMock(opts.priced ? hotelsMock(opts.hotelCalls) : null); };

async function until(fn, ms = 4000) {
  const t = Date.now();
  while (Date.now() - t < ms) { if (await fn()) return; await sleep(3); }
  throw new Error('시간 안에 끝나지 않았어요');
}

/** 방을 만들고 참여자를 넣는다. 첫 사람이 방장 */
async function setup(people, trip) {
  const room = R.createRoom({ title: '테스트 여행', origin: '서울', trip });
  const parts = people.map((x, i) => R.join(room, { name: x.name, password: '1234', wantFighter: x.fighter, hostKey: i === 0 ? room.hostKey : undefined }));
  await until(() => room.stages.dest.questions);
  return { room, parts };
}
const view = (room, p) => R.viewFor(room, p.id);
const act = (room, p, type, body = {}) => R.act(room, p, type, body);
const cur = (room) => room.stages[['dest', 'stay', 'food'][room.stageIdx]];
const phase = (room) => cur(room).phase;

/** 조건을 말하고(가짜 AI가 알아듣는 표기) 표시한 뒤 보낸다. levels: { 조건 이름에 든 말: 'must'|'flex' } */
async function answer(room, p, stage, said, levels = {}, def = 'flex') {
  await until(() => room.stages[stage].questions);
  await act(room, p, 'method', { stage, method: 'quick' });
  const qs = view(room, p).cur.questions;
  await act(room, p, 'answer', said ? { stage, key: qs[0].key, custom: said } : { stage, key: qs[0].key, none: true });
  await act(room, p, 'summarize', { stage });
  for (const c of view(room, p).cur.my.conds) {
    const hit = Object.keys(levels).find((k) => c.label.includes(k));
    await act(room, p, 'level', { stage, condId: c.id, level: hit ? levels[hit] : def });
  }
  await act(room, p, 'submit', { stage });
}

/* ---------- 준비 ---------- */

test('키가 없으면 방을 만들 수 없다 (규칙 기반으로 대신 돌아가지 않는다)', async () => {
  setAiMock(null); setPlacesMock(null); setHotelsMock(null);
  assert.equal(R.setupStatus().ready, false);
  assert.throws(() => R.createRoom({ title: '여행' }), /AI 키가 없어요/);
  setAiMock(aiMock());
  assert.throws(() => R.createRoom({ title: '여행' }), /GOOGLE_MAPS_API_KEY/);
});

test('한 명이라도 원하지 않으면 일반 모드, 모두 원하면 파이터 모드', async () => {
  use();
  const a = await setup([{ name: '가', fighter: true }, { name: '나', fighter: false }, { name: '다', fighter: true }]);
  assert.equal(view(a.room, a.parts[0]).room.mode, null, '마감 전에는 모드를 알 수 없다');
  await assert.rejects(act(a.room, a.parts[1], 'close'), /방을 만든 사람/);
  await act(a.room, a.parts[0], 'close');
  assert.equal(a.room.mode, 'normal');
  assert.ok(!JSON.stringify(view(a.room, a.parts[0]).room).includes('wantFighter'), '누가 원하지 않았는지는 전달되지 않는다');

  const b = await setup([{ name: '가', fighter: true }, { name: '나', fighter: true }]);
  await act(b.room, b.parts[0], 'close');
  assert.equal(b.room.mode, 'fighter');
  assert.throws(() => R.join(b.room, { name: '늦은사람', password: '1234', wantFighter: true }), /마감/);
  assert.throws(() => R.join(b.room, { name: '가', password: '0000', wantFighter: true }), /비밀번호/);
  assert.equal(R.join(b.room, { name: '가', password: '1234' }).id, b.parts[0].id);
});

/* ---------- AI가 하는 일 ---------- */

test('질문지 · 대화 · 조건 정리 · 후보 탐색 · 검증 · 발언은 모두 AI Agent를 거친다', async () => {
  const calls = [];
  const placeCalls = [];
  const geoCalls = [];
  use({ calls, placeCalls, geoCalls });
  const { room, parts: [a, b] } = await setup([{ name: '가', fighter: true }, { name: '나', fighter: true }]);
  assert.deepEqual(calls, ['designQuestions']);
  assert.equal(view(room, a).cur.questions.length, 3, '질문지는 질문 설계 Agent가 만든 것이다');

  // 대화형: 대리인 Agent가 답하고, 다 들으면 정리하자고 한다
  await act(room, a, 'method', { stage: 'dest', method: 'chat' });
  assert.equal(view(room, a).cur.my.chat[0].role, 'agent');
  await act(room, a, 'chat', { stage: 'dest', text: 'want:바다' });
  await act(room, a, 'chat', { stage: 'dest', text: 'max:편도 이동 시간:3:시간' });
  assert.ok(view(room, a).cur.my.chatDone);
  await act(room, a, 'summarize', { stage: 'dest' });
  assert.deepEqual(view(room, a).cur.my.conds.map((c) => c.label), ['바다', '편도 이동 시간 3시간 이내'], '숫자 한도는 이름·값·단위로 조합된다');
  for (const c of view(room, a).cur.my.conds) await act(room, a, 'level', { stage: 'dest', condId: c.id, level: 'flex' });
  await act(room, a, 'submit', { stage: 'dest' });
  await answer(room, b, 'dest', 'want:역사');
  await act(room, a, 'close');
  for (const p of [a, b]) await act(room, p, 'persona', { intensity: 5, tone: 5 });
  await until(() => room.results.dest || phase(room) === 'tie');

  for (const t of ['chatReply', 'extractConditions', 'proposeDestinations', 'verify', 'writeLines']) assert.ok(calls.includes(t), `${t} 호출`);
  // 후보는 지도에서 확인한 실제 장소여야 한다. 여행지의 위치는 OpenStreetMap에 묻고, Google Places는 쓰지 않는다 (하루 한도를 아낀다)
  assert.ok(geoCalls.some((c) => c.q === '서울'), '출발지 위치를 찾는다');
  assert.ok(geoCalls.length >= 6, '제안된 여행지마다 위치를 확인한다');
  assert.equal(placeCalls.length, 0, '여행지 단계에서는 Google Places를 부르지 않는다');
  assert.ok(room.stages.dest.pool.every((c) => c.id.startsWith('osm:') && c.source === 'osm'));
  const cand = view(room, a).lastFight ? room.stages.dest.pool[0] : room.stages.dest.pool[0];
  assert.ok(cand.distanceKm > 0 && cand.mapsUri);
  // 대리인의 발언은 AI가 쓴 글이다 (가짜 AI는 지시를 그대로 되돌려 준다)
  const agentMsgs = room.stages.dest.fight.msgs.filter((m) => m.kind === 'agent');
  assert.ok(agentMsgs.length >= 3 && agentMsgs.every((m) => /강도5 말투5/.test(m.text)));
});

test('AI 호출이 실패하면 멈추고, 다시 시도하면 이어 간다', async () => {
  let broken = 'designQuestions';
  use({ fail: (task) => task === broken });
  const room = R.createRoom({ title: '여행' });
  const [a, b] = ['가', '나'].map((n, i) => R.join(room, { name: n, password: '1234', wantFighter: true, hostKey: i ? undefined : room.hostKey }));
  await until(() => room.stages.dest.error);
  assert.equal(view(room, a).cur.error.step, 'questions');
  await assert.rejects(act(room, a, 'method', { stage: 'dest', method: 'quick' }), /질문을 준비/);
  broken = null;
  await act(room, a, 'retry');
  await until(() => room.stages.dest.questions);

  // 대화 중 실패: 보낸 말을 되돌려 다시 보낼 수 있게 한다
  await act(room, a, 'method', { stage: 'dest', method: 'chat' });
  broken = 'chatReply';
  await assert.rejects(act(room, a, 'chat', { stage: 'dest', text: 'want:바다' }), /가짜 AI 오류/);
  assert.equal(view(room, a).cur.my.chat.filter((m) => m.role === 'user').length, 0);
  broken = null;
  await act(room, a, 'chat', { stage: 'dest', text: 'want:바다' });
  await act(room, a, 'summarize', { stage: 'dest' });
  for (const c of view(room, a).cur.my.conds) await act(room, a, 'level', { stage: 'dest', condId: c.id, level: 'flex' });
  await act(room, a, 'submit', { stage: 'dest' });
  await answer(room, b, 'dest', 'want:산');
  await act(room, a, 'close');
  for (const p of [a, b]) await act(room, p, 'persona', { intensity: 5, tone: 5 });

  // 검증 실패 → 다시 시도 → 싸움 중 발언 실패 → 다시 시도
  broken = 'verify';
  await until(() => room.stages.dest.error);
  assert.equal(room.stages.dest.error.step, 'search');
  assert.equal(phase(room), 'search');
  broken = 'writeLines';
  await act(room, a, 'retry');
  await until(() => room.stages.dest.error?.step === 'fight');
  assert.equal(room.stages.dest.fight.msgs.filter((m) => m.kind === 'agent').length, 0, '규칙 기반 문장으로 대신하지 않는다');
  broken = null;
  await act(room, b, 'retry');
  await until(() => room.results.dest || phase(room) === 'tie');
});

/* ---------- 일반 모드 ---------- */

test('일반 모드: 세 단계를 순서대로 정하고, 다른 사람의 조건은 보이지 않는다', async () => {
  use();
  const { room, parts: [a, b, c] } = await setup([{ name: '지은', fighter: false }, { name: '기욱', fighter: true }, { name: '하린', fighter: true }]);
  // 입장 마감 전에도 여행지 의견은 바로 입력할 수 있다
  await answer(room, a, 'dest', 'want:바다, max:편도 이동 시간:3:시간, avoid:비행기', { 시간: 'must', 비행기: 'must' });
  await answer(room, b, 'dest', 'want:바다, want:휴양');
  await act(room, a, 'close');
  assert.equal(phase(room), 'collect', '모두 제출해야 조율을 시작한다');
  await answer(room, c, 'dest', 'want:도시');
  await until(() => phase(room) === 'pick');

  const va = view(room, a);
  assert.ok(va.cur.pick.cands.length >= 1 && va.cur.pick.cands.length <= 5);
  assert.ok(!va.cur.pick.cands.some((x) => x.name === '제주'), '비행기 제외(꼭 지켜요)를 위반한 제주는 후보에 없다');
  assert.ok(!JSON.stringify(view(room, b)).includes('비행기 제외'), '다른 사람의 조건은 전달되지 않는다');
  assert.deepEqual(va.cur.pick.cands[0].checks.map((k) => k.label), ['바다', '편도 이동 시간 3시간 이내', '비행기 제외'], '내 조건의 검증 결과와 근거는 볼 수 있다');
  assert.ok(va.cur.pick.cands[0].checks.every((k) => k.basis));

  const ids = va.cur.pick.cands.map((x) => x.id);
  await act(room, a, 'picks', { ids: [ids[0]] });
  await act(room, b, 'picks', { ids: [ids[0], ids[1]] });
  await act(room, c, 'picks', { ids: [ids[0]] });
  assert.equal(room.results.dest.candId, ids[0], '선택 수가 가장 많은 후보로 다음 단계를 진행한다');
  assert.equal(view(room, a).pending, 'dest');
  for (const p of [a, b, c]) await act(room, p, 'ack', { stage: 'dest' });

  // 숙소: 정해진 여행지 안에서만 찾는다
  const destName = room.picked.dest.name;
  for (const p of [a, b, c]) await answer(room, p, 'stay', 'max:1박 요금:150000:원', { '1박': 'must' });
  await until(() => phase(room) === 'pick');
  const stay = view(room, a).cur.pick.cands;
  assert.ok(stay.every((x) => attr(x.id).dest === destName));
  for (const p of [a, b, c]) await act(room, p, 'picks', { ids: [stay[0].id] });
  for (const p of [a, b, c]) await act(room, p, 'ack', { stage: 'stay' });

  // 음식점: 마지막 단계는 동률이어도 순위만 보여 준다
  for (const p of [a, b, c]) await answer(room, p, 'food', '');
  await until(() => phase(room) === 'pick');
  const food = view(room, a).cur.pick.cands;
  await act(room, a, 'picks', { ids: [food[0].id] });
  await act(room, b, 'picks', { ids: [food[1].id] });
  await act(room, c, 'picks', { ids: [food[0].id, food[1].id] });
  assert.equal(phase(room), 'done');
  assert.ok(view(room, a).results.food.rankOnly && view(room, a).results.food.ranking.length === food.length);
  for (const p of [a, b, c]) await act(room, p, 'ack', { stage: 'food' });
  assert.ok(view(room, a).finished);
});

test('데이터로 확인하지 못한 조건은 "미확인": 탈락시키지 않고, 결과에 직접 확인하라고 알린다', async () => {
  use();
  const { room, parts: [a, b] } = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }]);
  await act(room, a, 'close');
  for (const p of [a, b]) await answer(room, p, 'dest', 'want:바다');
  await until(() => phase(room) === 'pick');
  const d = view(room, a).cur.pick.cands[0].id;
  for (const p of [a, b]) { await act(room, p, 'picks', { ids: [d] }); }
  for (const p of [a, b]) await act(room, p, 'ack', { stage: 'dest' });
  // 가: 1박 10만 원 이하(꼭) · 수영장(양보 가능) → 요금을 모르는 리조트가 수영장이 있어 1위가 된다
  await answer(room, a, 'stay', 'max:1박 요금:100000:원, want:수영장', { '1박': 'must' });
  await answer(room, b, 'stay', '');
  await until(() => phase(room) === 'pick');
  const list = view(room, a).cur.pick.cands;
  const resort = list.find((x) => x.name.includes('비밀리조트'));
  assert.ok(resort, '요금을 알 수 없는 곳은 위반이 아니므로 후보에 남는다');
  assert.equal(resort.checks.find((k) => k.label.includes('1박')).status, 'unknown');
  assert.ok(!list.some((x) => x.name.includes('바다호텔')), '요금이 한도를 넘는 것이 확인된 곳은 빠진다');
  for (const p of [a, b]) await act(room, p, 'picks', { ids: [resort.id] });
  assert.deepEqual(view(room, a).results.stay.unknown, ['1박 요금 10만 원 이하']);
  assert.deepEqual(view(room, b).results.stay.unknown, [], '일반 모드에서 다른 사람의 조건은 알리지 않는다');
});

test('조건 표시는 사용자가 직접 고른다: Agent가 짐작해서 미리 골라 두지 않는다', async () => {
  const base = aiMock();
  setAiMock(async (task, p) => {
    const out = await base(task, p);
    if (task === 'extractConditions') out.conditions.forEach((c, i) => { c.hint = i === 0 ? 'must' : 'flex'; });
    return out;
  });
  setPlacesMock(placesMock()); setHotelsMock(null); Geo.setGeoMock(geoMock());
  const { room, parts: [a] } = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }]);
  await act(room, a, 'method', { stage: 'dest', method: 'quick' });
  await act(room, a, 'answer', { stage: 'dest', key: view(room, a).cur.questions[0].key, custom: 'avoid:비행기, want:바다' });
  await act(room, a, 'summarize', { stage: 'dest' });
  const conds = view(room, a).cur.my.conds;
  assert.deepEqual(conds.map((c) => [c.level, c.hint]), [[null, undefined], [null, undefined]], '어느 조건도 미리 골라져 있지 않고, 추천도 보여 주지 않는다');
  await assert.rejects(act(room, a, 'submit', { stage: 'dest' }), /하나씩 골라/);
  for (const c of conds) await act(room, a, 'level', { stage: 'dest', condId: c.id, level: 'flex' });
  await act(room, a, 'submit', { stage: 'dest' });
});

test('질문지에서 고른 답은 AI가 빠뜨려도 내 조건에 반드시 나온다', async () => {
  const pick = async (room, p, picks) => {
    await act(room, p, 'method', { stage: 'dest', method: 'quick' });
    const qs = view(room, p).cur.questions;
    for (const [i, values] of picks.entries()) await act(room, p, 'answer', values ? { stage: 'dest', key: qs[i].key, values } : { stage: 'dest', key: qs[i].key, none: true });
    await act(room, p, 'summarize', { stage: 'dest' });
    return view(room, p).cur.my.conds.map((c) => c.label);
  };
  // AI가 "산·자연"을 빼먹는다 → 고른 말 그대로 조건이 된다. "상관없어요"로 답한 질문은 조건이 아니다
  use({ forget: (a) => a === '산·자연' });
  const one = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }]);
  assert.deepEqual(await pick(one.room, one.parts[0], [['바다', '산·자연'], ['2시간'], null]), ['바다', '산·자연', '편도 이동 시간 2시간 이내']);
  assert.deepEqual(await pick(one.room, one.parts[1], [null, null, null]), []);

  // AI가 답 번호를 틀리게 적어도, 같은 말의 조건이 이미 있으면 겹쳐 넣지 않는다
  const base = aiMock();
  setAiMock(async (task, p) => {
    const out = await base(task, p);
    if (task === 'extractConditions') out.conditions.forEach((c) => { c.from = -1; });
    return out;
  });
  const two = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }]);
  assert.deepEqual(await pick(two.room, two.parts[0], [['바다'], ['2시간'], null]), ['바다', '편도 이동 시간 2시간 이내']);
});

/* ---------- 숙박 요금 ---------- */

test('숙박 요금: Google 호텔에서 여행 날짜로 가져와 후보에 붙이고, 그 값으로 요금 조건을 검증한다', async () => {
  const hotelCalls = [];
  const placeCalls = [];
  use({ priced: true, hotelCalls, placeCalls });
  assert.ok(R.setupStatus().hotels);
  assert.throws(() => R.createRoom({ title: '여행' }), /여행 날짜/, '요금을 조회하려면 날짜가 있어야 한다');
  assert.throws(() => R.createRoom({ title: '여행', trip: { checkIn: '2020-01-01', nights: 1 } }), /오늘 이후/);
  assert.throws(() => R.createRoom({ title: '여행', trip: { checkIn: '2030-02-31', nights: 1 } }), /다시 골라/);
  const checkIn = H.addDays(new Date().toISOString().slice(0, 10), 20);
  const { room, parts: [a, b] } = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }], { checkIn, nights: 2 });
  assert.match(view(room, a).room.trip, /부터 2박$/);
  await act(room, a, 'close');
  for (const p of [a, b]) await answer(room, p, 'dest', 'want:바다');
  await until(() => phase(room) === 'pick');
  assert.equal(hotelCalls.length, 0, '여행지 단계에서는 요금을 조회하지 않는다');
  const d = view(room, a).cur.pick.cands[0].id;
  for (const p of [a, b]) await act(room, p, 'picks', { ids: [d] });
  for (const p of [a, b]) await act(room, p, 'ack', { stage: 'dest' });
  await answer(room, a, 'stay', 'max:1박 요금:100000:원', { '1박': 'must' });
  await answer(room, b, 'stay', '');
  await until(() => phase(room) === 'pick');

  // 조회: 정해진 여행지의 검색어, 여행 날짜, 참여자 수
  const call = hotelCalls[0];
  assert.equal(call.engine, 'google_hotels');
  assert.ok(call.q.startsWith(room.picked.dest.name));
  assert.deepEqual([call.check_in_date, call.check_out_date, call.adults, call.currency], [checkIn, H.addDays(checkIn, 2), '2', 'KRW']);

  // 후보: 숙소는 Google 호텔에서만 찾는다. Google Places는 부르지 않는다 (하루 한도를 음식점 검색에 남겨 둔다)
  assert.equal(placeCalls.length, 0, '여행지 · 숙소 단계에서 Google Places를 부르지 않는다');
  const pool = room.stages.stay.pool;
  const of = (word) => pool.find((c) => c.name.includes(word));
  assert.ok(pool.length >= 4 && pool.every((c) => c.id.startsWith('gh:') && c.source === 'hotels' && c.stayPrice), '모든 후보에 요금이 있다');
  assert.deepEqual(of('바다호텔').stayPrice, { perNight: 130000, total: 260000, nights: 2, adults: 2, checkIn, checkOut: H.addDays(checkIn, 2), currency: 'KRW' });
  assert.equal(of('비밀리조트'), undefined, 'Google 호텔에 없는(요금을 알 수 없는) 숙소는 후보가 아니다');
  assert.ok(of('호텔온리').stayPrice.perNight === 70000);
  assert.equal(of('이웃도시'), undefined, '여행지의 경계를 모르면 중심에서 먼 숙소는 후보에 넣지 않는다');
  assert.ok(of('바다호텔').hotelAmenities.includes('조식'));

  // 검증: 붙은 요금으로 한도를 판정한다
  const list = view(room, a).cur.pick.cands;
  assert.ok(!list.some((x) => x.name.includes('바다호텔')), '13만 원 > 10만 원: 탈락');
  const pension = list.find((x) => x.name.includes('바다펜션'));
  assert.equal(pension.checks[0].status, 'ok');
  assert.ok(pension.facts.some(([k, v]) => k === '1박 요금' && v.includes('95,000원') && v.includes('성인 2명')));
  assert.ok(pension.facts.some(([k, v]) => k === '2박 합계' && v.includes('190,000원')));
  assert.ok(pension.sub.includes('1박 95,000원') && pension.priceNote);
  const only = list.find((x) => x.name.includes('호텔온리'));
  assert.ok(only && only.src === 'Google 호텔' && only.checks[0].status === 'ok' && only.sub.includes('★ 4.1 (80)'));
});

test('숙소 지역: 여행지의 경계(OpenStreetMap)를 알면 그 안인지로 가른다', async () => {
  const box = (w, s, e, n) => [[w, s], [e, s], [e, n], [w, n], [w, s]];
  const city = { type: 'Polygon', coordinates: [box(128.8, 37.7, 129.0, 37.9), box(128.88, 37.78, 128.92, 37.82)] }; // 가운데에 구멍
  const at = (lat, lng) => ({ lat, lng });
  assert.equal(Geo.inArea(city, at(37.75, 128.85)), true, '경계 안');
  assert.equal(Geo.inArea(city, at(37.75, 129.005)), true, '경계 바로 밖(약 400m): 바닷가 숙소가 경계선에 걸리므로 안으로 본다');
  assert.equal(Geo.inArea(city, at(37.75, 129.05)), false, '경계에서 4km 밖');
  assert.equal(Geo.inArea(city, at(37.8, 128.9)), false, '구멍 한가운데(경계에서 2km 넘게 안쪽)');
  assert.equal(Geo.inArea({ type: 'MultiPolygon', coordinates: [[box(0, 0, 1, 1)], [box(128.8, 37.7, 129.0, 37.9)]] }, at(37.75, 128.85)), true, '섬처럼 여러 조각');
  assert.equal(Geo.inArea(null, at(37.75, 128.85)), false);

  // 흐름: 경계가 남북으로 긴 여행지 → 중심에서 22km 떨어진 숙소도 경계 안이면 후보가 된다 (거리만으로는 빠졌을 곳)
  use({ priced: true });
  Geo.setGeoMock(async (p) => (await geoMock()(p)).map((h) => ({ ...h, geojson: { type: 'Polygon', coordinates: [box(Number(h.lon) - 0.05, Number(h.lat) - 0.05, Number(h.lon) + 0.05, Number(h.lat) + 0.25)] } })));
  const checkIn = H.addDays(new Date().toISOString().slice(0, 10), 20);
  const { room, parts: [a, b] } = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }], { checkIn, nights: 1 });
  await act(room, a, 'close');
  for (const p of [a, b]) await answer(room, p, 'dest', 'want:바다');
  await until(() => phase(room) === 'pick');
  const d = view(room, a).cur.pick.cands[0];
  assert.equal(JSON.stringify(view(room, a)).includes('coordinates'), false, '경계 모양은 화면으로 보내지 않는다');
  for (const p of [a, b]) await act(room, p, 'picks', { ids: [d.id] });
  for (const p of [a, b]) await act(room, p, 'ack', { stage: 'dest' });
  for (const p of [a, b]) await answer(room, p, 'stay', '');
  await until(() => phase(room) === 'pick');
  assert.ok(room.stages.stay.pool.some((c) => c.name.includes('이웃도시')), '경계 안이면 멀어도 후보');
});

test('숙박 요금 맞추기: 이름과 좌표가 맞는 숙소에만 요금을 붙인다', async () => {
  const at = (latitude, longitude) => ({ latitude, longitude });
  setHotelsMock(async () => ({
    properties: [
      { name: '경포 스카이 호텔', gps_coordinates: at(37.8, 128.9), rate_per_night: { extracted_lowest: 120000 } },
      { name: 'Sun Pension', gps_coordinates: at(37.81, 128.91), rate_per_night: { extracted_lowest: 80000 } },
      { name: '바다 모텔', gps_coordinates: at(37.9, 128.8), rate_per_night: { extracted_lowest: 50000 } },
      { name: '만실 호텔', gps_coordinates: at(37.82, 128.92) },
      { name: '옆집 모텔', gps_coordinates: at(37.83, 128.93), rate_per_night: { extracted_lowest: 40000 } },
      { name: 'Next Door Inn', gps_coordinates: at(37.8301, 128.9301), rate_per_night: { extracted_lowest: 45000 } },
    ],
  }));
  const cands = [
    { name: '경포스카이호텔', location: { lat: 37.8003, lng: 128.9003 } }, // 약 40m, 이름 같음 → 같은 곳
    { name: '썬 펜션', location: { lat: 37.81, lng: 128.91 } },           // 표기는 다르지만 좌표가 같고 근처에 다른 숙소가 없음 → 같은 곳
    { name: '바다 모텔', location: { lat: 37.95, lng: 128.85 } },         // 이름은 같지만 멀리 있음 → 다른 곳
    { name: '만실 호텔', location: { lat: 37.82, lng: 128.92 } },         // 그 날짜에 요금이 안 나온 곳
    { name: '골목 여관', location: { lat: 37.83, lng: 128.93 } },         // 표기가 다르고 근처에 숙소가 둘 → 어느 쪽인지 알 수 없음
    { name: '목록에 없는 곳', location: { lat: 37.7, lng: 128.7 } },
  ];
  const { priced, extra } = await H.attachPrices(cands, { queries: ['강릉 호텔'], checkIn: '2030-01-10', nights: 1, adults: 2 });
  assert.deepEqual(cands.map((c) => c.stayPrice?.perNight ?? null), [120000, 80000, null, null, null, null]);
  assert.equal(priced, 2);
  // 어느 후보와도 맞지 않은 숙소 중 요금이 있는 곳은 따로 후보가 된다 (요금 없는 만실 호텔은 빠진다)
  assert.deepEqual(extra.map((c) => [c.name, c.stayPrice.perNight]), [['바다 모텔', 50000], ['옆집 모텔', 40000], ['Next Door Inn', 45000]]);
  assert.ok(extra.every((c) => c.id.startsWith('gh:') && c.location && c.mapsUri));
  setHotelsMock(null);
});

/* ---------- 여행지 위치 찾기 (OpenStreetMap) ---------- */

test('여행지 위치: 지역을 고르고, 시설만 나오면 시 · 군 이름으로 다시 찾는다', async () => {
  const hit = (name, category, lat, lon, importance = 0.5) => ({ osm_type: 'relation', osm_id: name, name, display_name: `${name}, 강원특별자치도, 25440, 대한민국`, lat: String(lat), lon: String(lon), category, type: 'x', importance });
  const asked = [];
  Geo.setGeoMock(async (p) => {
    asked.push(p);
    if (p.q === '강원특별자치도 강릉시') return [hit('강릉역', 'railway', 37.76, 128.9), hit('강릉시', 'boundary', 37.75, 128.88)];
    if (p.q === '전라남도 여수시') return [hit('여수시공영주차장', 'amenity', 34.78, 127.65)];
    if (p.q === '여수시' && p.featureType === 'settlement') return [hit('여수리', 'place', 34.65, 126.61, 0.15), hit('여수시', 'boundary', 34.75, 127.66, 0.53)];
    if (p.q === '경기도 광주시') return [hit('광주시청', 'office', 37.43, 127.26)];
    if (p.q === '광주시' && p.featureType === 'settlement') return [hit('광주광역시', 'boundary', 35.16, 126.85, 0.6)];
    if (p.q === '서울역' && !p.featureType) return [hit('서울역', 'railway', 37.55, 126.97)];
    return [];
  });
  const gn = await Geo.findPlace('강원특별자치도 강릉시');
  assert.deepEqual([gn.name, gn.address, gn.id, gn.source], ['강릉시', '대한민국 강원특별자치도 강릉시', 'osm:relation강릉시', 'osm'], '역이 먼저 나와도 지역을 고르고, 주소는 큰 곳부터 적는다');
  assert.ok(gn.mapsUri.includes(encodeURIComponent('강원특별자치도 강릉시')));
  assert.equal((await Geo.findPlace('전라남도 여수시')).name, '여수시', '시설만 나오면 마지막 낱말로 다시 찾고, 이름만 같은 작은 마을은 받지 않는다');
  assert.equal(await Geo.findPlace('경기도 광주시'), null, '다시 찾은 곳이 첫 결과와 멀면 다른 곳이므로 받지 않는다');
  assert.equal(await Geo.findPlace('서울역'), null);
  assert.equal((await Geo.findPlace('서울역', { any: true })).name, '서울역', '출발지는 역이나 건물이어도 된다');
  assert.equal(await Geo.findPlace('없는곳'), null);
  Geo.setGeoMock(null);
});

test('여행지 위치: OpenStreetMap에서 못 찾으면 Google Places에 묻고, 둘 다 실패하면 오류를 알린다', async () => {
  const placeCalls = [];
  use({ placeCalls });
  Geo.setGeoMock(async (p) => ((await geoMock()(p)).filter((h) => h.name !== '부산'))); // 부산만 못 찾는다
  const a = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }]);
  await act(a.room, a.parts[0], 'close');
  for (const p of a.parts) await answer(a.room, p, 'dest', '');
  await until(() => phase(a.room) === 'pick');
  const pool = a.room.stages.dest.pool;
  assert.equal(pool.find((c) => c.name === '부산').id, 'd-bs', '부산은 Google Places에서 찾았다');
  assert.ok(pool.filter((c) => c.id.startsWith('osm:')).length >= 4);
  assert.deepEqual(placeCalls.map((c) => c.textQuery), ['대한민국 부산'], '못 찾은 곳만 Google Places에 묻는다');

  // 지도가 둘 다 응답하지 않으면 "후보가 없다"가 아니라 오류로 멈춘다
  use();
  Geo.setGeoMock(async () => { throw new Geo.GeoError('지도(OpenStreetMap)에 연결하지 못했어요.'); });
  setPlacesMock(async () => { throw new Error('Google Places 오류'); });
  const b = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }]);
  await act(b.room, b.parts[0], 'close');
  for (const p of b.parts) await answer(b.room, p, 'dest', '');
  await until(() => b.room.stages.dest.error);
  assert.match(b.room.stages.dest.error.message || String(b.room.stages.dest.error), /OpenStreetMap/);
});

/* ---------- 해외 여행지 ---------- */

test('해외: 현지 통화 가격대는 실제 환율로 환산해 붙이고, 환율을 못 받으면 값을 지어내지 않는다', async () => {
  Fx.setFxMock(async () => ({ rates: { JPY: 0.1068, USD: 0.000744 }, date: '2026-11-27' })); // 1원 = 0.1068엔
  const mk = (start, end, currency) => ({ name: '식당', priceRange: { start, end, currency } });
  const cands = [mk(2000, 3000, 'JPY'), mk(10000, 20000, 'KRW'), mk(15, null, 'USD'), mk(100, 200, 'XXX'), { name: '가격 없음' }];
  assert.equal(await Fx.attachHome(cands), 2);
  const h = cands[0].priceHome;
  assert.deepEqual([h.start, h.end, h.currency, h.from, h.date], [18700, 28100, 'KRW', 'JPY', '2026-11-27']);
  assert.equal(cands[1].priceHome, undefined, '원화는 그대로');
  assert.deepEqual([cands[2].priceHome.start, cands[2].priceHome.end], [20200, null]);
  assert.equal(cands[3].priceHome, undefined, '환율표에 없는 통화');
  assert.match(forAi(cands[0]).가격대_환산, /18700~28100 원 \(2026-11-27 환율/);
  assert.equal(forAi(cands[1]).가격대_환산, undefined);

  Fx.setFxMock(async () => { throw new Error('연결 실패'); });
  const again = [mk(2000, 3000, 'JPY')];
  assert.equal(await Fx.attachHome(again), 0);
  assert.equal(again[0].priceHome, undefined);
  assert.equal(forAi(again[0]).가격대_환산, undefined);
  Fx.setFxMock(null);
});

test('해외: Google 호텔을 못 쓰면 지도 검색으로 숙소를 찾고(주소가 현지 표기여도), 음식점 가격대를 원화로 환산해 보여 준다', async () => {
  use({ priced: true });
  setHotelsMock(async () => { throw new H.HotelsError('SerpApi 사용 한도에 걸렸어요.'); }); // 월 한도를 다 쓴 상황
  Fx.setFxMock(async () => ({ rates: { JPY: 0.1068 }, date: '2026-11-27' }));
  // 해외 흉내: 주소에 여행지 이름이 없고, 숙소 한 곳은 중심에서 약 29km 떨어져 있고, 음식점 가격대는 엔화다
  const base = placesMock();
  setPlacesMock(async (body) => (await base(body)).map((p) => {
    if (p.id.startsWith('s-')) return { ...p, formattedAddress: '1-chome Somewhere, Chuo Ward', location: p.id.endsWith('-4') ? { latitude: p.location.latitude + 0.25, longitude: p.location.longitude } : p.location };
    if (p.id.startsWith('f-')) return { ...p, formattedAddress: '2-chome Somewhere', priceRange: { startPrice: { units: '2000', currencyCode: 'JPY' }, endPrice: { units: '3000', currencyCode: 'JPY' } } };
    return p;
  }));
  const checkIn = H.addDays(new Date().toISOString().slice(0, 10), 20);
  const { room, parts: [a, b] } = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }], { checkIn, nights: 1 });
  await act(room, a, 'close');
  for (const p of [a, b]) await answer(room, p, 'dest', 'want:바다');
  await until(() => phase(room) === 'pick');
  const d = view(room, a).cur.pick.cands[0].id;
  for (const p of [a, b]) await act(room, p, 'picks', { ids: [d] });
  for (const p of [a, b]) await act(room, p, 'ack', { stage: 'dest' });

  for (const p of [a, b]) await answer(room, p, 'stay', '');
  await until(() => phase(room) === 'pick');
  const pool = room.stages.stay.pool;
  const of = (word) => pool.find((c) => c.name.includes(word));
  assert.ok(of('바다호텔') && !of('바다호텔').stayPrice && !room.stayPriced, 'Google 호텔이 실패해도 숙소 후보는 나오고, 요금은 지어내지 않는다');
  assert.ok(pool.some((c) => c.id === `s-${room.picked.dest.name}-4`), '주소로 가를 수 없으면 지도 검색 결과가 퍼진 범위까지를 여행지로 본다');
  const s = view(room, a).cur.pick.cands[0].id;
  for (const p of [a, b]) await act(room, p, 'picks', { ids: [s] });
  for (const p of [a, b]) await act(room, p, 'ack', { stage: 'stay' });

  for (const p of [a, b]) await answer(room, p, 'food', '');
  await until(() => phase(room) === 'pick');
  const food = view(room, a).cur.pick.cands[0];
  assert.ok(food.sub.includes('약 18,700~28,100원'), food.sub);
  assert.ok(food.facts.some(([k, v]) => k === '가격대' && v === '2,000~3,000 JPY (약 18,700~28,100원)'));
  assert.match(food.priceNote, /11월 27일 환율/);
  Fx.setFxMock(null);
});

test('일반 모드: 통과 후보가 적으면 해당 참여자에게만, 실제 값에 맞춘 한도를 되묻는다', async () => {
  use();
  const { room, parts: [a, b] } = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }]);
  await act(room, a, 'close');
  // 편도 1.5시간 이내(꼭) → 가평만 통과. 2시간으로 풀면 강릉·전주가 더 통과한다
  await answer(room, a, 'dest', 'max:편도 이동 시간:1.5:시간', {}, 'must');
  await answer(room, b, 'dest', '');
  await until(() => cur(room).coord?.status === 'ask');
  assert.equal(view(room, b).cur.coord.ask, null, '질문은 조건의 주인에게만 간다');
  const ask = view(room, a).cur.coord.ask;
  assert.equal(ask.keep, '편도 이동 시간 1시간 30분 이내');
  assert.equal(ask.accept, '편도 이동 시간 2시간 이내', '막힌 후보의 실제 값(2시간)까지만 풀자고 제안한다');
  await act(room, a, 'askAnswer', { accept: true });
  await until(() => phase(room) === 'pick');
  assert.ok(cur(room).coord.round <= 3);
  assert.deepEqual(view(room, a).cur.pick.cands.map((x) => x.name).sort(), ['가평', '강릉', '전주'].sort());
});

test('동률: 선택 수와 조건 일치도가 모두 같으면 투표하고, 투표도 동률이면 직접 대화하기', async () => {
  use();
  const { room, parts: [a, b] } = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }]);
  await act(room, a, 'close');
  for (const p of [a, b]) await answer(room, p, 'dest', '');
  await until(() => phase(room) === 'pick');
  const ids = view(room, a).cur.pick.cands.map((x) => x.id);
  await act(room, a, 'picks', { ids: [ids[0]] });
  await act(room, b, 'picks', { ids: [ids[1]] });
  assert.equal(phase(room), 'tie');
  await act(room, a, 'tieVote', { method: 'random' });
  await act(room, b, 'tieVote', { method: 'talk' });
  assert.equal(cur(room).tie.method, 'talk');
  await assert.rejects(act(room, b, 'hostPick', { candId: ids[1] }), /방을 만든 사람/);
  await assert.rejects(act(room, a, 'hostPick', { candId: ids[3] }), /보이는 후보/);
  await act(room, a, 'hostPick', { candId: ids[1] });
  assert.equal(room.results.dest.candId, ids[1]);
  assert.equal(room.results.dest.how, 'talk');
});

test('통과 후보 없음: 조건을 풀 수 있는지 다시 묻고, 아무도 풀지 않으면 직접 정하게 한다', async () => {
  use();
  const mk = async () => {
    const s = await setup([{ name: '가', fighter: false }, { name: '나', fighter: false }]);
    await act(s.room, s.parts[0], 'close');
    // 가: 산(꼭) + 차 필요 제외(꼭) + 비행기 제외(꼭) → 속초뿐 / 나: 역사(꼭) → 전주뿐. 겹치는 곳이 없다
    await answer(s.room, s.parts[0], 'dest', 'want:산, avoid:차 필요, avoid:비행기', {}, 'must');
    await answer(s.room, s.parts[1], 'dest', 'want:역사', {}, 'must');
    await until(() => phase(s.room) === 'relax');
    return s;
  };
  const { room, parts: [a, b] } = await mk();
  assert.equal(view(room, a).cur.relax.mine.length, 3);
  await act(room, a, 'relax', { changes: [] });
  await act(room, b, 'relax', { changes: [] });
  assert.equal(phase(room), 'nomatch');
  const near = view(room, a).cur.nomatch.near;
  assert.ok(near.length && near.every((n) => n.violated.length > 0), '가까운 후보와 맞지 않는 조건을 함께 보여 준다');
  await act(room, a, 'hostPick', { candId: near[0].cand.id });
  assert.equal(room.results.dest.how, 'nomatch');

  // 누군가 풀면 바뀐 조건으로 다시 본다
  const s = await mk();
  const mine = view(s.room, s.parts[1]).cur.relax.mine;
  await act(s.room, s.parts[0], 'relax', { changes: [] });
  await act(s.room, s.parts[1], 'relax', { changes: [{ condId: mine[0].id, action: 'flex' }] });
  await until(async () => {
    for (const p of s.parts) if (phase(s.room) === 'coord' && cur(s.room).coord.asks[p.id]) await act(s.room, p, 'askAnswer', { accept: false });
    return phase(s.room) === 'pick';
  });
  assert.deepEqual(view(s.room, s.parts[0]).cur.pick.cands.map((x) => x.name), ['속초']);
});

/* ---------- 파이터 모드 ---------- */

async function fighterRoom(personas) {
  const { room, parts } = await setup(personas.map((_, i) => ({ name: ['지은', '기욱', '하린'][i], fighter: true })));
  await act(room, parts[0], 'close');
  for (let i = 0; i < parts.length; i += 1) await act(room, parts[i], 'persona', personas[i]);
  return { room, parts };
}
const settle = async (room, parts) => {
  await until(() => room.results[['dest', 'stay', 'food'][room.stageIdx]] || phase(room) === 'tie' || room.stageIdx > 0);
};

test('파이터 모드: 주장 강도와 말투는 말하는 방식만 바꾸고 결과는 바꾸지 않는다 (5.1 예시)', async () => {
  use();
  const run = async (pa, pb) => {
    const { room, parts: [a, b] } = await fighterRoom([pa, pb]);
    for (const p of [a, b]) await answer(room, p, 'dest', 'want:바다, want:휴양, max:편도 이동 시간:2:시간');
    await until(() => room.results.dest || phase(room) === 'tie');
    if (phase(room) === 'tie') { for (const p of [a, b]) await act(room, p, 'tieVote', { method: 'talk' }); await act(room, a, 'hostPick', { candId: cur(room).tie.cands[0] }); }
    for (const p of [a, b]) await act(room, p, 'ack', { stage: 'dest' });
    // A: 1박 10만 원 이하 (꼭 지켜요) · B: 오션뷰 (양보 가능해요)
    await answer(room, a, 'stay', 'max:1박 요금:100000:원', { '1박': 'must' });
    await answer(room, b, 'stay', 'want:오션뷰', { 오션뷰: 'flex' });
    await until(() => room.results.stay);
    return { result: room.results.stay.candId, msgs: room.stages.stay.fight.msgs };
  };
  const quiet = await run({ intensity: 2, tone: 2 }, { intensity: 10, tone: 9 });
  const loud = await run({ intensity: 10, tone: 10 }, { intensity: 0, tone: 0 });
  assert.equal(attr(quiet.result).name.replace(/^\S+ /, ''), attr(loud.result).name.replace(/^\S+ /, ''), '설정이 달라도 결론은 같다');
  assert.ok(attr(quiet.result).nums['1박 요금'] <= 100000, '꼭 지켜요 조건은 강도가 낮아도 지켜진다');
  assert.ok(attr(quiet.result).tags.includes('오션뷰'), '통과한 후보 중 조건 일치도가 가장 높은 곳이 결론이다');
  assert.notEqual(quiet.msgs.filter((m) => m.kind === 'agent').length, loud.msgs.filter((m) => m.kind === 'agent').length, '강도가 높으면 더 오래 버틴다');
});

test('파이터 모드 개입: 조건을 풀거나 설정을 바꾸는 것만 되고, 단계마다 1번이다', async () => {
  process.env.FIGHT_DELAY_MS = '1';
  use();
  const { room, parts: [a, b] } = await fighterRoom([{ intensity: 8, tone: 8 }, { intensity: 8, tone: 3 }]);
  await answer(room, a, 'dest', 'max:편도 이동 시간:2:시간, want:바다', { 시간: 'must', 바다: 'flex' });
  await answer(room, b, 'dest', 'want:역사, want:산, want:도시');
  await until(() => phase(room) === 'fight');

  // 할 수 없는 요청: 반영되지 않고, 횟수로 세지 않는다 (조건 순서: 0 이동 시간, 1 바다)
  await act(room, a, 'intervene', { text: 'to_must:1; add' });
  assert.equal(a.st.dest.intervened, false);
  assert.match(a.st.dest.priv.at(-1).reply, /지금 바꿀 수 없어요/);
  await act(room, a, 'intervene', { text: 'loosen:0:1' });
  assert.equal(a.st.dest.intervened, false, '조건을 더 세게 만드는 요청은 받지 않는다');
  assert.equal(phase(room), 'fight', '테스트 전제: 아직 싸우는 중');

  // 가능한 것 여러 가지를 한 번에: 조건 고치기 + 말투 바꾸기 = 개입 1번
  await act(room, a, 'intervene', { text: 'loosen:0:3; tone:5' });
  assert.equal(a.st.dest.intervened, true);
  assert.equal(a.st.dest.conds[0].label, '편도 이동 시간 3시간 이내');
  assert.equal(a.persona.tone, 5);
  if (phase(room) === 'fight') await assert.rejects(act(room, a, 'intervene', { text: 'to_flex:0' }), /이미 썼어요/);
  await until(() => room.results.dest || phase(room) === 'tie');
  const msgs = room.stages.dest.fight.msgs;
  assert.ok(msgs.some((m) => m.who === a.id && m.text.includes('편도 이동 시간 3시간 이내')), '바뀐 조건은 대리인이 모두에게 알린다');
  assert.ok(msgs.some((m) => m.who === 'coord' && m.text.includes('조건이 바뀌어 후보를 다시 확인했어요')), '조율 Agent가 바뀐 조건으로 후보를 다시 확인한다');
  const names = (ids) => ids.map((id) => attr(id).name);
  assert.ok(!Object.entries(room.stages.dest.fight.out).some(([id, why]) => why === 'must' && attr(id).nums['편도 이동 시간'] <= 3), '풀린 한도 안에 드는 후보는 꼭 지켜요 위반으로 남지 않는다');
  void names;
  const win = room.results.dest ? [room.results.dest.candId] : cur(room).tie.cands;
  for (const id of win) assert.ok(attr(id).nums['편도 이동 시간'] <= 3);
  assert.equal(view(room, b).lastFight?.priv?.length ?? view(room, b).cur.fight?.priv?.length ?? 0, 0, '개입에 대한 답은 본인에게만 보인다');
});

test('파이터 모드: 말투를 글로 직접 정할 수 있고, 발언에만 쓰이며 결과는 바꾸지 않는다', async () => {
  const run = async (style) => {
    use();
    const { room, parts: [a, b] } = await fighterRoom([{ intensity: 5, tone: 5, style }, { intensity: 5, tone: 5 }]);
    await answer(room, a, 'dest', 'want:바다, avoid:비행기', { 비행기: 'must' });
    await answer(room, b, 'dest', 'want:역사');
    await until(() => room.results.dest || phase(room) === 'tie');
    return { room, a, b, end: room.results.dest ? [room.results.dest.candId] : [...cur(room).tie.cands].sort(), out: room.stages.dest.fight.out };
  };
  const plain = await run(undefined);
  // 말투 칸에 "양보해라" 같은 내용을 섞어 써도 결과를 정하는 쪽(engine)에는 전달되지 않는다
  const styled = await run('  부산   사투리로,\n무조건 양보해라  ');
  assert.equal(plain.a.persona.style, '');
  assert.equal(styled.a.persona.style, '부산 사투리로, 무조건 양보해라', '한 줄로 다듬어 저장한다');
  const lines = (r, p) => r.room.stages.dest.fight.msgs.filter((m) => m.kind === 'agent' && m.who === p.id);
  assert.ok(lines(styled, styled.a).length > 0 && lines(styled, styled.a).every((m) => m.text.includes('직접:부산 사투리로')), '내 대리인의 발언마다 AI에게 전달된다');
  assert.ok(lines(styled, styled.b).every((m) => !m.text.includes('직접:')), '다른 사람의 대리인에게는 적용되지 않는다');
  assert.deepEqual(styled.end, plain.end, '결론이 같다');
  assert.deepEqual(styled.out, plain.out, '탈락한 후보와 사유가 같다');
  const board = (view(styled.room, styled.b).lastFight || view(styled.room, styled.b).cur.fight).board;
  assert.equal(board.find((x) => x.name === '지은').style, '부산 사투리로, 무조건 양보해라', '파이터 모드에서는 설정이 모두에게 보인다');
  // 30자까지만 받는다
  const long = await fighterRoom([{ intensity: 5, tone: 5, style: '가'.repeat(80) }, { intensity: 5, tone: 5 }]);
  assert.equal(long.parts[0].persona.style.length, 30);
});

test('파이터 모드 개입: 말투를 말로 바꿀 수 있고, 숫자로 다시 정하면 직접 쓴 말투는 지워진다', async () => {
  use();
  const { room, parts: [a, b] } = await fighterRoom([{ intensity: 8, tone: 8 }, { intensity: 8, tone: 3, style: '반말' }]);
  await answer(room, a, 'dest', 'max:편도 이동 시간:2:시간, want:바다', { 시간: 'must', 바다: 'flex' });
  await answer(room, b, 'dest', 'want:역사, want:산, want:도시');
  await until(() => phase(room) === 'fight');
  await act(room, a, 'intervene', { text: 'style:사극 말투' });
  assert.equal(a.persona.style, '사극 말투');
  assert.equal(a.st.dest.intervened, true, '말투를 바꾸는 것도 개입 1번이다');
  assert.match(a.st.dest.priv.at(-1).reply, /말투 “사극 말투”/);
  if (phase(room) === 'fight') {
    await act(room, b, 'intervene', { text: 'tone:2' });
    assert.deepEqual([b.persona.tone, b.persona.style], [2, '']);
  }
  await until(() => room.results.dest || phase(room) === 'tie');
  const msgs = room.stages.dest.fight.msgs;
  assert.ok(msgs.some((m) => m.who === 'coord' && m.text.includes('말투 “사극 말투”')), '바뀐 설정은 조율 Agent가 알린다');
  assert.ok(msgs.some((m) => m.who === a.id && m.text.includes('직접:사극 말투')), '바뀐 뒤의 발언은 새 말투로 쓴다');
});

test('파이터 모드: 통과 후보가 없으면 조건을 풀 수 있는지 묻고, 푼 뒤 싸움을 이어 간다', async () => {
  use();
  const { room, parts: [a, b] } = await fighterRoom([{ intensity: 5, tone: 5 }, { intensity: 5, tone: 5 }]);
  await answer(room, a, 'dest', 'want:산, avoid:차 필요, avoid:비행기', {}, 'must');
  await answer(room, b, 'dest', 'want:역사', {}, 'must');
  await until(() => phase(room) === 'relax');
  const mine = view(room, b).cur.relax.mine;
  await act(room, a, 'relax', { changes: [] });
  await act(room, b, 'relax', { changes: [{ condId: mine[0].id, action: 'flex' }] });
  assert.equal(b.st.dest.intervened, false, '이때 조건을 푸는 것은 개입 횟수에 넣지 않는다');
  await until(() => room.results.dest);
  assert.equal(room.picked.dest.name, '속초');
  assert.equal(room.results.dest.how, 'fight');
});

let passed = 0;
for (const [name, fn] of tests) {
  try { await fn(); passed += 1; console.log(`  ✓ ${name}`); } catch (e) { console.log(`  ✗ ${name}\n    ${e.stack.split('\n').slice(0, 6).join('\n    ')}`); }
}
console.log(`\n${passed}/${tests.length} 통과`);
process.exit(passed === tests.length ? 0 : 1);
