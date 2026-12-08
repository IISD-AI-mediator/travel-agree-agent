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

async function copy(text, toast) {
  try { await navigator.clipboard.writeText(text); toast('복사했어요'); } catch {
    const el = document.createElement('textarea');
    el.value = text; document.body.appendChild(el); el.select();
    try { document.execCommand('copy'); toast('복사했어요'); } catch { toast('복사하지 못했어요. 직접 선택해 복사해 주세요.'); }
    el.remove();
  }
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
            <span class="v">${done && r.cand && !r.rankOnly ? r.cand.name : label}</span>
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
      <b>${error.step === "judge" ? "AI 판사의 판단을 받지 못했어요" : error.step === "questions" ? "질문을 준비하지 못했어요" : error.step === "search" ? "후보를 찾거나 검증하지 못했어요" : "대리인의 발언을 받지 못했어요"}</b>
      <p>${error.message}</p>
      <button class="btn sm" disabled=${busy} onClick=${async () => { setBusy(true); await act("retry"); setBusy(false); }}>다시 시도</button>
    </div>`;
}

function HelpSheet({ onClose }) {
  const steps = [
    ['방을 만들고 링크를 공유해요', '여행 이름, 출발지, 여행 날짜를 정해 초대해요. 목표 시간은 선택이에요.'],
    ['내 Agent에게 의견을 알려줘요', '여행지, 숙소, 음식점 순서로 하나씩 물어봐요. 간단 질문형과 대화형 중 편한 방식을 골라요.'],
    ['꼭 지킬 조건을 확인해요', 'Agent가 정리한 조건마다 꼭 지켜요 / 양보 가능해요를 골라요.'],
    ['Agent들이 대신 조율해요', '실제 장소를 찾아 조건을 검증해요. 일반 모드는 추천 순위를 알려주고, 모두가 원한 파이터 모드는 대리인들이 싸워서 한 곳으로 정해요.'],
  ];
  return html`
    <${Sheet} onClose=${onClose}>
      <div class="sheet-h"><h2>어떻게 쓰나요?</h2><button class="x" aria-label="닫기" onClick=${onClose}></button></div>
      <p class="sub">Agent가 각자의 조건을 모아 여행 계획을 정해요.</p>
      ${steps.map(([t, d], i) => html`<div class="how"><span class="n">${i + 1}</span><div><b>${t}</b><span>${d}</span></div></div>`)}
      <div class="hr"></div>
      <p class="note" style="margin-top:0">일반 모드에서는 개인 대화와 사유가 다른 참여자에게 보이지 않아요. 파이터 모드에서는 싸우는 중에 나온 조건이 모두에게 보여요.</p>
    <//>`;
}

/* ---------- 01 방 만들기 ---------- */

