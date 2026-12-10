// 여행 의견 조율 Agent — 화면
// 서버가 보내 주는 "내 화면 상태(view)"를 그대로 그린다. 빌드 과정 없이 Preact + htm으로 동작한다.

import { html, render, useState, useEffect, useRef, useMemo } from './vendor/htm-preact.js';
import qrcode from './vendor/qrcode.js';

/* ---------- 공통 ---------- */

const STAGES = [['dest', '여행지'], ['stay', '숙소'], ['food', '음식점']];
const path = location.pathname;
const ROOM_ID = (path.match(/^\/r\/([A-Za-z0-9]+)/) || [])[1]?.toUpperCase();
const SHARE_ID = (path.match(/^\/s\/([A-Za-z0-9]+)/) || [])[1]?.toUpperCase();

const session = {
  get: (id) => { try { return JSON.parse(sessionStorage.getItem(`trip:${id}`)) || {}; } catch { return {}; } },
  set: (id, v) => sessionStorage.setItem(`trip:${id}`, JSON.stringify({ ...session.get(id), ...v })),
};

async function api(method, url, body, token) {
  const res = await fetch(url, {
    method,
    headers: { ...(body ? { 'content-type': 'application/json' } : {}), ...(token ? { 'x-token': token } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.message || '요청을 처리하지 못했어요.'), { code: data.error, status: res.status });
  return data;
}

function josa(word, pair) {
  const [a, b] = pair.split('/');
  const ch = String(word).trim().slice(-1);
  const code = ch.charCodeAt(0) - 0xac00;
  if (code < 0 || code > 11171) return word + b;
  const jong = code % 28;
  if (pair === '으로/로') return word + (jong && jong !== 8 ? '으로' : '로');
  return word + (jong ? a : b);
}

const deadlineText = (d) => (d ? `목표 시간 ${d}` : '목표 시간 없음');

/** 복사했으면 true. quiet이면 성공 안내는 부른 쪽이 화면에서 직접 보여 준다 */
async function copy(text, toast, quiet) {
  const ok = () => { if (!quiet) toast('복사했어요'); return true; };
  try { await navigator.clipboard.writeText(text); return ok(); } catch {
    const el = document.createElement('textarea');
    el.value = text; document.body.appendChild(el); el.select();
    try {
      if (!document.execCommand('copy')) throw new Error('copy');
      return ok();
    } catch { toast('복사하지 못했어요. 직접 선택해 복사해 주세요.'); return false; } finally { el.remove(); }
  }
}

const ICONS = {
  copy: () => html`<rect x="5.5" y="5.5" width="8" height="8" rx="1.8" /><path d="M3.6 10.5h-.3a1.3 1.3 0 0 1-1.3-1.3V3.3A1.3 1.3 0 0 1 3.3 2h5.9a1.3 1.3 0 0 1 1.3 1.3v.3" />`,
  check: () => html`<path d="M3 8.4l3.2 3.2L13 4.8" />`,
  next: () => html`<path d="M2.5 8h11M9.5 4l4 4-4 4" />`,
};

function Icon({ name }) {
  return html`<svg class="ic" viewBox="0 0 16 16" aria-hidden="true">${ICONS[name]()}</svg>`;
}

/** 링크를 QR 코드의 검은 칸 경로로 바꾼다. 브라우저 안에서 만들며 링크를 밖으로 보내지 않는다. */
function qrPath(text) {
  const qr = qrcode(0, 'M');
  qr.addData(text);
  qr.make();
  const n = qr.getModuleCount();
  const quiet = 4; // 둘레 여백(칸 수): 이보다 좁으면 카메라가 잘 읽지 못한다
  let d = '';
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (!qr.isDark(r, c)) continue;
      let run = 1;
      while (c + run < n && qr.isDark(r, c + run)) run++;
      d += `M${c + quiet} ${r + quiet}h${run}v1h-${run}z`;
      c += run - 1;
    }
  }
  return { size: n + quiet * 2, d };
}

function QR({ text, label }) {
  const { size, d } = useMemo(() => qrPath(text), [text]);
  return html`
    <svg class="qr" viewBox=${`0 0 ${size} ${size}`} role="img" aria-label=${label} shape-rendering="crispEdges">
      <rect width=${size} height=${size} fill="#fff" />
      <path d=${d} fill="#000" />
    </svg>`;
}

/* ---------- 틀 ---------- */

function Frame({ title, back, right, steps, bar, tight, footer, overlay, notice, bodyRef, children }) {
  return html`
    <div class="phone">
      <header class="top">
        ${back && html`<button class="back" onClick=${back}>이전</button>`}
        <div class="top-title">${title}</div>
        ${right}
      </header>
      ${steps}
      ${bar}
      <main class=${`body${tight ? ' tight' : ''}`} ref=${bodyRef}>${children}</main>
      ${footer && html`<footer class="foot">${footer}</footer>`}
      ${overlay}
      ${notice}
    </div>`;
}

function Sheet({ onClose, mid, children }) {
  return html`
    <div class=${`scrim${mid ? ' mid' : ''}`} onClick=${onClose}>
      <div class="sheet" role="dialog" aria-modal="true" onClick=${(e) => e.stopPropagation()}>${children}</div>
    </div>`;
}

function Steps({ view }) {
  const idx = view.pending ? STAGES.findIndex(([k]) => k === view.pending) : view.room.stageIdx;
  return html`
    <nav class="steps" aria-label="진행 단계">
      ${STAGES.map(([k, label], i) => {
        const r = view.results[k];
        const done = !!r && i !== idx;
        return html`
          <div class=${`st${i === idx ? ' on' : ''}${done ? ' done' : ''}`}>
            <span class="n">${i + 1}</span>
            <span class="v">${done && r.cand ? (r.picks?.length > 1 ? `${r.cand.name} 외 ${r.picks.length - 1}곳` : r.cand.name) : label}</span>
          </div>`;
      })}
    </nav>`;
}

const CHECK = { ok: ['충족', '✓'], violate: ['위반', '✕'], unknown: ['미확인', '?'] };

/** 후보 정보와 내 조건을 검증한 결과 */
function Facts({ cand }) {
  return html`
    <div class="facts">
      ${cand.facts.map(([k, v]) => html`<div class="f"><span class="k">${k}</span><span class="v">${v}</span></div>`)}
    </div>
    ${cand.checks?.length > 0 && html`
      <div class="hr"></div>
      <div class="sec">내 조건 검증</div>
      <div class="checks">
        ${cand.checks.map((c) => html`
          <div class=${`chk ${c.status}`}>
            <span class="mark" aria-hidden="true">${CHECK[c.status][1]}</span>
            <div><b>${c.label}</b> <span class="st">${CHECK[c.status][0]}</span>${c.basis && html`<small>${c.basis}</small>`}</div>
          </div>`)}
      </div>`}
    <div class="src">
      ${cand.mapsUri && html`
        <a class="link" href=${cand.mapsUri} target="_blank" rel="noopener">
          ${cand.mapsTitle ? html`<span translate="no" style="white-space: nowrap">Google Maps</span> · ${cand.mapsTitle}` : '지도에서 보기'}
        </a>`}
      ${cand.webSource ? html`<span>
        <a class="link" href=${cand.webSource.url} target="_blank" rel="noopener">검색 출처 · ${cand.webSource.title}</a>
        ${cand.priceNote && html`<br />${cand.priceNote}`}
      </span>`
        : cand.mapsTitle ? (cand.priceNote && html`<span>${cand.priceNote}</span>`)
        : html`<span>장소 정보 · ${cand.src || 'Google Maps'}${cand.priceNote ? html`<br />${cand.priceNote}` : ''}</span>`}
    </div>`;
}

/** AI나 장소 API 호출이 실패했을 때 */
function ErrorCard({ error, act }) {
  const [busy, setBusy] = useState(false);
  return html`
    <div class="errcard" role="alert">
      <b>${error.step === "judge" ? "심판의 판단을 받지 못했어요" : error.step === "questions" ? "질문을 준비하지 못했어요" : error.step === "search" ? "후보를 찾거나 검증하지 못했어요" : "대리인의 발언을 받지 못했어요"}</b>
      <p>${error.message}</p>
      <button class="btn sm" disabled=${busy} onClick=${async () => { setBusy(true); await act("retry"); setBusy(false); }}>다시 시도</button>
    </div>`;
}

function HelpSheet({ onClose }) {
  const steps = [
    ['방을 만들고 링크를 공유해요', '여행 이름, 출발지, 여행 날짜, 음식점을 몇 곳 정할지 골라 초대해요. 목표 시간은 선택이에요.'],
    ['조건을 고르면서 중요도를 정해요', '여행지, 숙소, 음식점 순서로 하나씩 물어봐요. 답을 고르면서 꼭 지켜요 / 양보 가능해요를 함께 정해요.'],
    ['내 대리인이 조사해요', '대리인이 내 조건으로 실제 장소를 찾는 과정을 내 화면에서 볼 수 있어요.'],
    ['대리인들이 단체 대화방에서 토론해요', '한 명씩 짧게 말하고 서로의 말에 답해요. 끼어들고 싶으면 내 대리인에게 말해 주세요.'],
    ['심판의 후보를 승인하거나 거부해요', '심판이 정할 곳보다 2곳 많은 후보와 근거를 내요. 참여자의 절반을 넘게 승인한 곳으로 정해요.'],
  ];
  return html`
    <${Sheet} onClose=${onClose}>
      <div class="sheet-h"><h2>어떻게 쓰나요?</h2><button class="x" aria-label="닫기" onClick=${onClose}></button></div>
      <p class="sub">대리인 Agent가 각자의 조건으로 토론해 여행 계획을 정해요.</p>
      ${steps.map(([t, d], i) => html`<div class="how"><span class="n">${i + 1}</span><div><b>${t}</b><span>${d}</span></div></div>`)}
      <div class="hr"></div>
      <p class="note" style="margin-top:0">조건을 입력하는 대화와 내 대리인의 조사 과정은 나에게만 보여요. 토론에 나온 조건과 발언은 모든 참여자에게 보여요.</p>
    <//>`;
}

/* ---------- 01 방 만들기 ---------- */

const MAX_NIGHTS = 14; // 서버가 받는 가장 긴 숙박
const FOOD_COUNTS = [1, 2, 3]; // 방장이 정할 수 있는 음식점 수. 심판은 그보다 2곳 많은 후보를 낸다

