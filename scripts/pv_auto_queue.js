/* Polyv 批量采集 —— 浏览器侧自动队列 (v4)
 *
 * 用法：在 LMS 域页面控制台先设置配置，再粘贴本脚本。
 *
 *   window.__PV_CONFIG = {
 *     hub:  'http://127.0.0.1:8799',      // 本地采集中枢
 *     pid:  '<polyv pid>',
 *     prop: '<propertyId>',
 *     rate: 4,                             // 播放倍速（勿超 4~5，太快会丢分片/触发"网络较差"）
 *     wrap: '#pvbox',                      // 承载播放器的覆盖层
 *     tokenKeys: ['ieoToken'],             // localStorage 里存 {ssoId,token} 的键（可多个）
 *     tokenApi: '<playback-details 接口>', // 随 /token 一起发给中枢
 *     list: [
 *       { n:'shard', a:'<assetId/vid>', u:'<uMediaId>', d:时长秒, o:'输出.mp4' },
 *       ...
 *     ]
 *   };
 *   // 然后粘贴本文件
 *
 * v4 修复（v3 的竞态 bug 会导致某视频采集中断）：
 *   1. onEnded 先置哨兵 A.cur='FINISHING' 并 idx++，再 await finish —— 阻止 drive() 用旧 idx 重入
 *   2. start 失败时清空 A.cur，避免残留把队列卡死；同一视频最多重试 3 次
 *   3. finish 排空超时时把队列 HALT（而不是丢数据），等服务恢复后人工续跑
 *
 * 安全：全程不碰 video.currentTime（改了会触发保利威 #016 防篡改）。
 */
