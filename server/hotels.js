// 숙박 요금 — SerpApi의 Google Hotels API
// Google Places에는 숙박 요금이 없어서, 같은 검색어를 Google 호텔에서 여행 날짜로 조회해 1박 최저가를 가져온다.
// 가져온 숙소를 Google Places 후보와 이름 · 좌표로 맞춰 요금을 붙인다. 맞는 곳이 없으면 요금은 비워 둔다(지어내지 않는다).
// 문서: https://serpapi.com/google-hotels-api

import './env.js';

const KEY = process.env.SERPAPI_API_KEY || process.env.SERPAPI_KEY || '';
const URL_SEARCH = 'https://serpapi.com/search';
const CURRENCY = process.env.HOTELS_CURRENCY || 'KRW';
const GL = process.env.HOTELS_COUNTRY || 'kr';
const LANG = process.env.PLACES_LANGUAGE || 'ko';

let mock = null;
/** 테스트용: 실제 호출 대신 fn(params)가 돌려주는 응답 본문을 쓴다 */
export function setHotelsMock(fn) { mock = fn; }

export const hotelsReady = () => !!mock || !!KEY;
export const hotelsStatus = () => (mock ? '테스트용 가짜 데이터' : KEY
  ? 'Google 호텔 (SerpApi)'
  : 'SERPAPI_API_KEY가 없어요. 숙박 요금을 가져오지 못해 요금 조건은 “미확인”으로 남아요.');

export class HotelsError extends Error {}

const cache = new Map(); // 같은 조회를 되풀이하지 않는다 (서버 메모리, 1시간)
const TTL = 60 * 60 * 1000;