function DateSheet({ value, onApply, onClose, trip }) {
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const plus = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
  const between = (a, b) => Math.round((b - a) / 864e5);
  // 목표 시간은 날짜 하나, 여행 날짜는 가는 날(day)과 마지막 날(end)을 차례로 누른다
  const init = value?.date || (trip ? null : plus(today, 3));
  const [ym, setYm] = useState(() => { const d = init || today; return [d.getFullYear(), d.getMonth()]; });
  const [day, setDay] = useState(init);
  const [end, setEnd] = useState(trip && value ? plus(value.date, value.nights) : null);
  const [hour, setHour] = useState(value?.hour ?? 18);
  const [tooLong, setTooLong] = useState(false);
  const first = new Date(ym[0], ym[1], 1);
  const days = new Date(ym[0], ym[1] + 1, 0).getDate();
  const cells = [...Array(first.getDay()).fill(null), ...Array.from({ length: days }, (_, i) => new Date(ym[0], ym[1], i + 1))];
  const same = (a, b) => a && b && a.getTime() === b.getTime();
  const move = (d) => { const n = new Date(ym[0], ym[1] + d, 1); setYm([n.getFullYear(), n.getMonth()]); };
  const hh = `${String(hour).padStart(2, '0')}:00`;
  const DOW = ['일', '월', '화', '수', '목', '금', '토'];
  const md = (d) => `${d.getMonth() + 1}월 ${d.getDate()}일`;
  const withDow = (d) => `${md(d)} (${DOW[d.getDay()]})`;
  const nights = day && end ? between(day, end) : 0;
  const pick = (d) => {
    if (!trip) return setDay(d);
    setTooLong(false);
    // 처음 누르거나, 이미 다 골랐거나, 가는 날보다 앞을 누르면 가는 날부터 다시 고른다
    if (!day || end || d <= day) { setDay(d); setEnd(null); return; }
    if (between(day, d) > MAX_NIGHTS) return setTooLong(true);
    setEnd(d);
  };
  const mark = (d) => {
    if (same(d, day)) return end ? 'on from' : 'on';
    if (same(d, end)) return 'on to';
    return day && end && d > day && d < end ? 'in' : '';
  };
  const said = (d) => (!trip ? undefined : same(d, day) ? `${withDow(d)} 가는 날` : same(d, end) ? `${withDow(d)} 마지막 날` : undefined);
  const ymd = day && `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`;
  return html`
    <${Sheet} onClose=${onClose}>
      <div class="sheet-h"><h2>${trip ? '여행 날짜' : '목표 시간 설정'}</h2><button class="x" aria-label="닫기" onClick=${onClose}></button></div>
      <div class="cal-h">
        <button class="nav" aria-label="이전 달" onClick=${() => move(-1)}></button>
        <b>${ym[0]}년 ${ym[1] + 1}월</b>
        <button class="nav next" aria-label="다음 달" onClick=${() => move(1)}></button>
      </div>
      <div class="cal">
        ${DOW.map((d) => html`<div class="dow">${d}</div>`)}
        ${cells.map((d) => (d
          ? html`<div class=${`c ${mark(d)}`}><button disabled=${d < today} aria-label=${said(d)} aria-pressed=${!!(same(d, day) || same(d, end))} onClick=${() => pick(d)}>${d.getDate()}</button></div>`
          : html`<span></span>`))}
      </div>
      <div class="cal-t">
        ${!trip
          ? html`<span>목표 시각</span>
            <select value=${hour} onChange=${(e) => setHour(Number(e.target.value))} aria-label="목표 시각">
              ${Array.from({ length: 24 }, (_, h) => html`<option value=${h}>${String(h).padStart(2, '0')}:00</option>`)}
            </select>`
          : !day ? html`<span class="range hint" aria-live="polite">여행 가는 날을 눌러 주세요</span>`
          : !end ? html`<span class="range" aria-live="polite"><span>${withDow(day)} –</span> <span class="hint">마지막 날을 눌러 주세요</span></span>`
          : html`<span class="range" aria-live="polite"><span>${withDow(day)} –</span> <span>${withDow(end)}</span></span><span class="len">${nights}박 ${nights + 1}일</span>`}
      </div>
      ${tooLong && html`<p class="note" role="status">${MAX_NIGHTS}박 ${MAX_NIGHTS + 1}일까지 고를 수 있어요. 마지막 날을 다시 눌러 주세요.</p>`}
      <div class="actions">
        <button class="btn ghost auto" style="width:90px" onClick=${() => onApply(null)}>해제</button>
        ${trip
          ? html`<button class="btn" disabled=${!nights} onClick=${() => onApply({ date: day, nights, checkIn: ymd, text: `${md(day)} – ${md(end)} · ${nights}박 ${nights + 1}일` })}>적용</button>`
          : html`<button class="btn" onClick=${() => onApply({ date: day, hour, text: `${md(day)} ${hh}` })}>${md(day)} ${hh} 적용</button>`}
      </div>
    <//>`;
}

function Create() {
  const [title, setTitle] = useState('');
  const [origin, setOrigin] = useState('서울');
  const [setup, setSetup] = useState(null);
  useEffect(() => { api('GET', '/api/status').then(setSetup).catch(() => {}); }, []);
  const [deadline, setDeadline] = useState(null);
  const [trip, setTrip] = useState(null);
  const [foodCount, setFoodCount] = useState(1);
  const [sheet, setSheet] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const go = async () => {
    setBusy(true); setErr('');
    try {
      const r = await api('POST', '/api/rooms', { title, origin, deadline: deadline?.text, foodCount, trip: trip ? { checkIn: trip.checkIn, nights: trip.nights } : null });
      session.set(r.id, { hostKey: r.hostKey });
      location.href = `/r/${r.id}`;
    } catch (e) { setErr(e.message); setBusy(false); }
  };
  const needTrip = !!setup?.hotels; // 숙박 요금을 조회하는 서버에서는 여행 날짜가 있어야 한다
  const overlay = sheet === 'date'
    ? html`<${DateSheet} value=${deadline} onClose=${() => setSheet(null)} onApply=${(v) => { setDeadline(v); setSheet(null); }} />`
    : sheet === 'trip' ? html`<${DateSheet} trip value=${trip} onClose=${() => setSheet(null)} onApply=${(v) => { setTrip(v); setSheet(null); }} />`
    : sheet === 'help' ? html`<${HelpSheet} onClose=${() => setSheet(null)} />` : null;
  return html`
    <${Frame} title="새 방" right=${html`<button class="link" onClick=${() => setSheet('help')}>사용법</button>`} overlay=${overlay}
      footer=${html`<button class="btn" disabled=${!title.trim() || busy || (setup && !setup.ready) || (needTrip && !trip)} onClick=${go}>링크 생성하기</button>`}>
      <h1>어떤 여행을 정할까요?</h1>
      <label class="label" for="title">여행 이름</label>
      <input id="title" class="field" placeholder="예) 동기 겨울 여행" maxlength="24" value=${title}
        onInput=${(e) => setTitle(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && title.trim() && go()} />
      <label class="label" for="origin">출발지</label>
      <input id="origin" class="field" placeholder="예) 서울" maxlength="20" value=${origin} onInput=${(e) => setOrigin(e.target.value)} />
      <span class="label">여행 날짜${needTrip ? '' : ' · 선택'}</span>
      <button id="trip" class="field" onClick=${() => setSheet('trip')}><span>${trip ? trip.text : '날짜 고르기'}</span><span class="chev"></span></button>
      <p class="note">${setup && setup.ready && !setup.hotels
        ? '이 서버는 숙박 요금 조회가 꺼져 있어요(SERPAPI_API_KEY 없음). 숙소 요금 조건은 “미확인”으로 남아요.'
        : '숙소 요금을 이 날짜 기준으로 실제 조회해요.'}</p>
      <span class="label">정할 것</span>
      <div class="field fixed">여행지 → 숙소 → 음식점${foodCount > 1 ? ` ${foodCount}곳` : ''}</div>
      <span class="label" id="food-count">음식점은 몇 곳을 정할까요?</span>
      <div class="lv three" role="radiogroup" aria-labelledby="food-count">
        ${FOOD_COUNTS.map((n) => html`<button class=${foodCount === n ? 'on' : ''} role="radio" aria-checked=${foodCount === n} onClick=${() => setFoodCount(n)}>${n}곳</button>`)}
      </div>
      <span class="label">목표 시간 · 선택</span>
      <button class="field" onClick=${() => setSheet('date')}><span>${deadline ? deadline.text : '설정 안 함'}</span><span class="chev"></span></button>
      <p class="note">목표 시간 없이도 방을 만들 수 있어요.</p>
      ${setup && !setup.ready && html`
        <div class="errcard" role="alert">
          <b>서버에 API 키가 필요해요</b>
          ${!setup.ai && html`<p>${setup.aiText}</p>`}
          ${!setup.places && html`<p>${setup.placesText}</p>`}
          <p>키를 넣고 서버를 다시 시작해 주세요.</p>
        </div>`}
      ${err && html`<p class="err">${err}</p>`}
    <//>`;
}

/* ---------- 02 초대 · 입장 ---------- */

function Invite({ pub, onNext, toast }) {
  const link = `${location.origin}/r/${pub.id}`;
  // 링크를 복사했거나('copy') QR 코드를 크게 띄웠으면('qr') 보낸 것으로 보고 강조를 '내 의견 남기기'로 넘긴다.
  // 메신저에 다녀오느라 화면을 새로 읽어도 남도록 세션에 둔다
  const [sent, setSent] = useState(() => session.get(ROOM_ID).sent || '');
  const [qr, setQr] = useState(false);
  const [nudged, setNudged] = useState(false);
  const mark = (how) => { if (sent === 'copy') return; session.set(ROOM_ID, { sent: how }); setSent(how); };
  const copyLink = async () => { if (await copy(link, toast, true)) mark('copy'); };
  const next = () => {
    if (sent || nudged) return onNext();
    setNudged(true); // 안내는 한 번만. 다시 누르면 그대로 넘어간다
    toast('아직 링크를 안 보냈어요. 대기 화면에서도 보낼 수 있어요');
  };
  const copied = sent === 'copy';
  return html`
    <${Frame} title="초대하기"
      overlay=${qr && html`<${QRSheet} link=${link} onClose=${() => setQr(false)} />`}
      footer=${html`
        <p class="foot-hint">${sent ? '링크를 보냈다면, 이제 내 조건을 알려주세요' : '먼저 링크를 보내고 나서 내 조건을 남겨도 늦지 않아요'}</p>
        <button class=${`btn icon${sent ? '' : ' ghost'}`} onClick=${next}>내 의견 남기기<${Icon} name="next" /></button>`}>
      <h1>${pub.title} 방을${'\n'}만들었어요</h1>
      <p class="sub">함께 갈 사람에게 초대 링크를 보내주세요.</p>
      <span class="label">초대 링크</span>
      <div class="field" style="font-size:14px;overflow:hidden;white-space:nowrap">${link.replace(/^https?:\/\//, '')}</div>
      <button class=${`btn icon${copied ? ' done' : sent ? ' ghost' : ''}`} style="margin-top:8px" onClick=${copyLink}>
        ${copied ? html`<${Icon} name="check" />링크를 복사했어요 · 다시 복사` : html`<${Icon} name="copy" />초대 링크 복사`}
      </button>
      <span class="sr" role="status">${copied ? '링크를 복사했어요' : ''}</span>
      <button class="qrbox" aria-label="초대 링크 QR 코드 크게 보기" onClick=${() => { setQr(true); mark('qr'); }}>
        <${QR} text=${link} label="초대 링크 QR 코드" />
        <span class="cap">휴대폰 카메라로 찍으면 바로 들어올 수 있어요.</span>
      </button>
      <p class="note">${[`${pub.origin} 출발`, pub.trip, pub.foodCount > 1 && `음식점 ${pub.foodCount}곳`].filter(Boolean).join(' · ')}<br />${deadlineText(pub.deadline)}</p>
    <//>`;
}

function Join({ pub, hostKey, onJoined }) {
  const [name, setName] = useState('');
  const [pw, setPw] = useState('');
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [help, setHelp] = useState(false);
  const ready = name.trim() && /^\d{4}$/.test(pw);
  const go = async () => {
    if (!ready || busy) return;
    setBusy(true); setErr(null);
    try {
      const r = await api('POST', `/api/rooms/${pub.id}/join`, { name, password: pw, hostKey });
      onJoined(r.token);
    } catch (e) { setErr(e); setBusy(false); }
  };
  const wrong = err?.code === 'wrong_password';
  return html`
    <${Frame} title="초대받은 방" right=${html`<button class="link" onClick=${() => setHelp(true)}>사용법</button>`}
      overlay=${help && html`<${HelpSheet} onClose=${() => setHelp(false)} />`}
      footer=${html`<button class="btn" disabled=${!ready || busy} onClick=${go}>${wrong ? '다시 시도' : '들어가기'}</button>`}>
      <h1>${pub.title}</h1>
      <p class="sub">${[`${pub.origin} 출발`, pub.trip, pub.foodCount > 1 && `음식점 ${pub.foodCount}곳`, deadlineText(pub.deadline)].filter(Boolean).join(' · ')}</p>
      <div class="hr"></div>
      <label class="label" style="margin-top:0" for="nm">이름 또는 별명</label>
      <input id="nm" class="field" placeholder="예) 익명" maxlength="12" value=${name} onInput=${(e) => setName(e.target.value)} />
      <label class="label" for="pw">비밀번호</label>
      <input id="pw" class="field" type="password" inputmode="numeric" placeholder="숫자 4자리" maxlength="4" value=${pw}
        onInput=${(e) => setPw(e.target.value.replace(/\D/g, ''))} onKeyDown=${(e) => e.key === 'Enter' && go()} />
      ${wrong && html`<p class="err">비밀번호가 맞지 않아요.</p><p class="note" style="margin-top:4px">같은 이름으로 입장할 때 설정한 비밀번호를 입력해 주세요.</p>`}
      ${err && !wrong && html`<p class="err">${err.message}</p>`}
      ${pub.closed
        ? html`<p class="note">입장이 마감된 방이에요. 이미 들어왔던 이름과 비밀번호로만 다시 들어올 수 있어요.</p>`
        : html`<div class="notice">대리인들의 토론에 나온 조건과 발언은 모든 참여자에게 보여요. 조건을 입력하는 대화는 나에게만 보여요.</div>`}
    <//>`;
}

/* ---------- 03 의견 입력 ---------- */

