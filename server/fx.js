// 환율 — 해외 여행지에서는 Google 지도의 음식점 가격대가 현지 통화(엔, 달러 등)로 내려온다.
// 참여자의 예산 조건은 원화이므로, 실제 환율로 환산한 금액을 후보에 붙여 둔다. AI가 환율을 짐작하게 두지 않는다.
// 환율을 받지 못하면 환산 금액을 비워 두고(지어내지 않는다), 그 예산 조건은 “미확인”이 된다.
// 출처: ExchangeRate-API의 공개 환율(키 없음, 하루 한 번 갱신)  https://www.exchangerate-api.com/docs/free

import './env.js';

/** 참여자가 조건을 말하는 통화. 숙박 요금을 조회하는 통화와 같다 */
export const HOME = (process.env.HOTELS_CURRENCY || 'KRW').toUpperCase();
const URL_RATES = `https://open.er-api.com/v6/latest/${HOME}`;
const TTL = 12 * 60 * 60 * 1000;
const RETRY = 5 * 60 * 1000; // 실패하면 5분 동안은 다시 묻지 않는다

let mock = null;
let table = null; // { at, rates: { JPY: HOME 1단위가 몇 엔인지 }, date: 'YYYY-MM-DD' }
let failedAt = 0;
/** 테스트용: 실제 호출 대신 fn()이 돌려주는 { rates, date }를 쓴다 */
export function setFxMock(fn) { mock = fn; table = null; failedAt = 0; }

async function load() {
  if (table && Date.now() - table.at < TTL) return table;
  if (!mock && Date.now() - failedAt < RETRY) return null;
  try {
    if (mock) { table = { at: Date.now(), ...(await mock()) }; return table; }
    const res = await fetch(URL_RATES, { signal: AbortSignal.timeout(8000) });
    const data = await res.json();
    if (!res.ok || data?.result !== 'success' || !data.rates) throw new Error(data?.['error-type'] || `HTTP ${res.status}`);
    const at = Number(data.time_last_update_unix) * 1000;
    table = { at: Date.now(), rates: data.rates, date: new Date(Number.isFinite(at) && at > 0 ? at : Date.now()).toISOString().slice(0, 10) };
    return table;
  } catch (e) {
    failedAt = Date.now();
    console.warn(`[fx] 환율을 받지 못했어요: ${e.message}`);
    return null;
  }
}

/** currency 1단위가 HOME으로 얼마인지. 반환 { rate, date } 또는 null */
export async function rateOf(currency) {
  const cur = String(currency || '').toUpperCase();
  if (!cur || cur === HOME) return null;
  const t = await load();
  const per = t?.rates?.[cur];
  return Number.isFinite(per) && per > 0 ? { rate: 1 / per, date: t.date } : null;
}

// 환산한 금액은 어림값이므로 원화는 100원 단위로 맞춘다
const tidy = (n) => (HOME === 'KRW' || HOME === 'JPY' ? Math.round(n / 100) * 100 : Math.round(n * 100) / 100);

/**
 * 가격대가 다른 통화인 후보에 환산 금액을 붙인다: cand.priceHome = { start, end, currency, from, rate, date }
 * 환율을 못 받았거나 모르는 통화이면 아무것도 붙이지 않는다.
 */
export async function attachHome(cands) {
  let n = 0;
  for (const c of cands) {
    const r = c.priceRange;
    if (!r || !r.currency || r.currency.toUpperCase() === HOME) continue;
    const fx = await rateOf(r.currency);
    if (!fx) continue;
    c.priceHome = { start: tidy(r.start * fx.rate), end: r.end != null ? tidy(r.end * fx.rate) : null, currency: HOME, from: r.currency.toUpperCase(), rate: fx.rate, date: fx.date };
    n += 1;
  }
  return n;
}
