// 조율 엔진: 통과 · 탈락 · 일치도 · 결론을 정한다. AI를 부르지 않는다.
//
// 입력은 두 가지뿐이다.
//  · 검증표(matrix): 필수조건 검증이 실제 데이터에 근거해 채운 후보 × 조건의 충족 · 위반 · 미확인
//  · 조건 표시: 참여자가 고른 "꼭 지켜요 / 양보 가능해요"
//
// 원칙 (기획서 5.1)
//  1. 양보 여부는 조건 표시가 정한다.
//  2. 판정은 발언을 보지 않는다.
//  3. 결론도 조건으로 정한다. 꼭 지켜요 조건을 위반하지 않은 후보 중 조건 일치도가 가장 높은 한 곳.
// 주장 강도는 "양보하기 전에 몇 번 버티는가"에만 쓰인다. 말투는 여기서 쓰이지 않는다.

import { niceCeil, niceFloor, limitLabel } from './schema.js';

export const forceOf = (p) => (p.intensity <= 3 ? 0 : p.intensity <= 7 ? 1 : 2); // 0 약 · 1 중 · 2 강

const musts = (conds) => conds.filter((c) => c.level === 'must');
const flexes = (conds) => conds.filter((c) => c.level === 'flex');

export const cellOf = (m, cond, cand) => m.get(cand.id)?.get(cond.vkey) || null;

/** 조건 하나에 대한 후보의 판정: 'ok' | 'violate' | 'unknown' */
export function stat(m, cond, cand) {
  const cell = cellOf(m, cond, cand);
  if (!cell) return 'unknown';
  // 숫자 한도는 후보의 값이 알려져 있으면 그 값과 지금 한도를 직접 비교한다 (한도를 풀어도 다시 검증할 필요가 없다)
  if (cond.limit && cell.value != null) {
    return (cond.limit.dir === 'min' ? cell.value >= cond.limit.value : cell.value <= cond.limit.value) ? 'ok' : 'violate';
  }
  return cell.status;
}

/** 후보가 위반하는 꼭 지켜요 조건. 미확인은 위반으로 보지 않는다 */
export const mustViolations = (m, cand, conds) => musts(conds).filter((c) => stat(m, c, cand) === 'violate');
/** 꼭 지켜요 조건 중 데이터로 확인하지 못한 것 */
export const mustUnknowns = (m, cand, conds) => musts(conds).filter((c) => stat(m, c, cand) === 'unknown');

export const passSet = (m, pool, conds) => pool.filter((cand) => mustViolations(m, cand, conds).length === 0);

/** 조건 일치도: 양보 가능한 조건 중 충족이 확인된 개수 */
export function score(m, cand, conds) {
  const fl = flexes(conds);
  return { s: fl.filter((c) => stat(m, c, cand) === 'ok').length, t: fl.length };
}

export function scoreLabel({ s, t }) {
  if (t === 0) return '높음';
  const r = s / t;
  return r >= 0.75 ? '높음' : r >= 0.5 ? '보통' : '낮음';
}

/** 일치도 높은 순. 같으면 확인 못 한 꼭 지켜요 조건이 적은 순, 그다음 원래 순서 */
export function rankByScore(m, cands, conds) {
  return cands
    .map((c, i) => ({ c, i, sc: score(m, c, conds).s, un: mustUnknowns(m, c, conds).length }))
    .sort((a, b) => b.sc - a.sc || a.un - b.un || a.i - b.i)
    .map((x) => x.c);
}

/** 조건에 가장 가까운 후보: 위반한 꼭 지켜요 조건이 적은 순 */
export function nearest(m, pool, conds, n = 3) {
  return pool
    .map((c, i) => ({ c, i, v: mustViolations(m, c, conds) }))
    .sort((a, b) => a.v.length - b.v.length || score(m, b.c, conds).s - score(m, a.c, conds).s || a.i - b.i)
    .slice(0, n)
    .map((x) => ({ cand: x.c, violated: x.v }));
}

/**
 * 숫자 한도를 어디까지 풀면 후보가 더 통과하는지 계산한다.
 * 이 조건 때문에만 막힌 후보들의 실제 값 중 한도에 가장 가까운 값. 값을 아는 후보가 없으면 null
 */