function MethodSelect({ view, onPick, frame }) {
  const { cur } = view;
  const where = cur.key !== 'dest' && cur.dest ? `${cur.dest} ` : '';
  return html`
    <${Frame} ...${frame}>
      <h1>어떻게 의견을 남길까요?</h1>
      <p class="sub">지금은 ${where}${cur.label}에 대한 의견만 받아요.${cur.pickCount > 1 ? ` ${josa(cur.label, '은/는')} ${cur.pickCount}곳을 정해요.` : ''} 편한 방식을 직접 골라주세요.</p>
      <div style="margin-top:22px">
        <button class="opt" onClick=${() => onPick('quick')}>
          <b>간단 질문형</b><span>한 화면에서 선택지를 고르면서 중요도를 정해요.</span><span>짧게 의견을 남기고 싶을 때 좋아요.</span>
        </button>
        <button class="opt" onClick=${() => onPick('chat')}>
          <b>대화형</b><span>내 Agent와 대화하며 정리해요.</span><span>상황이나 이유를 자세히 전할 수 있어요.</span>
        </button>
      </div>
      <p class="note">방식을 바꿔도 작성한 의견은 유지돼요.</p>
    <//>`;
}

function Quick({ view, act, frame, onBack, onDone, fromEnd, correction, onResolve }) {
  const { cur } = view;
  const qs = correction ? cur.questions.filter((question) => question.key === correction.key) : cur.questions;
  const firstOpen = qs.findIndex((q) => !cur.my.answers[q.key]);
  const [i, setI] = useState(firstOpen < 0 ? (fromEnd ? qs.length - 1 : 0) : firstOpen);
  const q = qs[Math.min(i, qs.length - 1)];
  const a = cur.my.answers[q.key];
  const [sel, setSel] = useState(a?.values || []);
  const [none, setNone] = useState(!!a?.none);
  const [other, setOther] = useState(false);
  const [text, setText] = useState('');
  const [editedCustoms, setEditedCustoms] = useState(a?.customs || []);
  const [saving, setSaving] = useState(false);
  const heading = useRef(null);
  useEffect(() => {
    const cur2 = view.cur.my.answers[q.key];
    setSel(cur2?.values || []); setNone(!!cur2?.none); setOther(false); setText('');
  }, [q.key]);
  useEffect(() => { if (correction) heading.current?.focus(); }, [q.key]);
  const next = () => (i + 1 < qs.length ? setI(i + 1) : onDone());
  const send = async (body) => { if (await act('answer', { stage: cur.key, key: q.key, ...body })) next(); };
  const tap = (v) => {
    if (!q.multi && !correction) return send({ values: [v] });
    setNone(false);
    setSel(q.multi ? (sel.includes(v) ? sel.filter((x) => x !== v) : [...sel, v]) : [v]);
    if (correction && !q.multi) setEditedCustoms([]);
    return null;
  };
  const tapNone = () => {
    if (!correction && !q.multi) return send({ none: true });
    setNone(true); setSel([]);
    if (correction) setEditedCustoms([]);
  };
  const customs = correction ? editedCustoms : a?.customs || [];
  const addCustom = () => {
    const custom = text.trim();
    if (!custom) return;
    if (!correction) return send({ custom });
    setNone(false);
    if (!q.multi) setSel([]);
    setEditedCustoms(q.multi ? [...new Set([...customs, custom])] : [custom]);
    setOther(false); setText('');
  };
  const saveCorrection = async () => {
    setSaving(true);
    try { await onResolve({ key: q.key, values: sel, customs, none }); } finally { setSaving(false); }
  };
  return html`
    <${Frame} ...${frame} back=${() => (i > 0 ? setI(i - 1) : onBack())}
      footer=${correction
        ? html`<button class="btn" disabled=${saving || (!none && !sel.length && !customs.length)} onClick=${saveCorrection}>수정한 답 확인</button>`
        : q.multi && html`<button class="btn" disabled=${!none && !sel.length && !customs.length} onClick=${() => (none ? send({ none: true }) : sel.length ? send({ values: sel }) : next())}>다음</button>`}>
      <div class="kicker">${correction ? '내 Agent · 답변 다시 선택' : `내 Agent · 질문 ${i + 1}`}</div>
      <h1 ref=${heading} tabindex=${correction ? '-1' : undefined} aria-describedby=${correction ? 'input-conflict-reason' : undefined}>${q.q}</h1>
      ${correction && html`<p id="input-conflict-reason" class="sub" role="status">${correction.reason}</p>`}
      ${q.hint && html`<p class="sub">${q.hint}</p>`}
      ${q.multi && html`<p class="sub">여러 개를 골라도 돼요.</p>`}
      <div class="chips">
        ${q.options.map((o) => html`<button class=${`chip${sel.includes(o) && !none ? ' on' : ''}`} aria-pressed=${sel.includes(o) && !none} onClick=${() => tap(o)}>${o}</button>`)}
        <button class=${`chip${none ? ' on' : ''}`} aria-pressed=${none} onClick=${tapNone}>${q.none}</button>
      </div>
      ${customs.length > 0 && (correction
        ? html`<div class="chips">${customs.map((value) => html`<button class="chip on" aria-label=${`${value} 삭제`}
            onClick=${() => setEditedCustoms(customs.filter((item) => item !== value))}>${value} ×</button>`)}</div>`
        : html`<p class="note">직접 입력: ${customs.join(', ')}</p>`)}
      <div class="other">
        ${other
          ? html`
            <div class="row">
              <input class="field" placeholder=${q.other} aria-label=${q.other} value=${text} maxlength="40" autofocus onInput=${(e) => setText(e.target.value)}
                onKeyDown=${(e) => e.key === 'Enter' && !e.isComposing && addCustom()} />
              <button class="btn auto" style="width:76px" disabled=${!text.trim()} onClick=${addCustom}>확인</button>
            </div>`
          : html`<button class="link" style="color:var(--ink);font-weight:500" onClick=${() => setOther(true)}>${q.other}</button>`}
      </div>
    <//>`;
}

/** 한 화면에서 답을 고르면서 꼭 지켜요 / 양보 가능해요를 함께 정한다 */
function LevelSeg({ value, onPick, drop }) {
  return html`
    <div class=${`lv${drop ? ' three' : ''}`} role="radiogroup">
      <button class=${value === 'must' ? 'on' : ''} role="radio" aria-checked=${value === 'must'} onClick=${() => onPick('must')}>꼭 지켜요</button>
      <button class=${value === 'flex' ? 'on' : ''} role="radio" aria-checked=${value === 'flex'} onClick=${() => onPick('flex')}>양보 가능해요</button>
      ${drop && html`<button class=${value === null ? 'on' : ''} role="radio" aria-checked=${value === null} onClick=${() => onPick(null)}>뺄게요</button>`}
    </div>`;
}

function FormQuestion({ q, n, a, set }) {
  const [text, setText] = useState('');
  const values = a?.values || [];
  const customs = a?.customs || [];
  const levels = a?.levels || {};
  const none = !!a?.none;
  const put = (next) => set({ values, customs, levels, ...next, none: false });
  const tap = (o) => {
    if (values.includes(o)) return put({ values: values.filter((x) => x !== o) });
    return q.multi ? put({ values: [...values, o] }) : put({ values: [o], customs: [] });
  };
  const add = () => {
    const t = text.trim();
    if (!t) return;
    setText('');
    if (customs.includes(t) || values.includes(t)) return;
    q.multi ? put({ customs: [...customs, t] }) : put({ values: [], customs: [t] });
  };
  const chosen = [...values, ...customs];
  return html`
    <section class="fq">
      <div class="fq-h"><span class="n">${n}</span><h2>${q.q}</h2></div>
      ${(q.hint || q.multi) && html`<p class="fq-s">${[q.hint, q.multi ? '여러 개를 골라도 돼요.' : ''].filter(Boolean).join(' ')}</p>`}
      <div class="chips tightc">
        ${q.options.map((o) => html`<button class=${`chip${values.includes(o) ? ' on' : ''}`} aria-pressed=${values.includes(o)} onClick=${() => tap(o)}>${o}</button>`)}
        <button class=${`chip${none ? ' on' : ''}`} aria-pressed=${none} onClick=${() => set(none ? null : { none: true })}>${q.none}</button>
      </div>
      <div class="row addrow">
        <input class="field" placeholder=${q.other} aria-label=${`${q.q} ${q.other}`} value=${text} maxlength="40"
          onInput=${(e) => setText(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && !e.isComposing && add()} />
        <button class="btn ghost auto" style="width:64px" disabled=${!text.trim()} onClick=${add}>추가</button>
      </div>
      ${chosen.length > 0 && html`
        <div class="picked">
          ${chosen.map((v) => html`
            <div class="pk" key=${v}>
              <div class="pk-l"><span>${v}</span>
                ${customs.includes(v) && html`<button class="link" aria-label=${`${v} 지우기`} onClick=${() => put({ customs: customs.filter((x) => x !== v) })}>지우기</button>`}
              </div>
              <${LevelSeg} value=${levels[v]} onPick=${(level) => put({ levels: { ...levels, [v]: level } })} />
            </div>`)}
        </div>`}
    </section>`;
}

function CondForm({ view, frame, onBack, onSend }) {
  const { cur } = view;
  const qs = cur.questions;
  const [answers, setAnswers] = useState(() => {
    const init = {};
    for (const q of qs) if (cur.my.answers[q.key]) init[q.key] = cur.my.answers[q.key];
    return init;
  });
  // 지난 시도에 냈던 조건: 그대로 두거나, 표시를 바꾸거나, 뺀다
  const [kept, setKept] = useState(() => Object.fromEntries(cur.my.kept.map((c) => [c.id, c.level])));
  const set = (key, value) => setAnswers((prev) => {
    const next = { ...prev };
    if (value) next[key] = value; else delete next[key];
    return next;
  });
  const done = (a) => a && (a.none || [...(a.values || []), ...(a.customs || [])].length > 0);
  const leveled = (a) => a.none || [...(a.values || []), ...(a.customs || [])].every((v) => a.levels?.[v]);
  const answered = qs.filter((q) => done(answers[q.key])).length;
  const unmarked = qs.filter((q) => done(answers[q.key]) && !leveled(answers[q.key])).length;
  const ready = answered === qs.length && !unmarked;
  const send = () => onSend({
    answers: Object.fromEntries(qs.map((q) => {
      const a = answers[q.key];
      const picked = a.none ? [] : [...(a.values || []), ...(a.customs || [])];
      return [q.key, a.none ? { none: true } : { values: a.values || [], customs: a.customs || [], levels: Object.fromEntries(picked.map((v) => [v, a.levels[v]])) }];
    })),
    kept: cur.my.kept.filter((c) => kept[c.id]).map((c) => ({ id: c.id, level: kept[c.id] })),
  });
  const where = cur.key !== 'dest' && cur.dest ? `${cur.dest} ` : '';
  return html`
    <${Frame} ...${frame} back=${onBack}
      footer=${html`
        <div class="left"><span>${answered < qs.length ? `질문 ${qs.length}개 중 ${answered}개 답했어요` : unmarked ? '고른 답마다 꼭 지켜요 / 양보 가능해요를 골라 주세요' : '모두 골랐어요'}</span></div>
        <button class="btn" disabled=${!ready} onClick=${send}>조건 보내기</button>`}>
      <div class="kicker">내 Agent · ${where}${cur.label}${cur.pickCount > 1 ? ` ${cur.pickCount}곳` : ''}</div>
      <h1>원하는 조건을 고르고${'\n'}얼마나 중요한지 알려주세요</h1>
      <p class="sub">답을 고르면 바로 아래에서 ‘꼭 지켜요’와 ‘양보 가능해요’를 정할 수 있어요.</p>
      ${cur.lessons.length > 0 && html`
        <div class="notice col"><b>${cur.attempt}번째 시도예요</b>
          <span>${cur.lessons[cur.lessons.length - 1]}</span></div>`}
      ${cur.my.kept.length > 0 && html`
        <section class="fq">
          <div class="fq-h"><span class="n">↺</span><h2>지난번에 낸 조건</h2></div>
          <p class="fq-s">그대로 둘지, 바꿀지, 뺄지 골라 주세요.</p>
          <div class="picked">
            ${cur.my.kept.map((c) => html`
              <div class="pk" key=${c.id}>
                <div class="pk-l"><span class=${kept[c.id] ? '' : 'gone'}>${c.label}</span></div>
                <${LevelSeg} drop value=${kept[c.id] ?? null} onPick=${(level) => setKept({ ...kept, [c.id]: level })} />
              </div>`)}
          </div>
        </section>`}
      ${qs.map((q, i) => html`<${FormQuestion} key=${q.key} q=${q} n=${i + 1} a=${answers[q.key]} set=${(v) => set(q.key, v)} />`)}
      <p class="note">꼭 지켜요: 대리인이 끝까지 지키는 조건 · 양보 가능해요: 다른 사람의 조건과 부딪히면 양보할 수 있는 조건</p>
    <//>`;
}