const MAX_NIGHTS = 14; // 서버가 받는 가장 긴 숙박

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
  const [sheet, setSheet] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const go = async () => {
    setBusy(true); setErr('');
    try {
      const r = await api('POST', '/api/rooms', { title, origin, deadline: deadline?.text, trip: trip ? { checkIn: trip.checkIn, nights: trip.nights } : null });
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
      <div class="field fixed">여행지 → 숙소 → 음식점</div>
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
  return html`
    <${Frame} title="초대하기" footer=${html`<button class="btn ghost" onClick=${onNext}>내 의견 남기기</button>`}>
      <h1>${josa(pub.title, '을/를')} 위한${'\n'}방을 만들었어요</h1>
      <p class="sub">함께 갈 사람에게 초대 링크를 보내주세요.</p>
      <span class="label">초대 링크</span>
      <div class="field" style="font-size:14px;overflow:hidden;white-space:nowrap">${link.replace(/^https?:\/\//, '')}</div>
      <button class="btn" style="margin-top:8px" onClick=${() => copy(link, toast)}>초대 링크 복사</button>
      <div class="qrbox">
        <${QR} text=${link} label="초대 링크 QR 코드" />
        <p>휴대폰 카메라로 찍으면 바로 들어올 수 있어요.</p>
      </div>
      <p class="note">${[`${pub.origin} 출발`, pub.trip, deadlineText(pub.deadline)].filter(Boolean).join(' · ')}</p>
    <//>`;
}

function Join({ pub, hostKey, onJoined }) {
  const [name, setName] = useState('');
  const [pw, setPw] = useState('');
  const [want, setWant] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [help, setHelp] = useState(false);
  const ready = name.trim() && /^\d{4}$/.test(pw) && (want !== null || pub.closed);
  const go = async () => {
    if (!ready || busy) return;
    setBusy(true); setErr(null);
    try {
      const r = await api('POST', `/api/rooms/${pub.id}/join`, { name, password: pw, wantFighter: want ?? undefined, hostKey });
      onJoined(r.token);
    } catch (e) { setErr(e); setBusy(false); }
  };
  const wrong = err?.code === 'wrong_password';
  return html`
    <${Frame} title="초대받은 방" right=${html`<button class="link" onClick=${() => setHelp(true)}>사용법</button>`}
      overlay=${help && html`<${HelpSheet} onClose=${() => setHelp(false)} />`}
      footer=${html`<button class="btn" disabled=${!ready || busy} onClick=${go}>${wrong ? '다시 시도' : '들어가기'}</button>`}>
      <h1>${pub.title}</h1>
      <p class="sub">${[`${pub.origin} 출발`, pub.trip, deadlineText(pub.deadline)].filter(Boolean).join(' · ')}</p>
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
        : html`
          <span class="label">파이터 모드로 할까요?</span>
          <p class="note" style="margin:-2px 0 10px">대리인 Agent들이 서로 싸우는 과정을 실시간으로 보여 줘요. 참여자 모두가 원할 때만 해요.</p>
          <div class="seg" role="radiogroup" aria-label="파이터 모드">
            <button class=${want === true ? 'on' : ''} role="radio" aria-checked=${want === true} onClick=${() => setWant(true)}>원해요</button>
            <button class=${want === false ? 'on' : ''} role="radio" aria-checked=${want === false} onClick=${() => setWant(false)}>원하지 않아요</button>
          </div>
          <div class="notice">파이터 모드에서는 내 Agent에게 말한 내용이 다른 참여자에게 보일 수 있어요. 누가 무엇을 골랐는지는 공개되지 않아요.</div>`}
    <//>`;
}

/* ---------- 03 의견 입력 ---------- */

function MethodSelect({ view, onPick, frame }) {
  const { cur } = view;
  const where = cur.key !== 'dest' && cur.dest ? `${cur.dest} ` : '';
  return html`
    <${Frame} ...${frame}>
      <h1>어떻게 의견을 남길까요?</h1>
      <p class="sub">지금은 ${where}${cur.label}에 대한 의견만 받아요. 편한 방식을 직접 골라주세요.</p>
      <div style="margin-top:22px">
        <button class="opt" onClick=${() => onPick('quick')}>
          <b>간단 질문형</b><span>Agent가 제안한 선택지로 답해요.</span><span>짧게 의견을 남기고 싶을 때 좋아요.</span>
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

function Composer({ placeholder, onSend, disabled, hint, retainOnFailure, describedBy }) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const go = async () => {
    const t = text.trim();
    if (!t || busy || disabled) return;
    setBusy(true); setText('');
    try {
      if (await onSend(t) === false && retainOnFailure) setText((current) => current || t);
    } finally { setBusy(false); }
  };
  return html`
    ${hint}
    <div class="composer">
      <input class="field" placeholder=${placeholder} aria-label=${placeholder} aria-describedby=${describedBy} value=${text} maxlength="200" disabled=${disabled}
        onInput=${(e) => setText(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && !e.isComposing && go()} />
      <button class="send" aria-label="보내기" disabled=${!text.trim() || busy || disabled} onClick=${go}></button>
    </div>`;
}

function useStickBottom(dep) {
  const ref = useRef(null);
  useEffect(() => { const el = ref.current; if (el) el.scrollTop = el.scrollHeight; }, [dep]);
  return ref;
}

function Chat({ view, act, frame, onBack, onDone }) {
  const { cur } = view;
  const [wait, setWait] = useState(false);
  const ref = useStickBottom(`${cur.my.chat.length}${wait}${cur.my.chatDone}`);
  const send = async (text) => { setWait(true); try { return await act('chat', { stage: cur.key, text }); } finally { setWait(false); } };
  return html`
    <${Frame} ...${frame} back=${onBack} bodyRef=${ref}
      footer=${html`<${Composer} placeholder="답변 입력" onSend=${send} retainOnFailure />`}>
      <div class="agent-h">내 Agent</div>
      <div class="lock">이 대화는 나와 Agent만 볼 수 있어요.</div>
      <div class="chat">
        ${cur.my.chat.map((m) => html`<div class=${`bub${m.role === 'user' ? ' me' : ''}`}>${m.text}</div>`)}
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
  const [fromEnd, setFromEnd] = useState(false);
  const done = async () => { setBusy(true); const ok = await act('summarize', { stage }); setBusy(false); if (ok) setStep('confirm'); };
  const more = async () => { if (await act('more', { stage })) setStep('chat'); };
  const choose = async (method) => { setFromEnd(false); if (await act('method', { stage, method })) setStep(method); };
  const s = step === 'confirm' && !my.drafted ? (my.method || 'method') : step;
  if (cur.preparing) {
    // 질문 설계 Agent가 이 단계의 질문지를 만드는 중
    return html`<${Frame} ...${frame}><div class="center">
      ${cur.error ? html`<${ErrorCard} error=${cur.error} act=${act} />` : html`<div class="spin"></div><p class="sub">Agent가 ${cur.label} 질문을 준비하고 있어요.</p>`}
    </div><//>`;
  }
  if (busy) return html`<${Frame} ...${frame}><div class="center"><div class="spin"></div><p class="sub">Agent가 조건을 정리하고 있어요.</p></div><//>`;
  if (my.inputConflict) return html`<${CorrectInput} key=${my.inputConflict.id} view=${view} act=${act} frame=${frame} onDone=${done} />`;
  if (s === 'confirm') {
    return html`<${Confirm} view=${view} act=${act} frame=${frame} onMore=${more}
      onBack=${() => { setFromEnd(true); setStep(my.chat.length ? 'chat' : 'quick'); }} />`;
  }
  if (s === 'quick') return html`<${Quick} view=${view} act=${act} frame=${frame} fromEnd=${fromEnd} onBack=${() => setStep('method')} onDone=${done} />`;
  if (s === 'chat') return html`<${Chat} view=${view} act=${act} frame=${frame} onBack=${() => setStep('method')} onDone=${done} />`;
  return html`<${MethodSelect} view=${view} frame=${frame} onPick=${choose} />`;
}

/* ---------- 모드 안내 · 대리인 설정 ---------- */

function ModeNotice({ view, act }) {
  const fighter = view.room.mode === 'fighter';
  const title = view.cur.autoFight ? '조건이 충돌해 파이터 모드로 전환했어요'
    : fighter ? '모두가 원해서 파이터 모드로 진행해요' : '일반 모드로 진행해요';
  return html`
    <${Sheet} mid>
      <div class="mini"><b>진행 방식</b><span class=${`tag${fighter ? '' : ' soft'}`}>${fighter ? '파이터 모드' : '일반 모드'}</span></div>
      <h2 style="margin-top:10px">${title}</h2>
      <p class="sub">${fighter
        ? '대리인 Agent들이 서로 싸우는 과정을 실시간으로 볼 수 있어요. 싸우는 중에 나온 조건은 모든 참여자에게 보여요.'
        : 'Agent들이 뒤에서 조건을 맞춰 보고, 조율이 끝나면 추천 순위를 알려드려요. 개인 대화와 사유는 다른 참여자에게 보이지 않아요.'}</p>
      <p class="note">${view.cur.autoFight ? '자동 전환은 이 단계에 적용돼요.' : fighter
        ? '여행지, 숙소, 음식점 세 단계에 모두 적용돼요.'
        : '조건이 충돌하면 해당 단계에서 대리인들이 제출된 조건을 공개 토론해요.'}</p>
      <div class="actions"><button class="btn" onClick=${() => act('ackMode')}>확인</button></div>
    <//>`;
}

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
      <h1>내 대리인은${'\n'}어떻게 싸울까요?</h1>
      <div class="notice">주장 강도와 말투는 대리인의 발언에 반영돼요. AI 판사는 대화와 조건을 함께 검토해 조율하며, 꼭 지켜요 조건을 위반한 후보는 선택하지 않아요. 말투는 숫자로 고르거나 글로 직접 쓸 수 있어요.</div>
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
      <p class="note">한 번 정하면 다음 단계에도 유지되고, 단계마다 바꿀 수 있어요.</p>
    <//>`;
}

/* ---------- 대기 · 05 일반 모드 조율 ---------- */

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
  const fighter = room.mode === 'fighter';
  const modeText = !room.closed ? '입장 마감 후 결정' : fighter ? '파이터 모드' : '일반 모드';
  const waitingFor = !room.closed
    ? (me.isHost ? '모두 들어왔으면 입장을 마감해 주세요. 마감하면 진행 방식이 정해져요.' : '방을 만든 사람이 입장을 마감하면 진행 방식이 정해져요.')
    : '모두 조건을 보내면 Agent가 조율을 시작해요.';
  return html`
    <${Frame} ...${frame}
      overlay=${sheet === 'conds' ? html`<${MyCondsSheet} view=${view} onClose=${() => setSheet(null)} />`
        : sheet === 'qr' && !room.closed && html`<${QRSheet} link=${link} onClose=${() => setSheet(null)} />`}
      footer=${html`
        ${me.isHost && !room.closed && html`<button class="btn" disabled=${room.parts.length < 2} onClick=${() => act('close')}>입장 마감하기</button>`}
        <div class="row">
          <button class="btn ghost" onClick=${() => setSheet('conds')}>내 조건 보기</button>
          ${fighter && html`<button class="btn ghost" onClick=${onPersona}>대리인 설정</button>`}
        </div>`}>
      <h1>다른 참여자를${'\n'}기다리고 있어요</h1>
      <p class="sub">${waitingFor}</p>
      <div class="card" style="margin-top:22px">
        <div class="rw"><span class="k">참여자</span><span class="v">${room.parts.length}명${room.closed ? ' · 입장 마감' : ''}</span></div>
        <div class="rw"><span class="k">${cur.label} 의견 제출</span><span class="v">${cur.counts.total}명 중 ${cur.counts.submitted}명 제출</span></div>
        <div class="rw"><span class="k">진행 방식</span><span class="v">${modeText}</span></div>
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

function AskModal({ ask, act, onClose }) {
  const [accept, setAccept] = useState(false);
  return html`
    <${Sheet} mid onClose=${onClose}>
      <div class="mini"><b>내 Agent의 질문</b><span class="lock" style="margin:0">나에게만 보여요</span></div>
      <h2 style="margin-top:10px">${ask.title}</h2>
      <p class="sub" style="margin-bottom:14px">${ask.desc}</p>
      <button class=${`choice${!accept ? ' on' : ''}`} onClick=${() => setAccept(false)}><span class="l">기존 조건 유지</span><span class="r">${ask.keep}</span><span class="radio"></span></button>
      <button class=${`choice${accept ? ' on' : ''}`} onClick=${() => setAccept(true)}><span class="l">제안 수락</span><span class="r">${ask.accept}</span><span class="radio"></span></button>
      <div class="actions">
        <button class="btn ghost auto" style="width:84px" onClick=${onClose}>이전</button>
        <button class="btn" onClick=${() => act('askAnswer', { accept })}>답변 보내기</button>
      </div>
    <//>`;
}

