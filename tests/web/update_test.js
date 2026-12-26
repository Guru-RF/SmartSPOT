#!/usr/bin/env node
/* update_test.js — the Update tab (web/update.js): which version runs, for everybody; and for who is signed in the software update (check, download,
   apply) and the system update (what would change, and then exactly that), one step for one click.

     node tests/web/update_test.js

   The script runs as it is, with a small stand-in for a page around it: elements that hold what is put into them, a clock that only moves when the
   test says so, and no network. The unit's answers are those of image/setup/smartspot_setup/portal.py and update.py (image/tests/test_update.py). */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const WEB = process.env.WEB_DIR || path.join(__dirname, '../../web');
const js = fs.readFileSync(path.join(WEB, 'update.js'), 'utf8'), html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8'), css = fs.readFileSync(path.join(WEB, 'update.css'), 'utf8');

let checks = 0, failed = 0, what = '';
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }
const tests = [];
const T = (name, f) => tests.push([name, f]);

/* ---- a page ---- */
class El {
  constructor(tag, page) { Object.assign(this, { tag, page, kids: [], up: null, attrs: {}, hidden: false, disabled: false, id: '', classes: new Set(), dataset: {} }); }
  get className() { return [...this.classes].join(' '); }
  set className(v) { this.classes = new Set(String(v).split(' ').filter(Boolean)); this.page.turned(this); }
  get classList() {
    const e = this, set = (f) => { const was = e.className; f(); if (e.className !== was) e.page.turned(e); };
    return { contains: c => e.classes.has(c), add: c => set(() => e.classes.add(c)), remove: c => set(() => e.classes.delete(c)), toggle: (c, on) => set(() => on ? e.classes.add(c) : e.classes.delete(c)) };
  }
  get textContent() { return this.kids.map(k => typeof k === 'string' ? k : k.textContent).join(''); }
  set textContent(v) { this.writes = (this.writes || 0) + 1; this.kids = v === '' ? [] : [String(v)]; }
  append(...kids) { for (const k of kids) { if (k instanceof El) k.up = this; else if (typeof k !== 'string') throw new Error('not text and no element: ' + k); this.kids.push(k); } }
  replaceChildren(...kids) { this.made = (this.made || 0) + 1; this.kids = []; this.append(...kids); }
  before(e) { const i = this.up.kids.indexOf(this); this.up.kids.splice(i, 0, e); e.up = this.up; }
  remove() { if (this.up) this.up.kids.splice(this.up.kids.indexOf(this), 1); this.up = null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  set innerHTML(_) { throw new Error('innerHTML'); }
  set outerHTML(_) { throw new Error('outerHTML'); }
  * all() { yield this; for (const k of this.kids) if (k instanceof El) yield* k.all(); }
}
/* A unit's page at that address. reply(method, query): [status, answer] of the unit, "none" (no answer) or a promise of one. */
function open(reply, { at = '/dashboard/', tab = true } = {}) {
  const B = { asked: [], now: 0, timers: [], observers: [], turned(e) { for (const o of B.observers) if (o.of === e) B.later.push(o.f); }, later: [] };
  const body = new El('body', B), nav = new El('nav', B), foot = new El('footer', B);
  body.append(nav, foot);
  B.tabs = {};
  for (const name of ['control', 'radio'].concat(tab ? ['update'] : [])) { const t = B.tabs[name] = new El('button', B); t.className = 'tab'; t.dataset.page = name; nav.append(t); }
  B.tabs.control.classes.add('active');
  const document = {
    querySelector: q => q === 'footer' ? foot : q === '.tab[data-page=update]' ? (tab ? B.tabs.update : null) : (() => { throw new Error('asked for ' + q); })(),
    getElementById: id => { for (const e of body.all()) if (e.id === id) return e; return null; },
    createElement: t => new El(t, B),
  };
  class MutationObserver { constructor(f) { this.f = f; } observe(of, how) { eq(how, { attributes: true, attributeFilter: ['class'] }, 'what is watched'); B.observers.push({ of, f: this.f }); } }
  const fetch = (url, o) => {
    const method = o.method || 'GET', q = Object.fromEntries(new URLSearchParams(o.body || ''));
    B.asked.push(Object.assign({ method, url }, q));
    eq([url, o.cache, o.credentials], ['/dashboard/update', 'no-store', 'same-origin'], 'how it asks');
    if (method === 'POST') eq(o.headers, { 'Content-Type': 'application/x-www-form-urlencoded' }, 'the form');
    return Promise.resolve(reply(method, q)).then(r => {
      if (r === 'none') throw new TypeError('Failed to fetch');
      return { status: r[0], ok: r[0] < 300, json: () => typeof r[1] === 'string' ? Promise.reject(new SyntaxError('no JSON')) : Promise.resolve(JSON.parse(JSON.stringify(r[1]))) };
    });
  };
  const setTimeout_ = (f, ms) => { B.timers.push({ at: B.now + ms, f }); return B.timers[B.timers.length - 1]; };
  vm.runInNewContext(js, { document, location: { pathname: at }, MutationObserver, fetch, setTimeout: setTimeout_, clearTimeout: t => { B.timers = B.timers.filter(x => x !== t); },
                           URLSearchParams, encodeURIComponent, JSON, Object, Promise, console });
  B.settle = async () => { for (let i = 0; i < 12; i++) { while (B.later.length) B.later.shift()(); await null; await new Promise(r => setImmediate(r)); } };
  B.run = async (ms) => {
    const end = B.now + ms;
    await B.settle();
    for (;;) {
      const next = B.timers.filter(t => t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!next) break;
      B.now = next.at; B.timers = B.timers.filter(t => t !== next); next.f(); await B.settle();
    }
    B.now = end;
  };
  B.tab = async (name) => { for (const t of Object.values(B.tabs)) t.classList.toggle('active', t === B.tabs[name]); await B.settle(); };
  B.el = id => document.getElementById(id);
  B.seen = id => { for (let e = B.el(id); e; e = e.up) if (e.hidden) return false; return !!B.el(id); };       /* on the page, and nothing around it hidden */
  B.can = id => B.seen(id) && !B.el(id).disabled;
  B.press = async (id) => { if (!B.can(id)) return false; B.el(id).onclick({}); await B.settle(); return true; };
  B.posts = () => B.asked.filter(q => q.method === 'POST').map(({ token, op, of }) => ({ token, op, of }));
  B.text = () => { const on = e => typeof e === 'string' ? e : e.hidden ? '' : e.kids.map(on).join(' '); return on(B.el('page-update')).replace(/\s+/g, ' '); };
  B.buttons = () => ['upCheck', 'upFetch', 'upApply', 'upSysCheck', 'upSysApply'].filter(B.seen);
  return B;
}

/* ---- the unit: what it has, and what a step makes of it ---- */
function unit() {
  const U = { running: '1.1.0', installed: '1.1.0', busy: '', signed: true, down: false, refuse: '', software: { state: '', version: '', said: '' },
              system: { state: '', version: '', said: '', packages: [], kept: [], id: '' } };
  U.reply = (method, q) => {
    if (U.down) return U.down === true ? 'none' : U.down;
    if (method === 'GET') return [200, U.signed ? { ok: true, token: 'the-token', running: U.running, installed: U.installed, restart: !!U.running && U.running !== U.installed, busy: U.busy, software: U.software, system: U.system }
      : { ok: true, running: U.running }];
    if (!U.signed) return [403, ''];
    if (U.refuse) return [400, { ok: false, error: U.refuse }];
    const kind = q.op.startsWith('system') ? 'system' : 'software';
    U.busy = kind;
    U[kind] = Object.assign({}, U[kind], { state: { check: 'checking', fetch: 'fetching', apply: 'applying', 'system-check': 'checking', 'system-apply': 'applying' }[q.op], said: '' });
    return [200, { ok: true }];
  };
  U.done = (kind, now) => { U.busy = ''; U[kind] = Object.assign({}, U[kind], now); };
  return U;
}
const LIST = [['libssl3t64', '3.5.1-1', '3.5.1-1+deb13u1'], ['openssl', '3.5.1-1', '3.5.1-1+deb13u1']];
async function shown(U, o) { const B = open(U.reply, o); await B.tab('update'); return B; }

T('the page has the button, and where the setup pages are not in front the tab is gone', async () => {
  const block = html.split('<!-- software-update -->')[1].split('<!-- /software-update -->')[0];
  ok(/<button class="tab" data-page="update">Update<\/button>/.test(block), 'the button');
  ok(/<script src="update.js" defer><\/script>/.test(block), 'it has to run after the page is there');
  const U = unit(), B = open(U.reply, { at: '/' });
  await B.settle();
  eq([B.tabs.update.up, B.el('page-update'), B.asked], [null, null, []], 'on the hotspot program\u2019s own page');
  open(U.reply, { tab: false });                                     /* and a page without the button is left alone */
});

T('nothing is asked before the tab is open, and to open it does nothing but ask', async () => {
  const U = unit(), B = open(U.reply);
  await B.run(60000);
  eq([B.asked, B.el('page-update').hidden], [[], true], 'before');
  await B.tab('radio'); await B.run(60000);
  eq([B.asked, B.el('page-update').hidden], [[], true], 'another tab');
  await B.tab('update');
  eq([B.asked.length, B.el('page-update').hidden], [1, false], 'open');
  await B.run(45000);
  eq([B.asked.length, B.posts()], [4, []], 'every 15 s while nothing goes on');
  await B.tab('control'); await B.run(60000);
  eq([B.asked.length, B.el('page-update').hidden], [4, true], 'and closed again');
  await B.tab('update');
  eq(B.asked.length, 5, 'opened once more: how it is now');
});

T('a guest sees which version runs, and has nothing to press', async () => {
  const U = unit(); U.signed = false;
  const B = await shown(U);
  eq(B.el('upRuns').textContent, '1.1.0', 'the version');
  eq([B.buttons(), B.seen('upSystem'), B.seen('upHelp'), B.seen('upRestart'), B.seen('upSign')], [[], false, false, false, true], 'what is there');
  ok(/sign in/.test(B.el('upSign').textContent) && [...B.el('upSign').all()].some(e => e.href === '/dashboard/signin'), 'the way to sign in');
  for (const id of ['upCheck', 'upFetch', 'upApply', 'upSysCheck', 'upSysApply']) B.el(id).onclick({});          /* and if it were pressed all the same */
  await B.run(60000);
  eq(B.posts(), [], 'something was sent for a guest');
  U.running = ''; await B.run(20000);
  eq(B.el('upRuns').textContent, 'not known right now', 'no word of the hotspot program');
  ok(/body\.guest\.guest \.tabs \{ display: flex !important; \}/.test(css), 'a guest does not get to the tab');
  ok(/body\.guest \.tabs \.tab\[data-page=dtmf\] \{ display: none; \}/.test(css), 'a guest gets a tab with nothing in it');
});

T('check, download, apply: one click each, with the version that is on the button; and then the restart', async () => {
  const U = unit(), B = await shown(U);
  eq([B.buttons(), B.can('upCheck'), B.can('upSysCheck'), B.seen('upHelp')], [['upCheck', 'upSysCheck'], true, true, true], 'at first');
  ok(await B.press('upCheck'), 'Check');
  eq(B.posts(), [{ token: 'the-token', op: 'check', of: '' }], 'sent');
  eq([B.can('upCheck'), B.can('upSysCheck'), B.el('upSoftSaid').textContent, B.el('upSysSaid').textContent], [false, false, 'Looking for a newer release\u2026', 'A software update is under way.'], 'while it looks');
  U.done('software', { state: 'available', version: '1.2.0', said: 'Version 1.2.0 is available. It is not on this unit yet.' });
  await B.run(1500);
  eq([B.buttons(), B.el('upFetch').textContent, B.el('upSoftSaid').textContent], [['upCheck', 'upFetch', 'upSysCheck'], 'Download 1.2.0', 'Version 1.2.0 is available. It is not on this unit yet.'], 'available');
  await B.press('upFetch');
  eq([B.posts()[1], B.el('upSoftSaid').textContent, B.seen('upFetch')], [{ token: 'the-token', op: 'fetch', of: '1.2.0' }, 'Downloading version 1.2.0 and checking it\u2026', false], 'Download');
  U.done('software', { state: 'ready', said: 'Version 1.2.0 is on this unit and was checked. Nothing that runs has changed yet.' });
  await B.run(1500);
  eq([B.buttons(), B.el('upApply').textContent, B.el('upSoftSaid').className], [['upCheck', 'upApply', 'upSysCheck'], 'Apply 1.2.0', 'cal-result good'], 'ready');
  await B.press('upApply');
  eq([B.posts()[2], B.el('upSoftSaid').textContent, B.seen('upApply'), B.seen('upRestart')], [{ token: 'the-token', op: 'apply', of: '1.2.0' }, 'Putting version 1.2.0 in place\u2026', false, false], 'Apply');
  U.installed = '1.2.0'; U.done('software', { state: 'applied', said: 'Version 1.2.0 is in place. Restart this unit to run it.' });
  await B.run(1500);
  eq([B.seen('upRestart'), B.seen('upNext'), B.el('upNext').textContent, B.el('upRuns').textContent, B.seen('upSoftSaid')], [true, true, '1.2.0', '1.1.0', false], 'in place');
  ok(/^Restart required\. Version 1\.2\.0 is in place, and 1\.1\.0 runs until this unit is restarted\./.test(B.el('upRestart').textContent), B.el('upRestart').textContent);
  ok([...B.el('upRestart').all()].some(e => e.href === '/setup/'), 'where the restart is');
  eq(B.posts().length, 3, 'more was sent than was clicked');
  U.running = '1.2.0'; U.software = { state: '', version: '', said: '' };          /* the unit has started again */
  await B.run(15000);
  eq([B.seen('upRestart'), B.seen('upNext'), B.el('upRuns').textContent], [false, false, '1.2.0'], 'restarted');
});

T('a second click, and two clicks at once', async () => {
  const U = unit(), B = await shown(U);
  let answer; const reply = U.reply;
  U.reply = null;
  const slow = open((m, q) => m === 'POST' ? new Promise(r => { answer = () => r(reply(m, q)); }) : reply(m, q));
  await slow.tab('update');
  slow.el('upCheck').onclick({}); slow.el('upCheck').onclick({}); slow.el('upSysCheck').onclick({});
  await slow.settle();
  eq([slow.posts().length, slow.can('upCheck'), slow.can('upSysCheck')], [1, false, false], 'while the first is on its way');
  answer(); await slow.settle();
  eq([slow.posts().length, slow.el('upSoftSaid').textContent], [1, 'Looking for a newer release\u2026'], 'then');
  eq(B.posts(), [], 'the other page');
});

T('the packages: first what would change, then exactly that', async () => {
  const U = unit(), B = await shown(U);
  await B.press('upSysCheck');
  eq([B.posts(), B.el('upSysSaid').textContent, B.el('upSoftSaid').textContent, B.can('upCheck')],
     [[{ token: 'the-token', op: 'system-check', of: '' }], 'Asking which packages have a newer version\u2026', 'A system update is under way.', false], 'while it looks');
  U.done('system', { state: 'listed', said: '2 packages can be updated. Nothing has changed yet.', packages: LIST, kept: ['linux-image-rpi-v8', 'raspi-firmware'], id: '0123456789abcdef' });
  await B.run(1500);
  eq([...B.el('upRows').kids].map(r => r.kids.map(d => d.textContent)), LIST, 'the list');
  eq([B.seen('upList'), B.el('upSysApply').textContent, B.el('upKept').textContent], [true, 'Update these 2 packages', 'These stay as they are: linux-image-rpi-v8, raspi-firmware'], 'around it');
  const made = B.el('upRows').made; await B.run(30000);
  eq([B.posts().length, B.el('upRows').made], [1, made], 'it started by itself, or the list was made anew under who reads it');
  await B.press('upSysApply');
  eq(B.posts()[1], { token: 'the-token', op: 'system-apply', of: '0123456789abcdef' }, 'Update');
  ok(/Do not take this unit\u2019s power away/.test(B.el('upSysSaid').textContent), B.el('upSysSaid').textContent);
  eq([B.seen('upSysApply'), B.seen('upList'), B.el('upHeads').textContent], [false, true, 'PackageNowNew'], 'while it goes on');
  U.done('system', { state: 'done', said: '2 packages are updated. Restart this unit, so that everything runs with them.' });
  await B.run(1500);
  eq([B.el('upSysSaid').textContent, B.el('upSysSaid').className, B.seen('upSysApply')], ['2 packages are updated. Restart this unit, so that everything runs with them.', 'cal-result good', false], 'done');
  eq([B.seen('upList'), B.el('upHeads').textContent, B.el('upList').attrs['aria-label']], [true, 'PackageBeforeNow', 'Packages that were updated'], 'and then the list says what was there before');
  U.done('system', { state: 'listed', packages: LIST.slice(0, 1), kept: [], id: 'x' }); await B.run(15000);
  eq([B.el('upSysApply').textContent, B.seen('upKept')], ['Update this package', false], 'one');
  U.done('system', { state: 'listed', packages: [], said: 'An earlier update was not finished (x). That is done first.' }); await B.run(15000);
  eq([B.el('upSysApply').textContent, B.can('upSysApply'), B.seen('upList')], ['Finish the earlier update', true, false], 'only what was left');
});

T('while one goes on nothing of the other can be pressed, also when somebody else began it', async () => {
  for (const [busy, other] of [['system', 'upSoftSaid'], ['software', 'upSysSaid']]) {
    const U = unit();
    U.software = { state: 'ready', version: '1.2.0', said: 'x' }; U.system = Object.assign(U.system, { state: 'listed', packages: LIST, id: 'y' });
    const B = await shown(U);
    eq([B.can('upApply'), B.can('upSysApply')], [true, true], 'before');
    U.busy = busy; U[busy] = Object.assign({}, U[busy], { state: 'applying' });
    await B.run(15000);
    eq([B.can('upCheck'), B.can('upApply'), B.can('upSysCheck'), B.can('upSysApply')], [false, false, false, false], busy);
    eq(B.el(other).textContent, `A ${busy} update is under way.`, 'why');
    const n = B.asked.length; await B.run(6000);
    eq(B.asked.length - n, 4, 'how often it asks meanwhile');
  }
});

T('what the unit refuses is said as it says it, and stays until the next click', async () => {
  const U = unit(), B = await shown(U);
  U.refuse = '<img src=x onerror=alert(1)> A system update is under way on this unit.';
  await B.press('upCheck');
  eq([B.el('upSoftSaid').textContent, B.el('upSoftSaid').className, B.can('upCheck')], [U.refuse, 'cal-result bad', true], 'refused');
  await B.run(20000);
  eq([B.el('upSoftSaid').textContent, B.el('upSysSaid').textContent, B.el('upSoftSaid').writes], [U.refuse, '', 1], 'later (and a screen reader hears it once)');
  U.refuse = ''; await B.press('upSysCheck');
  U.done('system', { state: 'failed', said: 'The lists of packages could not be fetched: no route' });
  await B.run(1500);
  eq([B.el('upSoftSaid').textContent, B.el('upSysSaid').textContent, B.el('upSysSaid').className], ['', 'The lists of packages could not be fetched: no route', 'cal-result bad'], 'the next one');
  U.done('software', { state: 'undone', said: 'The update to 1.2.0 was interrupted and is undone. The previous files are back.' }); await B.run(15000);
  eq([B.el('upSoftSaid').className, B.can('upCheck')], ['cal-result bad', true], 'undone');
});

T('a unit that does not answer, and one that does again', async () => {
  const U = unit(), B = await shown(U);
  U.down = true; await B.press('upCheck');
  ok(/did not answer/.test(B.el('upSoftSaid').textContent) && B.seen('upAway'), 'nothing is said');
  eq([B.can('upCheck'), B.el('upRuns').textContent], [false, '1.1.0'], 'while it is away');
  U.down = [503, { ok: false, error: 'The unit did not answer. Try again in a moment.' }]; await B.run(1500);
  eq(B.el('upAway').textContent, 'The unit did not answer. Try again in a moment.', 'the pages\u2019 own word');
  U.down = false; await B.run(1500);
  eq([B.seen('upAway'), B.can('upCheck')], [false, true], 'back');
  const V = unit(); V.down = true; const C = await shown(V);
  eq([C.buttons(), C.el('upRuns').textContent, C.seen('upAway')], [[], '\u2026', true], 'not once an answer');
});

T('a session that is over: said, and then what a guest gets', async () => {
  const U = unit(), B = await shown(U);
  U.signed = false; await B.press('upCheck');
  eq([B.buttons(), B.seen('upSign'), B.seen('upSystem'), B.el('upRuns').textContent], [[], true, false, '1.1.0'], 'signed out');
  await B.run(30000);
  eq(B.posts().length, 1, 'it was sent again');
});

T('an answer that comes late does not take the place of a newer one', async () => {
  const U = unit(), late = [];
  let hold = false;
  const B = open((m, q) => { const r = U.reply(m, q); return hold && m === 'GET' ? new Promise(done => late.push(() => done(r))) : r; });
  await B.tab('update');
  hold = true; await B.run(15000);                              /* asked, and no answer yet */
  hold = false; U.software = { state: 'available', version: '1.2.0', said: 'new' };
  await B.tab('control'); await B.tab('update');
  eq(B.el('upSoftSaid').textContent, 'new', 'the newer one');
  late.forEach(f => f()); await B.settle();
  eq(B.el('upSoftSaid').textContent, 'new', 'after the late one');
});

T('the help: that nothing starts by itself, what an interruption does, and the way back', async () => {
  const B = await shown(unit()), help = B.el('upHelp').textContent;
  for (const words of ['Nothing starts by itself.', 'the previous files are the ones that run', 'before the hotspot program does', 'sudo smartspot-helper update-back', 'restart the unit',
                       'no software update begins during a system update, nor the other way around', 'There is no way back from a system update']) ok(help.includes(words), 'not said: ' + words);
});

(async () => {
  for (const [name, f] of tests) { what = name; try { await f(); } catch (e) { failed++; console.log(`FAIL [${name}] ${e.stack}`); } }
  console.log(`update_test: ${tests.length} tests, ${checks} checks, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