export function loosenTarget(m, pool, conds, c) {
  if (!c.limit) return null;
  const others = conds.filter((x) => x !== c);
  const vals = pool
    .filter((cand) => stat(m, c, cand) === 'violate' && mustViolations(m, cand, others).length === 0)
    .map((cand) => cellOf(m, c, cand)?.value)
    .filter((v) => v != null);
  if (!vals.length) return null;
  return c.limit.dir === 'min' ? niceFloor(Math.max(...vals), c.limit.unit) : niceCeil(Math.min(...vals), c.limit.unit);
}

/** 조건을 풀 때 제안할 한도: 후보가 더 통과하는 값. 값을 아는 후보가 없으면 20%만큼 푼다 */
export function relaxValue(m, pool, conds, c) {
  if (!c.limit) return null;
  const t = loosenTarget(m, pool, conds, c);
  if (t != null) return t;
  return c.limit.dir === 'min' ? niceFloor(c.limit.value * 0.8, c.limit.unit) : niceCeil(c.limit.value * 1.2, c.limit.unit);
}

/* ---------- 일반 모드: 개인에게만 되묻기 ---------- */

/** 통과 후보가 적을 때, 조건을 풀면 후보가 늘어나는 참여자를 찾아 한 사람에 하나씩 질문을 만든다 */
export function findAsks(m, pool, conds, declined) {
  const base = passSet(m, pool, conds).length;
  const best = new Map();
  for (const c of musts(conds)) {
    if (declined.has(c.id)) continue;
    const target = loosenTarget(m, pool, conds, c);
    let trial; let ask;
    if (target != null) {
      const limit = { ...c.limit, value: target };
      trial = conds.map((x) => (x === c ? { ...c, limit } : x));
      const more = c.limit.dir === 'min' ? '낮추면' : '늘리면';
      ask = { condId: c.id, pid: c.pid, action: 'loosen', value: target, title: `${c.limit.name} 조정 요청`, desc: `${c.limit.name}의 한도를 ${more} 후보를 더 찾을 수 있어요.`, keep: c.label, accept: limitLabel(limit) };
    } else {
      trial = conds.map((x) => (x === c ? { ...c, level: 'flex' } : x));
      ask = { condId: c.id, pid: c.pid, action: 'flex', title: '조건 조정 요청', desc: '이 조건을 양보 가능해요로 바꾸면 후보를 더 찾을 수 있어요.', keep: `${c.label} · 꼭 지켜요`, accept: `${c.label} · 양보 가능해요` };
    }
    const gain = passSet(m, pool, trial).length - base;
    if (gain <= 0) continue;
    const cur = best.get(c.pid);
    if (!cur || gain > cur.gain) best.set(c.pid, { ...ask, gain });
  }
  return [...best.values()];
}

/* ---------- 파이터 모드 ---------- */

export function newFight() {
  return {
    phase: 'open',   // open → must → flex → final | tie | empty
    alive: [],
    out: {},         // candId → 'must' | 'flex'
    queue: [],
    msgs: [],
    epoch: 0,        // 개입 · 조건 변경이 생기면 올린다. 계획해 둔 발언은 버린다
    beats: 0,
    spoke: {},
    favorite: {},
  };
}

const ownFit = (m, cand, conds) => conds.filter((c) => stat(m, c, cand) === 'ok').length;
const why = (m, cond, cand) => cellOf(m, cond, cand)?.basis || '';

function favoriteOf(m, part, pool) {
  const ok = pool.filter((c) => mustViolations(m, c, part.conds).length === 0);
  if (!ok.length || !part.conds.length) return null;
  return ok.map((c, i) => ({ c, i, v: ownFit(m, c, part.conds) })).sort((a, b) => b.v - a.v || a.i - b.i)[0].c;
}