function Coord({ view, act, frame }) {
  const { cur } = view;
  const co = cur.coord;
  const searching = cur.phase === 'search';
  const [sheet, setSheet] = useState(null);
  const askKey = co.ask ? `${co.ask.title}${co.ask.keep}` : '';
  useEffect(() => { setSheet(co.ask ? 'ask' : (s) => (s === 'ask' ? null : s)); }, [askKey]);
  const overlay = sheet === 'conds' ? html`<${MyCondsSheet} view=${view} onClose=${() => setSheet(null)} />`
    : sheet === 'ask' && co.ask ? html`<${AskModal} ask=${co.ask} act=${act} onClose=${() => setSheet(null)} />` : null;
  return html`
    <${Frame} ...${frame} overlay=${overlay} footer=${html`<button class="btn ghost" onClick=${() => setSheet('conds')}>내 조건 보기</button>`}>
      <h1>${cur.judging ? 'AI 판사가 검토 중이에요' : 'Agent가 조율 중이에요'}</h1>
      <p class="sub">조건과 선호를 모아 추천 후보를 비교하고 있어요.</p>
      <div class="card" style="margin-top:22px">
        <div class="rw"><span class="k">Agent 조율</span><span class="v">${co.round}회차 · 최대 ${co.max}회</span></div>
        <div class="rw"><span class="k">의견 제출</span><span class="v">${cur.counts.total}명 중 ${cur.counts.submitted}명 제출</span></div>
        <div class="rw"><span class="k">추천 후보</span><span class="v">${searching ? (cur.search === 'verify' ? `${cur.counts.cands}곳 검증 중` : '탐색 중') : co.status === 'ask' ? '추가 질문 중' : `${cur.counts.cands}곳 비교 중`}</span></div>
      </div>
      ${cur.error && html`<${ErrorCard} error=${cur.error} act=${act} />`}
      ${co.ask && html`
        <div class="card" style="margin-top:14px;padding:14px 16px;display:flex;justify-content:space-between;align-items:center;gap:12px">
          <div><b style="font-size:14px">Agent의 추가 질문</b><div style="font-size:13.5px;color:var(--ink-2);margin-top:4px">${co.ask.title}</div></div>
          <button class="btn ghost sm" onClick=${() => setSheet('ask')}>질문 보기</button>
        </div>`}
      ${co.status === 'ask' && !co.ask && html`<p class="note">다른 참여자가 Agent의 추가 질문에 답하고 있어요.</p>`}
      ${co.status !== 'ask' && !cur.error && html`<div class="status"><div class="spin"></div>${cur.judging ? 'AI 판사가 조건과 검증 근거를 검토하고 있어요.' : !searching ? '검증 결과로 후보를 비교하고 있어요.' : cur.search === 'verify' ? '실제 장소 정보로 각 조건을 검증하고 있어요.' : '조건에 맞는 실제 장소를 찾고 있어요.'}</div>`}
    <//>`;
}

