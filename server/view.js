// 참여자 한 명에게 보여 줄 화면 상태를 만든다.
// 일반 모드에서는 다른 사람의 조건·대화·사유를 절대 넣지 않는다. 파이터 모드에서는 싸움에 나온 조건이 모두에게 보인다.
// 장소 정보는 Google Places에서 가져온 그대로이고, 리뷰 원문은 화면에 싣지 않는다 (검증 근거로만 쓴다).

import { STAGES, STAGE_LABEL, limitLabel, fmtDay, tripText } from './schema.js';
import * as E from './engine.js';
import { aiStatus } from './ai.js';

const stars = (c) => (c.rating != null ? `★ ${c.rating}${c.ratingCount != null ? ` (${c.ratingCount.toLocaleString('ko-KR')})` : ''}` : null);
const price = (c) => (c.priceRange
  ? `${c.priceRange.start.toLocaleString('ko-KR')}${c.priceRange.end != null ? `~${c.priceRange.end.toLocaleString('ko-KR')}` : '~'} ${c.priceRange.currency === 'KRW' ? '원' : c.priceRange.currency}`
  : c.priceLevel);
const won = (n, cur) => `${Math.round(n).toLocaleString('ko-KR')}${cur === 'KRW' ? '원' : ` ${cur}`}`;
// 해외 음식점: 현지 통화 가격대를 실제 환율로 환산한 값 (fx.js). 환율을 못 받았으면 없다
const homePrice = (c) => (c.priceHome
  ? `약 ${c.priceHome.start.toLocaleString('ko-KR')}${c.priceHome.end != null ? `~${c.priceHome.end.toLocaleString('ko-KR')}` : '~'}${c.priceHome.currency === 'KRW' ? '원' : ` ${c.priceHome.currency}`}`
  : null);
// 숙박 요금: Google 호텔에서 여행 날짜로 조회한 1박 최저가 (hotels.js)
const night = (c) => (c.stayPrice ? `1박 ${won(c.stayPrice.perNight, c.stayPrice.currency)}~` : null);

/**
 * 후보 한 곳의 공개 정보.
 * checkConds를 주면 그 조건들에 대한 검증 결과(충족·위반·미확인과 근거)를 함께 싣는다.
 */
export function candView(room, sk, id, checkConds = []) {
  const c = room.cands.get(id);
  if (!c) return null;
  const st = room.stages[sk];
  const bits = sk === 'dest'
    ? [c.address, c.distanceKm != null ? `${room.origin}에서 약 ${c.distanceKm}km` : null]
    : [c.type, stars(c), night(c) || homePrice(c) || price(c)];
  const facts = [];
  if (sk === 'dest') {
    facts.push(['위치', c.address]);
    if (c.distanceKm != null) facts.push(['거리', `${room.origin}에서 직선거리 약 ${c.distanceKm}km`]);
  } else {
    if (c.type) facts.push(['유형', c.type]);
    if (c.address) facts.push(['주소', c.address]);
    if (stars(c)) facts.push(['평점', stars(c)]);
    if (c.stayPrice) {
      const p = c.stayPrice;
      facts.push(['1박 요금', `${won(p.perNight, p.currency)}부터 · ${fmtDay(p.checkIn)} 체크인 · 성인 ${p.adults}명 · 객실 1개`]);
      if (p.nights > 1) facts.push([`${p.nights}박 합계`, `${won(p.total, p.currency)}부터`]);
    } else if (sk === 'stay' && room.stayPriced) {
      facts.push(['1박 요금', '이 날짜의 요금을 찾지 못했어요']);
    }
    if (price(c)) facts.push(['가격대', homePrice(c) ? `${price(c)} (${homePrice(c)})` : price(c)]);
    const amen = [...new Set([...c.amenities, ...(c.hotelAmenities || [])])].slice(0, 10);
    if (amen.length) facts.push(['편의', amen.join(' · ')]);
    const hi = c.hotelInfo;
    if (hi?.locationRating) facts.push(['위치 평점', `${hi.locationRating} / 5`]);
    if (hi?.topics?.length) facts.push(['리뷰에서', hi.topics.slice(0, 4).map((t) => `${t.name} 긍정 ${t.pos} · 부정 ${t.neg}`).join(', ')]);
    if (hi?.nearby?.length) facts.push(['주변', hi.nearby.slice(0, 3).join(', ')]);
    if (hi?.checkIn || hi?.checkOut) facts.push(['체크인', [hi.checkIn, hi.checkOut && `체크아웃 ${hi.checkOut}`].filter(Boolean).join(' · ')]);
  }
  return {
    id: c.id, name: c.name, sub: bits.filter(Boolean).join(' · '), blurb: c.summary || null,
    facts, mapsUri: c.mapsUri || null,
    src: c.source === 'hotels' ? 'Google 호텔' : c.source === 'osm' ? '© OpenStreetMap' : 'Google Maps',
    priceNote: c.stayPrice ? '요금 · Google 호텔, 조회 시점 최저가'
      : c.priceHome ? `원화 환산 · ${fmtDay(c.priceHome.date)} 환율 (ExchangeRate-API)` : null,
    checks: checkConds.map((k) => ({ label: k.label, status: E.stat(st.matrix, k, c), basis: E.cellOf(st.matrix, k, c)?.basis || '' })),
  };
}