function Composer({ placeholder, onSend, disabled, hint, retainOnFailure, describedBy, onTyping }) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const go = async () => {
    const t = text.trim();
    if (!t || busy || disabled) return;
    setBusy(true); setText(''); onTyping?.(false);
    try {
      if (await onSend(t) === false && retainOnFailure) setText((current) => current || t);
    } finally { setBusy(false); }
  };
  return html`
    ${hint}
    <div class="composer">
      <input class="field" placeholder=${placeholder} aria-label=${placeholder} aria-describedby=${describedBy} value=${text} maxlength="200" disabled=${disabled}
        onInput=${(e) => { setText(e.target.value); onTyping?.(!!e.target.value.trim()); }} onKeyDown=${(e) => e.key === 'Enter' && !e.isComposing && go()} />
      <button class="send" aria-label="보내기" disabled=${!text.trim() || busy || disabled} onClick=${go}></button>
    </div>`;
}

function useStickBottom(dep) {
  const ref = useRef(null);
  useEffect(() => { const el = ref.current; if (el) el.scrollTop = el.scrollHeight; }, [dep]);
  return ref;
}

/** 단체 대화방용: 맨 아래를 보고 있을 때만 새 말을 따라 내려간다.
 *  위쪽을 읽는 중이면 자리를 지키고, 그 사이 새 말이 왔는지(last가 커졌는지) fresh로 알려 준다 */
function useFollowBottom(dep, last) {
  const ref = useRef(null);
  const stick = useRef(true);
  const latest = useRef(last);
  const seen = useRef(last);      // 맨 아래에서 마지막으로 본 말
  const [away, setAway] = useState(false);
  latest.current = last;
  const jump = () => {
    stick.current = true; seen.current = latest.current; setAway(false);
    const el = ref.current;
    if (el) el.scrollTop = el.scrollHeight;
  };
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const onScroll = () => {
      const at = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
      stick.current = at;
      if (at) seen.current = latest.current;
      setAway(!at);
    };
    el.addEventListener('scroll', onScroll, { passive: true });
    return () => el.removeEventListener('scroll', onScroll);
  }, []);
  useEffect(() => {
    if (!stick.current) return;
    const el = ref.current;
    if (el) el.scrollTop = el.scrollHeight;
    seen.current = last;
  }, [dep]);
  return { ref, fresh: away && last > seen.current, jump };
}

function Chat({ view, act, frame, onBack, onDone }) {
  const { cur } = view;
  // 서버는 내 말을 Agent의 답과 함께 저장한다. 그때까지는 보낸 말을 화면에 먼저 보여 준다
  const [sent, setSent] = useState(null);
  const wait = !!sent;
  const mine = sent && sent.at === cur.my.chat.length ? sent.text : null;
  const ref = useStickBottom(`${cur.my.chat.length}${wait}${cur.my.chatDone}`);
  const send = async (text) => {
    setSent({ text, at: cur.my.chat.length });
    try { return await act('chat', { stage: cur.key, text }); } finally { setSent(null); }
  };
  return html`
    <${Frame} ...${frame} back=${onBack} bodyRef=${ref}
      footer=${html`<${Composer} placeholder="답변 입력" onSend=${send} retainOnFailure />`}>
      <div class="agent-h">내 Agent</div>
      <div class="lock">이 대화는 나와 Agent만 볼 수 있어요.</div>
      <div class="chat">
        ${cur.my.chat.map((m) => html`<div class=${`bub${m.role === 'user' ? ' me' : ''}`}>${m.text}</div>`)}
        ${mine && html`<div class="bub me">${mine}</div>`}
        ${wait && html`<div class="bub typing">•••</div>`}
        ${cur.my.chatDone && !wait && html`
          <div class="quick-row"><button class="btn sm" onClick=${onDone}>조건 정리하기</button></div>`}
      </div>
    <//>`;
}

/* ---------- 04 Agent가 정리한 내 조건 ---------- */

function CondCard({ view, act }) {
  const { cur } = view;
  const [open, setOpen] = useState(null);
  const conds = cur.my.conds;
  const chosen = conds.filter((c) => c.level).length;
  const all = chosen === conds.length;
  const set = (c, level) => { setOpen(null); act('level', { stage: cur.key, condId: c.id, level }); };
  return html`
    <div class="card">
      <div class="card-h"><b>내 조건 확인</b>${conds.length > 0 && html`<span>${chosen} / ${conds.length} 선택</span>`}</div>
      <div class="card-s">${!conds.length ? '따로 조건이 없어요. 다른 참여자의 조건에 맞춰 진행해요.' : all ? '선택한 값은 눌러 바꿀 수 있어요.' : '조건마다 하나씩 골라주세요.'}</div>
      ${conds.map((c) => {
        const picking = !c.level || open === c.id;
        return html`
          <div class="cond">
            <div class="line">
              <span>${c.label}</span>
              ${c.level && !picking
                ? html`<button class="pill" onClick=${() => setOpen(c.id)}>${c.level === 'must' ? '꼭 지켜요' : '양보 가능해요'}</button>`
                : html`<span class="need">${c.level ? '다시 선택' : '선택 필요'}</span>`}
            </div>
            ${picking && html`
              <div class="seg">
                <button class=${c.level === 'must' ? 'on' : ''} onClick=${() => set(c, 'must')}>꼭 지켜요</button>
                <button class=${c.level === 'flex' ? 'on' : ''} onClick=${() => set(c, 'flex')}>양보 가능해요</button>
              </div>`}
          </div>`;
      })}
      <div style="padding:14px 0 12px"><button class="btn" disabled=${!all} onClick=${() => act('submit', { stage: cur.key })}>조건 보내기</button></div>
    </div>`;
}

function Confirm({ view, act, frame, onBack, onMore }) {
  const { cur } = view;
  const [yes, setYes] = useState(false);
  const ref = useStickBottom(`${yes}${cur.my.conds.map((c) => c.level).join()}`);
  // 간단 질문형으로 답한 내용은 대화처럼 다시 보여 준다
  const recap = [];
  if (!cur.my.chat.length) {
    for (const q of cur.questions) {
      const a = cur.my.answers[q.key];
      if (!a) continue;
      const labels = a.none ? [q.none] : [...(a.values || []), ...(a.customs || [])];
      recap.push({ role: 'agent', text: q.q }, { role: 'user', text: labels.join(', ') });
    }
  }
  return html`
    <${Frame} ...${frame} back=${onBack} bodyRef=${ref}>
      <div class="agent-h">내 Agent</div>
      <div class="lock">이 대화는 나와 Agent만 볼 수 있어요.</div>
      <div class="chat">
        ${[...recap, ...cur.my.chat].map((m) => html`<div class=${`bub${m.role === 'user' ? ' me' : ''}`}>${m.text}</div>`)}
        <div class="bub">지금까지 나눈 의견을 바탕으로${'\n'}조건을 정리해 드릴게요.</div>
        ${!yes
          ? html`<div class="quick-row">
              <button class="btn sm" style="min-width:64px" onClick=${() => setYes(true)}>네</button>
              <button class="btn sm" style="background:var(--chip);color:var(--ink);border-color:var(--chip)" onClick=${onMore}>더 할 얘기가 있어요</button>
            </div>`
          : html`<div class="bub me">네</div>
            <${CondCard} view=${view} act=${act} />
            <button class="link" style="align-self:flex-start" onClick=${onMore}>더 할 얘기가 있어요</button>`}
      </div>
    <//>`;
}

function CorrectInput({ view, act, frame, onDone }) {
  const { cur } = view;
  const issue = cur.my.inputConflict;
  const questions = cur.questions.filter((q) => issue.questionKeys.includes(q.key));
  const initial = questions.length === 1 && !issue.canChat ? questions[0].key : null;
  const [questionKey, setQuestionKey] = useState(initial);
  const [chat, setChat] = useState(!questions.length && issue.canChat);
  const heading = useRef(null);
  useEffect(() => { if (!questionKey) heading.current?.focus(); }, [questionKey, chat, issue.pending]);

  const resolve = async (answer) => {
    const saved = await act('resolveInput', { stage: cur.key, conflictId: issue.id, ...answer });
    if (!saved) return false;
    await onDone();
    return true;
  };
  if (issue.pending) {
    return html`<${Frame} ...${frame}>
      <h1 ref=${heading} tabindex="-1">수정한 답을 확인해 주세요</h1>
      <p class="sub" role="status">수정한 답이 저장됐어요.</p>
      <button class="btn" onClick=${onDone}>다시 확인</button>
    <//>`;
  }
  if (questionKey) {
    return html`<${Quick} key=${questionKey} view=${view} act=${act} frame=${frame}
      correction=${{ key: questionKey, reason: issue.reason }} onResolve=${resolve}
      onBack=${() => setQuestionKey(null)} />`;
  }
  return html`<${Frame} ...${frame} back=${chat && questions.length ? () => setChat(false) : undefined}
    footer=${chat && html`<${Composer} placeholder="이 질문에 답하기" onSend=${(text) => resolve({ text })}
      retainOnFailure describedBy="input-conflict-reason" />`}>
    <h1 ref=${heading} tabindex="-1" aria-describedby="input-conflict-reason">${chat ? issue.question : '어떤 답을 바꿀까요?'}</h1>
    <p id="input-conflict-reason" class="sub" role="status">${issue.reason}</p>
    ${!chat && questions.map((q) => html`<button class="opt" key=${q.key} onClick=${() => setQuestionKey(q.key)}><b>${q.q}</b></button>`)}
    ${!chat && issue.canChat && html`<button class="opt" onClick=${() => setChat(true)}><b>${issue.question}</b></button>`}
  <//>`;
}

function InputFlow({ view, act, frame }) {
  const { cur } = view;
  const my = cur.my;
  const stage = cur.key;
  const [step, setStep] = useState(() => (my.drafted ? 'confirm' : my.method || 'method'));
  const [busy, setBusy] = useState(false);
  const done = async () => { setBusy(true); const ok = await act('summarize', { stage }); setBusy(false); if (ok) setStep('confirm'); };
  // 한 화면 입력: 답과 중요도를 함께 보낸다. 모두 표시됐으면 확인 화면 없이 바로 제출된다
  const sendForm = async (body) => { setBusy(true); const ok = await act('form', { stage, ...body }); setBusy(false); if (ok) setStep('confirm'); };
  const more = async () => { if (await act('more', { stage })) setStep('chat'); };
  const choose = async (method) => { if (await act('method', { stage, method })) setStep(method); };
  const s = step === 'confirm' && !my.drafted ? (my.method || 'method') : step;
  if (cur.preparing) {
    // planner가 이 항목의 질문을 만드는 중
    return html`<${Frame} ...${frame}><div class="center">
      ${cur.error ? html`<${ErrorCard} error=${cur.error} act=${act} />` : html`<div class="spin"></div><p class="sub">${cur.attempt > 1 ? `지난 시도를 돌아보고 ${cur.label} 질문을 다시 준비하고 있어요.` : `Agent가 ${cur.label} 질문을 준비하고 있어요.`}</p>`}
    </div><//>`;
  }
  if (busy) return html`<${Frame} ...${frame}><div class="center"><div class="spin"></div><p class="sub">Agent가 조건을 정리하고 있어요.</p></div><//>`;
  if (my.inputConflict) return html`<${CorrectInput} key=${my.inputConflict.id} view=${view} act=${act} frame=${frame} onDone=${done} />`;
  if (s === 'confirm') {
    return html`<${Confirm} view=${view} act=${act} frame=${frame} onMore=${more}
      onBack=${() => setStep(my.chat.length ? 'chat' : 'quick')} />`;
  }
  if (s === 'quick') return html`<${CondForm} view=${view} frame=${frame} onBack=${() => setStep('method')} onSend=${sendForm} />`;
  if (s === 'chat') return html`<${Chat} view=${view} act=${act} frame=${frame} onBack=${() => setStep('method')} onDone=${done} />`;
  return html`<${MethodSelect} view=${view} frame=${frame} onPick=${choose} />`;
}

/* ---------- 대리인 설정 ---------- */

function Range({ title, desc, lo, hi, value, onInput }) {
  return html`
    <div class="slider">
      <div class="hd"><b>${title}</b><span class="val">${value}</span></div>
      <div class="desc">${desc}</div>
      <input type="range" min="0" max="10" step="1" value=${value} aria-label=${title} style=${`--fill:${value * 10}%`} onInput=${(e) => onInput(Number(e.target.value))} />
      <div class="ends"><span>0 · ${lo}</span><span>${hi} · 10</span></div>
    </div>`;
}