/* ---------- 06 후보 선택 · 추천 순위 ---------- */

function DetailSheet({ cand, kicker, why, onClose }) {
  return html`
    <${Sheet} onClose=${onClose}>
      <div class="sheet-h"><div class="kicker" style="margin:0">${kicker}</div><button class="x" aria-label="닫기" onClick=${onClose}></button></div>
      <h2>${cand.name}</h2>
      <p class="sub">${cand.blurb || cand.sub}</p>
      <div class="hr"></div>
      <${Facts} cand=${cand} />
      ${why && html`<div class="hr"></div><div class="sec">Agent의 추천 이유</div><p style="font-size:14.5px">${why}</p>`}
    <//>`;
}

function Pick({ view, act, frame }) {
  const { cur } = view;
  const [sel, setSel] = useState([]);
  const [detail, setDetail] = useState(null);
  const toggle = (id) => setSel(sel.includes(id) ? sel.filter((x) => x !== id) : [...sel, id]);
  if (cur.my.picks) {
    return html`
      <${Frame} ...${frame}>
        <h1>다른 참여자의 선택을${'\n'}기다리고 있어요</h1>
        <p class="sub">모두 고르면 Agent가 추천 순위를 정리해요.</p>
        <div class="card" style="margin-top:22px">
          <div class="rw"><span class="k">후보 선택</span><span class="v">${cur.pick.total}명 중 ${cur.pick.picked}명 선택</span></div>
          <div class="rw"><span class="k">내가 고른 곳</span><span class="v">${cur.pick.cands.filter((c) => cur.my.picks.includes(c.id)).map((c) => c.name).join(', ')}</span></div>
        </div>
      <//>`;
  }
  return html`
    <${Frame} ...${frame}
      overlay=${detail && html`<${DetailSheet} cand=${detail} kicker="Agent 추천 후보" why=${`꼭 지켜요 조건을 위반하지 않은 후보예요. 조건 일치도는 ${detail.level}이에요.`} onClose=${() => setDetail(null)} />`}
      footer=${html`<button class="btn" disabled=${!sel.length} onClick=${() => act('picks', { ids: sel })}>선택 보내기</button>`}>
      <h1>괜찮은 곳을 골라주세요</h1>
      <p class="sub">AI 판사가 검토한 추천 후보 중 여러 곳을 골라도 돼요.</p>
      <div style="margin-top:20px">
        ${cur.pick.cands.map((c) => html`
          <div class=${`cand${sel.includes(c.id) ? ' on' : ''}`} role="checkbox" aria-checked=${sel.includes(c.id)} tabindex="0"
            onClick=${() => toggle(c.id)} onKeyDown=${(e) => (e.key === ' ' || e.key === 'Enter') && (e.preventDefault(), toggle(c.id))}>
            <div class="t"><b>${c.name}</b><small>${c.sub}</small>
              <button class="link" style="font-size:13px;margin-top:6px" onClick=${(e) => { e.stopPropagation(); setDetail(c); }}>상세 보기</button>
            </div>
            <span class="box"></span>
          </div>`)}
      </div>
      <p class="note">꼭 지켜요 조건을 위반하지 않은 후보예요. 실제 장소 정보로 검증했고, 근거는 상세 보기에 있어요.</p>
    <//>`;
}