function resultView(room, sk, me) {
  const r = room.results[sk];
  if (!r) return null;
  const total = room.parts.length;
  const idx = STAGES.indexOf(sk);
  const rankOnly = room.mode === 'normal' && sk === 'food'; // 일반 모드 음식점은 순위만 보여 준다
  const mine = me ? me.st[sk].conds.filter((c) => c.level) : [];
  // 확인하지 못한 꼭 지켜요 조건: 일반 모드에서는 내 것만, 파이터 모드에서는 모두의 것을 보여 준다
  const unknown = r.unknown.filter((u) => room.mode === 'fighter' || (me && u.pid === me.id)).map((u) => u.label);
  return {
    key: sk, label: STAGE_LABEL[sk], mode: room.mode, how: r.how, rankOnly,
    cand: candView(room, sk, r.candId, mine),
    score: r.score, unknown: [...new Set(unknown)],
    ranking: r.ranking ? r.ranking.map((x, i) => ({ rank: i + 1, cand: candView(room, sk, x.id, mine), picks: x.picks, total, level: E.scoreLabel(x) })) : null,
    tied: r.tied ? r.tied.map((id) => room.cands.get(id).name) : null,
    next: idx < STAGES.length - 1 ? STAGE_LABEL[STAGES[idx + 1]] : null,
  };
}

/** 공유 링크로 보는 여행 계획 요약 */
export function summaryView(room) {
  const done = STAGES.every((k) => room.results[k]);
  return {
    id: room.id, title: room.title, mode: room.mode, done, people: room.parts.length, trip: tripText(room.trip),
    results: done ? Object.fromEntries(STAGES.map((k) => [k, resultView(room, k, null)])) : null,
  };
}

export const publicView = (room) => ({ id: room.id, title: room.title, deadline: room.deadline, origin: room.origin, trip: tripText(room.trip), closed: room.closed, people: room.parts.length });

/** 싸움 기록. 파이터 모드에서는 대리인들의 발언과 조건이 모든 참여자에게 그대로 보인다 */
function fightView(room, me, sk) {
  const st = room.stages[sk];
  const f = st.fight;
  const ps = me.st[sk];
  const nameOf = (id) => room.parts.find((p) => p.id === id)?.name;
  return {
    msgs: f.msgs.map((m) => ({ id: m.id, who: m.who, kind: m.kind, text: m.text, name: m.who === 'coord' ? null : nameOf(m.who), mine: m.who === me.id })),
    priv: ps.priv, // 내 개입에 대한 답은 나에게만 보인다
    cands: st.pool.map((c) => ({ id: c.id, name: c.name, alive: f.alive.includes(c.id) })),
    board: room.parts.map((p) => ({
      name: p.name, me: p.id === me.id, intensity: p.persona.intensity, tone: p.persona.tone, style: p.persona.style || '',
      conds: p.st[sk].conds.filter((c) => c.level).map((c) => ({ label: c.label, level: c.level })),
    })),
    canIntervene: st.phase === 'fight' && !ps.intervened && !st.error,
  };
}

