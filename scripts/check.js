// 실제 키로 연결을 점검한다.  실행: npm run check   (다른 AI를 시험하려면 AI_PROVIDER=openai npm run check)
// AI 한 번, Google Places 세 번, 조건 검증 한 번, 숙박 요금 조회(SerpApi) 한 번을 실제로 호출하므로 소액의 사용량이 발생한다.
import { setupStatus } from '../server/rooms.js';
import * as A from '../server/agents.js';
import * as P from '../server/places.js';
import * as H from '../server/hotels.js';
import * as F from '../server/fx.js';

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

if (su.places) {
  let dest = null;
  await step('Google Places — 여행지 찾기 (강릉)', async () => {
    dest = await P.findPlace('강원특별자치도 강릉시');
    if (!dest) throw new Error('결과가 없어요.');
    destPlace = dest;
    return `${dest.name} · ${dest.address} · (${dest.location.lat.toFixed(3)}, ${dest.location.lng.toFixed(3)})`;
  });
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

// 숙박 요금: Google 호텔에서 2주 뒤 1박 요금을 조회하고, Google Places 숙소 후보와 얼마나 맞는지 본다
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
  if (su.places && destPlace) {
    await step('숙박 요금 — Google Places 숙소 후보에 요금 붙이기', async () => {
      const pool = await P.searchPlaces('stay', ['강릉 호텔'], destPlace.location, 25000, 24);
      // 위 조회와 같은 요청이라 다시 과금되지 않는다
      const { priced: n, extra } = await H.attachPrices(pool, { queries: ['강릉 호텔'], checkIn, nights: 1, adults: 2 });
      if (!n && !extra.length) throw new Error(`후보 ${pool.length}곳 중 요금이 붙은 곳이 없어요. 이름 · 좌표 맞추기를 손봐야 해요.`);
      return [`Google Places 후보 ${pool.length}곳 중 ${n}곳에 요금이 붙었고, Google 호텔에만 있는 요금 확인된 숙소가 ${extra.length}곳 더 있어요`, ...pool.filter((c) => c.stayPrice).slice(0, 4).map((c) => `${c.name} · 1박 ${won(c.stayPrice.perNight)}`)].join('\n  ');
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