/** 대화와 결과에서 같은 순서로 표시: 결론 → 이유 → 확인할 점. 문자열은 HTML로 해석하지 않는다. */
function JudgeExplanation({ explanation, evidence = [], chat = false }) {
  if (!explanation) return null;
  return html`
    <section class=${`judge-card${chat ? ' judge-chat' : ''}`} aria-label="AI 판사의 판단">
      <div class="judge-label">AI 판사 · 결론</div>
      <p class="judge-summary">${explanation.summary}</p>
      ${explanation.reasons?.length > 0 && html`
        <div class="judge-section">
          <h3>핵심 이유</h3>
          <ul>${explanation.reasons.map((reason, i) => html`<li key=${i}>${reason}</li>`)}</ul>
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
      ${evidence.length > 0 && html`
        <details class="judge-details">
          <summary>검증 근거 ${evidence.length}개 보기</summary>
          <div class="judge-evidence">${evidence.map((e, i) => html`
            <div key=${i}><b>${e.candidate} · ${e.condition}</b><span>${CHECK[e.status]?.[0] || '미확인'}${e.basis ? ` — ${e.basis}` : ''}</span></div>`)}
          </div>
        </details>`}
    </section>`;
}

const HOW = {
  rank: null,
  fight: (r) => r.judge ? r.judge.rationale : `꼭 지켜요 조건을 위반하지 않았고, 조건 일치도가 가장 높아요${r.score ? ` (${r.score.s}/${r.score.t})` : ''}.`,
  random: (r) => `${(r.tied || []).join(', ')}의 조건 일치도가 같아서, 투표 결과에 따라 무작위로 골랐어요.`,
  talk: (r) => `${(r.tied || []).join(', ')}의 조건 일치도가 같아서, 직접 이야기해서 정했어요.`,
  nomatch: () => '조건이 모두 맞는 곳이 없어서, 가장 가까운 후보 중에 직접 이야기해서 정했어요.',
};

function Result({ view, act, frame }) {
  const r = view.results[view.pending];
  const [detail, setDetail] = useState(null);
  const nextLabel = r.next ? `${r.next} 정하기` : '여행 계획 보기';
  const footer = html`<button class="btn" onClick=${() => act('ack', { stage: r.key })}>${nextLabel}</button>`;
  const why = HOW[r.how]?.(r);
  // 꼭 지켜요 조건인데 데이터로 확인하지 못한 것: 통과로 치지 않고, 직접 확인하도록 알린다
  const unknown = !r.rankOnly && r.unknown.length > 0 && html`
    <div class="notice">${r.unknown.map((u) => `‘${u}’`).join(', ')} 조건은 검색 자료에서 확인하지 못했어요. 예약하기 전에 직접 확인해 주세요.</div>`;
  const overlay = detail && html`<${DetailSheet} cand=${detail.cand} kicker=${detail.kicker} why=${detail.why} onClose=${() => setDetail(null)} />`;

  if (r.recommendations?.length) {
    return html`
      <${Frame} ...${frame} overlay=${overlay} footer=${footer}>
        <div class="kicker">${r.label} · 파이터 모드</div>
        <h1>AI 판사 추천 ${r.recommendations.length}곳</h1>
        ${r.judge?.explanation
          ? html`<${JudgeExplanation} explanation=${r.judge.explanation} evidence=${r.judge.evidence} />`
          : why && html`<p class="sub">${why}</p>`}
        ${r.next && html`<div class="banner"><b>${josa(r.cand.name, '으로/로')} ${josa(r.next, '을/를')} 정해요</b><span>판사의 1순위를 기준으로 다음 단계를 진행해요.</span></div>`}
        ${r.recommendations.map((item, i) => html`
          <div class="rank" key=${item.cand.id}>
            <div class="hd"><span class="no">${i + 1}</span><b>${item.cand.name}</b></div>
            <div class="ln"><span>${item.cand.sub}</span>
              <button class="link" onClick=${() => setDetail({ cand: item.cand, kicker: `AI 판사 추천 ${i + 1}위` })}>상세 보기</button>
            </div>
            ${item.violated.length > 0 && html`<p class="note">맞추지 못한 필수조건 · ${item.violated.join(', ')}</p>`}
            ${item.unknown.length > 0 && html`<p class="note">미확인 필수조건 · ${item.unknown.join(', ')}</p>`}
          </div>`)}
      <//>`;
  }

  if (r.ranking) {
    return html`
      <${Frame} ...${frame} overlay=${overlay} footer=${footer}>
        <h1>Agent 추천 순위</h1>
        <p class="sub">참여자 선택과 조건 일치도를 함께 정리했어요.</p>
        ${!r.rankOnly && html`<div class="banner"><b>${josa(r.cand.name, '으로/로')} ${josa(r.next, '을/를')} 정해요</b><span>${why || '선택 수가 가장 많은 후보를 기준으로 다음 단계를 진행해요.'}</span></div>`}
        ${unknown}
        <div style=${r.rankOnly ? 'margin-top:20px' : 'margin-top:14px'}>
          ${r.ranking.map((x) => html`
            <div class="rank">
              <div class="hd"><span class="no">${x.rank}</span><b>${x.cand.name}</b></div>
              <div class="ln"><b>${x.total}명 중 ${x.picks}명 선택</b><span>일치도 ${x.level}</span></div>
              <div class="ln"><span>${x.cand.sub}</span>
                <button class="link" style="font-size:13px" onClick=${() => setDetail({ cand: x.cand, kicker: `Agent 추천 ${x.rank}위`, why: `참여자 ${x.total}명 중 ${x.picks}명이 선택했고, 조건 일치도는 ${x.level}이에요.` })}>상세 보기</button>
              </div>
            </div>`)}
        </div>
        <p class="note">${r.aiOrder ? '선택 수가 같으면 AI 판사의 추천 순서를 따릅니다.' : '일치도는 양보 가능한 조건을 기준으로 비교해요.'}</p>
      <//>`;
  }
  return html`
    <${Frame} ...${frame} footer=${footer}>
      <div class="kicker">${r.how === 'fight' ? `${r.label} · 싸움의 결론` : `${r.label} 결정`}</div>
      <h1>${r.cand.name}</h1>
      <p class="sub">${r.cand.blurb || r.cand.sub}</p>
      <div class="hr"></div>
      <${Facts} cand=${r.cand} />
      <div class="hr"></div>
      <div class="sec">${r.how === 'fight' && r.judge ? 'AI 판사의 판단' : r.how === 'fight' ? '결론 이유' : '정한 방법'}</div>
      ${r.how === 'fight' && r.judge?.explanation
        ? html`<${JudgeExplanation} explanation=${r.judge.explanation} evidence=${r.judge.evidence} />`
        : html`<p style="font-size:14.5px">${why}</p>`}
      ${unknown}
    <//>`;
}

