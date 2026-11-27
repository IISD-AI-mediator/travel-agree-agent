// 실제 키로 연결을 점검한다.  실행: npm run check   (다른 AI를 시험하려면 AI_PROVIDER=openai npm run check)
// AI 한 번, OpenStreetMap 한 번, Google Places 두 번, 조건 검증 한 번, 숙박 요금 조회(SerpApi) 한 번을 실제로 호출하므로 소액의 사용량이 발생한다.
import { setupStatus } from '../server/rooms.js';
import * as A from '../server/agents.js';
import * as P from '../server/places.js';
import * as H from '../server/hotels.js';
import * as F from '../server/fx.js';
import * as G from '../server/geo.js';

const su = setupStatus();
console.log(`AI:          ${su.aiText}`);
console.log(`장소 데이터: ${su.placesText}`);
console.log(`숙박 요금:   ${su.hotelsText}\n`);
let failed = false;
const step = async (name, fn) => {
  const t = Date.now();
  try { const out = await fn(); console.log(`✓ ${name} (${((Date.now() - t) / 1000).toFixed(1)}초)\n  ${out}\n`); return true; } catch (e) { failed = true; console.log(`✗ ${name}\n  ${e.message}\n`); return false; }
};

let cands = [];
let destPlace = null;
if (su.ai) {
  await step('질문 설계 Agent — 여행지 질문지 만들기', async () => {
    const qs = await A.designQuestions({ stage: 'dest', origin: '서울' });
    return qs.map((q) => `${q.q} [${q.options.join(' / ')}]`).join('\n  ');
  });
} else { failed = true; console.log('✗ AI 키가 없어 AI 점검을 건너뜁니다.\n'); }

// 여행지의 위치는 OpenStreetMap에서 찾는다 (키 없음). Google Places의 하루 한도는 숙소 · 음식점 검색에 쓴다
let dest = null;
await step('OpenStreetMap — 여행지 찾기 (강릉)', async () => {
  dest = await G.findPlace('강원특별자치도 강릉시');
  if (!dest) throw new Error('결과가 없어요.');
  destPlace = dest;
  return `${dest.name} · ${dest.address} · (${dest.location.lat.toFixed(3)}, ${dest.location.lng.toFixed(3)})`;
});

if (su.places) {
  if (dest) {
    await step('Google Places — 음식점 찾기 (강릉 맛집)', async () => {
      cands = await P.searchPlaces('food', ['강릉 맛집'], dest.location, 20000, 3);
      if (!cands.length) throw new Error('결과가 없어요.');
      return cands.map((c) => `${c.name} · ★${c.rating ?? '-'} (${c.ratingCount ?? 0}) · ${c.priceRange ? `${c.priceRange.start}~${c.priceRange.end ?? ''} ${c.priceRange.currency}` : c.priceLevel || '가격 정보 없음'} · 리뷰 ${c.reviews.length}건`).join('\n  ');
    });
  }
} else { failed = true; console.log('✗ Google Places 키가 없어 장소 점검을 건너뜁니다.\n'); }

if (su.ai && cands.length) {
  await step('필수조건 검증 — 실제 장소 데이터로 조건 판정', async () => {
    const conds = [
      { key: 'a', label: '1인 식사 예산 2만 원 이하', type: 'limit', limit: { name: '1인 식사 예산', value: 20000, unit: '원', dir: 'max' } },
      { key: 'b', label: '해산물 제외', type: 'avoid', limit: null },
    ];
    const m = await A.verify({ stage: 'food', origin: '서울', dest: '강릉', cands, conds });
    return cands.map((c) => `${c.name}: ${conds.map((k) => { const x = m.get(c.id).get(k.key); return `${k.label} → ${x.status}${x.value != null ? ` (${x.value})` : ''} · ${x.basis}`; }).join(' | ')}`).join('\n  ');
  });
}

// 숙소: Google 호텔에서 2주 뒤 1박 요금과 함께 숙소를 받아, 여행지 안에 있는 곳을 고른다 (숙소 단계는 Google Places를 쓰지 않는다)
if (su.hotels) {
  const checkIn = H.addDays(new Date().toISOString().slice(0, 10), 14);
  const won = (n) => `${n.toLocaleString('ko-KR')}원`;
  await step(`숙박 요금 — Google 호텔 조회 (강릉 호텔, ${checkIn} 1박, 성인 2명)`, async () => {
    const props = await H.searchHotels({ query: '강릉 호텔', checkIn, nights: 1, adults: 2 });
    if (!props.length) throw new Error('결과가 없어요.');
    const priced = props.filter((p) => p.perNight);
    if (!priced.length) throw new Error(`숙소 ${props.length}곳을 받았지만 요금이 하나도 없어요.`);
    return [`숙소 ${props.length}곳 중 ${priced.length}곳에 요금`, ...priced.slice(0, 4).map((p) => `${p.name} · 1박 ${won(p.perNight)}`)].join('\n  ');
  });
  if (destPlace) {
    await step('숙소 후보 — Google 호텔의 숙소 중 강릉 안에 있는 곳 고르기', async () => {
      // 위 조회와 같은 요청이라 다시 과금되지 않는다
      const stays = await H.searchStays({ queries: ['강릉 호텔'], checkIn, nights: 1, adults: 2 });
      const inside = stays.filter((s) => (destPlace.area ? G.inArea(destPlace.area, s.location) : P.distanceKm(destPlace.location, s.location) <= 12));
      if (inside.length < 3) throw new Error(`요금이 있는 숙소 ${stays.length}곳 중 강릉 안에 있는 곳이 ${inside.length}곳뿐이에요.`);
      return [`요금이 있는 숙소 ${stays.length}곳 중 ${inside.length}곳이 강릉 안 (${destPlace.area ? '행정 구역 경계로 확인' : '중심에서 12km 안'})`, ...inside.slice(0, 4).map((s) => `${s.name} · 1박 ${won(s.stayPrice.perNight)}`)].join('\n  ');
    });
  }
} else { console.log('– 숙박 요금 키(SERPAPI_API_KEY)가 없어 요금 점검을 건너뜁니다. 숙소 요금 조건은 미확인으로 남아요.\n'); }

// 환율: 해외 여행지의 음식점 가격대(현지 통화)를 원화로 환산할 때 쓴다. 키가 필요 없고, 못 받아도 국내 여행에는 영향이 없다
{
  const fx = await F.rateOf('JPY');
  const usd = await F.rateOf('USD');
  console.log(fx && usd
    ? `✓ 환율 — ExchangeRate-API (${fx.date} 기준)\n  100엔 = ${Math.round(fx.rate * 100).toLocaleString('ko-KR')}원 · 1달러 = ${Math.round(usd.rate).toLocaleString('ko-KR')}원\n`
    : '– 환율을 받지 못했어요. 해외 여행지에서 현지 통화로 된 가격대의 예산 조건은 미확인으로 남아요.\n');
}

console.log(failed ? '점검에 실패한 항목이 있어요. 위 메시지를 확인해 주세요.' : '모두 정상이에요. npm start로 실행하세요.');
process.exit(failed ? 1 : 0);