export function buildView(room, pid) {
  const me = room.parts.find((p) => p.id === pid);
  const sk = STAGES[room.stageIdx];
  const st = room.stages[sk];
  const ps = me.st[sk];
  const fighter = room.mode === 'fighter';
  const allConds = room.parts.flatMap((p) => p.st[sk].conds.filter((c) => c.level));
  const mine = ps.conds.filter((c) => c.level);

  const cur = {
    key: sk, label: STAGE_LABEL[sk], phase: st.phase,
    dest: room.picked.dest?.name || null, stay: room.picked.stay?.name || null,
    preparing: !st.questions,                       // 질문 설계 Agent가 질문지를 만드는 중
    error: st.error,                                // AI나 장소 API 호출이 실패했을 때: { step, message }
    search: st.search?.step || null,                // find → verify → done
    questions: ps.submitted || !st.questions ? [] : st.questions,
    my: {
      method: ps.method, answers: ps.answers, chat: ps.chat, chatDone: ps.chatDone,
      conds: ps.conds.map((c) => ({ id: c.id, label: c.label, level: c.level })),
      drafted: ps.drafted, submitted: ps.submitted, picks: ps.picks, intervened: ps.intervened,
    },
    counts: { total: room.parts.length, submitted: room.parts.filter((p) => p.st[sk].submitted).length, cands: st.pool.length },
  };

  if (st.coord) {
    const ask = st.coord.asks[pid];
    cur.coord = {
      round: Math.max(1, st.coord.round), max: 3, status: st.coord.status,
      ask: ask ? { title: ask.title, desc: ask.desc, keep: ask.keep, accept: ask.accept } : null, // 질문은 본인에게만 보인다
    };
  }

  if (st.pick) {
    cur.pick = {
      cands: st.pick.cands.map((id) => ({ ...candView(room, sk, id, mine), level: E.scoreLabel(E.score(st.matrix, room.cands.get(id), allConds)) })),
      picked: room.parts.filter((p) => p.st[sk].picks).length, total: room.parts.length,
    };
  }

  if (st.fight) cur.fight = fightView(room, me, sk);

  if (st.phase === 'relax') {
    cur.relax = {
      round: st.relax.round, answered: !!st.relax.answers[pid],
      count: Object.keys(st.relax.answers).length, total: room.parts.length,
      mine: ps.conds.filter((c) => c.level === 'must').map((c) => {
        const v = E.relaxValue(st.matrix, st.pool, allConds, c);
        return { id: c.id, label: c.label, loosen: v != null ? limitLabel({ ...c.limit, value: v }) : null };
      }),
    };
  }

  if (st.phase === 'tie') {
    cur.tie = {
      cands: st.tie.cands.map((id) => candView(room, sk, id, mine)), score: st.tie.score,
      myVote: st.tie.votes[pid] || null, voted: Object.keys(st.tie.votes).length, total: room.parts.length,
      method: st.tie.method, ranked: !!st.ranking,
    };
  }

  if (st.phase === 'nomatch') {
    cur.nomatch = { near: st.nomatch.near.map((n) => ({ cand: candView(room, sk, n.id, mine), violated: n.violated })) };
  }

  const pending = STAGES.find((k) => room.results[k] && !me.st[k].ack) || null;
  const finished = STAGES.every((k) => room.results[k] && me.st[k].ack);

  return {
    ai: aiStatus().provider,
    room: {
      id: room.id, title: room.title, deadline: room.deadline, origin: room.origin, trip: tripText(room.trip), closed: room.closed, mode: room.mode,
      stageIdx: room.stageIdx,
      parts: room.parts.map((p) => ({ id: p.id, name: p.name, isHost: p.isHost, me: p.id === pid, submitted: p.st[sk].submitted, ready: !fighter || p.persona.set })),
    },
    me: { id: me.id, name: me.name, isHost: me.isHost, wantFighter: me.wantFighter, persona: me.persona, modeAck: me.modeAck },
    cur, pending, finished,
    // 방금 끝난 싸움: 결론을 확인하기 전까지 기록을 계속 볼 수 있다
    lastFight: pending && room.stages[pending].fight ? fightView(room, me, pending) : null,
    results: Object.fromEntries(STAGES.filter((k) => room.results[k]).map((k) => [k, resultView(room, k, me)])),
  };
}
