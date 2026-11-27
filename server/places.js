// Google Places API (New) — 실제 장소 데이터
// 여행지 확인, 대표 명소, 숙소, 음식점을 모두 Text Search로 가져온다.
// 문서: https://developers.google.com/maps/documentation/places/web-service/text-search

import './env.js';

const KEY = process.env.GOOGLE_MAPS_API_KEY || process.env.GOOGLE_PLACES_API_KEY || '';
const URL_SEARCH = 'https://places.googleapis.com/v1/places:searchText';
const LANG = process.env.PLACES_LANGUAGE || 'ko';

let mock = null;
/** 테스트용: 실제 호출 대신 fn(body, mask)가 돌려주는 places 배열을 쓴다 */
export function setPlacesMock(fn) { mock = fn; }

export const placesReady = () => !!mock || !!KEY;
export const placesStatus = () => (mock ? '테스트용 가짜 데이터' : KEY ? 'Google Places API' : 'GOOGLE_MAPS_API_KEY가 없어요. .env에 Google Places API 키를 넣어 주세요.');

export class PlacesError extends Error {}

// 필드 마스크. 요청한 필드에 따라 과금 등급이 달라진다 (기본 정보 < 평점·가격 < 리뷰·편의 정보)
const BASIC = ['id', 'displayName', 'formattedAddress', 'location', 'types', 'primaryType', 'primaryTypeDisplayName', 'googleMapsUri', 'businessStatus'];
const RATED = [...BASIC, 'rating', 'userRatingCount', 'priceLevel', 'priceRange', 'websiteUri'];
// reviews는 요청해도 내려오지 않는 키가 있다(실제 호출로 확인). 내려오면 검증 근거로 쓰고, 없으면 나머지 필드로 판정한다
const RICH = [...RATED, 'editorialSummary', 'reviews', 'parkingOptions', 'accessibilityOptions', 'regularOpeningHours',
  'goodForGroups', 'goodForChildren', 'menuForChildren', 'allowsDogs', 'reservable', 'outdoorSeating', 'restroom', 'liveMusic',
  'dineIn', 'takeout', 'delivery', 'servesBreakfast', 'servesBrunch', 'servesLunch', 'servesDinner',
  'servesVegetarianFood', 'servesBeer', 'servesWine', 'servesCocktails', 'servesDessert', 'servesCoffee'];
const mask = (fields) => fields.map((f) => `places.${f}`).join(',');

const cache = new Map(); // 같은 검색을 되풀이하지 않는다 (서버 메모리, 1시간)
const TTL = 60 * 60 * 1000;

async function searchText(body, fields) {
  const m = mask(fields);
  const full = { languageCode: LANG, ...body };
  if (mock) return mock(full, m);
  if (!KEY) throw new PlacesError(placesStatus());
  const key = JSON.stringify([full, m]);
  const hit = cache.get(key);
  if (hit && Date.now() - hit.at < TTL) return hit.places;
  let res;
  try {
    res = await fetch(URL_SEARCH, {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'X-Goog-Api-Key': KEY, 'X-Goog-FieldMask': m },
      body: JSON.stringify(full),
      signal: AbortSignal.timeout(20000),
    });
  } catch (e) {
    throw new PlacesError(e.name === 'TimeoutError' ? 'Google Places의 응답이 너무 늦어요.' : 'Google Places에 연결하지 못했어요.');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = data?.error?.message || `HTTP ${res.status}`;
    console.warn(`[places] ${res.status} ${data?.error?.status || ''}: ${msg}`);
    if (res.status === 400 && /API key/i.test(msg)) throw new PlacesError('Google Places 키가 올바르지 않아요. .env의 GOOGLE_MAPS_API_KEY를 확인해 주세요.');
    if (res.status === 403) throw new PlacesError(`Google Places를 쓸 수 없어요. 키가 올바른지, Google Cloud에서 “Places API (New)”를 켰는지 확인해 주세요. (${msg})`);
    if (res.status === 429 && /per day/i.test(msg)) throw new PlacesError('Google Places의 하루 사용 한도를 다 썼어요. 한도는 하루 뒤(미국 태평양 시간 자정)에 풀리고, Google Cloud 콘솔의 할당량에서 올릴 수 있어요.');
    if (res.status === 429) throw new PlacesError('Google Places 사용 한도에 걸렸어요. 잠시 뒤에 다시 시도해 주세요.');
    throw new PlacesError(`Google Places 오류 (${res.status}): ${msg}`);
  }
  const places = data.places || [];
  cache.set(key, { at: Date.now(), places });
  return places;
}

