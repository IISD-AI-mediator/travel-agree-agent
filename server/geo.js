// 지명 → 위치 — OpenStreetMap(Nominatim)
// 여행지 단계에서는 AI가 제안한 도시가 실제로 있는지와 좌표만 알면 된다. 평점 · 가격이 필요 없으므로
// Google Places를 쓰지 않고 OpenStreetMap에 묻는다 (키 없음, 무료, 해외 포함). Google Places의 하루 한도를 숙소 · 음식점 검색에 남겨 두려는 것이다.
// 이용 정책: 1초에 한 번만 요청, 앱을 알리는 User-Agent, 결과 캐시.  https://operations.osmfoundation.org/policies/nominatim/

import './env.js';

const URL_SEARCH = process.env.GEO_URL || 'https://nominatim.openstreetmap.org/search';
const LANG = process.env.PLACES_LANGUAGE || 'ko';
const UA = process.env.GEO_USER_AGENT || 'trip-planner-server/1.0';
const GAP = 1100;                       // 요청 사이 간격 (ms)
const TTL = 24 * 60 * 60 * 1000;        // 도시는 움직이지 않는다

let mock = null;
/** 테스트용: 실제 호출 대신 fn(params)가 돌려주는 결과 배열을 쓴다 */
export function setGeoMock(fn) { mock = fn; cache.clear(); }

export class GeoError extends Error {}

const cache = new Map();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let chain = Promise.resolve();
let lastAt = 0;
/** 요청을 한 줄로 세워 1초에 한 번만 나가게 한다 */
function inTurn(fn) {
  const run = chain.then(async () => {
    const wait = lastAt + GAP - Date.now();
    if (wait > 0) await sleep(wait);
    lastAt = Date.now(); // 요청을 보낸 때부터 잰다
    return fn();
  });
  chain = run.catch(() => {});
  return run;
}

async function request(params) {
  if (mock) return mock(params);
  const key = JSON.stringify(params);
  const hit = cache.get(key);
  if (hit && Date.now() - hit.at < TTL) return hit.list;
  const list = await inTurn(async () => {
    const again = cache.get(key); // 줄 서 있는 동안 같은 요청이 끝났을 수 있다
    if (again && Date.now() - again.at < TTL) return again.list;
    let res;
    try {
      res = await fetch(`${URL_SEARCH}?${new URLSearchParams({ format: 'jsonv2', 'accept-language': LANG, ...params })}`, {
        headers: { 'User-Agent': UA }, signal: AbortSignal.timeout(12000),
      });
    } catch (e) {
      throw new GeoError(e.name === 'TimeoutError' ? '지도(OpenStreetMap)의 응답이 너무 늦어요.' : '지도(OpenStreetMap)에 연결하지 못했어요.');
    }
    if (!res.ok) {
      console.warn(`[geo] ${res.status}`);
      throw new GeoError(res.status === 429 ? '지도(OpenStreetMap) 요청이 너무 잦아요. 잠시 뒤에 다시 시도해 주세요.' : `지도(OpenStreetMap) 오류 (${res.status})`);
    }
    const data = await res.json().catch(() => []);
    return Array.isArray(data) ? data : [];
  });
  cache.set(key, { at: Date.now(), list });
  return list;
}