function Persona({ view, act, frame, onClose }) {
  const p = view.me.persona;
  const [intensity, setI] = useState(p.intensity);
  const [tone, setT] = useState(p.tone);
  const [style, setStyle] = useState(p.style || '');
  const [sample, setSample] = useState(null);
  const [busy, setBusy] = useState(false);
  // 미리 듣기: 지금 설정으로 대리인(AI)이 실제로 한마디 해 본다
  const listen = async () => {
    setBusy(true);
    const r = await act('preview', { intensity, tone, style });
    setBusy(false);
    if (r) setSample({ text: r.data.text, intensity, tone, style: style.trim() });
  };
  const save = async () => { if (await act('persona', { intensity, tone, style })) onClose?.(); };
  const typed = style.trim();
  return html`
    <${Frame} ...${frame} back=${onClose} footer=${html`<button class="btn" onClick=${save}>이 설정으로 하기</button>`}>
      <div class="kicker">대리인 Agent 설정</div>
      <h1>내 대리인은${'\n'}어떻게 말할까요?</h1>
      <div class="notice">주장 강도와 말투는 토론에서 대리인의 말에 반영돼요. 심판은 말투나 강도가 아니라 검증된 조건으로 후보를 골라요. 말투는 숫자로 고르거나 글로 직접 쓸 수 있어요.</div>
      <${Range} title="주장 강도" desc="의견을 얼마나 강하게 내는가" lo="약하게" hi="강하게" value=${intensity} onInput=${setI} />
      <${Range} title="말투" desc="어떤 말투로 말하는가" lo="공손하고 부드럽게" hi="거칠고 직설적으로" value=${tone} onInput=${setT} />
      <label class="label" for="style">말투 직접 쓰기 · 선택</label>
      <input id="style" class="field" placeholder="예) 부산 사투리, 사극 말투, 친구 같은 반말" maxlength="30" value=${style} onInput=${(e) => setStyle(e.target.value)} />
      <p class="note">${typed ? '직접 쓴 말투가 있으면 위의 말투 숫자 대신 이 말투로 말해요.' : '원하는 말투를 글로 적으면 대리인이 그 말투로 말해요.'} 욕설이나 사람을 깎아내리는 말은 쓰지 않아요.</p>
      <div class="preview">
        <div class="cap">미리 듣기 · 조건이 ‘1박 요금 10만 원 이하, 꼭 지켜요’인데 후보가 12만 원일 때</div>
        <div class="chat">
          ${busy ? html`<div class="bub typing">•••</div>` : sample && html`<div class="bub wide">${sample.text}</div>`}
          <div class="quick-row"><button class="btn ghost sm" disabled=${busy} onClick=${listen}>${sample ? '이 설정으로 다시 듣기' : '이 설정으로 들어 보기'}</button></div>
        </div>
        ${sample && !busy && (sample.intensity !== intensity || sample.tone !== tone || sample.style !== typed) && html`<p class="note" style="margin-top:8px">위 발언은 주장 강도 ${sample.intensity} · 말투 ${sample.style ? `“${sample.style}”` : sample.tone}일 때예요.</p>`}
      </div>
      <p class="note">한 번 정하면 다음 항목에도 유지돼요. 토론 중에는 대리인에게 말해서 바꿀 수 있어요.</p>
    <//>`;
}

/* ---------- 대기 ---------- */

function MyCondsSheet({ view, onClose }) {
  const conds = view.cur.my.conds;
  return html`
    <${Sheet} onClose=${onClose}>
      <h2>내 조건 보기</h2>
      <p class="sub" style="margin-bottom:12px">제출한 조건을 확인할 수 있어요.</p>
      ${conds.length ? conds.map((c) => html`<div class="rw"><span>${c.label}</span><b>${c.level === 'must' ? '꼭 지켜요' : '양보 가능해요'}</b></div>`)
        : html`<p class="empty">따로 조건이 없어요.</p>`}
      <div class="actions"><button class="btn" onClick=${onClose}>이전</button></div>
    <//>`;
}

function QRSheet({ link, onClose }) {
  return html`
    <${Sheet} mid onClose=${onClose}>
      <div class="sheet-h"><h2>QR 코드로 초대하기</h2><button class="x" aria-label="닫기" onClick=${onClose}></button></div>
      <p class="sub" style="margin-bottom:14px">휴대폰 카메라로 찍으면 바로 들어올 수 있어요.</p>
      <div class="qrbox" style="margin-top:0"><${QR} text=${link} label="초대 링크 QR 코드" /></div>
    <//>`;
}