/* ---------- 장소 → 후보 ---------- */

const PRICE_LEVEL = {
  PRICE_LEVEL_FREE: '무료', PRICE_LEVEL_INEXPENSIVE: '저렴한 편', PRICE_LEVEL_MODERATE: '보통',
  PRICE_LEVEL_EXPENSIVE: '비싼 편', PRICE_LEVEL_VERY_EXPENSIVE: '매우 비싼 편',
};
const money = (m) => (m && m.units != null ? { amount: Number(m.units), currency: m.currencyCode || '' } : null);
const yes = (v, label) => (v === true ? label : v === false ? `${label} 없음` : null);

function toCand(p, stage) {
  const start = money(p.priceRange?.startPrice);
  const end = money(p.priceRange?.endPrice);
  const park = p.parkingOptions || {};
  const parking = Object.values(park).some((v) => v === true) ? '주차 가능' : Object.keys(park).length ? '주차 정보상 불가' : null;
  return {
    id: p.id, stage,
    name: p.displayName?.text || '(이름 없음)',
    address: p.formattedAddress || '',
    location: p.location ? { lat: p.location.latitude, lng: p.location.longitude } : null,
    type: p.primaryTypeDisplayName?.text || '',
    types: p.types || [],
    rating: p.rating ?? null,
    ratingCount: p.userRatingCount ?? null,
    priceLevel: PRICE_LEVEL[p.priceLevel] || null,
    priceRange: start ? { start: start.amount, end: end?.amount ?? null, currency: start.currency } : null,
    summary: p.editorialSummary?.text || '',
    mapsUri: p.googleMapsUri || '',
    website: p.websiteUri || '',
    // 조건 검증에 쓰는 편의 정보. Google에 값이 있는 것만 남긴다
    amenities: [
      parking, yes(p.goodForGroups, '단체 이용 적합'), yes(p.goodForChildren, '아이 동반 적합'), yes(p.allowsDogs, '반려견 동반'),
      yes(p.servesBreakfast, '아침 식사 제공'), yes(p.servesVegetarianFood, '채식 메뉴'), yes(p.reservable, '예약'), yes(p.outdoorSeating, '야외 좌석'),
      yes(p.menuForChildren, '어린이 메뉴'), yes(p.accessibilityOptions?.wheelchairAccessibleEntrance, '휠체어 출입'), yes(p.restroom, '화장실'), yes(p.liveMusic, '라이브 음악'),
      yes(p.takeout, '포장'), yes(p.delivery, '배달'), yes(p.servesBrunch, '브런치'), yes(p.servesLunch, '점심 영업'), yes(p.servesDinner, '저녁 영업'),
      p.servesBeer === true || p.servesWine === true || p.servesCocktails === true ? '주류 판매' : p.servesBeer === false && p.servesWine === false ? '주류 판매 없음' : null,
      yes(p.servesDessert, '디저트'), yes(p.servesCoffee, '커피'),
    ].filter(Boolean),
    hours: p.regularOpeningHours?.weekdayDescriptions || [],
    // 리뷰는 조건 검증의 근거로만 쓰고 화면에 그대로 싣지 않는다 (키에 따라 Google이 리뷰를 주지 않으면 빈 배열)
    reviews: (p.reviews || []).map((r) => (r.text?.text || '').replace(/\s+/g, ' ').slice(0, 280)).filter(Boolean).slice(0, 5),
  };
}

const R = 6371;
const rad = (d) => (d * Math.PI) / 180;
export function distanceKm(a, b) {
  if (!a || !b) return null;
  const dLat = rad(b.lat - a.lat);
  const dLng = rad(b.lng - a.lng);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(dLng / 2) ** 2;
  return Math.round(2 * R * Math.asin(Math.sqrt(h)));
}

const open = (p) => !p.businessStatus || p.businessStatus === 'OPERATIONAL';

/** 이름으로 장소 한 곳을 찾는다 (출발지, 여행지 확인용) */
export async function findPlace(query) {
  const places = await searchText({ textQuery: query, pageSize: 1 }, BASIC);
  return places[0] ? toCand(places[0], 'dest') : null;
}

