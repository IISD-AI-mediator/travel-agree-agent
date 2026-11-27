// 테스트용 가짜 AI와 가짜 장소 데이터.
// 실제 서비스에서는 쓰이지 않는다. 키 없이도 진행 흐름과 조율 규칙을 검증하려고 둔다.
//
// 가짜 AI가 알아듣는 말 (질문지 직접 입력이나 대화에 쓴다)
//   want:오션뷰            → 원하는 것
//   avoid:비행기           → 피하고 싶은 것 (조건 이름은 "비행기 제외")
//   max:1박 요금:100000:원 → 숫자 한도
// 개입: "loosen:0:120000" "to_flex:1" "to_must:0" "add" "tone:2" "intensity:9" "style:사투리" (세미콜론으로 여러 개)

const D = (id, name, lat, lng, tags, nums) => ({ id, name, lat, lng, tags, nums });
const DESTS = [
  D('d-gn', '강릉', 37.75, 128.88, ['바다', '휴양'], { '편도 이동 시간': 2 }),
  D('d-sc', '속초', 38.2, 128.59, ['바다', '산'], { '편도 이동 시간': 2.5 }),
  D('d-bs', '부산', 35.18, 129.07, ['바다', '도시', '붐빔'], { '편도 이동 시간': 3 }),
  D('d-jj', '전주', 35.82, 127.15, ['역사', '도시'], { '편도 이동 시간': 2 }),
  D('d-jeju', '제주', 33.5, 126.53, ['바다', '산', '휴양', '비행기', '붐빔'], { '편도 이동 시간': 3.5 }),
  D('d-gp', '가평', 37.83, 127.51, ['산', '휴양', '차 필요'], { '편도 이동 시간': 1.5 }),
];
const ORIGIN = { id: 'o-seoul', name: '서울', lat: 37.56, lng: 126.97 };

// 숙소: 요금을 모르는 곳(null)도 섞어 둔다. 실제 Google 데이터에는 숙박 요금이 없는 경우가 많다
const stay = (dest, n, name, price, tags) => ({ id: `s-${dest}-${n}`, dest, name, tags, nums: price == null ? {} : { '1박 요금': price } });
const food = (dest, n, name, price, tags) => ({ id: `f-${dest}-${n}`, dest, name, tags, nums: { '1인 식사 예산': price } });
const PLACES = [];
for (const d of DESTS) {
  PLACES.push(
    stay(d.name, 1, `${d.name} 바다호텔`, 130000, ['호텔', '오션뷰', '조식']),
    stay(d.name, 2, `${d.name} 바다펜션`, 95000, ['펜션', '오션뷰', '바비큐']),
    stay(d.name, 3, `${d.name} 한옥스테이`, 110000, ['한옥', '조식']),
    stay(d.name, 4, `${d.name} 게스트하우스`, 45000, ['게스트하우스', '공용 욕실']),
    stay(d.name, 5, `${d.name} 비밀리조트`, null, ['리조트', '수영장']),
    food(d.name, 1, `${d.name} 순두부집`, 11000, ['한식', '단체석']),
    food(d.name, 2, `${d.name} 횟집`, 35000, ['해산물', '날것', '단체석']),
    food(d.name, 3, `${d.name} 칼국수`, 9000, ['면', '매운 음식']),
    food(d.name, 4, `${d.name} 한우구이`, 38000, ['고기', '조용한 곳']),
    food(d.name, 5, `${d.name} 파스타`, 19000, ['양식', '조용한 곳']),
  );
}
const ATTR = new Map([...DESTS, ...PLACES].map((x) => [x.id, x]));
for (const d of DESTS) ATTR.set(`osm:${d.id}`, d); // 여행지는 OpenStreetMap에서 찾으므로 후보 id가 osm:으로 시작한다

const raw = (x, lat, lng) => ({
  id: x.id, displayName: { text: x.name }, formattedAddress: `${x.dest || x.name} 어딘가`,
  location: { latitude: lat, longitude: lng }, primaryTypeDisplayName: { text: x.tags?.[0] || '' }, googleMapsUri: `https://maps.example/${x.id}`,
  rating: 4.3, userRatingCount: 120, businessStatus: 'OPERATIONAL',
});

/**
 * 가짜 Google 호텔(SerpApi): 요청 파라미터를 받아 응답 본문을 돌려준다.
 * 요금을 모르는 숙소(비밀리조트)는 목록에 없다. 실제로도 Google 호텔에 없는 숙소는 요금을 붙이지 못한다.
 */
