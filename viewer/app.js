'use strict';
/* AI Shooter Fight — 관전 뷰어 (신의 시점)
 * 서버 → SSE 이벤트: init(맵/참가자) · frame(실시간 상태) · items · crates · series(누적 전적)
 */
const $ = (s) => document.querySelector(s);
const TAU = Math.PI * 2;
const canvas = $('#view');
const ctx = canvas.getContext('2d');
const mini = $('#minimap');
const mctx = mini.getContext('2d');

const KIND = ['wall', 'rock', 'tree', 'bush', 'crate'];
const S = {
  init: null, frame: null, items: [], crates: new Map(), series: null,
  meta: new Map(), obstacles: [], bushes: [], crateObs: [],
  cam: { x: 160, y: 160, scale: 3 }, needFit: true,
  selected: -1, follow: false,
  opts: { vision: false, pov: false, names: true, intents: false, itemLabels: true },
  fx: [], feedSeen: new Set(), feedEls: [], deaths: new Map(),
  lastBoard: 0, lastDetail: 0, lastMini: 0, gameNo: -1, drag: null, lastSeriesHtml: '',
};

// ------------------------------------------------------------------ 유틸
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function fmtTime(t) {
  t = Math.max(0, t || 0);
  const m = Math.floor(t / 60), s = Math.floor(t % 60);
  return String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
}
function post(cmd) {
  return fetch('/api/control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(cmd) })
    .catch(() => {});
}
function meta(id) { return S.meta.get(id) || { name: '#' + id, color: '#999', label: '?', agent: '?' }; }
function weaponName(k) { return (S.init && S.init.weapons[k]) ? S.init.weapons[k].name : k; }
function weaponColor(k) { return (S.init && S.init.weapons[k]) ? S.init.weapons[k].color : '#fff'; }
function hpClass(hp) { return hp > 60 ? '' : hp > 30 ? 'mid' : 'low'; }
function playerRow(id) {
  const f = S.frame;
  if (!f) return null;
  for (const p of f.p) if (p[0] === id) return p;
  return null;
}

// ------------------------------------------------------------------ 카메라
function resize() {
  const dpr = window.devicePixelRatio || 1;
  const r = canvas.getBoundingClientRect();
  canvas.width = Math.max(1, Math.round(r.width * dpr));
  canvas.height = Math.max(1, Math.round(r.height * dpr));
  const mdpr = dpr;
  mini.width = 180 * mdpr; mini.height = 180 * mdpr;
}
window.addEventListener('resize', () => { resize(); });
function viewSize() { const r = canvas.getBoundingClientRect(); return [r.width, r.height]; }
function fitMap() {
  if (!S.init) return;
  const [w, h] = viewSize();
  S.cam.scale = Math.min(w, h) / S.init.size * 0.94;
  S.cam.x = S.init.size / 2; S.cam.y = S.init.size / 2;
}
function toWorld(sx, sy) {
  const [w, h] = viewSize();
  return [(sx - w / 2) / S.cam.scale + S.cam.x, (sy - h / 2) / S.cam.scale + S.cam.y];
}
function toScreen(x, y) {
  const [w, h] = viewSize();
  return [(x - S.cam.x) * S.cam.scale + w / 2, (y - S.cam.y) * S.cam.scale + h / 2];
}
function worldTransform() {
  const dpr = window.devicePixelRatio || 1;
  const [w, h] = viewSize();
  const s = S.cam.scale * dpr;
  ctx.setTransform(s, 0, 0, s, (w / 2 - S.cam.x * S.cam.scale) * dpr, (h / 2 - S.cam.y * S.cam.scale) * dpr);
}
function screenTransform() {
  const dpr = window.devicePixelRatio || 1;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

// ------------------------------------------------------------------ 입력
canvas.addEventListener('wheel', (e) => {
  e.preventDefault();
  const r = canvas.getBoundingClientRect();
  const sx = e.clientX - r.left, sy = e.clientY - r.top;
  const [wx, wy] = toWorld(sx, sy);
  const k = Math.exp(-e.deltaY * 0.0015);
  S.cam.scale = Math.min(60, Math.max(0.5, S.cam.scale * k));
  if (!S.follow) {
    const [w, h] = viewSize();
    S.cam.x = wx - (sx - w / 2) / S.cam.scale;
    S.cam.y = wy - (sy - h / 2) / S.cam.scale;
  }
}, { passive: false });
canvas.addEventListener('mousedown', (e) => {
  S.drag = { x: e.clientX, y: e.clientY, cx: S.cam.x, cy: S.cam.y, moved: false };
});
window.addEventListener('mousemove', (e) => {
  const d = S.drag;
  if (!d) return;
  const dx = e.clientX - d.x, dy = e.clientY - d.y;
  if (!d.moved && Math.hypot(dx, dy) > 4) { d.moved = true; canvas.classList.add('dragging'); S.follow = false; }
  if (d.moved) { S.cam.x = d.cx - dx / S.cam.scale; S.cam.y = d.cy - dy / S.cam.scale; }
});
window.addEventListener('mouseup', (e) => {
  const d = S.drag;
  S.drag = null;
  canvas.classList.remove('dragging');
  if (!d || d.moved || e.target !== canvas) return;
  const r = canvas.getBoundingClientRect();
  const [wx, wy] = toWorld(e.clientX - r.left, e.clientY - r.top);
  const id = pickPlayer(wx, wy);
  select(id, false);
});
canvas.addEventListener('dblclick', (e) => {
  const r = canvas.getBoundingClientRect();
  const [wx, wy] = toWorld(e.clientX - r.left, e.clientY - r.top);
  const id = pickPlayer(wx, wy);
  if (id >= 0) select(id, true);
});
function pickPlayer(wx, wy) {
  if (!S.frame) return -1;
  let best = -1, bd = Math.max(2.2, 14 / S.cam.scale);
  for (const p of S.frame.p) {
    const pos = p[6] ? [p[1], p[2]] : (S.deaths.get(p[0]) || null);
    if (!pos) continue;
    const d = Math.hypot(pos[0] - wx, pos[1] - wy);
    if (d < bd) { bd = d; best = p[0]; }
  }
  return best;
}
function select(id, follow) {
  S.selected = id;
  S.follow = id >= 0 && follow;
  S.lastBoard = 0; S.lastDetail = 0;
}
mini.addEventListener('click', (e) => {
  if (!S.init) return;
  const r = mini.getBoundingClientRect();
  const k = S.init.size / r.width;
  S.cam.x = (e.clientX - r.left) * k; S.cam.y = (e.clientY - r.top) * k;
  S.follow = false;
});
window.addEventListener('keydown', (e) => {
  if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA')) return;
  const k = e.key;
  if (k === ' ') { e.preventDefault(); post({ cmd: 'toggle' }); }
  else if (k === '.') post({ cmd: 'step', n: 3 });
  else if (k >= '1' && k <= '6') post({ cmd: 'speed', value: [0.5, 1, 2, 4, 8, 0][+k - 1] });
  else if (k === 'f' || k === 'F') { if (S.selected >= 0) S.follow = !S.follow; }
  else if (k === 'v' || k === 'V') setOpt('vision', !S.opts.vision);
  else if (k === 'p' || k === 'P') setOpt('pov', !S.opts.pov);
  else if (k === 'i' || k === 'I') setOpt('intents', !S.opts.intents);
  else if (k === 'n' || k === 'N') post({ cmd: 'restart' });
  else if (k === 'Escape') { select(-1, false); }
  else if (k === '0') fitMap();
});
function setOpt(name, v) {
  S.opts[name] = v;
  const el = document.querySelector(`#toggles input[data-opt="${name}"]`);
  if (el) el.checked = v;
}
document.querySelectorAll('#toggles input').forEach((el) => {
  el.addEventListener('change', () => { S.opts[el.dataset.opt] = el.checked; });
});
$('#btn-pause').addEventListener('click', () => post({ cmd: 'toggle' }));
$('#btn-step').addEventListener('click', () => post({ cmd: 'step', n: 3 }));
$('#btn-new').addEventListener('click', () => post({ cmd: 'restart' }));
document.querySelectorAll('#speed-seg button').forEach((b) => {
  b.addEventListener('click', () => post({ cmd: 'speed', value: parseFloat(b.dataset.speed) }));
});
$('#board').addEventListener('click', (e) => {
  const tr = e.target.closest('tr[data-id]');
  if (tr) select(parseInt(tr.dataset.id, 10), true);
});

// ------------------------------------------------------------------ 네트워크
function connect() {
  const es = new EventSource('/api/stream');
  es.addEventListener('init', (e) => onInit(JSON.parse(e.data)));
  es.addEventListener('frame', (e) => onFrame(JSON.parse(e.data)));
  es.addEventListener('items', (e) => { S.items = JSON.parse(e.data); });
  es.addEventListener('crates', (e) => { S.crates = new Map(JSON.parse(e.data)); });
  es.addEventListener('series', (e) => { S.series = JSON.parse(e.data); renderSeries(); });
  es.onopen = () => setBanner('');
  es.onerror = () => setBanner('서버 연결이 끊겼습니다. 재연결 중…');
}
function setBanner(text) {
  const b = $('#banner');
  if (!text) { b.hidden = true; return; }
  b.textContent = text; b.hidden = false;
}
function onInit(d) {
  const newGame = d.game !== S.gameNo;
  S.init = d;
  S.gameNo = d.game;
  S.meta = new Map(d.players.map((p) => [p.id, p]));
  S.obstacles = d.obstacles.map((o) => ({ id: o[0], kind: KIND[o[1]], circle: o[2] === 0, a: o[3], b: o[4], c: o[5], d: o[6] }));
  S.bushes = S.obstacles.filter((o) => o.kind === 'bush');
  S.crateObs = S.obstacles.filter((o) => o.kind === 'crate');
  S.crates = new Map(S.crateObs.map((o) => [o.id, 60]));
  if (newGame) {
    S.fx = []; S.feedSeen.clear(); S.deaths.clear(); S.items = []; S.dbg = {};
    $('#feed').innerHTML = '';
    if (S.selected >= d.players.length) select(-1, false);
  }
  if (S.needFit || newGame) { resize(); fitMap(); S.needFit = false; }
  $('#gameover').hidden = true;
  S.lastBoard = 0; S.lastDetail = 0;
}
function onFrame(f) {
  if (!S.init || f.game !== S.init.game) return;
  S.frame = f;
  if (f.dbg) S.dbg = f.dbg;
  const now = performance.now();
  for (const x of f.fx) S.fx.push({ k: x[0], x: x[1], y: x[2], a: x[3], w: x[4], t0: now });
  if (S.fx.length > 500) S.fx.splice(0, S.fx.length - 500);
  for (const p of f.p) if (!p[6] && !S.deaths.has(p[0])) S.deaths.set(p[0], [p[1], p[2]]);
  for (const k of f.feed) addFeed(k);
  updateTop(f);
  if (f.over && f.result) showGameOver(f); else $('#gameover').hidden = true;
  if (f.waiting && f.waiting.length) setBanner('응답 대기 중 (lockstep): ' + f.waiting.join(', '));
  else if (!$('#banner').textContent.startsWith('서버')) setBanner('');
}

// ------------------------------------------------------------------ 상단바/피드/게임오버
function updateTop(f) {
  $('#st-game').innerHTML = `게임 <b>#${f.game}</b>`;
  $('#st-time').textContent = fmtTime(f.t);
  $('#st-alive').innerHTML = `생존 <b>${f.alive}</b>/${f.total}`;
  const z = f.zone;
  const nPh = S.init.zonePhases;
  const ph = Math.min(z[6] + 1, nPh);
  const st = z[6] >= nPh ? '최종' : (z[7] ? `수축 중 ${Math.ceil(z[8])}s` : `수축까지 ${Math.ceil(z[8])}s`);
  $('#st-zone').innerHTML = `자기장 <b>${ph}/${nPh}</b> · ${st} · 밖 피해 <b>${z[9]}</b>/s`;
  $('#btn-pause').textContent = f.paused ? '▶' : '⏸';
  $('#btn-pause').classList.toggle('on', f.paused);
  document.querySelectorAll('#speed-seg button').forEach((b) => {
    b.classList.toggle('on', parseFloat(b.dataset.speed) === f.speed);
  });
}
function addFeed(k) {
  const key = k.t + ':' + k.victim;
  if (S.feedSeen.has(key)) return;
  S.feedSeen.add(key);
  const v = meta(k.victim);
  const el = document.createElement('div');
  el.className = 'kill';
  const vic = `<span style="color:${v.color}">${esc(v.name)}</span>`;
  if (k.killer >= 0) {
    const kl = meta(k.killer);
    el.innerHTML = `<span style="color:${kl.color}">${esc(kl.name)}</span><span class="w">${esc(weaponName(k.weapon))}</span>${vic}`;
  } else {
    el.innerHTML = `<span class="w">☠ 자기장</span>${vic}`;
  }
  const box = $('#feed');
  box.prepend(el);
  while (box.children.length > 7) box.lastChild.remove();
  setTimeout(() => { el.style.opacity = '0'; }, 9000);
  setTimeout(() => { el.remove(); }, 9700);
}
function showGameOver(f) {
  const r = f.result;
  const box = $('#gameover');
  const w = r.winner;
  const m = meta(w.id);
  const rows = r.ranking.slice(0, 6).map((x) => {
    const mm = meta(x.id);
    return `<tr><td>#${x.placement}</td><td><span class="dot" style="background:${mm.color}"></span>${esc(x.name)}<span class="tag">${esc(x.agent)}</span></td>
      <td class="num">${x.kills}킬</td><td class="num">${Math.round(x.damage_dealt)}딜</td></tr>`;
  }).join('');
  const next = f.nextIn >= 0 ? `다음 게임 ${Math.max(0, Math.ceil(f.nextIn))}초 후 · <a href="#" id="go-next">바로 시작</a>` : '자동 재시작 꺼짐 · <a href="#" id="go-next">새 판 시작</a>';
  const html = `<div class="crown">🏆</div><h2><span style="color:${m.color}">${esc(w.name)}</span> 우승</h2>
    <div class="dim">${esc(w.agent)} · ${w.kills}킬 · ${Math.round(w.damage_dealt)} 피해 · 게임시간 ${fmtTime(r.time)}</div>
    <table>${rows}</table><div class="next">${next}</div>`;
  if (box.dataset.html !== html) {
    box.innerHTML = html;
    box.dataset.html = html;
    const a = $('#go-next');
    if (a) a.addEventListener('click', (e) => { e.preventDefault(); post({ cmd: 'restart' }); });
  }
  box.hidden = false;
}

// ------------------------------------------------------------------ 지도 그리기
function draw() {
  requestAnimationFrame(draw);
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(canvas.getBoundingClientRect().width * dpr)) resize();
  screenTransform();
  ctx.fillStyle = '#0b0e11';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  if (!S.init || !S.frame) return;
  const f = S.frame;
  const size = S.init.size;
  const sc = S.cam.scale;
  const px = 1 / sc;   // 화면 1픽셀 = 월드 단위
  if (S.follow && S.selected >= 0) {
    const p = playerRow(S.selected);
    const pos = p && p[6] ? [p[1], p[2]] : S.deaths.get(S.selected);
    if (pos) { S.cam.x += (pos[0] - S.cam.x) * 0.15; S.cam.y += (pos[1] - S.cam.y) * 0.15; }
  }
  worldTransform();
  // 땅 + 격자
  ctx.fillStyle = '#1a261d';
  ctx.fillRect(0, 0, size, size);
  ctx.strokeStyle = 'rgba(255,255,255,0.035)';
  ctx.lineWidth = px;
  ctx.beginPath();
  for (let g = 0; g <= size; g += 20) { ctx.moveTo(g, 0); ctx.lineTo(g, size); ctx.moveTo(0, g); ctx.lineTo(size, g); }
  ctx.stroke();
  // 건물 바닥
  for (const b of S.init.buildings) {
    ctx.fillStyle = b[4] === 'bunker' ? '#2d2a24' : '#262b31';
    ctx.fillRect(b[0], b[1], b[2] - b[0], b[3] - b[1]);
  }
  drawItems(px);
  drawObstacles(px);
  drawDeaths(px);
  drawPlayers(f, px);
  drawBullets(f, px);
  // 덤불은 위에 반투명으로 (숨은 플레이어도 신의 시점에선 보임)
  ctx.fillStyle = 'rgba(64, 148, 72, 0.62)';
  ctx.strokeStyle = 'rgba(30, 80, 36, 0.9)';
  ctx.lineWidth = 2 * px;
  for (const o of S.bushes) { ctx.beginPath(); ctx.arc(o.a, o.b, o.c, 0, TAU); ctx.fill(); ctx.stroke(); }
  drawFx(px);
  drawZone(f, size, px);
  drawVision(f, size, px);
  screenTransform();
  drawLabels(f);
  const t = performance.now();
  if (t - S.lastBoard > 250) { S.lastBoard = t; renderBoard(); }
  if (t - S.lastDetail > 120) { S.lastDetail = t; renderDetail(); }
  if (t - S.lastMini > 100) { S.lastMini = t; drawMinimap(); }
}

function drawObstacles(px) {
  for (const o of S.obstacles) {
    if (o.kind === 'bush') continue;
    if (o.kind === 'wall') {
      ctx.fillStyle = '#8d939c';
      ctx.fillRect(o.a, o.b, o.c - o.a, o.d - o.b);
    } else if (o.kind === 'rock') {
      ctx.fillStyle = '#5f6670';
      ctx.strokeStyle = '#3c4148';
      ctx.lineWidth = 0.25;
      ctx.beginPath(); ctx.arc(o.a, o.b, o.c, 0, TAU); ctx.fill(); ctx.stroke();
      ctx.fillStyle = 'rgba(255,255,255,0.08)';
      ctx.beginPath(); ctx.arc(o.a - o.c * 0.25, o.b - o.c * 0.25, o.c * 0.45, 0, TAU); ctx.fill();
    } else if (o.kind === 'tree') {
      ctx.fillStyle = '#245c30';
      ctx.beginPath(); ctx.arc(o.a, o.b, o.c * 1.35, 0, TAU); ctx.fill();
      ctx.fillStyle = '#2f7a3d';
      ctx.beginPath(); ctx.arc(o.a, o.b, o.c, 0, TAU); ctx.fill();
      ctx.fillStyle = '#5a3d22';
      ctx.beginPath(); ctx.arc(o.a, o.b, o.c * 0.32, 0, TAU); ctx.fill();
    } else if (o.kind === 'crate') {
      const hp = S.crates.get(o.id);
      if (hp === undefined) continue;   // 부서짐
      const w = o.c - o.a, h = o.d - o.b;
      ctx.fillStyle = '#9a6a35';
      ctx.fillRect(o.a, o.b, w, h);
      ctx.strokeStyle = '#5b3c1a';
      ctx.lineWidth = 0.22;
      ctx.strokeRect(o.a + 0.11, o.b + 0.11, w - 0.22, h - 0.22);
      ctx.beginPath(); ctx.moveTo(o.a, o.b); ctx.lineTo(o.c, o.d); ctx.moveTo(o.c, o.b); ctx.lineTo(o.a, o.d); ctx.stroke();
      if (hp < 60) {
        ctx.fillStyle = 'rgba(0,0,0,0.5)';
        ctx.fillRect(o.a, o.d + 0.25, w, 0.35);
        ctx.fillStyle = '#e0b070';
        ctx.fillRect(o.a, o.d + 0.25, w * hp / 60, 0.35);
      }
    }
  }
}

function drawItems(px) {
  const it = S.init.items;
  for (const [, type, x, y] of S.items) {
    const spec = it[type];
    if (!spec) continue;
    const r = spec.cat === 'gun' ? 0.75 : 0.55;
    ctx.fillStyle = 'rgba(0,0,0,0.45)';
    ctx.beginPath(); ctx.arc(x, y, r + 0.18, 0, TAU); ctx.fill();
    ctx.fillStyle = spec.color;
    if (spec.cat === 'gun') {
      ctx.beginPath(); ctx.arc(x, y, r, 0, TAU); ctx.fill();
      ctx.fillStyle = '#111'; ctx.fillRect(x - 0.45, y - 0.12, 0.9, 0.24);
    } else if (spec.cat === 'vest' || spec.cat === 'helmet' || spec.cat === 'pack') {
      ctx.fillRect(x - r, y - r, r * 2, r * 2);
    } else if (spec.cat === 'scope') {
      ctx.beginPath(); ctx.arc(x, y, r, 0, TAU); ctx.fill();
      ctx.strokeStyle = '#1b1030'; ctx.lineWidth = 0.15;
      ctx.beginPath(); ctx.arc(x, y, r * 0.5, 0, TAU); ctx.stroke();
    } else {
      ctx.beginPath(); ctx.arc(x, y, r, 0, TAU); ctx.fill();
    }
  }
}

function drawDeaths(px) {
  ctx.lineWidth = 0.3;
  for (const [id, pos] of S.deaths) {
    const m = meta(id);
    ctx.strokeStyle = m.color;
    ctx.globalAlpha = 0.55;
    const s = 0.7;
    ctx.beginPath();
    ctx.moveTo(pos[0] - s, pos[1] - s); ctx.lineTo(pos[0] + s, pos[1] + s);
    ctx.moveTo(pos[0] + s, pos[1] - s); ctx.lineTo(pos[0] - s, pos[1] + s);
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
}

function activeWeaponKey(id, active) {
  const inv = S.frame && S.frame.inv[String(id)];
  if (active === 2 || !inv || !inv.w[active]) return 'fists';
  return inv.w[active][0];
}
function povHidden(id) {
  if (!S.opts.pov || S.selected < 0 || id === S.selected) return false;
  const sel = playerRow(S.selected);
  if (!sel || !sel[6]) return false;
  const seen = S.frame.sees[String(S.selected)] || [];
  return seen.indexOf(id) < 0;
}

function drawPlayers(f, px) {
  for (const p of f.p) {
    const [id, x, y, a, hp, boost, alive, active, flags] = p;
    if (!alive) continue;
    const m = meta(id);
    const inv = f.inv[String(id)];
    ctx.globalAlpha = povHidden(id) ? 0.16 : 1;
    const wk = activeWeaponKey(id, active);
    const len = wk === 'fists' ? 1.35 : wk === 'sniper' ? 2.7 : wk === 'lmg' ? 2.4 : wk === 'pistol' ? 1.7 : 2.1;
    ctx.strokeStyle = wk === 'fists' ? '#d9c9a3' : '#20242a';
    ctx.lineWidth = wk === 'fists' ? 0.42 : 0.5;
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.moveTo(x + Math.cos(a) * 0.5, y + Math.sin(a) * 0.5);
    ctx.lineTo(x + Math.cos(a) * len, y + Math.sin(a) * len);
    ctx.stroke();
    if (wk !== 'fists') {
      ctx.strokeStyle = weaponColor(wk);
      ctx.lineWidth = 0.22;
      ctx.beginPath();
      ctx.moveTo(x + Math.cos(a) * 0.9, y + Math.sin(a) * 0.9);
      ctx.lineTo(x + Math.cos(a) * len, y + Math.sin(a) * len);
      ctx.stroke();
    }
    ctx.lineCap = 'butt';
    if (id === S.selected) {
      ctx.strokeStyle = '#ffffff';
      ctx.lineWidth = Math.max(0.15, 2 * px);
      ctx.beginPath(); ctx.arc(x, y, 1.75, 0, TAU); ctx.stroke();
    }
    ctx.fillStyle = m.color;
    ctx.beginPath(); ctx.arc(x, y, 1, 0, TAU); ctx.fill();
    ctx.lineWidth = 0.2;
    ctx.strokeStyle = (flags & 32) ? '#ff3355' : (flags & 16) ? '#ffb020' : 'rgba(0,0,0,0.7)';
    ctx.stroke();
    if (flags & 8) {     // 덤불 속
      ctx.setLineDash([0.4, 0.3]); ctx.strokeStyle = '#b6ffb0'; ctx.lineWidth = 0.15;
      ctx.beginPath(); ctx.arc(x, y, 1.3, 0, TAU); ctx.stroke(); ctx.setLineDash([]);
    }
    if (inv && inv.us) {  // 치료/부스트 진행
      ctx.strokeStyle = (inv.us[0] === 'soda' || inv.us[0] === 'pills') ? '#4dd0e1' : '#6fdc8c';
      ctx.lineWidth = 0.3;
      ctx.beginPath(); ctx.arc(x, y, 1.45, -Math.PI / 2, -Math.PI / 2 + TAU * inv.us[1]); ctx.stroke();
    } else if (inv && inv.rl >= 0) {  // 재장전 진행
      ctx.strokeStyle = '#ffffff';
      ctx.lineWidth = 0.22;
      ctx.beginPath(); ctx.arc(x, y, 1.45, -Math.PI / 2, -Math.PI / 2 + TAU * inv.rl); ctx.stroke();
    }
    if (flags & 1 && wk !== 'fists') {   // 사격 섬광
      ctx.fillStyle = 'rgba(255,230,140,0.85)';
      ctx.beginPath(); ctx.arc(x + Math.cos(a) * (len + 0.3), y + Math.sin(a) * (len + 0.3), 0.45, 0, TAU); ctx.fill();
    }
  }
  ctx.globalAlpha = 1;
}

function drawBullets(f, px) {
  ctx.lineCap = 'round';
  const keys = S.init.weaponKeys;
  for (const b of f.b) {
    const [x, y, vx, vy, wi] = b;
    const c = weaponColor(keys[wi]);
    ctx.strokeStyle = c;
    ctx.lineWidth = Math.max(0.18, 1.2 * px);
    const k = 0.03;
    ctx.beginPath(); ctx.moveTo(x - vx * k, y - vy * k); ctx.lineTo(x, y); ctx.stroke();
  }
  ctx.lineCap = 'butt';
}

function drawFx(px) {
  const now = performance.now();
  const keep = [];
  for (const e of S.fx) {
    const age = now - e.t0;
    let dur = 0;
    if (e.k === 'shot') dur = 90;
    else if (e.k === 'hit') dur = 260;
    else if (e.k === 'death') dur = 900;
    else if (e.k === 'crate') dur = 600;
    else if (e.k === 'spark') dur = 160;
    else if (e.k === 'melee') dur = 160;
    if (age > dur) continue;
    keep.push(e);
    const t = age / dur;
    if (e.k === 'hit') {
      ctx.fillStyle = e.a > 0.5 ? `rgba(255,240,120,${1 - t})` : `rgba(255,70,80,${0.9 * (1 - t)})`;
      ctx.beginPath(); ctx.arc(e.x, e.y, 0.8 + t * 1.2, 0, TAU); ctx.fill();
    } else if (e.k === 'death') {
      ctx.strokeStyle = `rgba(255,255,255,${0.9 * (1 - t)})`;
      ctx.lineWidth = 0.3;
      ctx.beginPath(); ctx.arc(e.x, e.y, 1 + t * 5, 0, TAU); ctx.stroke();
    } else if (e.k === 'crate') {
      ctx.fillStyle = `rgba(200,140,70,${0.8 * (1 - t)})`;
      for (let i = 0; i < 6; i++) {
        const an = i * 1.05 + e.x;
        ctx.fillRect(e.x + Math.cos(an) * t * 3, e.y + Math.sin(an) * t * 3, 0.5, 0.5);
      }
    } else if (e.k === 'spark') {
      ctx.fillStyle = `rgba(255,255,220,${1 - t})`;
      ctx.beginPath(); ctx.arc(e.x, e.y, 0.35, 0, TAU); ctx.fill();
    } else if (e.k === 'melee') {
      ctx.strokeStyle = `rgba(255,255,255,${0.8 * (1 - t)})`;
      ctx.lineWidth = 0.25;
      ctx.beginPath(); ctx.arc(e.x, e.y, 2.2, e.a - 0.8, e.a + 0.8); ctx.stroke();
    }
  }
  S.fx = keep;
}

function drawZone(f, size, px) {
  const z = f.zone;
  ctx.beginPath();
  ctx.rect(-200, -200, size + 400, size + 400);
  ctx.arc(z[0], z[1], Math.max(0.01, z[2]), 0, TAU, true);
  ctx.fillStyle = 'rgba(200, 30, 70, 0.22)';
  ctx.fill('evenodd');
  ctx.strokeStyle = '#ff4d6d';
  ctx.lineWidth = 2.5 * px;
  ctx.beginPath(); ctx.arc(z[0], z[1], Math.max(0.01, z[2]), 0, TAU); ctx.stroke();
  if (z[6] < S.init.zonePhases) {
    ctx.setLineDash([8 * px, 6 * px]);
    ctx.strokeStyle = 'rgba(255,255,255,0.75)';
    ctx.lineWidth = 1.5 * px;
    ctx.beginPath(); ctx.arc(z[3], z[4], Math.max(0.01, z[5]), 0, TAU); ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.strokeStyle = 'rgba(255,255,255,0.25)';
  ctx.lineWidth = px;
  ctx.strokeRect(0, 0, size, size);
}

function drawVision(f, size, px) {
  if (S.opts.vision) {
    for (const p of f.p) {
      if (!p[6]) continue;
      ctx.strokeStyle = meta(p[0]).color;
      ctx.globalAlpha = p[0] === S.selected ? 0.9 : 0.28;
      ctx.lineWidth = (p[0] === S.selected ? 2 : 1) * px;
      ctx.beginPath(); ctx.arc(p[1], p[2], p[9], 0, TAU); ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }
  if (S.opts.pov && S.selected >= 0) {
    const p = playerRow(S.selected);
    if (p && p[6]) {
      ctx.beginPath();
      ctx.rect(-200, -200, size + 400, size + 400);
      ctx.arc(p[1], p[2], p[9], 0, TAU, true);
      ctx.fillStyle = 'rgba(0,0,0,0.58)';
      ctx.fill('evenodd');
      ctx.strokeStyle = 'rgba(255,255,255,0.6)';
      ctx.lineWidth = 1.5 * px;
      ctx.beginPath(); ctx.arc(p[1], p[2], p[9], 0, TAU); ctx.stroke();
    }
  }
}

function drawLabels(f) {
  const sc = S.cam.scale;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  if (S.opts.itemLabels && sc >= 7) {
    ctx.font = '600 10px ui-monospace, Menlo, monospace';
    for (const [, type, x, y, qty] of S.items) {
      const spec = S.init.items[type];
      if (!spec) continue;
      const [sx, sy] = toScreen(x, y);
      if (sx < -20 || sy < -20 || sx > canvas.width || sy > canvas.height) continue;
      const txt = spec.short + (spec.cat === 'ammo' || (type === 'bandage' && qty > 1) ? '×' + qty : '');
      ctx.fillStyle = 'rgba(0,0,0,0.6)';
      ctx.fillText(txt, sx + 1, sy + sc * 1.25 + 1);
      ctx.fillStyle = spec.color;
      ctx.fillText(txt, sx, sy + sc * 1.25);
    }
  }
  for (const p of f.p) {
    const [id, x, y, , hp, boost, alive] = p;
    if (!alive) continue;
    const m = meta(id);
    const [sx, sy] = toScreen(x, y);
    const hidden = povHidden(id);
    ctx.globalAlpha = hidden ? 0.25 : 1;
    if (sc >= 5) {
      ctx.font = `700 ${Math.min(13, Math.max(8, sc * 0.9))}px -apple-system, sans-serif`;
      ctx.fillStyle = 'rgba(0,0,0,0.75)';
      ctx.fillText(m.label, sx, sy + 0.5);
    }
    const top = sy - Math.max(9, sc * 1.6);
    const bw = 26;
    ctx.fillStyle = 'rgba(0,0,0,0.6)';
    ctx.fillRect(sx - bw / 2 - 1, top - 1, bw + 2, 5);
    ctx.fillStyle = hp > 60 ? '#6fdc8c' : hp > 30 ? '#ffb020' : '#ff5d6c';
    ctx.fillRect(sx - bw / 2, top, bw * Math.max(0, hp) / 100, 3);
    if (boost > 0) { ctx.fillStyle = '#58a6ff'; ctx.fillRect(sx - bw / 2, top + 3, bw * boost / 100, 1); }
    if (S.opts.names || id === S.selected) {
      ctx.font = '600 11px -apple-system, "Apple SD Gothic Neo", sans-serif';
      ctx.fillStyle = 'rgba(0,0,0,0.7)';
      ctx.fillText(m.name, sx + 1, top - 7);
      ctx.fillStyle = id === S.selected ? '#ffffff' : m.color;
      ctx.fillText(m.name, sx, top - 8);
    }
    if (S.opts.intents || id === S.selected) {
      const inv = f.inv[String(id)];
      if (inv && inv.in) {
        ctx.font = '11px -apple-system, "Apple SD Gothic Neo", sans-serif';
        const txt = inv.in.length > 42 ? inv.in.slice(0, 41) + '…' : inv.in;
        const w = ctx.measureText(txt).width + 8;
        const by = sy + Math.max(10, sc * 1.6) + 6;
        ctx.fillStyle = 'rgba(10,14,18,0.78)';
        ctx.fillRect(sx - w / 2, by - 7, w, 14);
        ctx.fillStyle = '#bfe9e2';
        ctx.fillText(txt, sx, by);
      }
    }
  }
  ctx.globalAlpha = 1;
}

function drawMinimap() {
  if (!S.init || !S.frame) return;
  const dpr = window.devicePixelRatio || 1;
  const W = mini.width;
  const k = W / S.init.size;
  mctx.setTransform(1, 0, 0, 1, 0, 0);
  mctx.clearRect(0, 0, W, W);
  mctx.fillStyle = '#16211a';
  mctx.fillRect(0, 0, W, W);
  mctx.setTransform(k, 0, 0, k, 0, 0);
  for (const b of S.init.buildings) {
    mctx.fillStyle = b[4] === 'bunker' ? '#9b7a45' : '#59606b';
    mctx.fillRect(b[0], b[1], b[2] - b[0], b[3] - b[1]);
  }
  const z = S.frame.zone;
  mctx.lineWidth = 1.5 / k;
  mctx.strokeStyle = '#ff4d6d';
  mctx.beginPath(); mctx.arc(z[0], z[1], Math.max(0.01, z[2]), 0, TAU); mctx.stroke();
  mctx.strokeStyle = 'rgba(255,255,255,0.7)';
  mctx.beginPath(); mctx.arc(z[3], z[4], Math.max(0.01, z[5]), 0, TAU); mctx.stroke();
  for (const p of S.frame.p) {
    if (!p[6]) continue;
    mctx.fillStyle = meta(p[0]).color;
    mctx.beginPath(); mctx.arc(p[1], p[2], (p[0] === S.selected ? 3.2 : 2.2) / k * dpr, 0, TAU); mctx.fill();
  }
  const [w, h] = viewSize();
  mctx.strokeStyle = 'rgba(255,255,255,0.8)';
  mctx.lineWidth = 1 / k;
  mctx.strokeRect(S.cam.x - w / 2 / S.cam.scale, S.cam.y - h / 2 / S.cam.scale, w / S.cam.scale, h / S.cam.scale);
}

// ------------------------------------------------------------------ 사이드 패널
function weaponChips(inv, active) {
  if (!inv) return '';
  let out = '';
  for (let i = 0; i < 2; i++) {
    const w = inv.w[i];
    if (!w) continue;
    const short = (S.init.items[w[0]] || {}).short || w[0];
    out += `<span class="wpn${active === i ? ' act' : ''}" style="color:${weaponColor(w[0])}">${esc(short)}</span>`;
  }
  return out || '<span class="dim">맨손</span>';
}
function renderBoard() {
  const f = S.frame;
  if (!f) return;
  const rows = f.p.map((p) => ({ p, inv: f.inv[String(p[0])] }));
  rows.sort((a, b) => {
    if (a.p[6] !== b.p[6]) return b.p[6] - a.p[6];
    if (a.p[6]) return (b.inv.k - a.inv.k) || (b.inv.dd - a.inv.dd);
    return (a.inv.pl || 999) - (b.inv.pl || 999);
  });
  let rank = 0;
  const body = rows.map(({ p, inv }) => {
    const [id, , , , hp, boost, alive, active] = p;
    const m = meta(id);
    rank++;
    const place = alive ? (f.over ? '#' + (inv.pl || 1) : rank) : '#' + inv.pl;
    let status;
    if (alive) {
      status = `<span class="hpbar"><i class="${hpClass(hp)}" style="width:${Math.max(0, hp)}%"></i>${boost > 0 ? `<b style="left:0;width:${boost}%;height:2px"></b>` : ''}</span>`;
    } else {
      const killer = inv.kl >= 0 ? meta(inv.kl).name : (inv.kb === 'zone' ? '자기장' : '');
      status = `<span class="dim" title="${esc(killer)}">☠ ${esc(killer).slice(0, 10)}</span>`;
    }
    const gear = `<span class="dim">${inv.g[0] ? 'V' + inv.g[0] : ''}${inv.g[1] ? ' H' + inv.g[1] : ''}${inv.g[3] > 1 ? ' ' + inv.g[3] + 'x' : ''}</span>`;
    return `<tr class="row${alive ? '' : ' dead'}${id === S.selected ? ' sel' : ''}" data-id="${id}">
      <td class="num">${place}</td>
      <td><span class="dot" style="background:${m.color}"></span>${esc(m.name)}</td>
      <td>${status}</td><td class="num">${inv.k}</td><td>${alive ? weaponChips(inv, active) : ''}</td><td>${alive ? gear : ''}</td></tr>`;
  }).join('');
  $('#board').innerHTML = `<table class="tb"><thead><tr><th>#</th><th>AI</th><th>HP</th><th class="num">킬</th><th>무기</th><th>장비</th></tr></thead><tbody>${body}</tbody></table>`;
  $('#board-sub').textContent = `· 생존 ${f.alive}명`;
}

function bar(label, val, max, color, txt) {
  return `<span class="dim">${label}</span><div class="bar"><i style="width:${Math.max(0, Math.min(100, val / max * 100))}%;background:${color}"></i></div><span class="mono">${txt}</span>`;
}
function renderDetail() {
  const box = $('#detail');
  const f = S.frame;
  if (!f || S.selected < 0) {
    if (!box.querySelector('.empty')) box.innerHTML = '<div class="empty">플레이어를 선택하면 인벤토리, 장비, 통계, 현재 의도가 보입니다.</div>';
    return;
  }
  const id = S.selected;
  const p = playerRow(id);
  const inv = f.inv[String(id)];
  if (!p || !inv) return;
  const m = meta(id);
  const [, x, y, , hp, boost, alive, active, flags, vision] = p;
  const cap = S.init.capacity;
  const pack = inv.g[2];
  const dbg = (S.dbg || {})[String(id)];
  let status;
  if (alive) {
    const st = [];
    if (flags & 4 && inv.us) st.push(`${inv.us[0]} 사용 중`);
    if (flags & 2) st.push('재장전');
    if (flags & 16) st.push('<span style="color:var(--warn)">사격 감속</span>');
    if (flags & 8) st.push('덤불 속');
    if (flags & 32) st.push('<span style="color:var(--bad)">자기장 밖!</span>');
    status = `<span style="color:var(--good)">생존</span>${st.length ? ' · ' + st.join(' · ') : ''}`;
  } else {
    const by = inv.kl >= 0 ? `${esc(meta(inv.kl).name)} (${esc(weaponName(inv.kb))})` : (inv.kb === 'zone' ? '자기장' : '-');
    status = `<span style="color:var(--bad)">사망 #${inv.pl}</span> · ${by}`;
  }
  const slotHtml = [0, 1, 2].map((i) => {
    let key, mag = '', reserve = '';
    if (i < 2) {
      const w = inv.w[i];
      if (!w) return `<div class="slot"><span class="dim">슬롯 ${i + 1}: 비어 있음</span></div>`;
      key = w[0];
      const spec = S.init.weapons[key];
      const ammoIdx = { light: 0, heavy: 1, shell: 2 }[spec.ammo];
      mag = `${w[1]}/${spec.mag}`;
      reserve = ` · 예비 ${inv.am[ammoIdx]}`;
    } else key = 'fists';
    const prog = (i === active && inv.rl >= 0) ? `<div class="prog"><i style="width:${inv.rl * 100}%"></i></div>` : '';
    return `<div class="slot${i === active ? ' act' : ''}"><span class="dot" style="background:${weaponColor(key)}"></span>
      <div style="flex:1"><span class="nm">${esc(weaponName(key))}</span>${prog}</div><span class="am">${mag}${reserve}</span></div>`;
  }).join('');
  const ammo = ['light', 'heavy', 'shell'].map((k, i) => `<span class="chip">${{ light: '경탄', heavy: '중탄', shell: '산탄' }[k]} ${inv.am[i]}<span class="dim">/${cap[k][pack]}</span></span>`).join('');
  const cons = ['bandage', 'medkit', 'soda', 'pills'].map((k, i) => `<span class="chip${inv.it[i] ? '' : ' off'}">${{ bandage: '붕대', medkit: '구급상자', soda: '음료', pills: '알약' }[k]} ${inv.it[i]}<span class="dim">/${cap[k][pack]}</span></span>`).join('');
  const gear = `<span class="chip${inv.g[0] ? '' : ' off'}">조끼 Lv${inv.g[0]}</span><span class="chip${inv.g[1] ? '' : ' off'}">헬멧 Lv${inv.g[1]}</span>
    <span class="chip${inv.g[2] ? '' : ' off'}">배낭 Lv${inv.g[2]}</span><span class="chip">스코프 ${inv.g[3]}× <span class="dim">(시야 ${vision})</span></span>`;
  const acc = inv.sh ? Math.round(100 * inv.hi / inv.sh) + '%' : '-';
  const stats = [['킬', inv.k], ['준 피해', inv.dd], ['받은 피해', inv.dt], ['명중률', acc], ['발사', inv.sh], ['명중', inv.hi], ['주운 아이템', inv.pk], ['치료 사용', inv.hu]]
    .map(([k, v]) => `<div class="kv"><span class="k">${k}</span><span class="v">${v}</span></div>`).join('');
  box.innerHTML = `
    <div class="d-head"><span class="dot" style="background:${m.color};width:14px;height:14px"></span>
      <span class="big">${esc(m.name)}</span><span class="tag">${esc(m.agent)}</span>
      <span class="d-status">${status}</span></div>
    ${alive ? `<div class="bars">${bar('HP', hp, 100, hp > 60 ? 'var(--good)' : hp > 30 ? 'var(--warn)' : 'var(--bad)', Math.round(hp))}${bar('부스트', boost, 100, '#58a6ff', Math.round(boost))}</div>` : ''}
    <div class="sec">현재 의도</div><div class="intent">${esc(inv.in || '-')}</div>
    ${inv.er ? `<div class="err">⚠ ${esc(inv.er)}</div>` : ''}
    ${dbg ? `<div class="sec">AI 내부 상태</div><div class="dbg">${dbg.map((l) => `<div>${esc(l)}</div>`).join('')}</div>` : ''}
    <div class="sec">무기</div><div class="slots">${slotHtml}</div>
    <div class="sec">장비</div><div class="chips">${gear}</div>
    <div class="sec">탄약</div><div class="chips">${ammo}</div>
    <div class="sec">소모품</div><div class="chips">${cons}</div>
    <div class="sec">통계 · 위치 (${x.toFixed(0)}, ${y.toFixed(0)})</div><div class="grid2">${stats}</div>`;
}

function renderSeries() {
  const s = S.series;
  if (!s || !s.rows) return;
  $('#series-sub').textContent = `· ${s.games}판`;
  const rows = s.rows.map((r) => `<tr><td>${esc(r.agent)}</td><td class="num">${r.entries}</td><td class="num">${r.wins}</td>
    <td class="num">${(100 * r.win_per_bot).toFixed(1)}%</td><td class="num">${r.avg_place.toFixed(1)}</td>
    <td class="num">${r.avg_kills.toFixed(2)}</td><td class="num">${Math.round(r.avg_damage)}</td></tr>`).join('');
  const hist = (s.history || []).slice(-6).reverse().map((h) => `#${h.game} ${esc(h.winner)} (${esc(h.agent)}, ${h.kills}킬)`).join(' · ');
  const html = `<table class="tb"><thead><tr><th>AI 종류</th><th class="num">참가</th><th class="num">우승</th><th class="num">봇당 우승</th><th class="num">평균순위</th><th class="num">평균킬</th><th class="num">평균딜</th></tr></thead>
    <tbody>${rows}</tbody></table><div class="hist">최근 우승: ${hist || '-'}</div>`;
  if (html !== S.lastSeriesHtml) { $('#series').innerHTML = html; S.lastSeriesHtml = html; }
}

resize();
connect();
requestAnimationFrame(draw);