/** 여행지의 대표 명소 몇 곳 (여행지 조건 검증의 근거) */
export async function attractions(destName, center) {
  const body = { textQuery: `${destName} 가볼만한곳`, pageSize: 6, includedType: 'tourist_attraction' };
  if (center) body.locationBias = { circle: { center: { latitude: center.lat, longitude: center.lng }, radius: 30000 } };
  const places = await searchText(body, RATED);
  return places.filter(open).map((p) => ({ name: p.displayName?.text || '', type: p.primaryTypeDisplayName?.text || '', rating: p.rating ?? null, ratingCount: p.userRatingCount ?? null }));
}

/**
 * 숙소 · 음식점 후보를 찾는다. 검색어 여러 개의 결과를 합치고, 평점과 리뷰 수로 추려 limit곳을 돌려준다.
 * center: 검색 중심 (정해진 여행지 또는 숙소), radius: m (최대 50000)
 */
export async function searchPlaces(stage, queries, center, radius, limit = 10) {
  const includedType = stage === 'stay' ? 'lodging' : 'restaurant';
  const seen = new Map();
  for (const q of queries) {
    const body = { textQuery: q, pageSize: 12, includedType };
    if (center) body.locationBias = { circle: { center: { latitude: center.lat, longitude: center.lng }, radius: Math.min(50000, radius) } };
    const places = await searchText(body, RICH);
    places.filter(open).forEach((p, i) => {
      if (!seen.has(p.id)) seen.set(p.id, { cand: toCand(p, stage), order: i, hits: 1 }); else seen.get(p.id).hits += 1;
    });
  }
  let list = [...seen.values()];
  // 너무 먼 곳은 뺀다 (검색 중심은 "선호"일 뿐이라 다른 지역 결과가 섞일 수 있다)
  if (center) list = list.filter((x) => !x.cand.location || distanceKm(center, x.cand.location) <= Math.max(10, (radius / 1000) * 1.5));
  // 여러 검색어에 걸린 곳, 검색 순위가 높은 곳, 리뷰가 충분한 곳을 앞에 둔다
  const score = (x) => x.hits * 3 - x.order * 0.25 + (x.cand.ratingCount >= 20 ? (x.cand.rating || 0) : 0);
  return list.sort((a, b) => score(b) - score(a)).slice(0, limit).map((x) => x.cand);
}

/** AI에게 넘길 후보 요약. 화면에 싣지 않는 리뷰도 여기에는 들어간다 */
export function forAi(c) {
  const out = { 이름: c.name };
  if (c.address) out.주소 = c.address;
  if (c.type) out.유형 = c.type;
  if (c.rating != null) out.평점 = `${c.rating} (리뷰 ${c.ratingCount ?? 0}개)`;
  if (c.priceRange) {
    out.가격대 = `${c.priceRange.start}~${c.priceRange.end ?? ''} ${c.priceRange.currency}`;
    // 현지 통화 가격대를 실제 환율로 환산한 값 (fx.js). 환율을 못 받았으면 없다
    const h = c.priceHome;
    if (h) out.가격대_환산 = `약 ${h.start}~${h.end ?? ''} ${h.currency === 'KRW' ? '원' : h.currency} (${h.date} 환율로 환산)`;
  } else if (c.priceLevel) out.가격수준 = c.priceLevel;
  if (c.summary) out.소개 = c.summary;
  if (c.amenities?.length) out.편의정보 = c.amenities;
  if (c.hours?.length) out.영업시간 = c.hours;
  // 숙박 요금 · 등급 · 시설은 Google 호텔에서 여행 날짜로 조회한 값이다 (hotels.js)
  if (c.stayPrice) {
    const p = c.stayPrice;
    out['1박_요금'] = `${p.perNight.toLocaleString('ko-KR')}${p.currency === 'KRW' ? '원' : ` ${p.currency}`} (객실 1개 · 성인 ${p.adults}명 · ${p.checkIn} 체크인 ${p.nights}박 기준 최저가, 출처 Google 호텔)`;
  }
  if (c.hotelClass) out.호텔등급 = `${c.hotelClass}성급`;
  if (c.hotelAmenities?.length) out.숙소시설 = c.hotelAmenities;
  if (c.distanceKm != null) out.출발지에서_직선거리_km = c.distanceKm;
  if (c.attractions?.length) out.대표명소 = c.attractions.map((a) => `${a.name}${a.type ? ` (${a.type})` : ''}`);
  if (c.reviews?.length) out.리뷰발췌 = c.reviews;
  return out;
}