export function hotelsMock(calls) {
  return async (params) => {
    calls?.push(params);
    const d = DESTS.find((x) => params.q.startsWith(x.name));
    const nights = Math.round((Date.parse(params.check_out_date) - Date.parse(params.check_in_date)) / 86400000);
    if (!d) return { properties: [] };
    // Google 호텔에만 있는 숙소도 하나 섞는다 (Google Places 검색에는 안 나온 곳)
    const only = { type: 'hotel', name: `${d.name} 호텔온리`, property_token: `tok-${d.id}`, gps_coordinates: { latitude: d.lat + 0.02, longitude: d.lng + 0.02 }, overall_rating: 4.12, reviews: 80, rate_per_night: { extracted_lowest: 70000 }, total_rate: { extracted_lowest: 70000 * nights }, amenities: ['수영장', '조식'] };
    // 직선거리로는 가깝지만 이웃 지역에 있는 숙소 (약 22km)
    const far = { type: 'hotel', name: '이웃도시 호텔', property_token: `far-${d.id}`, gps_coordinates: { latitude: d.lat + 0.2, longitude: d.lng }, rate_per_night: { extracted_lowest: 30000 }, amenities: [] };
    return {
      properties: [...PLACES.filter((p) => p.dest === d?.name && p.id.startsWith('s-') && p.nums['1박 요금'] != null).map((p) => ({
        type: 'hotel', name: p.name, gps_coordinates: { latitude: d.lat + 0.01, longitude: d.lng + 0.01 },
        rate_per_night: { lowest: '', extracted_lowest: p.nums['1박 요금'] }, total_rate: { lowest: '', extracted_lowest: p.nums['1박 요금'] * nights },
        amenities: p.tags.slice(1),
      })), only, far],
    };
  };
}

/** 가짜 OpenStreetMap(Nominatim): 요청 파라미터를 받아 결과 배열을 돌려준다. 출발지와 여행지의 위치만 안다 */
export function geoMock(calls) {
  return async (params) => {
    calls?.push(params);
    const q = params.q;
    const hit = q === ORIGIN.name ? ORIGIN : DESTS.find((x) => q.includes(x.name));
    return hit ? [{ osm_type: '', osm_id: hit.id, name: hit.name, display_name: `${hit.name}, 대한민국`, lat: String(hit.lat), lon: String(hit.lng), category: 'boundary', type: 'administrative', importance: 0.6 }] : [];
  };
}

/** 가짜 Google Places: Text Search 요청 본문을 받아 places 배열을 돌려준다 */
export function placesMock(calls) {
  return async (body) => {
    calls?.push(body);
    const q = body.textQuery;
    if (body.includedType === 'lodging' || body.includedType === 'restaurant') {
      const d = DESTS.find((x) => q.startsWith(x.name));
      const pre = body.includedType === 'lodging' ? 's-' : 'f-';
      return PLACES.filter((p) => p.dest === d?.name && p.id.startsWith(pre)).map((p) => raw(p, d.lat + 0.01, d.lng + 0.01));
    }
    if (q === ORIGIN.name) return [raw(ORIGIN, ORIGIN.lat, ORIGIN.lng)];
    const d = DESTS.find((x) => q.includes(x.name));
    return d ? [raw(d, d.lat, d.lng)] : [];
  };
}

function parseConds(text) {
  const out = [];
  for (const word of String(text).split(/[,;]/).map((t) => t.trim())) {
    const tok = SAY[word] || word;
    const [kind, a, b, c] = tok.split(':').map((t) => t.trim());
    if (kind === 'want' && a) out.push({ label: a, type: 'want', limit: null, hint: null });
    else if (kind === 'avoid' && a) out.push({ label: `${a} 제외`, type: 'avoid', limit: null, hint: null });
    else if ((kind === 'max' || kind === 'min') && a && Number(b) > 0) out.push({ label: '', type: 'limit', limit: { name: a, value: Number(b), unit: c || '', dir: kind }, hint: null });
  }
  return out;
}

// 질문지 선택지(사람이 읽는 말) → 가짜 AI가 알아듣는 표기
const SAY = {
  바다: 'want:바다', '산·자연': 'want:산', '도시·핫플': 'want:도시', '역사·문화': 'want:역사', '휴양·힐링': 'want:휴양',
  '2시간': 'max:편도 이동 시간:2:시간', '3시간': 'max:편도 이동 시간:3:시간',
  비행기: 'avoid:비행기', '차가 꼭 필요한 곳': 'avoid:차 필요', '사람 많은 곳': 'avoid:붐빔',
  '10만 원': 'max:1박 요금:100000:원', '15만 원': 'max:1박 요금:150000:원',
  오션뷰: 'want:오션뷰', 조식: 'want:조식', 바비큐: 'want:바비큐', 수영장: 'want:수영장', '공용 욕실': 'avoid:공용 욕실',
  해산물: 'avoid:해산물', '매운 음식': 'avoid:매운 음식', '날것(회)': 'avoid:날것',
  '2만 원': 'max:1인 식사 예산:20000:원', '3만 원': 'max:1인 식사 예산:30000:원',
  한식: 'want:한식', 고기: 'want:고기', 면: 'want:면', 양식: 'want:양식',
};
const QUESTIONS = {
  dest: [['어떤 여행을 원하세요?', true, ['바다', '산·자연', '도시·핫플', '역사·문화', '휴양·힐링']], ['이동 시간은 편도 얼마까지 괜찮으세요?', false, ['2시간', '3시간']], ['피하고 싶은 게 있나요?', true, ['비행기', '차가 꼭 필요한 곳', '사람 많은 곳']]],
  stay: [['1박 요금은 얼마까지 괜찮으세요?', false, ['10만 원', '15만 원']], ['있었으면 하는 게 있나요?', true, ['오션뷰', '조식', '바비큐', '수영장']], ['피하고 싶은 게 있나요?', true, ['공용 욕실']]],
  food: [['피하고 싶은 음식이 있나요?', true, ['해산물', '매운 음식', '날것(회)']], ['1인 예산은 얼마까지?', false, ['2만 원', '3만 원']], ['어떤 음식이 끌리세요?', true, ['한식', '고기', '면', '양식']]],
};

