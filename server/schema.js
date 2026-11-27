// 공통 표기 도우미와 조건 형식
//
// 조건(cond) = { id, pid, stage, label, type: 'limit'|'want'|'avoid', limit: {name, value, unit, dir}|null, level: 'must'|'flex'|null }
// - 조건의 내용은 대리인 Agent(AI)가 대화에서 뽑는다. 정해진 질문 은행은 없다.
// - 숫자 한도(limit)가 있는 조건은 이름을 서버가 조합한다. 그래야 한도를 풀었을 때 이름을 다시 만들 수 있다.

export const STAGES = ['dest', 'stay', 'food'];
export const STAGE_LABEL = { dest: '여행지', stay: '숙소', food: '음식점' };

export function fmtWon(n) {
  if (n >= 10000 && n % 10000 === 0) return `${n / 10000}만 원`;
  if (n >= 10000 && n % 1000 === 0) return `${Math.floor(n / 10000)}만 ${(n % 10000) / 1000}천 원`;
  if (n < 10000 && n % 1000 === 0) return `${n / 1000}천 원`;
  return `${Math.round(n).toLocaleString('ko-KR')}원`;
}
export const fmtHours = (h) => (Number.isInteger(h) ? `${h}시간` : h % 1 === 0.5 ? `${Math.floor(h)}시간 30분` : `${h}시간`);

export function fmtValue(v, unit) {
  if (unit === '원') return fmtWon(v);
  if (unit === '시간') return fmtHours(v);
  return `${Number(v).toLocaleString('ko-KR')}${unit || ''}`;
}

/** 숫자 조건의 이름. 예: { name:'1박 요금', value:100000, unit:'원', dir:'max' } → '1박 요금 10만 원 이하' */
export function limitLabel({ name, value, unit, dir }) {
  const tail = dir === 'min' ? '이상' : ['시간', '분', 'km'].includes(unit) ? '이내' : '이하';
  return `${name} ${fmtValue(value, unit)} ${tail}`;
}

/** 한도를 풀 때 쓸 깔끔한 값: v 이상이면서 읽기 좋은 수 */
export function niceCeil(v, unit) {
  if (unit === '원') {
    const step = v < 50000 ? 1000 : v < 200000 ? 5000 : 10000;
    return Math.ceil(v / step) * step;
  }
  if (unit === '시간') return Math.ceil(v * 2) / 2;
  return Math.ceil(v);
}
export function niceFloor(v, unit) {
  if (unit === '원') {
    const step = v < 50000 ? 1000 : v < 200000 ? 5000 : 10000;
    return Math.floor(v / step) * step;
  }
  if (unit === '시간') return Math.floor(v * 2) / 2;
  return Math.floor(v);
}

const DIGIT_BATCHIM = { 0: 1, 1: 1, 3: 1, 6: 1, 7: 1, 8: 1 };
const DIGIT_RIEUL = { 1: 1, 7: 1, 8: 1 };
/** 조사 붙이기. josa('강릉', '은/는') → '강릉은' */
export function josa(word, pair) {
  const [withB, noB] = pair.split('/');
  const m = String(word).match(/[가-힣0-9](?=[^가-힣0-9]*$)/);
  if (!m) return word + noB;
  const ch = m[0];
  let batchim; let rieul;
  if (/[0-9]/.test(ch)) { batchim = !!DIGIT_BATCHIM[ch]; rieul = !!DIGIT_RIEUL[ch]; } else {
    const jong = (ch.charCodeAt(0) - 0xac00) % 28;
    batchim = jong !== 0; rieul = jong === 8;
  }
  if (pair === '으로/로') return word + (batchim && !rieul ? '으로' : '로');
  return word + (batchim ? withB : noB);
}

/** 'YYYY-MM-DD' → "12월 5일" */
export const fmtDay = (d) => `${Number(d.slice(5, 7))}월 ${Number(d.slice(8, 10))}일`;
/** 여행 날짜 { checkIn, nights } → "12월 5일부터 1박" */
export const tripText = (trip) => (trip ? `${fmtDay(trip.checkIn)}부터 ${trip.nights}박` : null);