/* ---------- 조건 풀기 · 동률 · 직접 정하기 (일반/파이터 공통) ---------- */

function RelaxBody({ view, act }) {
  const { cur, room } = view;
  const rx = cur.relax;
  const [ch, setCh] = useState({});
  const changes = Object.entries(ch).filter(([, a]) => a !== 'keep').map(([condId, action]) => ({ condId, action }));
  if (rx.answered) {
    return html`
      <h2>다른 참여자의 답을${'\n'}기다리고 있어요</h2>
      <p class="sub">${rx.mine.length ? '모두 답하면 바뀐 조건으로 후보를 다시 찾아요.' : '꼭 지켜요로 표시한 조건이 없어서 따로 여쭤보지 않았어요.'}</p>
      <div class="card" style="margin-top:16px"><div class="rw"><span class="k">조건 다시 확인</span><span class="v">${rx.total}명 중 ${rx.count}명 답변</span></div></div>`;
  }
  return html`
    <h2>${rx.round > 1 ? '아직 맞는 곳이 없어요' : '조건이 모두 맞는 곳이 없어요'}</h2>
    <p class="sub">모든 참여자의 꼭 지켜요 조건을 통과하는 후보가 없어요. 풀 수 있는 조건이 있나요?</p>
    ${room.mode === 'fighter' && html`<p class="note" style="margin-top:6px">지금 조건을 푸는 것은 개입 횟수에 넣지 않아요.</p>`}
    <div style="margin-top:8px">
      ${rx.mine.map((c) => {
        const v = ch[c.id] || 'keep';
        const set = (a) => setCh({ ...ch, [c.id]: a });
        return html`
          <div class="cond">
            <div class="line"><span>${c.label}</span><span class="pill">꼭 지켜요</span></div>
            <div class="seg three">
              <button class=${v === 'keep' ? 'on' : ''} onClick=${() => set('keep')}>그대로 둘게요</button>
              ${c.loosen && html`<button class=${v === 'loosen' ? 'on' : ''} onClick=${() => set('loosen')}>‘${c.loosen}’로 풀게요</button>`}
              <button class=${v === 'flex' ? 'on' : ''} onClick=${() => set('flex')}>양보 가능해요로 바꿀게요</button>
            </div>
          </div>`;
      })}
    </div>
    <div class="actions"><button class="btn" onClick=${() => act('relax', { changes })}>${changes.length ? '조건 풀기' : '풀 조건이 없어요'}</button></div>`;
}

function CandChoice({ cands, sel, setSel, extra }) {
  return cands.map((c, i) => html`
    <button class=${`cand${sel === c.id ? ' on' : ''}`} onClick=${() => setSel?.(c.id)} disabled=${!setSel}>
      <div class="t"><b>${c.name}</b><small>${c.sub}</small>${extra?.[i]}</div>
      ${setSel && html`<span class="radio"></span>`}
    </button>`);
}

function TieBody({ view, act }) {
  const { cur, me } = view;
  const t = cur.tie;
  const [sel, setSel] = useState(null);
  const names = t.cands.map((c) => c.name).join(', ');
  if (t.method === 'talk') {
    return html`
      <h2>직접 이야기해서${'\n'}정해 주세요</h2>
      <p class="sub">${me.isHost ? '메신저나 직접 만나서 이야기한 뒤, 정해진 한 곳을 눌러 주세요.' : '메신저나 직접 만나서 이야기해 주세요. 방을 만든 사람이 정해진 곳을 입력하면 다음으로 넘어가요.'}</p>
      <div style="margin-top:16px"><${CandChoice} cands=${t.cands} sel=${sel} setSel=${me.isHost ? setSel : null} /></div>
      ${me.isHost && html`<div class="actions"><button class="btn" disabled=${!sel} onClick=${() => act('hostPick', { candId: sel })}>이곳으로 정하기</button></div>`}`;
  }
  return html`
    <h2>동률이에요</h2>
    <p class="sub">${names}의 ${t.ranked ? '선택 수와 조건 일치도가 모두' : '조건 일치도가'} 같아요${t.score && t.score.t ? ` (${t.score.s}/${t.score.t})` : ''}. 어떻게 정할지 투표해 주세요.</p>
    <div style="margin-top:16px">
      <button class=${`opt${t.myVote === 'talk' ? ' on' : ''}`} disabled=${!!t.myVote} onClick=${() => act('tieVote', { method: 'talk' })}>
        <b>직접 대화하기</b><span>앱 밖에서 이야기해 정하고, 방을 만든 사람이 정해진 곳을 입력해요.</span>
      </button>
      <button class=${`opt${t.myVote === 'random' ? ' on' : ''}`} disabled=${!!t.myVote} onClick=${() => act('tieVote', { method: 'random' })}>
        <b>무작위 고르기</b><span>동률인 후보 중 한 곳을 무작위로 골라요.</span>
      </button>
    </div>
    <p class="note">${t.total}명 중 ${t.voted}명 투표${t.myVote ? ' · 다른 참여자를 기다리고 있어요' : ''}. 투표도 동률이면 직접 대화하기로 해요.</p>`;
}