/**
 * 가짜 AI. opts.fail(task)이 true를 돌려주면 그 호출은 실패한다 (AI 오류 상황 테스트용).
 * opts.calls에 호출한 task 이름이 쌓인다.
 */
export function aiMock(opts = {}) {
  return async (task, p) => {
    opts.calls?.push(task);
    if (opts.fail?.(task, p)) throw new Error('가짜 AI 오류');
    if (task === 'designQuestions') return { questions: QUESTIONS[p.stage].map(([question, multi, options]) => ({ question, hint: '', multi, options, none: '상관없어요', other: '직접 입력' })) };
    if (task === 'chatReply') {
      const said = p.chat.filter((m) => m.role === 'user').length;
      return said >= 2 ? { reply: '조건을 정리해 드릴게요.', done: true } : { reply: said ? '더 알려주실 게 있나요?' : '어떤 조건이 있으세요?', done: false };
    }
    if (task === 'extractConditions') {
      // 질문지 답변은 번호(from)를 붙여, 대화에서 나온 조건은 -1로 돌려준다. opts.forget(답)이 true인 답은 빠뜨린다 (AI가 조건을 빼먹는 상황)
      const parts = [...p.recap.map((r, i) => [opts.forget?.(r.a) ? '' : r.a, i]), [p.chat.filter((m) => m.role === 'user').map((m) => m.text).join(','), -1]];
      return { conditions: parts.flatMap(([text, from]) => parseConds(text).map((c) => ({ label: c.label, type: c.type, limit_name: c.limit?.name || '', limit_value: c.limit?.value ?? null, limit_unit: c.limit?.unit || '', limit_dir: c.limit?.dir || 'none', hint: 'none', from }))) };
    }
    if (task === 'proposeDestinations') return { destinations: DESTS.map((d) => ({ name: d.name, query: `대한민국 ${d.name}` })) };
    if (task === 'planSearch') return { queries: [`${p.dest} ${p.stage === 'stay' ? '숙소' : '맛집'}`] };
    if (task === 'verify') {
      p.priced = opts.priced; // 숙박 요금 조회를 켠 테스트: 요금은 Google 호텔 데이터에서만 읽는다
      return {
        rows: p.cands.map((cand, ci) => {
          const x = ATTR.get(cand.id) || { tags: cand.hotelAmenities || [], nums: {} }; // Google 호텔에만 있는 숙소
          return {
            cand: ci,
            checks: p.conds.map((cond, ki) => {
              if (cond.limit) {
                const v = cond.limit.name === '1박 요금' && p.priced ? (cand.stayPrice?.perNight ?? null) : x.nums[cond.limit.name];
                if (v == null) return { cond: ki, status: 'unknown', value: null, basis: '요금 정보 없음' };
                const ok = cond.limit.dir === 'min' ? v >= cond.limit.value : v <= cond.limit.value;
                return { cond: ki, status: ok ? 'ok' : 'violate', value: v, basis: `${cond.limit.name} ${v}` };
              }
              const tag = cond.type === 'avoid' ? cond.label.replace(/ 제외$/, '') : cond.label;
              const has = x.tags.includes(tag);
              return { cond: ki, status: (cond.type === 'avoid' ? !has : has) ? 'ok' : 'violate', value: null, basis: has ? `${tag} 있음` : `${tag} 없음` };
            }),
          };
        }),
      };
    }
    if (task === 'writeLines') return { lines: p.lines.map((l) => ({ i: l.i, text: `(${l.speaker} 강도${l.intensity} 말투${l.tone}${l.style ? ` 직접:${l.style}` : ''}) ${l.direction}` })) };
    if (task === 'parseIntervention') {
      const ops = String(p.text).split(';').map((t) => t.trim()).filter(Boolean).map((tok) => {
        const [op, a, b] = tok.split(':');
        if (op === 'loosen') return { op, cond: Number(a), value: Number(b), level: null };
        if (op === 'to_flex' || op === 'to_must') return { op, cond: Number(a), value: null, level: null };
        if (op === 'tone' || op === 'intensity') return { op, cond: -1, value: null, level: Number(a) };
        if (op === 'style') return { op, cond: -1, value: null, level: null, text: a };
        return { op: op === 'add' ? 'add' : 'other', cond: -1, value: null, level: null };
      });
      return { ops };
    }
    throw new Error(`가짜 AI가 모르는 일: ${task}`);
  };
}

export const fixture = { DESTS, PLACES, ATTR };