(() => {
  const C = window.__PV_CONFIG;
  if (!C || !C.list || !C.list.length) {
    console.error('[pv] 请先设置 window.__PV_CONFIG = {hub,pid,prop,list:[...]}');
    return { ready: false, error: 'no-config' };
  }
  const HUB = C.hub || 'http://127.0.0.1:8799';
  const PID = C.pid;
  const PROP = C.prop;
  const LIST = C.list;
  const RATE = C.rate || 4;
  const WRAP = C.wrap || '#pvbox';
  const TOKEN_KEYS = C.tokenKeys || ['ieoToken'];
  const TOKEN_API = C.tokenApi || '';

  if (window.__autoTimer) { clearInterval(window.__autoTimer); window.__autoTimer = null; }
  if (window.__lockTimer) { clearInterval(window.__lockTimer); window.__lockTimer = null; }

  const A = window.__AUTO = {
    v: 4, list: LIST, idx: 0, cur: null, curDur: 0, curOut: null, startedAt: 0,
    busy: false, finished: false, halted: false, log: [], failures: [], retry: {}
  };

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const post = (p, b) => fetch(HUB + p, { method: 'POST', body: b }).then((r) => r.text());

  if (!window.__hooked) {
    window.__hooked = true;
    const orig = SourceBuffer.prototype.appendBuffer;
    SourceBuffer.prototype.appendBuffer = function (buf) {
      try { (window.__cap = window.__cap || []).push(new Uint8Array(buf.slice(0))); } catch (e) {}
      return orig.apply(this, arguments);
    };
  }

  function installSender(name) {
    window.__name = name;
    window.__next = 0; window.__cap = []; window.__pending = [];
    window.__dbg = { sent: 0, fail: 0, lastErr: null };
    if (window.__timer) clearInterval(window.__timer);
    window.__timer = setInterval(async () => {
      if (!window.__pending.length && window.__cap.length) {
        while (window.__cap.length) {
          window.__pending.push({ seq: String(window.__next++).padStart(6, '0'), data: window.__cap.shift() });
        }
      }
      while (window.__pending.length) {
        const it = window.__pending[0];
        try {
          const r = await fetch(HUB + '/seg/' + name + '/' + it.seq, { method: 'POST', body: it.data });
          if (!r.ok) throw new Error('http ' + r.status);
          window.__pending.shift(); window.__dbg.sent++;
        } catch (e) { window.__dbg.fail++; window.__dbg.lastErr = String(e); break; }
      }
    }, 1500);
  }

  async function drain(maxMs) {
    const t0 = Date.now();
    while ((window.__pending || []).length && Date.now() - t0 < maxMs) await sleep(500);
    return (window.__pending || []).length;
  }

  function readAuth() {
    for (const k of TOKEN_KEYS) {
      try {
        const v = JSON.parse(localStorage.getItem(k) || 'null');
        if (v && (v.ssoId || v.token)) return v;
      } catch (e) {}
    }
    throw new Error('未在 localStorage 找到鉴权键: ' + TOKEN_KEYS.join(', '));
  }

  async function getToken(asset, umedia) {
    const tk = readAuth();
    const body = {
      ssoId: tk.ssoId, tKn: tk.token,
      assetId: asset, propertyId: PROP, uMediaId: umedia,
    };
    if (TOKEN_API) body.api = TOKEN_API;
    const r = await fetch(HUB + '/token', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const j = await r.json();
    if (!j || !j.vURL) throw new Error('token fail: ' + JSON.stringify(j).slice(0, 200));
    return j.vURL;
  }

  function clearProgress(vid) {
    try {
      const k1 = 'vdo-player-time';
      const m1 = JSON.parse(localStorage.getItem(k1) || '{}');
      delete m1[vid]; localStorage.setItem(k1, JSON.stringify(m1));
      const k2 = 'polyvPlayerStorage';
      const m2 = JSON.parse(localStorage.getItem(k2) || '{}');
      Object.keys(m2).forEach((k) => { if (k.indexOf('startTime') === 0 || k.indexOf(vid) >= 0) delete m2[k]; });
      localStorage.setItem(k2, JSON.stringify(m2));
    } catch (e) {}
  }

  async function start(item) {
    A.cur = item.n; A.curDur = item.d; A.curOut = item.o; A.startedAt = Date.now();
    installSender(item.n);
    clearProgress(item.a);
    const vURL = await getToken(item.a, item.u);
    let box = document.querySelector(WRAP);
    if (!box) {
      box = document.createElement('div');
      box.id = WRAP.replace('#', '');
      box.style.cssText = 'position:fixed;left:0;top:0;width:960px;height:540px;z-index:2147483647;background:#000';
      document.body.appendChild(box);
    }
    if (window.__player && window.__player.destroy) { try { window.__player.destroy(); } catch (e) {} }
    box.innerHTML = '';
    window.__player = window.polyvPlayer({
      wrap: WRAP, width: 960, height: 540,
      vid: item.a, pid: PID, playsafe: vURL, autoplay: true, volume: 0.02
    });
    if (window.__lockTimer) clearInterval(window.__lockTimer);
    let attached = false;
    window.__lockTimer = setInterval(() => {
      const v = document.querySelector(WRAP + ' video');
      if (!v) return;
      if (v.playbackRate !== RATE) { try { v.playbackRate = RATE; } catch (e) {} }
      if (v.paused && !v.ended) { v.play().catch(() => {}); }
      if (!attached) { attached = true; v.addEventListener('ended', () => onEnded(item)); }
    }, 1000);
    A.log.push({ t: Date.now(), ev: 'start', name: item.n });
  }

  // v4 修复 3：排空超时 → HALT（保数据）
  async function finish(name, out, expect) {
    let left = await drain(90000);
    let waited = 0;
    while (left > 0 && waited < 1800) { await sleep(20000); waited += 20; left = await drain(20000); }
    const dbg = window.__dbg || {};
    A.log.push({ t: Date.now(), ev: 'finish', name, sent: dbg.sent, fail: dbg.fail, pendingLeft: left, expect });
    if (left > 0) {
      A.halted = true;
      A.failures.push({ name, reason: 'hub-unreachable', pendingLeft: left });
      A.log.push({ t: Date.now(), ev: 'HALTED-hub-unreachable', name });
      return false;
    }
    for (let i = 0; i < 5; i++) {
      try { await post('/done/' + name, out); return true; }
      catch (e) { await sleep(10000); }
    }
    A.failures.push({ name, reason: 'done-failed' });
    return false;
  }

  // v4 修复 1：哨兵 + 先 idx++，阻止 drive 重入
  async function onEnded(item) {
    if (A.cur !== item.n) return;
    A.cur = 'FINISHING'; A.startedAt = 0;
    A.idx++;
    await finish(item.n, item.o, item.d);
    A.cur = null;
    if (!A.halted) setTimeout(drive, 3000);
  }

  async function drive() {
    if (A.halted) return;
    if (A.busy || A.cur) {
      if (A.cur && A.cur !== 'FINISHING' && A.startedAt &&
          (Date.now() - A.startedAt) / 1000 > (A.curDur / RATE) * 1.8 + 300) {
        const stuck = A.cur, dur = A.curDur, out = A.curOut;
        A.cur = 'FINISHING'; A.startedAt = 0; A.idx++;
        A.failures.push({ name: stuck, reason: 'stuck-timeout' });
        A.log.push({ t: Date.now(), ev: 'stuck', name: stuck });
        await finish(stuck, out, dur);
        A.cur = null;
        if (!A.halted) setTimeout(drive, 3000);
      }
      return;
    }
    if (A.finished) return;
    if (A.idx >= A.list.length) { A.finished = true; A.log.push({ t: Date.now(), ev: 'ALLDONE' }); return; }
    const item = A.list[A.idx];
    A.busy = true;
    try { await start(item); }
    catch (e) {
      // v4 修复 2：清状态 + 有上限重试
      A.cur = null; A.startedAt = 0;
      A.log.push({ t: Date.now(), ev: 'startErr', name: item.n, err: String(e) });
      A.retry[item.n] = (A.retry[item.n] || 0) + 1;
      if (A.retry[item.n] >= 3) {
        A.failures.push({ name: item.n, reason: 'start-fail', err: String(e) });
        A.idx++;
      }
      setTimeout(drive, 20000);
    } finally { A.busy = false; }
  }

  window.__qDrive = drive;
  window.__autoTimer = setInterval(drive, 5000);
  drive();

  return { ready: true, v: 4, total: A.list.length, first: A.list[0].n };
})();