const R = 6371;
const rad = (d) => (d * Math.PI) / 180;
const km = (a, b) => {
  const h = Math.sin(rad(b.lat - a.lat) / 2) ** 2 + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(rad(b.lng - a.lng) / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
};
const point = (h) => ({ lat: Number(h.lat), lng: Number(h.lon) });
const located = (h) => Number.isFinite(Number(h?.lat)) && Number.isFinite(Number(h?.lon));

// "강릉시, 강원특별자치도, 25440, 대한민국" → "대한민국 강원특별자치도 강릉시" (우편번호는 뺀다)
const address = (display) => String(display || '').split(',').map((t) => t.trim()).filter((t) => t && !/^[\d\s-]+$/.test(t)).reverse().join(' ');

/** 후보(Google Places 후보와 같은 모양)로 바꾼다 */
function toPlace(h, query) {
  return {
    id: `osm:${h.osm_type || ''}${h.osm_id ?? h.place_id}`, stage: 'dest', source: 'osm',
    name: h.name || query, address: address(h.display_name), location: point(h),
    type: '', types: [], rating: null, ratingCount: null, priceLevel: null, priceRange: null, summary: '', website: '',
    mapsUri: `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(query)}`,
    amenities: [], reviews: [], hours: [],
    // 행정 구역의 경계(GeoJSON). 숙소가 이 여행지 안에 있는지 가릴 때 쓴다. 화면이나 AI에게는 보내지 않는다
    area: h.geojson && (h.geojson.type === 'Polygon' || h.geojson.type === 'MultiPolygon') ? h.geojson : null,
  };
}

// 경계 모양도 함께 받는다. 점이 너무 많지 않게 약 300m 단위로 단순화한 것
const SHAPE = { polygon_geojson: '1', polygon_threshold: '0.003' };

const rings = (area) => (area.type === 'Polygon' ? [area.coordinates] : area.coordinates); // → [[바깥 고리, 구멍…], …]
function inRing(ring, lng, lat) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i, i += 1) {
    const [xi, yi] = ring[i]; const [xj, yj] = ring[j];
    if ((yi > lat) !== (yj > lat) && lng < ((xj - xi) * (lat - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}
/** 점에서 고리의 변까지 가장 가까운 거리(km). 좁은 범위라 평면으로 어림한다 */
function edgeKm(ring, lng, lat) {
  const kx = 111.32 * Math.cos(rad(lat)); const ky = 110.57;
  let best = Infinity;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i, i += 1) {
    const ax = (ring[j][0] - lng) * kx; const ay = (ring[j][1] - lat) * ky;
    const bx = (ring[i][0] - lng) * kx; const by = (ring[i][1] - lat) * ky;
    const dx = bx - ax; const dy = by - ay;
    const len = dx * dx + dy * dy;
    const t = len ? Math.max(0, Math.min(1, -(ax * dx + ay * dy) / len)) : 0;
    best = Math.min(best, Math.hypot(ax + t * dx, ay + t * dy));
  }
  return best;
}
/**
 * 위치가 지역의 경계 안에 있는가. 경계가 단순화되어 있고 바닷가 숙소가 경계선에 걸리므로, 경계에서 nearKm 안쪽이면 안으로 본다.
 */
export function inArea(area, loc, nearKm = 1) {
  if (!area || !loc) return false;
  let near = false;
  for (const poly of rings(area)) {
    if (!poly.length) continue;
    if (inRing(poly[0], loc.lng, loc.lat) && !poly.slice(1).some((hole) => inRing(hole, loc.lng, loc.lat))) return true;
    if (!near && poly.some((ring) => edgeKm(ring, loc.lng, loc.lat) <= nearKm)) near = true;
  }
  return near;
}

// 행정 구역(시 · 군 · 도)이나 지명(도시 · 섬). 역 · 건물 · 가게 같은 시설이 아닌 것
const REGION = new Set(['boundary', 'place']);

/**
 * 이름으로 지역 한 곳을 찾는다. 못 찾으면 null.
 * any: true이면 역이나 건물 같은 시설도 받는다 (출발지는 "서울역"처럼 적을 수 있다)
 */
export async function findPlace(query, { any = false } = {}) {
  const q = String(query || '').trim();
  if (!q) return null;
  const first = (await request({ q, limit: '5', ...SHAPE })).filter(located);
  let hit = first.find((h) => REGION.has(h.category)) || (any ? first[0] : null);
  if (!hit) {
    // 도 이름이 지도의 표기와 다르면 시설만 나오거나 아무것도 안 나온다. 마지막 낱말(시 · 군 이름)만으로 지역을 다시 찾는다.
    // 같은 이름의 작은 마을이 걸리지 않게 잘 알려진 곳만 받고, 첫 검색 결과가 있으면 그 근처여야 한다
    const last = q.split(/\s+/).pop();
    if (last.length >= 2) {
      const second = (await request({ q: last, limit: '5', featureType: 'settlement', ...SHAPE })).filter(located);
      hit = second
        .filter((h) => Number(h.importance) >= 0.3 && (!first.length || km(point(first[0]), point(h)) <= 100))
        .sort((a, b) => Number(b.importance) - Number(a.importance))[0] || null;
    }
  }
  return hit ? toPlace(hit, q) : null;
}
