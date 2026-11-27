// 여행 의견 조율 Agent — HTTP 서버
// 실행: npm start  →  http://localhost:3000

import { ROOT } from './env.js';
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRoom, getRoom, join, partByToken, subscribe, act, viewFor, setupStatus, AppError } from './rooms.js';
import { publicView, summaryView } from './view.js';

const PORT = Number(process.env.PORT || 3000);
const PUBLIC = path.join(ROOT, 'public');
const STATIC = {
  '/app.js': [path.join(PUBLIC, 'app.js'), 'text/javascript; charset=utf-8'],
  '/styles.css': [path.join(PUBLIC, 'styles.css'), 'text/css; charset=utf-8'],
  '/vendor/htm-preact.js': [path.join(ROOT, 'node_modules/htm/preact/standalone.module.js'), 'text/javascript; charset=utf-8'],
};
const INDEX = path.join(PUBLIC, 'index.html');

const json = (res, status, data) => {
  res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  res.end(JSON.stringify(data));
};

function readBody(req) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (c) => {
      size += c.length;
      if (size > 20000) { reject(new AppError('too_large', '요청이 너무 커요.')); req.destroy(); return; }
      chunks.push(c);
    });
    req.on('end', () => {
      try { resolve(chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {}); } catch { reject(new AppError('bad_json', '요청 형식이 올바르지 않아요.')); }
    });
    req.on('error', reject);
  });
}

function serveFile(res, file, type) {
  fs.readFile(file, (err, buf) => {
    if (err) { res.writeHead(404); res.end('not found'); return; }
    res.writeHead(200, { 'content-type': type, 'cache-control': 'no-cache' });
    res.end(buf);
  });
}

function auth(room, req, url) {
  const p = partByToken(room, req.headers['x-token'] || url.searchParams.get('token'));
  if (!p) throw new AppError('auth', '다시 입장해 주세요.');
  return p;
}

async function api(req, res, url) {
  const seg = url.pathname.split('/').filter(Boolean); // api, rooms, :id, :verb
  if (seg[1] === 'status' && req.method === 'GET') return json(res, 200, setupStatus());
  if (seg[1] !== 'rooms') throw new AppError('not_found', '없는 주소예요.');

  if (seg.length === 2 && req.method === 'POST') {
    const room = createRoom(await readBody(req));
    return json(res, 200, { id: room.id, hostKey: room.hostKey });
  }

  const room = getRoom(seg[2]);
  if (!room) throw new AppError('no_room', '방을 찾을 수 없어요. 서버를 다시 시작하면 방이 사라져요.');
  const verb = seg[3];

  if (!verb && req.method === 'GET') return json(res, 200, publicView(room));
  if (verb === 'summary' && req.method === 'GET') return json(res, 200, summaryView(room));
  if (verb === 'join' && req.method === 'POST') {
    const p = join(room, await readBody(req));
    return json(res, 200, { token: p.token });
  }
  if (verb === 'state' && req.method === 'GET') {
    return json(res, 200, viewFor(room, auth(room, req, url).id));
  }
  if (verb === 'act' && req.method === 'POST') {
    const p = auth(room, req, url);
    const body = await readBody(req);
    const data = await act(room, p, body.type, body);
    return json(res, 200, { ok: true, data: data ?? null, view: viewFor(room, p.id) });
  }
  if (verb === 'events' && req.method === 'GET') {
    const p = auth(room, req, url);
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-store', connection: 'keep-alive', 'x-accel-buffering': 'no' });
    const send = (view) => res.write(`data: ${JSON.stringify(view)}\n\n`);
    send(viewFor(room, p.id));
    const off = subscribe(room, p.id, send);
    const ping = setInterval(() => res.write(': ping\n\n'), 25000);
    req.on('close', () => { off(); clearInterval(ping); });
    return undefined;
  }
  throw new AppError('not_found', '없는 주소예요.');
}

const STATUS = { auth: 401, no_room: 404, not_found: 404, wrong_password: 403, closed: 403, host_only: 403, ai: 502, places: 502, setup: 503 };

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  try {
    if (url.pathname.startsWith('/api/')) { await api(req, res, url); return; }
    if (req.method !== 'GET') { res.writeHead(405); res.end(); return; }
    const s = STATIC[url.pathname];
    if (s) { serveFile(res, s[0], s[1]); return; }
    if (url.pathname === '/' || /^\/(r|s)\/[A-Za-z0-9]+$/.test(url.pathname)) { serveFile(res, INDEX, 'text/html; charset=utf-8'); return; }
    res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' });
    res.end('not found');
  } catch (e) {
    if (e instanceof AppError) { json(res, STATUS[e.code] || 400, { error: e.code, message: e.message }); return; }
    console.error(e);
    if (!res.headersSent) json(res, 500, { error: 'server', message: '서버에서 문제가 생겼어요.' });
  }
});

server.listen(PORT, () => {
  const lan = Object.values(os.networkInterfaces()).flat().filter((i) => i && i.family === 'IPv4' && !i.internal).map((i) => i.address);
  console.log('여행 의견 조율 Agent');
  console.log(`  내 컴퓨터:    http://localhost:${PORT}`);
  for (const ip of lan) console.log(`  같은 와이파이: http://${ip}:${PORT}`);
  const su = setupStatus();
  console.log(`  AI:           ${su.aiText}`);
  console.log(`  장소 데이터:  ${su.placesText}`);
  console.log(`  숙박 요금:    ${su.hotelsText}`);
  if (!su.ready) console.log('  ※ 키가 없으면 방을 만들 수 없어요. .env.example을 참고해 .env를 채운 뒤 다시 시작해 주세요.');
});