function NomatchBody({ view, act }) {
  const { cur, me } = view;
  const [sel, setSel] = useState(null);
  const near = cur.nomatch.near;
  return html`
    <h2>조건이 맞는 곳이 없어요</h2>
    <p class="sub">조건에 가장 가까운 후보예요. ${me.isHost ? '앱 밖에서 이야기한 뒤, 정해진 한 곳을 눌러 주세요.' : '앱 밖에서 이야기해 주세요. 방을 만든 사람이 정해진 곳을 입력하면 다음으로 넘어가요.'}</p>
    <div style="margin-top:16px">
      <${CandChoice} cands=${near.map((n) => n.cand)} sel=${sel} setSel=${me.isHost ? setSel : null}
        extra=${near.map((n) => html`<small class="viol">맞지 않는 조건: ${n.violated.join(', ')}</small>`)} />
    </div>
    ${me.isHost && html`<div class="actions"><button class="btn" disabled=${!sel} onClick=${() => act('hostPick', { candId: sel })}>이곳으로 정하기</button></div>`}`;
}

const SPECIAL = { relax: RelaxBody, tie: TieBody, nomatch: NomatchBody };

function Special({ view, act, frame }) {
  const Body = SPECIAL[view.cur.phase];
  return html`<${Frame} ...${frame}><div class="sheetlike"><${Body} view=${view} act=${act} /></div><//>`;
}

/* ---------- 05 파이터 모드 ---------- */

function BoardSheet({ board, onClose }) {
  return html`
    <${Sheet} onClose=${onClose}>
      <div class="sheet-h"><h2>모두의 조건</h2><button class="x" aria-label="닫기" onClick=${onClose}></button></div>
      <p class="sub">파이터 모드에서는 참여자들의 조건이 모두에게 보여요.</p>
      <div class="board">
        ${board.map((p) => html`
          <div class="who"><b>${p.name}${p.me ? ' (나)' : ''}</b><span>주장 강도 ${p.intensity} · 말투 ${p.style ? `“${p.style}”` : p.tone}</span></div>
          ${p.conds.length ? p.conds.map((c) => html`<div class="rw"><span>${c.label}</span><b>${c.level === 'must' ? '꼭 지켜요' : '양보 가능해요'}</b></div>`)
            : html`<p class="empty">따로 조건이 없어요.</p>`}`)}
      </div>
    <//>`;
}

function Fight({ view, act, frame, f, phase, done, onConclude }) {
  const [board, setBoard] = useState(false);
  const [hide, setHide] = useState(false);
  const last = f.msgs.length ? f.msgs[f.msgs.length - 1].id : 0;
  const ref = useStickBottom(`${last}:${f.priv.length}`);
  useEffect(() => { setHide(false); }, [phase]);

  // 나에게만 보이는 개입 답변을 대화 흐름 사이에 끼워 넣는다
  const items = [];
  const privAt = (after) => f.priv.filter((p) => p.after === after).forEach((p) => items.push({ priv: p }));
  privAt(0);
  for (const m of f.msgs) { items.push({ m }); privAt(m.id); }
  f.priv.filter((p) => p.after > last).forEach((p) => items.push({ priv: p }));

  const Body = done ? null : SPECIAL[phase];
  const overlay = board ? html`<${BoardSheet} board=${f.board} onClose=${() => setBoard(false)} />`
    : Body && !hide ? html`<${Sheet} onClose=${() => setHide(true)}><${Body} view=${view} act=${act} /><//>` : null;

  let footer;
  const error = !done && view.cur.error;
  if (done) footer = html`<button class="btn" onClick=${onConclude}>결론 보기</button>`;
  else if (error) footer = html`<${ErrorCard} error=${error} act=${act} />`;
  else if (phase === 'search') footer = html`<div class="status" style="margin:4px 0"><div class="spin"></div>${view.cur.search === 'verify' ? '실제 장소 정보로 각 조건을 검증하고 있어요.' : '조건에 맞는 실제 장소를 찾고 있어요.'}</div>`;
  else if (Body) footer = html`<button class="btn" onClick=${() => setHide(false)}>${phase === 'tie' ? '동률 정하기' : phase === 'relax' ? '조건 다시 확인하기' : '직접 정하기'}</button>`;
  else {
    footer = html`<${Composer} placeholder=${f.canIntervene ? '내 대리인에게 말하기' : '이번 단계의 개입을 모두 썼어요'} disabled=${!f.canIntervene}
      onSend=${(text) => act('intervene', { text })}
      hint=${html`<div class="left"><span>조건을 풀어 주거나 주장 강도 · 말투를 바꿀 수 있어요</span><b>남은 개입 ${f.canIntervene ? 1 : 0}번</b></div>`} />`;
  }

  return html`
    <${Frame} ...${frame} tight bodyRef=${ref} overlay=${overlay} footer=${footer}
      right=${html`<button class="link" onClick=${() => setBoard(true)}>모두의 조건</button>`}
      bar=${html`<div class="pool" aria-label="후보 현황">${f.cands.map((c) => html`<span class=${c.alive ? '' : 'out'}>${c.name}</span>`)}</div>`}>
      <div class="fight" aria-live="polite">
        ${!f.msgs.length && html`<div class="status" style="margin:0;align-self:center"><div class="spin"></div>대리인 Agent들이 모이고 있어요.</div>`}
        ${f.cands.length === 0 && html`<p class="note" style="align-self:center;margin:0">후보가 정해지면 여기에서 싸움이 시작돼요.</p>`}
        ${items.map((it) => {
          if (it.priv) {
            return html`<div class="priv" key=${`p${it.priv.after}:${it.priv.mine}`}><div class="cap"><span class="lock" style="margin:0">나에게만 보여요</span></div><div class="q">나: ${it.priv.mine}</div><div class="a">내 대리인: ${it.priv.reply}</div></div>`;
          }
          const m = it.m;
          if (m.who === 'coord' && m.kind === 'judge') return html`<${JudgeExplanation} key=${`m${m.id}`} explanation=${m.explanation || { summary: m.text }} chat=${true} />`;
          if (m.who === 'coord') return html`<div class=${`sys ${m.kind}`} key=${`m${m.id}`}>${m.kind === 'coord' ? '조율 Agent · ' : ''}${m.text}</div>`;
          return html`
            <div class=${`fmsg${m.mine ? ' me' : ''}`} key=${`m${m.id}`}>
              <span class="av">${m.name.slice(0, 1)}</span>
              <div><div class="who">${m.mine ? '내 대리인' : `${m.name}의 대리인`}</div><div class="bub">${m.text}</div></div>
            </div>`;
        })}
        ${phase === 'fight' && !error && f.msgs.length > 0 && html`<div class="sys thinking" key="thinking">${f.judging ? 'AI 판사가 근거와 주장을 검토하고 있어요' : '대리인들이 다음 말을 고르고 있어요'} <span class="dots">•••</span></div>`}
      </div>
    <//>`;
}