function Waiting({ view, act, frame, toast, onPersona }) {
  const { room, cur, me } = view;
  const [sheet, setSheet] = useState(null);
  const link = `${location.origin}/r/${room.id}`;
  const waitingFor = !room.closed
    ? (me.isHost ? '모두 들어왔으면 입장을 마감해 주세요. 마감하고 모두 조건을 보내면 대리인들이 조사를 시작해요.' : '방을 만든 사람이 입장을 마감하고 모두 조건을 보내면 대리인들이 조사를 시작해요.')
    : '모두 조건을 보내면 대리인들이 조사를 시작해요.';
  return html`
    <${Frame} ...${frame}
      overlay=${sheet === 'conds' ? html`<${MyCondsSheet} view=${view} onClose=${() => setSheet(null)} />`
        : sheet === 'qr' && !room.closed && html`<${QRSheet} link=${link} onClose=${() => setSheet(null)} />`}
      footer=${html`
        ${me.isHost && !room.closed && html`<button class="btn" disabled=${room.parts.length < 2} onClick=${() => act('close')}>입장 마감하기</button>`}
        <div class="row">
          <button class="btn ghost" onClick=${() => setSheet('conds')}>내 조건 보기</button>
          <button class="btn ghost" onClick=${onPersona}>대리인 설정</button>
        </div>`}>
      <h1>다른 참여자를${'\n'}기다리고 있어요</h1>
      <p class="sub">${waitingFor}</p>
      <div class="card" style="margin-top:22px">
        <div class="rw"><span class="k">참여자</span><span class="v">${room.parts.length}명${room.closed ? ' · 입장 마감' : ''}</span></div>
        <div class="rw"><span class="k">${cur.label} 의견 제출</span><span class="v">${cur.counts.total}명 중 ${cur.counts.submitted}명 제출</span></div>
        ${cur.attempt > 1 && html`<div class="rw"><span class="k">시도</span><span class="v">${cur.attempt}번째 · 최대 ${cur.maxAttempts}번</span></div>`}
      </div>
      <div class="people">
        ${room.parts.map((p) => html`
          <div class="p">
            <span>${p.name}${p.me ? ' (나)' : ''}${p.isHost ? ' · 방장' : ''}</span>
            <span class=${`s${p.submitted && p.ready ? ' ok' : ''}`}>${!p.submitted ? '의견 작성 중' : !p.ready ? '대리인 설정 중' : '제출 완료'}</span>
          </div>`)}
      </div>
      ${!room.closed && html`
        <div class="hr"></div>
        <div class="mini">
          <span class="cut">${link.replace(/^https?:\/\//, '')}</span>
          <span class="links">
            <button class="link" onClick=${() => setSheet('qr')}>QR 코드</button>
            <button class="link" onClick=${() => copy(link, toast)}>초대 링크 복사</button>
          </span>
        </div>
        ${me.isHost && room.parts.length < 2 && html`<p class="note">두 명 이상 들어와야 마감할 수 있어요.</p>`}`}
    <//>`;
}

/* ---------- 장소 카드: 사진 · 지도 미리보기 ---------- */

/** OpenStreetMap 타일 한 장과 그 안에서의 위치 */
function tileOf(loc, z) {
  const n = 2 ** z;
  const x = ((loc.lng + 180) / 360) * n;
  const r = (loc.lat * Math.PI) / 180;
  const y = ((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * n;
  return { src: `https://tile.openstreetmap.org/${z}/${Math.floor(x)}/${Math.floor(y)}.png`, fx: (x % 1) * 100, fy: (y % 1) * 100 };
}

function MapThumb({ loc, wide, label }) {
  const [bad, setBad] = useState(false);
  const t = useMemo(() => tileOf(loc, wide ? 9 : 14), [loc.lat, loc.lng, wide]);
  if (bad) return null;
  return html`
    <div class="map" role="img" aria-label=${`${label} 지도 미리보기`}>
      <img src=${t.src} alt="" loading="lazy" referrerpolicy="origin" onError=${() => setBad(true)} />
      <i style=${`left:${t.fx}%;top:${t.fy}%`}></i>
      <small>© OpenStreetMap</small>
    </div>`;
}

function PlaceCard({ card, onDetail }) {
  const [bad, setBad] = useState(false);
  const photo = card.image && !bad;
  return html`
    <div class="place">
      ${(photo || card.location) && html`
        <div class=${`media${photo && card.location ? ' two' : ''}`}>
          ${photo && html`<img class="ph" src=${card.image} alt=${`${card.name} 사진`} loading="lazy" referrerpolicy="no-referrer" onError=${() => setBad(true)} />`}
          ${card.location && html`<${MapThumb} loc=${card.location} wide=${card.stage === 'dest'} label=${card.name} />`}
        </div>`}
      <div class="meta">
        <b>${card.name}</b>
        ${card.sub && html`<span>${card.sub}</span>`}
        <div class="ln2">
          <small>${card.by?.length ? `${card.by.join(', ')}의 대리인이 조사 · ` : ''}${card.src}</small>
          <span class="links">
            ${onDetail && html`<button class="link" onClick=${onDetail}>상세</button>`}
            ${card.mapsUri && html`<a class="link" href=${card.mapsUri} target="_blank" rel="noopener">지도</a>`}
          </span>
        </div>
      </div>
    </div>`;
}

function DetailSheet({ cand, kicker, why, onClose }) {
  return html`
    <${Sheet} onClose=${onClose}>
      <div class="sheet-h"><div class="kicker" style="margin:0">${kicker}</div><button class="x" aria-label="닫기" onClick=${onClose}></button></div>
      <h2>${cand.name}</h2>
      <p class="sub">${cand.blurb || cand.sub}</p>
      <div style="margin-top:12px"><${PlaceCard} card=${cand} /></div>
      <div class="hr"></div>
      <${Facts} cand=${cand} />
      ${why && html`<div class="hr"></div><div class="sec">심판의 이유</div><p style="font-size:14.5px">${why}</p>`}
    <//>`;
}

/** 대화와 결과에서 같은 순서로 표시: 결론 → 이유 → 확인할 점. 문자열은 HTML로 해석하지 않는다. */
function JudgeExplanation({ explanation, chat = false }) {
  if (!explanation) return null;
  return html`
    <section class=${`judge-card${chat ? ' judge-chat' : ''}`} aria-label="심판의 판단">
      <div class="judge-label">심판 · 결론</div>
      <p class="judge-summary">${explanation.summary}</p>
      ${explanation.reasons?.length > 0 && html`
        <div class="judge-section">
          <h3>핵심 이유</h3>
          <ul>${explanation.reasons.map((reason, i) => html`<li key=${i}>${reason}</li>`)}</ul>
        </div>`}
      ${explanation.method && html`
        <div class="judge-section">
          <h3>절충 방식</h3>
          <p class="judge-method">${explanation.method}</p>
        </div>`}
      ${explanation.deals?.length > 0 && html`
        <div class="judge-section">
          <h3>누가 무엇을 내려놓고, 무엇을 얻나요</h3>
          <ul class="deals">${explanation.deals.map((deal, i) => html`
            <li key=${i}><b>${deal.who}</b><span class="give">‘${deal.gives}’ 내려놓기</span><span class="get">→ ${deal.gets}</span></li>`)}</ul>
        </div>`}
      ${explanation.checks?.length > 0 && html`
        <div class="judge-section judge-checks">
          <h3>확인할 점</h3>
          <ul>${explanation.checks.map((check, i) => html`<li key=${i}>${check}</li>`)}</ul>
        </div>`}
      ${explanation.details?.length > 0 && html`
        <details class="judge-details">
          <summary>전체 설명 보기</summary>
          ${explanation.details.map((paragraph, i) => html`<p key=${i}>${paragraph}</p>`)}
        </details>`}
    </section>`;
}

/* ---------- 심판의 후보와 근거 ---------- */

const LEVEL = { must: '꼭 지켜요', flex: '양보 가능해요' };

function Cites({ title, items, kind }) {
  if (!items.length) return null;
  return html`
    <div class=${`cites ${kind}`}>
      <h4>${title} <span>${items.length}</span></h4>
      ${items.map((c, i) => html`
        <div class="ci" key=${i}>
          <span class="mark" aria-hidden="true">${kind === 'ok' ? '✓' : c.status === 'unknown' ? '?' : '△'}</span>
          <div>
            <b>${c.label}</b><small class="own">${c.owners.join(', ')} · ${LEVEL[c.level]}</small>
            ${c.how ? html`<small>${c.how}</small>` : c.basis && html`<small>${c.basis}</small>`}
          </div>
        </div>`)}
    </div>`;
}

/** 후보 한 곳: 왜 이 순위인지 → 반영한 조건 → 절충한 점. 긴 글 대신 항목으로 나눠 보여 준다.
 *  거부한 후보에는 카드 바로 아래에 이유를 적는 칸이 붙는다 */
function RankCard({ row, total, vote, onVote, onDetail, open, reason, onReason }) {
  const [show, setShow] = useState(open);
  const n = row.reflected.length + row.conceded.length;
  return html`
    <div class=${`rank${vote === true ? ' v-yes' : vote === false ? ' v-no' : ''}`}>
      <div class="hd"><span class="no">${row.rank}</span><b>${row.cand.name}</b>
        ${row.approvals != null && html`<span class="ap">${total}명 중 ${row.approvals}명 승인</span>`}</div>
      <${PlaceCard} card=${row.cand} onDetail=${onDetail} />
      <p class="why"><span>왜 ${row.rank}순위인가요</span>${row.why}</p>
      ${row.people?.length > 0 && html`
        <div class="sat" aria-label="사람별 만족도">
          ${row.people.map((p) => html`
            <div class="srow" key=${p.name}>
              <span class="nm">${p.name}</span>
              <span class="bar"><i style=${`width:${p.score}%`}></i></span>
              <span class="num">${p.must[1] ? `꼭 ${p.must[0]}/${p.must[1]}` : ''}${p.must[1] && p.flex[1] ? ' · ' : ''}${p.flex[1] ? `양보 ${p.flex[0]}/${p.flex[1]}` : ''}${!p.must[1] && !p.flex[1] ? '조건 없음' : ''}</span>
            </div>`)}
        </div>`}
      ${n > 0 && html`
        <button class="fold" aria-expanded=${show} onClick=${() => setShow(!show)}>
          <span>반영한 조건 ${row.reflected.length}개${row.conceded.length ? ` · 절충한 점 ${row.conceded.length}개` : ''}</span><i>${show ? '접기' : '펼치기'}</i>
        </button>
        ${show && html`
          <${Cites} title="반영한 조건" kind="ok" items=${row.reflected} />
          <${Cites} title="절충한 점" kind="give" items=${row.conceded} />`}`}
      ${onVote && html`
        <div class="vote" role="radiogroup" aria-label=${`${row.cand.name} 승인 또는 거부`}>
          <button class=${vote === true ? 'on' : ''} role="radio" aria-checked=${vote === true} onClick=${() => onVote(true)}>승인하기</button>
          <button class=${vote === false ? 'on' : ''} role="radio" aria-checked=${vote === false} onClick=${() => onVote(false)}>거부하기</button>
        </div>`}
    </div>
    ${onReason && vote === false && html`
      <div class="whyno">
        <label for=${`why-${row.cand.id}`}>${josa(row.cand.name, '을/를')} 거부한 이유 · 선택</label>
        <input id=${`why-${row.cand.id}`} class="field" maxlength="200" placeholder="예) 예산을 너무 넘겨요" value=${reason || ''} onInput=${(e) => onReason(e.target.value)} />
      </div>`}`;
}

/* ---------- 승인 / 거부 (HITL ②) ---------- */

/** 확정 규칙 한 줄. 음식점을 여러 곳 정할 때(pick > 1)는 승인이 많은 순서로 그 수만큼 정한다 */
const ruleText = (rv) => (rv.pick > 1
  ? `${rv.total}명 중 ${rv.need}명 이상이 승인한 후보 가운데 승인이 많은 ${rv.pick}곳으로 정해요.`
  : `${rv.total}명 중 ${rv.need}명 이상이 승인한 후보가 있으면 그곳으로 정해요.`);

function Review({ view, act, frame, onChat }) {
  const { cur } = view;
  const rv = cur.review;
  const [votes, setVotes] = useState(rv.myVotes || {});
  const [reasons, setReasons] = useState(rv.myReasons || {});  // 거부한 이유는 후보마다 따로 적는다
  const [detail, setDetail] = useState(null);
  const [edit, setEdit] = useState(!rv.myVotes);
  const [busy, setBusy] = useState(false);
  const all = rv.ranking.every((r) => typeof votes[r.cand.id] === 'boolean');
  const anyNo = rv.ranking.some((r) => votes[r.cand.id] === false);
  // 승인으로 바꾼 후보에 적어 둔 이유는 보내지 않는다 (다시 거부로 바꾸면 쓰던 글이 그대로 있다)
  const whyNo = Object.fromEntries(rv.ranking.map((r) => [r.cand.id, (reasons[r.cand.id] || '').trim()])
    .filter(([id, text]) => votes[id] === false && text));
  const send = async () => { setBusy(true); if (await act('vote', { votes, reasons: whyNo })) setEdit(false); setBusy(false); };
  const overlay = detail && html`<${DetailSheet} cand=${detail.cand} kicker=${`심판 추천 ${detail.rank}순위`} why=${detail.why} onClose=${() => setDetail(null)} />`;
  const canTalk = cur.debate?.canIntervene;
  const many = rv.pick > 1;
  // 보내고 나면 긴 후보 목록 중간에 그대로 머물지 않도록, 화면을 바꾸고 맨 위부터 보여 준다
  const body = useRef(null);
  useEffect(() => { if (body.current) body.current.scrollTop = 0; }, [edit]);

  if (!edit) {
    const sent = rv.voted.length;
    const mine = rv.myVotes || votes;
    const why = rv.myReasons || whyNo;
    // 서버가 예전 코드로 떠 있으면 people이 없다: 그때도 화면이 멈추지 않게 이름 목록으로 만든다
    const people = rv.people || view.room.parts.map((p) => ({ name: p.name, me: p.me, voted: rv.voted.includes(p.name) }));
    return html`
      <${Frame} ...${frame} bodyRef=${body}
        footer=${html`<div class="row"><button class="btn ghost" onClick=${() => setEdit(true)}>내 선택 바꾸기</button>
          <button class="btn ghost" onClick=${onChat}>대화 보기</button></div>`}>
        <div class="kicker">${cur.label} · 승인 / 거부를 보냈어요</div>
        <h1>다른 참여자를${'\n'}기다리는 중 (${sent}/${rv.total})</h1>
        <p class="sub">모두 보내면 바로 결과로 넘어가요. ${ruleText(rv)}</p>
        <div class="waitbar" role="progressbar" aria-valuemin="0" aria-valuemax=${rv.total} aria-valuenow=${sent}
          aria-label=${`${rv.total}명 중 ${sent}명이 보냈어요`}><i style=${`width:${(sent / rv.total) * 100}%`}></i></div>
        <div class="status" role="status"><div class="spin"></div>${rv.waiting.length ? `${rv.waiting.join(', ')}님의 선택을 기다리고 있어요.` : '결과를 정리하고 있어요.'}</div>
        <div class="people">
          ${people.map((p) => html`
            <div class="p">
              <span>${p.name}${p.me ? ' (나)' : ''}</span>
              <span class=${`s${p.voted ? ' ok' : ''}`}>${p.voted ? '보냈어요' : '고르는 중'}</span>
            </div>`)}
        </div>
        <div class="sec" style="margin-top:22px">내 선택</div>
        <div class="card">
          ${rv.ranking.map((row) => html`
            <div class="rw" key=${row.cand.id}>
              <span class="k">${row.rank}순위 · ${row.cand.name}${!mine[row.cand.id] && why[row.cand.id] && html`<small>이유: ${why[row.cand.id]}</small>`}</span>
              <span class="v">${mine[row.cand.id] ? '승인' : '거부'}</span>
            </div>`)}
        </div>
      <//>`;
  }

  return html`
    <${Frame} ...${frame} overlay=${overlay} bodyRef=${body}
      footer=${html`<button class="btn" disabled=${!all || busy} onClick=${send}>${rv.myVotes ? '다시 보내기' : '승인 / 거부 보내기'}</button>
        <button class="btn ghost" onClick=${onChat}>${canTalk ? '대화로 돌아가 대리인에게 말하기' : '대화 다시 보기'}</button>`}>
      <div class="kicker">${cur.label}${many ? ` ${rv.pick}곳` : ''} · 심판의 후보</div>
      <h1>후보 ${rv.ranking.length}곳을 보고${'\n'}승인 또는 거부해 주세요</h1>
      <p class="sub">${ruleText(rv)} ${!many ? '없으면 이유를 돌아보고 다시 계획해요.'
        : rv.last ? `마지막 시도라, ${rv.pick}곳이 안 되면 승인받은 곳까지만 정해요.` : `${rv.pick}곳이 안 되면 이유를 돌아보고 다시 계획해요.`}</p>
      <${JudgeExplanation} explanation=${rv.judge} />
      ${rv.ranking.map((row, i) => html`
        ${many && i === 0 && html`<div class="sec" style="margin-top:22px">심판이 제안한 ${rv.pick}곳</div>`}
        ${many && row.alt && !rv.ranking[i - 1]?.alt && html`<div class="sec" style="margin-top:22px">대안 · 제안한 곳이 승인받지 못하면</div>`}
        <${RankCard} key=${row.cand.id} row=${row} total=${rv.total} open=${row.rank === 1}
          vote=${votes[row.cand.id]} onVote=${(v) => setVotes({ ...votes, [row.cand.id]: v })}
          reason=${reasons[row.cand.id]} onReason=${(text) => setReasons({ ...reasons, [row.cand.id]: text })}
          onDetail=${() => setDetail(row)} />`)}
      ${anyNo && html`<p class="note">거부한 이유를 적으면 다시 계획할 때 반영해요.</p>`}
      ${canTalk && html`<p class="note">조건을 잘못 알아들었거나 생각이 바뀌었다면, 대화로 돌아가 대리인에게 말해 주세요. 토론을 다시 열어요.</p>`}
    <//>`;
}

/* ---------- 결과: 확정된 곳과 그 근거 ---------- */

function Result({ view, act, frame }) {
  const r = view.results[view.pending];
  const [detail, setDetail] = useState(null);
  const nextLabel = r.next ? `${r.next} 정하기` : '여행 계획 보기';
  const overlay = detail && html`<${DetailSheet} cand=${detail.cand} kicker=${`심판 추천 ${detail.rank}순위`} why=${detail.why} onClose=${() => setDetail(null)} />`;
  // 확정된 곳들: 여행지와 숙소는 한 곳, 음식점은 방장이 정한 수까지 (예전 서버의 응답에는 picks가 없다)
  const picks = r.picks || [{ cand: r.cand, approvals: r.approvals }];
  const many = picks.length > 1;
  const rowOf = (cand) => r.ranking.find((row) => row.cand.id === cand.id);
  const short = r.wanted > picks.length ? ` ${r.wanted}곳을 정하려 했지만 절반을 넘게 승인받은 곳은 ${picks.length}곳이었어요.` : '';
  return html`
    <${Frame} ...${frame} overlay=${overlay} footer=${html`<button class="btn" onClick=${() => act('ack', { stage: r.key })}>${nextLabel}</button>`}>
      <div class="kicker">${r.label} 확정${r.attempt > 1 ? ` · ${r.attempt}번째 시도` : ''}</div>
      <h1>${many ? `${r.label} ${picks.length}곳을${'\n'}정했어요` : r.cand.name}</h1>
      <p class="sub">${many ? `참여자 ${r.total}명의 절반을 넘게 승인받은 곳이에요.` : `${r.total}명 중 ${r.approvals}명이 승인했어요.`}${short}</p>
      ${picks.map((p) => html`
        <div style="margin-top:14px" key=${p.cand.id}>
          ${many && html`<div class="sec" style="margin-bottom:6px">${p.cand.name} · ${r.total}명 중 ${p.approvals}명 승인</div>`}
          <${PlaceCard} card=${p.cand} onDetail=${() => setDetail({ cand: p.cand, rank: rowOf(p.cand)?.rank || 1, why: rowOf(p.cand)?.why })} />
        </div>`)}
      ${r.unknown.length > 0 && html`
        <div class="notice">${r.unknown.map((u) => `‘${u}’`).join(', ')} 조건은 검색 자료에서 확인하지 못했어요. 예약하기 전에 직접 확인해 주세요.</div>`}
      <div class="sec" style="margin-top:22px">${many ? '왜 이 곳들인가요' : '왜 이곳인가요'}</div>
      <${JudgeExplanation} explanation=${r.judge} />
      <div class="sec" style="margin-top:22px">후보별 판단 근거</div>
      ${r.ranking.map((row) => html`
        <${RankCard} key=${row.cand.id} row=${row} total=${r.total} open=${picks.some((p) => p.cand.id === row.cand.id)} onDetail=${() => setDetail(row)} />`)}
      ${r.next && html`<div class="banner"><b>${josa(r.cand.name, '으로/로')} ${josa(r.next, '을/를')} 정해요</b><span>확정된 곳을 기준으로 다음 항목을 진행해요.</span></div>`}
    <//>`;
}

/* ---------- 내 대리인의 조사 ---------- */

function ResearchLog({ research, live }) {
  const log = research.log;
  return html`
    <div class="rlog" aria-live="polite">
      ${log.map((e, i) => html`
        <div class=${`rl ${e.kind}`} key=${i}>
          <span class="dot" aria-hidden="true">${e.kind === 'search' ? '⌕' : e.kind === 'found' ? '✓' : e.kind === 'pick' ? '★' : e.kind === 'note' ? '!' : '•'}</span>
          <div>
            <b>${e.text}</b>
            ${e.items?.length > 0 && (e.kind === 'search' || e.kind === 'plan'
              ? html`<div class="tags">${e.items.map((t) => html`<span>${t}</span>`)}</div>`
              : html`<ul>${e.items.map((t) => html`<li>${t}</li>`)}</ul>`)}
          </div>
        </div>`)}
      ${live && research.status === 'run' && html`<div class="rl wait"><span class="dot"><i class="spin sm"></i></span><div><b>${log.length ? '찾고 있어요' : '조사를 시작하고 있어요'} <span class="dots">•••</span></b></div></div>`}
    </div>`;
}

function Research({ view, act, frame }) {
  const { cur } = view;
  const rs = cur.research;
  const others = rs.agents.filter((a) => !a.me);
  return html`
    <${Frame} ...${frame}>
      <div class="kicker">내 대리인 · ${cur.label} 조사</div>
      <h1>${rs.status === 'done' ? `내 대리인이${'\n'}조사를 마쳤어요` : `내 대리인이${'\n'}내 조건으로 찾고 있어요`}</h1>
      <p class="sub">대리인마다 자기 사용자의 조건으로 후보를 찾아 토론에 들고 가요.</p>
      <div class="lock" style="margin-top:14px">이 조사 과정은 나에게만 보여요.</div>
      <${ResearchLog} research=${rs} live=${!cur.error} />
      ${rs.cands.length > 0 && html`
        <div class="sec" style="margin-top:18px">토론에 들고 갈 후보</div>
        <div class="cards">${rs.cands.map((c) => html`<${PlaceCard} key=${c.id} card=${c} />`)}</div>`}
      <div class="people">
        ${others.map((a) => html`<div class="p"><span>${a.name}의 대리인</span><span class=${`s${a.status === 'done' ? ' ok' : ''}`}>${a.status === 'done' ? `${a.found}곳 찾음` : '조사 중'}</span></div>`)}
      </div>
      ${cur.error ? html`<${ErrorCard} error=${cur.error} act=${act} />`
        : html`<div class="status"><div class="spin"></div>${rs.step === 'run' ? '모든 대리인의 조사가 끝나면 토론을 시작해요.' : '모은 후보를 모두의 조건과 대조하고 있어요. 곧 토론을 시작해요.'}</div>`}
    <//>`;
}

function ResearchSheet({ research, onClose }) {
  return html`
    <${Sheet} onClose=${onClose}>
      <div class="sheet-h"><h2>내 대리인의 조사</h2><button class="x" aria-label="닫기" onClick=${onClose}></button></div>
      <p class="sub">내 조건으로 이렇게 찾았어요. 나에게만 보여요.</p>
      <${ResearchLog} research=${research} />
      ${research.cands.length > 0 && html`<div class="cards" style="margin-top:12px">${research.cands.map((c) => html`<${PlaceCard} key=${c.id} card=${c} />`)}</div>`}
    <//>`;
}

/* ---------- 대리인들의 단체 대화방 ---------- */

function BoardSheet({ board, onClose }) {
  return html`
    <${Sheet} onClose=${onClose}>
      <div class="sheet-h"><h2>모두의 조건</h2><button class="x" aria-label="닫기" onClick=${onClose}></button></div>
      <p class="sub">토론에서는 참여자들의 조건이 모두에게 보여요.</p>
      <div class="board">
        ${board.map((p) => html`
          <div class="who"><b>${p.name}${p.me ? ' (나)' : ''}</b><span>주장 강도 ${p.intensity} · 말투 ${p.style ? `“${p.style}”` : p.tone}</span></div>
          ${p.conds.length ? p.conds.map((c) => html`<div class="rw"><span>${c.label}</span><b>${LEVEL[c.level]}</b></div>`)
            : html`<p class="empty">따로 조건이 없어요.</p>`}`)}
      </div>
    <//>`;
}

function Debate({ view, act, frame, f, phase, done, onConclude, onReview }) {
  const [sheet, setSheet] = useState(null);
  const [holding, setHolding] = useState(false);
  const hold = useRef(null);
  const last = f.msgs.length ? f.msgs[f.msgs.length - 1].id : 0;
  const typing = !done && f.typing;
  // 위쪽을 읽고 있으면 새 말이 와도 화면을 끌어내리지 않고, 아래에 새 말 알림만 띄운다
  const { ref, fresh, jump } = useFollowBottom(`${last}:${f.priv.length}:${typing ? typing.who + typing.kind : ''}`, last);
  const canHold = !done && f.canIntervene && (phase === 'debate' || phase === 'judge');

  // 쓰는 동안에는 대화를 멈춰 둔다: 다 쓰기 전에 토론이 끝나 버리지 않게 한다
  const stopHold = (tell) => {
    if (!hold.current) return;
    clearInterval(hold.current); hold.current = null; setHolding(false);
    if (tell) act('hold', { on: false }, true);
  };
  const onTyping = (on) => {
    if (on && canHold && !hold.current) {
      act('hold', { on: true }, true);
      hold.current = setInterval(() => act('hold', { on: true }, true), 4000);
      setHolding(true);
    } else if (!on) stopHold(true);
  };
  useEffect(() => () => stopHold(true), []);
  useEffect(() => { if (!canHold) stopHold(false); }, [canHold]);

  // 나에게만 보이는 답(끼어들기)을 대화 흐름 사이에 끼워 넣는다
  const items = [];
  const privAt = (after) => f.priv.filter((p) => p.after === after).forEach((p) => items.push({ priv: p }));
  privAt(0);
  for (const m of f.msgs) { items.push({ m }); privAt(m.id); }
  f.priv.filter((p) => p.after > last).forEach((p) => items.push({ priv: p }));

  const overlay = sheet === 'board' ? html`<${BoardSheet} board=${f.board} onClose=${() => setSheet(null)} />`
    : sheet === 'research' ? html`<${ResearchSheet} research=${view.cur.research} onClose=${() => setSheet(null)} />`
    : sheet?.cand ? html`<${DetailSheet} cand=${sheet.cand} kicker="대화에 나온 후보" onClose=${() => setSheet(null)} />` : null;

  const error = !done && view.cur.error;
  const composer = html`<${Composer} placeholder=${f.canIntervene ? '내 대리인에게 말하기' : '이번 항목의 끼어들기를 모두 썼어요'} disabled=${!f.canIntervene}
    onSend=${(text) => { stopHold(false); jump(); return act('intervene', { text }); }} onTyping=${onTyping} retainOnFailure
    hint=${html`<div class="left"><span>${holding ? '쓰는 동안 대화를 잠시 멈춰 둘게요' : '조건을 고치거나 더하거나 빼 달라고, 이렇게 말해 달라고 할 수 있어요'}</span><b>남은 ${f.left}번</b></div>`} />`;
  let footer;
  if (done) footer = html`<button class="btn" onClick=${onConclude}>결과 보기</button>`;
  else if (error) footer = html`<${ErrorCard} error=${error} act=${act} />`;
  else if (phase === 'review') footer = html`<button class="btn" onClick=${onReview}>심판의 후보 보고 승인 / 거부하기</button>${composer}`;
  else footer = composer;

  // 새 말 알림: 가장 최근 말을 한 줄로 보여 주고, 누르면 최신 대화로 내려간다
  const newest = fresh && f.msgs[f.msgs.length - 1];
  if (newest) {
    const by = newest.kind === 'judge' ? '심판' : newest.who === 'coord' ? '진행자' : newest.mine ? '내 대리인' : `${newest.name}의 대리인`;
    const said = newest.kind === 'judge' ? (newest.explanation?.summary || newest.text)
      : newest.kind === 'search' ? `웹에서 찾아봤어요: ‘${newest.text}’` : newest.text;
    footer = html`
      <button class=${`newmsg${newest.mine ? ' me' : ''}`} aria-label="새 대화가 있어요. 최신 대화로 이동" onClick=${jump}>
        <span class="av" aria-hidden="true">${(newest.name || by).slice(0, 1)}</span><b>${by}</b><span class="tx">${said}</span>
      </button>${footer}`;
  }

  const lastAgent = (i) => { const p = items[i - 1]?.m; return p && p.kind === 'agent' ? p.who : null; };
  return html`
    <${Frame} ...${frame} tight bodyRef=${ref} overlay=${overlay} footer=${footer}
      right=${html`<span class="links">${!done && html`<button class="link" onClick=${() => setSheet('research')}>내 조사</button>`}<button class="link" onClick=${() => setSheet('board')}>모두의 조건</button></span>`}
      bar=${html`<div class="pool" aria-label="대리인이 미는 후보">
        <span class="rd">${f.round ? `${f.round} / ${f.maxRounds} 라운드` : '시작 전'}</span>
        ${f.picks.map((p) => html`<span class=${p.cand ? '' : 'yet'}>${p.me ? '내 대리인' : p.name} → ${p.cand || '아직'}</span>`)}</div>`}>
      <div class="fight" aria-live="polite">
        ${!f.msgs.length && html`<div class="status" style="margin:0;align-self:center"><div class="spin"></div>대리인들이 모이고 있어요.</div>`}
        ${items.map((it, i) => {
          if (it.priv) {
            return html`<div class="priv" key=${`p${it.priv.after}:${it.priv.mine}`}><div class="cap"><span class="lock" style="margin:0">나에게만 보여요</span></div><div class="q">나: ${it.priv.mine}</div><div class="a">내 대리인: ${it.priv.reply}</div></div>`;
          }
          const m = it.m;
          if (m.kind === 'judge') return html`<${JudgeExplanation} key=${`m${m.id}`} explanation=${m.explanation || { summary: m.text }} chat=${true} />`;
          if (m.kind === 'search') {
            return html`<div class="sys search" key=${`m${m.id}`}>⌕ ${m.mine ? '내 대리인' : `${m.name}의 대리인`}이 웹에서 찾아봤어요: ‘${m.text}’
              ${m.source && html` · <a class="link" href=${m.source.url} target="_blank" rel="noopener">${m.source.title || '출처'}</a>`}</div>`;
          }
          if (m.who === 'coord') return html`<div class=${`sys ${m.kind}`} key=${`m${m.id}`}>${m.kind === 'coord' ? '진행자 · ' : ''}${m.text}</div>`;
          const cont = lastAgent(i) === m.who;
          return html`
            <div class=${`fmsg${m.mine ? ' me' : ''}${cont ? ' cont' : ''}`} key=${`m${m.id}`}>
              <span class="av" aria-hidden="true">${cont ? '' : m.name.slice(0, 1)}</span>
              <div>
                ${!cont && html`<div class="who">${m.mine ? '내 대리인' : `${m.name}의 대리인`}</div>`}
                ${m.re && html`<div class="re">↪ ${m.re.mine ? '내 대리인' : m.re.name}: ${m.re.text}</div>`}
                <div class="bub">${m.text}</div>
                ${m.card && html`<${PlaceCard} card=${m.card} onDetail=${null} />`}
              </div>
            </div>`;
        })}
        ${typing && !error && (typing.kind === 'agent' || typing.kind === 'search'
          ? html`<div class=${`fmsg${typing.who === view.me.id ? ' me' : ''}`} key="typing">
              <span class="av" aria-hidden="true">${(typing.name || '?').slice(0, 1)}</span>
              <div><div class="who">${typing.who === view.me.id ? '내 대리인' : `${typing.name}의 대리인`}${typing.kind === 'search' ? ' · 검색 중' : ' · 입력 중'}</div>
                <div class="bub typing" aria-label=${typing.text}><span class="dots">•••</span></div></div>
            </div>`
          : html`<div class="sys thinking" key="typing">${typing.text} <span class="dots">•••</span></div>`)}
      </div>
    <//>`;
}

/* ---------- 합의하지 못했을 때 ---------- */

function Failed({ view, frame }) {
  const fl = view.failed;
  return html`
    <${Frame} ...${frame} footer=${html`<a class="btn" style="text-decoration:none;display:grid;place-items:center" href="/">조건을 바꿔 새 방 만들기</a>`}>
      <div class="kicker">${fl.label} · 확정하지 않았어요</div>
      <h1>이번에는${'\n'}합의하지 못했어요</h1>
      <p class="sub">${fl.text} 승인받지 못한 곳을 자동으로 정하지는 않아요.</p>
      <div class="sec" style="margin-top:22px">시도마다 돌아본 이유</div>
      <div class="card plain">${fl.lessons.map((t, i) => html`<div class="rw"><span class="k">${i + 1}번째</span><span class="v" style="font-weight:400;text-align:left;flex:1">${t}</span></div>`)}</div>
      <p class="note">${view.me.isHost ? '참여자들과 이야기해 조건을 조정한 뒤 새 방에서 다시 시도해 주세요.' : '방을 만든 사람과 조건을 조정해 다시 시도해 주세요.'}</p>
      ${Object.keys(view.results).length > 0 && html`<div class="sec" style="margin-top:22px">여기까지 정한 것</div><${PlanBlocks} results=${view.results} />`}
    <//>`;
}

/* ---------- 마지막 화면: 여행 계획 요약 ---------- */

function PlanBlocks({ results }) {
  return STAGES.map(([k, label], i) => {
    const r = results[k];
    if (!r) return null;
    const picks = r.picks || [{ cand: r.cand, approvals: r.approvals }];
    if (picks.length > 1) {
      // 음식점 여러 곳: 곳마다 이름 · 정보 · 승인 수를 적고, 심판의 결론은 맨 아래에 한 번만 둔다
      return html`
        <section class="plan">
          <div class="k"><i>${i + 1}</i>${label} ${picks.length}곳</div>
          ${picks.map((p, n) => html`
            <div class="nm" style=${n ? 'margin-top:14px' : ''}>${p.cand.name}</div><div class="sb">${p.cand.sub}</div>
            <div class="sb">${r.total}명 중 ${p.approvals}명 승인</div>`)}
          ${r.judge?.summary && html`<div class="sb" style="margin-top:10px">${r.judge.summary}</div>`}
        </section>`;
    }
    return html`
      <section class="plan">
        <div class="k"><i>${i + 1}</i>${label}</div>
        <div class="nm">${r.cand.name}</div><div class="sb">${r.cand.sub}</div>
        <div class="sb">${r.total}명 중 ${r.approvals}명 승인${r.judge?.summary ? ` · ${r.judge.summary}` : ''}</div>
      </section>`;
  });
}

function Summary({ view, frame, toast }) {
  const link = `${location.origin}/s/${view.room.id}`;
  return html`
    <${Frame} ...${frame} steps=${null} footer=${html`<button class="btn" onClick=${() => copy(link, toast)}>공유 링크 복사</button>`}>
      <div class="kicker">여행 계획 요약</div>
      <h1>${view.room.title}</h1>
      <p class="sub">${view.room.parts.length}명의 여행 의견을 조율했어요.</p>
      <div style="margin-top:20px"><${PlanBlocks} results=${view.results} /></div>
      <span class="label">공유 링크</span>
      <div class="field" style="font-size:14px;overflow:hidden;white-space:nowrap">${link.replace(/^https?:\/\//, '')}</div>
      <div class="qrbox">
        <${QR} text=${link} label="공유 링크 QR 코드" />
        <p>휴대폰 카메라로 찍으면 이 요약을 바로 볼 수 있어요.</p>
      </div>
      <p class="note">링크를 받은 사람은 로그인 없이 이 요약을 볼 수 있어요.</p>
    <//>`;
}

function Share() {
  const [s, setS] = useState(null);
  const [err, setErr] = useState('');
  useEffect(() => { api('GET', `/api/rooms/${SHARE_ID}/summary`).then(setS).catch((e) => setErr(e.message)); }, []);
  if (err) return html`<${Frame} title="여행 계획"><div class="center"><h1>여행 계획을${'\n'}찾을 수 없어요</h1><p class="sub">${err}</p></div><//>`;
  if (!s) return html`<${Frame} title="여행 계획"><div class="center"><div class="spin"></div></div><//>`;
  return html`
    <${Frame} title="여행 계획" footer=${html`<a class="btn ghost" style="text-decoration:none;display:grid;place-items:center" href="/">나도 방 만들기</a>`}>
      <div class="kicker">여행 계획 요약</div>
      <h1>${s.title}</h1>
      ${s.done
        ? html`<p class="sub">${s.people}명의 대리인이 토론하고, 참여자들이 승인해서 정했어요.</p><div style="margin-top:20px"><${PlanBlocks} results=${s.results} /></div>`
        : s.failed ? html`<p class="sub">${s.failed.text}</p>`
        : html`<p class="sub">아직 정하는 중이에요. 세 가지가 모두 정해지면 여기에서 볼 수 있어요.</p>`}
    <//>`;
}

/* ---------- 방 ---------- */

function Room() {
  const [pub, setPub] = useState(null);
  const [gone, setGone] = useState('');
  const [sess, setSess] = useState(() => session.get(ROOM_ID));
  const [view, setView] = useState(null);
  const [toastMsg, setToastMsg] = useState('');
  const [ui, setUi] = useState({});
  const timer = useRef(null);
  const fast = useRef(false);     // 토론 중에는 말풍선이 하나씩 보이도록 더 자주 읽는다
  const seenPhase = useRef(null);
  const toast = (m) => { setToastMsg(m); clearTimeout(timer.current); timer.current = setTimeout(() => setToastMsg(''), 2600); };
  const save = (v) => { session.set(ROOM_ID, v); setSess(session.get(ROOM_ID)); };

  useEffect(() => { api('GET', `/api/rooms/${ROOM_ID}`).then(setPub).catch((e) => setGone(e.message)); }, []);

  // 화면 상태는 짧은 주기로 다시 읽는다. 늦게 도착한 오래된 응답은 stamp로 가려 버린다
  const show = (next) => setView((prev) => (prev && next && next.stamp < prev.stamp ? prev : next));

  useEffect(() => {
    if (!sess.token) return undefined;
    let alive = true; let handle = 0; let reading = false;
    const refresh = async () => {
      if (!alive || reading) return;
      reading = true; clearTimeout(handle);
      try {
        show(await api('GET', `/api/rooms/${ROOM_ID}/state`, null, sess.token));
      } catch (err) {
        // 연결이 끊기면 다음 차례에 다시 읽는다. 토큰이 더는 유효하지 않으면 입장 화면으로 돌아간다
        if (err.status === 401 || err.status === 404) { alive = false; save({ token: null }); setView(null); if (err.status === 404) setGone(err.message); }
      } finally {
        reading = false;
        if (alive) handle = setTimeout(refresh, document.hidden ? 4500 : fast.current ? 800 : 1400);
      }
    };
    const wake = () => { if (!document.hidden) refresh(); };
    refresh();
    document.addEventListener('visibilitychange', wake);
    window.addEventListener('online', refresh);
    return () => { alive = false; clearTimeout(handle); document.removeEventListener('visibilitychange', wake); window.removeEventListener('online', refresh); };
  }, [sess.token]);

  const act = async (type, body = {}, quiet = false) => {
    try {
      const r = await api('POST', `/api/rooms/${ROOM_ID}/act`, { type, ...body }, sess.token);
      show(r.view);
      return r;
    } catch (e) { if (!quiet) toast(e.message); return false; }
  };

  // 심판의 후보가 나와도 보고 있던 대화를 갑자기 바꾸지 않는다. 대화 아래의 버튼으로 직접 넘어간다.
  // 승인을 기다리는 중에 화면을 새로 열었을 때만 바로 후보 화면을 보여 준다
  const phaseKey = view ? `${view.cur.key}:${view.cur.attempt}:${view.cur.phase}` : '';
  useEffect(() => {
    if (!view) return;
    const first = seenPhase.current === null;
    seenPhase.current = phaseKey;
    fast.current = ['research', 'debate', 'judge', 'reflect', 'advance'].includes(view.cur.phase);
    setUi((u) => ({ ...u, review: view.cur.phase === 'review' && (first || !!view.cur.review?.myVotes) }));
  }, [phaseKey]);

  const Toast = toastMsg && html`<div class="toast" role="status">${toastMsg}</div>`;

  if (gone) {
    return html`<${Frame} title="여행 의견 조율" footer=${html`<a class="btn" style="text-decoration:none;display:grid;place-items:center" href="/">새 방 만들기</a>`}>
      <div class="center"><h1>방을 찾을 수 없어요</h1><p class="sub">${gone}</p></div><//>`;
  }
  if (!pub) return html`<${Frame} title="여행 의견 조율"><div class="center"><div class="spin"></div></div><//>`;

  if (!sess.token) {
    if (sess.hostKey && !sess.invited) return html`<${Invite} pub=${pub} toast=${toast} onNext=${() => save({ invited: true })} />${Toast}`;
    return html`<${Join} pub=${pub} hostKey=${sess.hostKey} onJoined=${(token) => save({ token, invited: true })} />${Toast}`;
  }
  if (!view) return html`<${Frame} title=${pub.title}><div class="center"><div class="spin"></div></div><//>`;

  const { cur, room, me } = view;
  const frame = {
    title: room.title,
    steps: html`<${Steps} view=${view} />`,
    right: cur.attempt > 1 && !view.pending ? html`<span class="tag soft">${cur.attempt}번째 시도</span>` : null,
  };

  let screen;
  if (view.failed) {
    screen = html`<${Failed} view=${view} frame=${frame} />`;
  } else if (view.pending && view.lastDebate && !ui[`seen:${view.pending}`]) {
    // 토론이 막 끝났다: 마지막 말까지 본 뒤 직접 결과 화면으로 넘어간다
    screen = html`<${Debate} key=${view.pending} view=${view} act=${act} frame=${frame} f=${view.lastDebate} phase="done" done=${true}
      onConclude=${() => setUi({ ...ui, [`seen:${view.pending}`]: true })} />`;
  } else if (view.pending) {
    screen = html`<${Result} key=${view.pending} view=${view} act=${act} frame=${frame} />`;
  } else if (view.finished) {
    screen = html`<${Summary} view=${view} frame=${frame} toast=${toast} />`;
  } else if (!cur.my.submitted) {
    screen = html`<${InputFlow} key=${`${cur.key}:${cur.attempt}`} view=${view} act=${act} frame=${frame} />`;
  } else if (cur.phase === 'collect' && (!me.persona.set || ui.persona)) {
    screen = html`<${Persona} view=${view} act=${act} frame=${frame} onClose=${me.persona.set ? () => setUi({ ...ui, persona: false }) : null} />`;
  } else if (cur.phase === 'collect') {
    screen = html`<${Waiting} view=${view} act=${act} frame=${frame} toast=${toast} onPersona=${() => setUi({ ...ui, persona: true })} />`;
  } else if (cur.phase === 'research' || !cur.debate) {
    screen = html`<${Research} view=${view} act=${act} frame=${frame} />`;
  } else if (cur.phase === 'review' && cur.review && ui.review) {
    screen = html`<${Review} key=${`${cur.key}:${cur.attempt}`} view=${view} act=${act} frame=${frame} onChat=${() => setUi({ ...ui, review: false })} />`;
  } else {
    screen = html`<${Debate} key=${`${cur.key}:${cur.attempt}`} view=${view} act=${act} frame=${frame} f=${cur.debate} phase=${cur.phase}
      onReview=${() => setUi({ ...ui, review: true })} />`;
  }
  return html`${screen}${Toast}`;
}

function App() {
  if (SHARE_ID) return html`<${Share} />`;
  if (ROOM_ID) return html`<${Room} />`;
  return html`<${Create} />`;
}

render(html`<${App} />`, document.getElementById('app'));