/** 조건이 바뀐 뒤 살아 있는 후보를 다시 계산한다. 되살아난 후보 id를 돌려준다 */
export function recomputeAlive(m, f, pool, conds) {
  const pass = passSet(m, pool, conds);
  const before = new Set(f.alive);
  let alive = pass.filter((c) => f.out[c.id] !== 'flex');
  const max = Math.max(-1, ...alive.map((c) => score(m, c, conds).s));
  // 일치도가 낮아 빠졌던 후보라도, 바뀐 조건에서 최고 일치도 이상이면 다시 올린다
  for (const c of pass) if (f.out[c.id] === 'flex' && score(m, c, conds).s >= max) alive.push(c);
  alive = pool.filter((c) => alive.includes(c));
  f.alive = alive.map((c) => c.id);
  for (const id of f.alive) delete f.out[id];
  for (const id of before) if (!f.alive.includes(id) && !f.out[id]) f.out[id] = 'must';
  return f.alive.filter((id) => !before.has(id));
}

/**
 * 다음 장면의 수를 계획한다. 누가 무엇을 하는지만 정하고, 말은 대리인 Agent(AI)가 쓴다.
 * ctx = { stage, m, pool, parts:[{id,name,persona,conds}], f, maxBeats }
 * 반환: 수 목록. 각 수 = { who:'coord'|pid, type, ...재료, effect? } — effect는 화면에 보일 때 적용된다
 */