/* ---------- 마지막 화면: 여행 계획 요약 ---------- */

function PlanBlocks({ results }) {
  return STAGES.map(([k, label], i) => {
    const r = results[k];
    if (!r) return null;
    return html`
      <section class="plan">
        <div class="k"><i>${i + 1}</i>${label}${r.rankOnly || r.recommendations?.length ? ' · 추천 순위' : ''}</div>
        ${r.recommendations?.length
          ? html`<ol>${r.recommendations.map((x, index) => html`<li key=${x.cand.id}><span class="no">${index + 1}</span><span>${x.cand.name}</span></li>`)}</ol>`
          : r.rankOnly
          ? html`<ol>${r.ranking.map((x) => html`<li><span class="no">${x.rank}</span><span>${x.cand.name}</span><small>${x.total}명 중 ${x.picks}명 선택</small></li>`)}</ol>`
          : html`<div class="nm">${r.cand.name}</div><div class="sb">${r.cand.sub}</div>`}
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
        ? html`<p class="sub">${s.people}명이 ${s.mode === 'fighter' ? '파이터 모드' : '일반 모드'}로 정했어요.</p><div style="margin-top:20px"><${PlanBlocks} results=${s.results} /></div>`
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
        if (alive) handle = setTimeout(refresh, document.hidden ? 4500 : 1400);
      }
    };
    const wake = () => { if (!document.hidden) refresh(); };
    refresh();
    document.addEventListener('visibilitychange', wake);
    window.addEventListener('online', refresh);
    return () => { alive = false; clearTimeout(handle); document.removeEventListener('visibilitychange', wake); window.removeEventListener('online', refresh); };
  }, [sess.token]);

  const act = async (type, body = {}) => {
    try {
      const r = await api('POST', `/api/rooms/${ROOM_ID}/act`, { type, ...body }, sess.token);
      show(r.view);
      return r;
    } catch (e) { toast(e.message); return false; }
  };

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
  const fighter = room.mode === 'fighter';
  const frame = {
    title: room.title,
    steps: html`<${Steps} view=${view} />`,
    right: room.mode ? html`<span class=${`tag${fighter ? '' : ' soft'}`}>${fighter ? '파이터 모드' : '일반 모드'}</span>` : null,
    notice: room.mode && !me.modeAck ? html`<${ModeNotice} view=${view} act=${act} />` : null,
  };

  let screen;
  if (view.pending && view.lastFight && !ui[`seen:${view.pending}`]) {
    // 싸움이 막 끝났다: 마지막 발언까지 본 뒤 직접 결론 화면으로 넘어간다
    const fightFrame = { ...frame, right: html`<span class="tag">파이터 모드</span>` };
    screen = html`<${Fight} key=${view.pending} view=${view} act=${act} frame=${fightFrame} f=${view.lastFight} phase="done" done=${true}
      onConclude=${() => setUi({ ...ui, [`seen:${view.pending}`]: true })} />`;
  } else if (view.pending) {
    screen = html`<${Result} key=${view.pending} view=${view} act=${act} frame=${frame} />`;
  } else if (view.finished) {
    screen = html`<${Summary} view=${view} frame=${frame} toast=${toast} />`;
  } else if (!cur.my.submitted) {
    screen = html`<${InputFlow} key=${cur.key} view=${view} act=${act} frame=${frame} />`;
  } else if (fighter && cur.phase === 'collect' && (!me.persona.set || ui.persona)) {
    screen = html`<${Persona} view=${view} act=${act} frame=${frame} onClose=${me.persona.set ? () => setUi({ ...ui, persona: false }) : null} />`;
  } else if (cur.phase === 'collect') {
    screen = html`<${Waiting} view=${view} act=${act} frame=${frame} toast=${toast} onPersona=${() => setUi({ ...ui, persona: true })} />`;
  } else if (cur.fight) {
    screen = html`<${Fight} key=${cur.key} view=${view} act=${act} frame=${frame} f=${cur.fight} phase=${cur.phase} />`;
  } else if (cur.coord && (cur.phase === 'coord' || cur.phase === 'search')) {
    screen = html`<${Coord} view=${view} act=${act} frame=${frame} />`;
  } else if (cur.phase === 'pick') {
    screen = html`<${Pick} view=${view} act=${act} frame=${frame} />`;
  } else if (SPECIAL[cur.phase]) {
    screen = html`<${Special} view=${view} act=${act} frame=${frame} />`;
  } else {
    screen = html`<${Frame} ...${frame}><div class="center"><div class="spin"></div></div><//>`;
  }
  return html`${screen}${Toast}`;
}

function App() {
  if (SHARE_ID) return html`<${Share} />`;
  if (ROOM_ID) return html`<${Room} />`;
  return html`<${Create} />`;
}

render(html`<${App} />`, document.getElementById('app'));