async function request(params) {
  if (mock) return mock(params);
  if (!KEY) throw new HotelsError(hotelsStatus());
  const key = JSON.stringify(params);
  const hit = cache.get(key);
  if (hit && Date.now() - hit.at < TTL) return hit.data;
  const url = `${URL_SEARCH}?${new URLSearchParams({ ...params, api_key: KEY })}`;
  let res;
  try {
    res = await fetch(url, { signal: AbortSignal.timeout(30000) });
  } catch (e) {
    throw new HotelsError(e.name === 'TimeoutError' ? '숙박 요금 조회(SerpApi)의 응답이 너무 늦어요.' : '숙박 요금 조회(SerpApi)에 연결하지 못했어요.');
  }
  const data = await res.json().catch(() => ({}));
  const msg = typeof data?.error === 'string' ? data.error : '';
  // 결과가 없을 때도 error 문구가 온다. 이것은 실패가 아니다
  if (/hasn't returned any results|no results/i.test(msg)) return { properties: [] };
  if (!res.ok || msg) {
    console.warn(`[hotels] ${res.status}: ${msg || 'HTTP 오류'}`);
    if (res.status === 401 || /invalid api key/i.test(msg)) throw new HotelsError('SerpApi 키가 올바르지 않아요. .env의 SERPAPI_API_KEY를 확인해 주세요.');
    if (res.status === 429 || /run out of searches/i.test(msg)) throw new HotelsError('SerpApi 사용 한도에 걸렸어요. 한도가 풀린 뒤에 다시 시도해 주세요.');
    throw new HotelsError(`숙박 요금 조회 오류 (${res.status}): ${msg || '응답을 읽지 못했어요.'}`);
  }
  cache.set(key, { at: Date.now(), data });
  return data;
}

const num = (v) => (Number.isFinite(v) && v > 0 ? v : null);

// Google 호텔의 시설 이름은 hl=ko로 요청해도 영어로 내려온다(실제 호출로 확인). 자주 나오는 것만 우리말로 옮기고, 모르는 것은 그대로 둔다
const AMENITY = {
  'wi-fi': '와이파이', parking: '주차', breakfast: '조식', pool: '수영장', pools: '수영장', 'outdoor pool': '야외 수영장', 'indoor pool': '실내 수영장',
  'hot tub': '온수 욕조', 'air conditioning': '에어컨', restaurant: '레스토랑', bar: '바', 'fitness center': '피트니스', spa: '스파',
  'beach access': '해변 인접', 'kid-friendly': '아이 동반 적합', 'child-friendly': '아이 동반 적합', 'pet-friendly': '반려동물 동반', 'pets allowed': '반려동물 동반',
  kitchen: '주방', 'kitchen in some rooms': '일부 객실 주방', 'smoke-free property': '전 객실 금연', 'room service': '룸서비스',
  'airport shuttle': '공항 셔틀', 'full-service laundry': '세탁 서비스', laundry: '세탁', washer: '세탁기', accessible: '휠체어 이용 가능',
  'business center': '비즈니스 센터', golf: '골프', 'ev charger': '전기차 충전', elevator: '엘리베이터', balcony: '발코니', heating: '난방',
  'outdoor grill': '바비큐 그릴', patio: '테라스', fireplace: '벽난로', microwave: '전자레인지', 'cable tv': 'TV', tv: 'TV', crib: '아기 침대',
  'ironing board': '다리미', 'oven stove': '조리대', dishwasher: '식기세척기', sauna: '사우나', 'private bathroom': '전용 욕실', 'shared bathroom': '공용 욕실',
  // 해외 숙소에서 자주 나오는 것. Public bath는 대욕장이지 온천이라는 뜻은 아니다
  'public bath': '대욕장', 'hot spring': '온천', transfer: '픽업 서비스', 'private beach': '전용 해변', casino: '카지노', 'water park': '워터파크',
  'all-inclusive available': '올인클루시브 가능', 'breakfast buffet': '조식 뷔페', garden: '정원', 'ocean view': '오션뷰', terrace: '테라스',
};
export function amenityKo(text) {
  let s = String(text).trim();
  const paid = /\(\$\)\s*$/.test(s);
  s = s.replace(/\s*\(\$\)\s*$/, '');
  const free = /^free\s+/i.test(s);
  s = s.replace(/^free\s+/i, '');
  const ko = AMENITY[s.toLowerCase()];
  if (!ko) return String(text).trim();
  return `${free ? '무료 ' : ''}${ko}${paid ? ' (유료)' : ''}`;
}

const RIDE = { 'public transport': '대중교통', taxi: '택시', walking: '도보', driving: '차' };
/** 평점 외에 조건 검증에 쓸 수 있는 정보: 위치 평점, 리뷰를 주제별로 센 것, 주변 명소까지의 이동 시간, 체크인 시간, 없는 시설 */
function extraInfo(p) {
  const topics = (Array.isArray(p.reviews_breakdown) ? p.reviews_breakdown : [])
    .filter((t) => t?.name && Number(t.total_mentioned) >= 5)
    .map((t) => ({ name: String(t.name), total: Number(t.total_mentioned), pos: Number(t.positive) || 0, neg: Number(t.negative) || 0 }))
    .slice(0, 8);
  const nearby = (Array.isArray(p.nearby_places) ? p.nearby_places : []).filter((n) => n?.name).slice(0, 4).map((n) => {
    const t = Array.isArray(n.transportations) ? n.transportations[0] : null;
    return t?.duration ? `${n.name} (${RIDE[String(t.type || '').toLowerCase()] || t.type || '이동'} ${t.duration})` : String(n.name);
  });
  const info = {
    locationRating: Number.isFinite(p.location_rating) && p.location_rating > 0 ? Math.round(p.location_rating * 10) / 10 : null,
    topics, nearby,
    checkIn: typeof p.check_in_time === 'string' ? p.check_in_time : '',
    checkOut: typeof p.check_out_time === 'string' ? p.check_out_time : '',
    missing: Array.isArray(p.excluded_amenities) ? [...new Set(p.excluded_amenities.map(amenityKo))].slice(0, 10) : [],
  };
  return info.locationRating || topics.length || nearby.length || info.checkIn || info.missing.length ? info : null;
}

function toProp(p) {
  const g = p.gps_coordinates;
  return {
    info: extraInfo(p),
    name: String(p.name || ''),
    location: g && Number.isFinite(g.latitude) && Number.isFinite(g.longitude) ? { lat: g.latitude, lng: g.longitude } : null,
    perNight: num(p.rate_per_night?.extracted_lowest),
    total: num(p.total_rate?.extracted_lowest),
    kind: p.type || '',
    hotelClass: num(p.extracted_hotel_class),
    amenities: Array.isArray(p.amenities) ? [...new Set(p.amenities.map(amenityKo))].slice(0, 14) : [],
    link: p.link || '',
    token: p.property_token || '',
    rating: Number.isFinite(p.overall_rating) ? Math.round(p.overall_rating * 10) / 10 : null,
    ratingCount: Number.isFinite(p.reviews) ? p.reviews : null,
    description: typeof p.description === 'string' ? p.description : '',
  };
}

const KIND = { hotel: '호텔', 'vacation rental': '숙소 (독채 · 렌털)' };
const priceOf = (prop, { checkIn, nights, adults }) => {
  const perNight = prop.perNight ?? (prop.total ? Math.round(prop.total / nights) : null);
  return perNight == null ? null : { perNight, total: prop.total ?? perNight * nights, nights, adults, checkIn, checkOut: addDays(checkIn, nights), currency: CURRENCY };
};

/** Google 호텔에만 있는 숙소를 후보로 만든다 (Google Places 후보와 같은 모양) */
function propToCand(prop, stayPrice) {
  return {
    id: `gh:${prop.token || norm(prop.name)}`, stage: 'stay', source: 'hotels',
    name: prop.name, address: '', location: prop.location,
    // Google 호텔은 펜션 · 모텔 · 게스트하우스도 모두 hotel로 내려 준다. 등급이 있을 때만 호텔이라고 적는다
    type: prop.kind === 'vacation rental' ? KIND[prop.kind] : prop.hotelClass ? `${prop.hotelClass}성급 호텔` : '숙소', types: [],
    rating: prop.rating, ratingCount: prop.ratingCount, priceLevel: null, priceRange: null,
    summary: prop.description, website: prop.link,
    mapsUri: `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(prop.name)}`,
    amenities: [], reviews: [], hours: [],
    hotelAmenities: prop.amenities, hotelClass: prop.hotelClass, hotelInfo: prop.info, stayPrice,
  };
}

const ymd = (d) => `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`;
/** 'YYYY-MM-DD' + n일 */
export function addDays(date, n) {
  const d = new Date(`${date}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return ymd(d);
}

/**
 * Google 호텔에서 검색어 하나를 조회한다.
 * 반환 [{ name, location, perNight, total, kind, hotelClass, amenities, link }] — 요금은 객실 1개의 1박 최저가
 */
export async function searchHotels({ query, checkIn, nights = 1, adults = 2 }) {
  const data = await request({
    engine: 'google_hotels', q: query,
    check_in_date: checkIn, check_out_date: addDays(checkIn, nights),
    adults: String(adults), currency: CURRENCY, gl: GL, hl: LANG,
  });
  // 검색어가 숙소 한 곳과 딱 맞으면 목록 없이 그 숙소의 상세가 바로 온다
  const list = Array.isArray(data?.properties) ? data.properties : data?.name && data?.rate_per_night ? [data] : [];
  return list.map(toProp).filter((p) => p.name);
}

/**
 * 숙소 후보를 Google 호텔에서만 만든다 (Google Places를 쓰지 않는다).
 * 검색어마다 조회해 합치고, 여러 검색어에 걸린 곳 · 검색 순위가 높은 곳 · 평점이 좋은 곳을 앞에 둔다.
 * 그 날짜에 요금이 나온 숙소만 돌려준다. 반환: 후보 배열 (Google Places 후보와 같은 모양, stayPrice 포함)
 */
export async function searchStays({ queries, checkIn, nights, adults }) {
  const trip = { checkIn, nights, adults };
  const lists = await Promise.all(queries.map((query) => searchHotels({ query, checkIn, nights, adults })));
  const seen = new Map();
  for (const list of lists) {
    list.forEach((prop, order) => {
      const key = prop.token || norm(prop.name);
      const hit = seen.get(key);
      if (hit) { hit.hits += 1; hit.order = Math.min(hit.order, order); } else seen.set(key, { prop, order, hits: 1 });
    });
  }
  // 시설 목록이 있는 숙소를 조금 앞세운다. 정보가 거의 없는 숙소는 조건을 확인할 수 없어 "미확인"만 늘린다
  const score = (x) => x.hits * 3 - x.order * 0.25 + (x.prop.ratingCount >= 20 ? (x.prop.rating || 0) : 0) + (x.prop.amenities.length >= 4 ? 1.5 : 0);
  return [...seen.values()].filter((x) => x.prop.location).sort((a, b) => score(b) - score(a))
    .map((x) => [x.prop, priceOf(x.prop, trip)]).filter(([, price]) => price).map(([prop, price]) => propToCand(prop, price));
}

/* ---------- Google Places 후보와 맞추기 ---------- */

const norm = (s) => String(s || '').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
function bigrams(s) { const out = []; for (let i = 0; i < s.length - 1; i += 1) out.push(s.slice(i, i + 2)); return out; }
/** 이름이 얼마나 같은지 0~1 */
export function nameSim(a, b) {
  const x = norm(a); const y = norm(b);
  if (!x || !y) return 0;
  if (x === y) return 1;
  if (x.length >= 3 && y.length >= 3 && (x.includes(y) || y.includes(x))) return 0.9;
  const A = bigrams(x); const B = bigrams(y);
  if (!A.length || !B.length) return 0;
  const left = [...B];
  let hit = 0;
  for (const g of A) { const i = left.indexOf(g); if (i >= 0) { hit += 1; left.splice(i, 1); } }
  return (2 * hit) / (A.length + B.length);
}

function meters(a, b) {
  if (!a || !b) return null;
  const rad = (d) => (d * Math.PI) / 180;
  const x = rad(b.lng - a.lng) * Math.cos(rad((a.lat + b.lat) / 2));
  const y = rad(b.lat - a.lat);
  return Math.sqrt(x * x + y * y) * 6371000;
}

/** 같은 곳이라고 볼 수 있으면 점수(클수록 확실), 아니면 0 */
function sameScore(cand, prop, props) {
  const sim = nameSim(cand.name, prop.name);
  const d = meters(cand.location, prop.location);
  if (d == null) return sim === 1 ? 1 : 0;                 // 좌표가 없으면 이름이 완전히 같을 때만
  if (d <= 150 && sim >= 0.5) return sim + 1 - d / 1000;
  if (d <= 400 && sim >= 0.9) return sim + 1 - d / 1000;
  // 이름 표기가 다른 경우(한글/영문): 좌표가 사실상 같고, 근처에 다른 숙소가 없을 때만 같은 곳으로 본다
  if (d <= 10 && props.filter((o) => { const od = meters(cand.location, o.location); return od != null && od <= 60; }).length === 1) return 0.5;
  return 0;
}

/**
 * 후보(cands)에 숙박 요금을 붙인다. 후보 객체에 stayPrice와 hotelAmenities를 써 넣는다.
 * 반환 { priced: 요금을 붙인 후보 수, extra: Google 호텔에만 있고 요금이 확인된 숙소(후보 모양, 검색 순위 순) }
 */
export async function attachPrices(cands, { queries, checkIn, nights, adults }) {
  const trip = { checkIn, nights, adults };
  const lists = await Promise.all(queries.map((query) => searchHotels({ query, checkIn, nights, adults })));
  const props = [];
  for (const p of lists.flat()) if (!props.some((o) => o.name === p.name && meters(o.location, p.location) === 0)) props.push(p);

  const pairs = [];
  for (const cand of cands) for (const prop of props) { const s = sameScore(cand, prop, props); if (s > 0) pairs.push({ cand, prop, s }); }
  pairs.sort((a, b) => b.s - a.s);
  const usedC = new Set(); const usedP = new Set();
  let n = 0;
  for (const { cand, prop } of pairs) {
    if (usedC.has(cand) || usedP.has(prop)) continue;
    usedC.add(cand); usedP.add(prop);
    if (prop.amenities.length) cand.hotelAmenities = prop.amenities;
    if (prop.hotelClass) cand.hotelClass = prop.hotelClass;
    if (prop.info) cand.hotelInfo = prop.info;
    const price = priceOf(prop, trip);
    if (!price) continue; // 그 날짜에 요금이 안 나온 곳 (만실 등)
    cand.stayPrice = price;
    n += 1;
  }
  const extra = props.filter((p) => !usedP.has(p) && p.location).map((p) => [p, priceOf(p, trip)]).filter(([, price]) => price).map(([p, price]) => propToCand(p, price));
  return { priced: n, extra };
}