export function planBeat(ctx) {
  const { stage, m, pool, parts, f } = ctx;
  const conds = parts.flatMap((p) => p.conds);
  const byId = new Map(pool.map((c) => [c.id, c]));
  const alive = () => f.alive.map((id) => byId.get(id));
  const name = (id) => byId.get(id).name;
  const moves = [];
  f.beats += 1;

  if (f.phase === 'open') {
    moves.push({ who: 'coord', type: 'start', stage, names: pool.map((c) => c.name) });
    for (const p of parts) {
      const fav = favoriteOf(m, p, pool);
      f.favorite[p.id] = fav?.id || null;
      moves.push({
        who: p.id, type: 'open', pick: fav?.name || null,
        musts: musts(p.conds).map((c) => c.label), flexes: flexes(p.conds).map((c) => c.label),
      });
    }
    f.phase = 'must';
    return moves;
  }

  if (f.phase === 'must') {
    const claimed = new Set();
    const lost = new Map();
    for (const p of parts) {
      for (const c of musts(p.conds)) {
        const hit = alive().filter((cand) => !claimed.has(cand.id) && stat(m, c, cand) === 'violate');
        if (!hit.length) continue;
        hit.forEach((x) => claimed.add(x.id));
        moves.push({ who: p.id, type: 'veto', cands: hit.map((x) => x.name), cond: c.label, notes: hit.slice(0, 3).map((x) => `${x.name}: ${why(m, c, x)}`).filter((t) => !t.endsWith(': ')) });
        moves.push({ who: 'coord', kind: 'verify', type: 'outMust', cands: hit.map((x) => x.name), owner: p.name, cond: c.label, effect: { out: hit.map((x) => x.id), why: 'must' } });
        for (const o of parts) {
          if (o.id !== p.id && !lost.has(o.id) && hit.some((x) => x.id === f.favorite[o.id])) lost.set(o.id, name(f.favorite[o.id]));
        }
      }
    }
    for (const [pid, cname] of lost) moves.push({ who: pid, type: 'protest', cand: cname });
    const left = f.alive.filter((id) => !claimed.has(id));
    if (!left.length) {
      moves.push({ who: 'coord', type: 'empty', effect: { pending: { type: 'empty' } } });
      f.phase = 'empty';
      return moves;
    }
    f.phase = 'flex';
    if (claimed.size === 0 && f.rechecked) {
      f.rechecked = false;
      f.beats -= 1;
      return planBeat(ctx);
    }
    f.rechecked = false;
    moves.push({ who: 'coord', type: 'passed', names: left.map(name), none: claimed.size === 0 });
    return moves;
  }

  if (f.phase === 'flex') {
    const list = alive();
    const scored = list.map((c) => ({ c, ...score(m, c, conds) }));
    const max = Math.max(...scored.map((x) => x.s));
    const min = Math.min(...scored.map((x) => x.s));

    // 안전장치: 더 좁혀지지 않으면 조건 일치도가 가장 높은 후보로 정리한다
    if (f.beats > ctx.maxBeats && list.length > 1) {
      const drop = scored.filter((x) => x.s < max).map((x) => x.c.id);
      moves.push({ who: 'coord', type: 'safeguard', effect: drop.length ? { out: drop, why: 'flex' } : undefined });
      f.beats = 0;
      if (drop.length) return moves;
    }

    if (list.length === 1) {
      const w = list[0];
      const sc = score(m, w, conds);
      let agreed = 0;
      for (const p of parts) {
        const lostC = flexes(p.conds).filter((c) => stat(m, c, w) !== 'ok');
        if (lostC.length) {
          // 강도는 양보하기 전에 얼마나 버티는지만 바꾼다. 양보 가능한 조건은 결국 양보한다
          if (forceOf(p.persona) >= 1) moves.push({ who: p.id, type: 'resist', cand: w.name, conds: lostC.map((c) => c.label) });
          moves.push({ who: p.id, type: 'concede', cand: w.name, conds: lostC.map((c) => c.label), force: forceOf(p.persona) });
        } else if (agreed < 2) {
          agreed += 1;
          moves.push({ who: p.id, type: 'agree', cand: w.name });
        }
      }
      const unknown = [...new Set(mustUnknowns(m, w, conds).map((c) => c.label))];
      moves.push({ who: 'coord', kind: 'final', type: 'final', cand: w.name, ...sc, unknown, effect: { pending: { type: 'result', id: w.id, score: sc } } });
      f.phase = 'final';
      return moves;
    }

    if (max === min) {
      const sc = { s: max, t: scored[0].t };
      moves.push({ who: 'coord', kind: 'final', type: 'tie', names: list.map((c) => c.name), ...sc, effect: { pending: { type: 'tie', ids: list.map((c) => c.id), score: sc } } });
      f.phase = 'tie';
      return moves;
    }

    // 일치도가 가장 낮은 후보를 두고 싸운다
    const lows = scored.filter((x) => x.s === min);
    const favCount = (id) => parts.filter((p) => f.favorite[p.id] === id).length;
    const low = lows.sort((a, b) => favCount(a.c.id) - favCount(b.c.id))[0];
    const L = low.c;
    const hits = parts.map((p) => ({ p, lost: flexes(p.conds).filter((c) => stat(m, c, L) !== 'ok') })).filter((x) => x.lost.length);
    hits.sort((a, b) => b.lost.length - a.lost.length || (f.spoke[a.p.id] || 0) - (f.spoke[b.p.id] || 0));
    const attacker = hits[0].p;
    moves.push({
      who: attacker.id, type: 'attack', cand: L.name, conds: hits[0].lost.map((c) => c.label),
      notes: hits[0].lost.slice(0, 2).map((c) => why(m, c, L)).filter(Boolean),
    });

    const others = parts.filter((p) => p.id !== attacker.id)
      .map((p) => ({ p, fit: ownFit(m, L, p.conds), fav: f.favorite[p.id] === L.id ? 1 : 0 }))
      .sort((a, b) => b.fav - a.fav || b.fit - a.fit || (f.spoke[a.p.id] || 0) - (f.spoke[b.p.id] || 0));
    const d = others[0];
    if (d && (d.fav || d.fit > 0)) {
      const good = d.p.conds.filter((c) => stat(m, c, L) === 'ok').slice(0, 2);
      // 주장 강도가 높을수록 오래 버틴다. 결과는 같다
      const rounds = forceOf(d.p.persona);
      for (let n = 1; n <= rounds; n += 1) {
        moves.push({ who: d.p.id, type: 'defend', cand: L.name, goods: good.map((c) => c.label), notes: good.map((c) => why(m, c, L)).filter(Boolean), n });
        moves.push({ who: attacker.id, type: 'rebut', cand: L.name, s: low.s, t: low.t, n });
      }
      moves.push({ who: d.p.id, type: 'giveup', cand: L.name, force: rounds });
    } else if (d) {
      moves.push({ who: d.p.id, type: 'okout', cand: L.name });
    }
    moves.push({ who: 'coord', kind: 'verify', type: 'outFlex', cand: L.name, s: low.s, t: low.t, effect: { out: [L.id], why: 'flex' } });
    return moves;
  }

  return moves; // final · tie · empty: 더 할 일이 없다
}
