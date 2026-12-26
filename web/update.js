/* update.js — the Update tab: the software update and the system update of this unit, one step at a time (docs/UPDATE.md).

   Its button is in index.html; all that belongs to it is made here. It is there behind the unit's setup pages only: they pass each
   step on to the unit (image/setup/smartspot_setup: portal.py, update.py, packages.py). The hotspot program's own page has nobody
   who could do it, and no such tab.

   Opening the tab asks how things stand (GET /dashboard/update) and does nothing else: only a button sends anything, for the step
   that is on it. Which version runs, what there is to update and how it went is the unit's word. So is what a guest gets, which is
   the version that runs and nothing more: without the token of a session there is no button here, and the unit would take none.
   What the unit says is put into the page as text and never as anything else. */
(function () {
  'use strict';
  const tab = document.querySelector('.tab[data-page=update]');
  if (!tab) return;
  if (location.pathname.indexOf('/dashboard/') !== 0) { tab.remove(); return; }

  const URL_ = '/dashboard/update';
  const SOON = 1500, LATER = 15000;                         /* ms till the unit is asked again: while something goes on, and else */
  const DOING = { software: { checking: 'Looking for a newer release…', fetching: 'Downloading version % and checking it…', applying: 'Putting version % in place…' },
                  system: { checking: 'Asking which packages have a newer version…',
                            applying: 'Updating the packages. This can take many minutes. Do not take this unit’s power away.' } };
  const LOOKS = { failed: 'bad', undone: 'bad', ready: 'good', applied: 'good', back: 'good', done: 'good' };
  const WHOSE = { software: 'A software update is under way.', system: 'A system update is under way.' };

  let is = null, token = '', lost = '', open = false, sending = false, timer = 0, turn = 0;
  const no = { software: '', system: '' };                  /* why the unit did not take the last click */

  /* ---- what is on the tab ---- */
  const make = (tag, set, ...kids) => { const e = Object.assign(document.createElement(tag), set); e.append(...kids); return e; };
  const P = (...kids) => make('p', {}, ...kids), B = (text) => make('b', {}, text), A = (href, text) => make('a', { href }, text);
  const button = (id, text, kind, op, of) => make('button', { id, type: 'button', className: 'go', textContent: text, onclick: () => press(kind, op, of) });
  const said = (id) => { const e = make('p', { id, className: 'cal-result', hidden: true }); e.setAttribute('role', 'status'); return e; };

  const runs = make('dd', { id: 'upRuns' }), nextName = make('dt', { hidden: true }, 'In place for the next start'), next = make('dd', { id: 'upNext', hidden: true });
  const restart = make('p', { id: 'upRestart', className: 'up-restart', hidden: true }, B('Restart required.'), ' ', make('span', { id: 'upRestartWhy' }),
                       ' Reboot is on the ', A('/setup/', 'System page'), ', under Power.');
  const sign = make('p', { id: 'upSign', className: 'cfg-hint', hidden: true }, 'To check for an update, download it and apply it: ', A('/dashboard/signin', 'sign in'), ' with the setup code of this unit.');
  const away = said('upAway');
  const softSaid = said('upSoftSaid'), sysSaid = said('upSysSaid');
  const check = button('upCheck', 'Check for an update', 'software', 'check', () => '');
  const fetchIt = button('upFetch', 'Download', 'software', 'fetch', () => is.software.version);
  const apply = button('upApply', 'Apply', 'software', 'apply', () => is.software.version);
  const softBar = make('div', { className: 'toolbar' }, check, fetchIt, apply);
  const softWhat = make('p', { className: 'cfg-hint' }, 'A newer release of the SmartSPOT program, with this dashboard and its service file. It is not in use until this unit is restarted. ' +
                        'Your settings, and the packages of the system, stay as they are.');

  const sysCheck = button('upSysCheck', 'Check for system updates', 'system', 'system-check', () => '');
  const sysApply = button('upSysApply', 'Update', 'system', 'system-apply', () => is.system.id);
  const rows = make('tbody', { id: 'upRows' }), was = make('th', { scope: 'col' }), then = make('th', { scope: 'col' });
  const list = make('div', { id: 'upList', className: 'up-list', hidden: true, tabIndex: 0 },
                    make('table', {}, make('thead', {}, make('tr', { id: 'upHeads' }, make('th', { scope: 'col' }, 'Package'), was, then)), rows));
  list.setAttribute('role', 'region');
  const kept = make('p', { id: 'upKept', className: 'cfg-hint', hidden: true });
  const system = make('section', { id: 'upSystem', className: 'panel', hidden: true }, make('h2', {}, 'System update'), sysSaid, list, kept,
                      make('div', { className: 'toolbar' }, sysCheck, sysApply),
                      make('p', { className: 'cfg-hint' }, 'Newer versions of the packages of Raspberry Pi OS that are on this unit, with the system’s own package tool. ' +
                           'It shows what would change first, and installs nothing before you say so.'));

  const help = make('details', { id: 'upHelp', className: 'howto', hidden: true }, make('summary', {}, 'How updating works, and how to go back'), make('div', { className: 'howto-body' },
    P(B('Nothing starts by itself.'), ' Every step is a button, and one thing goes on at a time: no software update begins during a system update, nor the other way around.'),
    P(B('Software update.'), ' An update is taken only when every file in it has the checksum on its list, when it brings no file from outside the program’s own places, and when it is newer ' +
      'than the version on this unit. Otherwise it is refused, and nothing changes.'),
    P(B('If applying is interrupted'), ' (the power goes, or the unit is restarted), the previous files are the ones that run. The new ones are written beside them and moved into place at the very end. ' +
      'If that does not get to its end, the previous files are put back: at the latest when the unit starts again, before the hotspot program does. Then check, download and apply once more.'),
    P(B('To go back'), ' to the version from before the last update, open a shell on this unit (SSH is on the ', A('/setup/', 'System page'), '), type ',
      make('code', {}, 'sudo smartspot-helper update-back'), ' and restart the unit.'),
    P(B('System update.'), ' What is installed is exactly the list you have seen. If there is another list by then, that one is shown and nothing is installed. A package that needs others which are not on this unit, ' +
      'such as a new kernel, stays as it is. There is no way back from a system update. If it is interrupted, check again and update again: it first finishes what was left.')));

  const page = make('div', { id: 'page-update', hidden: true },
                    make('section', { id: 'upSoftware', className: 'panel' }, make('h2', {}, 'Software update'),
                         make('dl', { className: 'facts' }, make('dt', {}, 'Running version'), runs, nextName, next), restart, away, softSaid, softBar, softWhat, sign),
                    system, help);
  document.querySelector('footer').before(page);

  /* ---- how things stand ---- */
  function say(e, text, look) {                             /* touched only when it changes: a screen reader says it then */
    if (e.textContent !== text) e.textContent = text;
    e.className = 'cal-result' + (look ? ' ' + look : '');
    e.hidden = !text;
  }
  function state(kind) {                                    /* one of the two, in words */
    const s = is[kind], doing = DOING[kind][s.state];
    if (doing) return [doing.replace('version %', s.version ? 'version ' + s.version : 'it'), ''];
    if (no[kind]) return [no[kind], 'bad'];
    if (is.busy && is.busy !== kind) return [WHOSE[is.busy], ''];
    return [s.said, LOOKS[s.state] || ''];
  }
  function draw() {
    const mine = !!(is && token), free = mine && !lost && !sending && !is.busy;
    say(away, lost, 'bad');
    runs.textContent = !is ? '…' : is.running || (mine ? 'none: the hotspot program is not running' : 'not known right now');
    nextName.hidden = next.hidden = !(mine && is.installed && is.installed !== is.running);
    next.textContent = mine ? is.installed : '';
    restart.hidden = !(mine && is.restart);
    document.getElementById('upRestartWhy').textContent = mine && is.restart ? `Version ${is.installed} is in place, and ${is.running} runs until this unit is restarted.` : '';
    sign.hidden = !is || mine;
    for (const e of [softBar, softWhat, system, help]) e.hidden = !mine;
    if (!mine) { say(softSaid, ''); return; }
    const s = is.software, y = is.system, n = y.packages.length;
    say(softSaid, ...(is.restart && !no.software && !is.busy && LOOKS[s.state] === 'good' && s.state !== 'ready' ? [''] : state('software')));   /* (the line above says it) */
    say(sysSaid, ...state('system'));
    for (const b of [check, fetchIt, apply, sysCheck, sysApply]) b.disabled = !free;
    fetchIt.hidden = s.state !== 'available'; fetchIt.textContent = 'Download ' + s.version;
    apply.hidden = s.state !== 'ready'; apply.textContent = 'Apply ' + s.version;
    sysApply.hidden = y.state !== 'listed'; sysApply.textContent = n === 1 ? 'Update this package' : n ? `Update these ${n} packages` : 'Finish the earlier update';
    list.hidden = !n;
    [was.textContent, then.textContent] = y.state === 'done' ? ['Before', 'Now'] : ['Now', 'New'];
    list.setAttribute('aria-label', y.state === 'done' ? 'Packages that were updated' : 'Packages that would be updated');
    const now = JSON.stringify(y.packages);
    if (rows.shows !== now) { rows.shows = now; rows.replaceChildren(...y.packages.map(p => make('tr', {}, ...p.map(t => make('td', {}, t))))); }
    kept.hidden = !y.kept.length;
    kept.textContent = y.kept.length ? 'These stay as they are: ' + y.kept.join(', ') : '';
  }

  /* ---- the unit ---- */
  function look() {
    clearTimeout(timer);
    const mine = ++turn;
    return fetch(URL_, { cache: 'no-store', credentials: 'same-origin' }).then(r => r.json()).catch(() => null).then(m => {
      if (mine !== turn) return;                            /* it was asked again meanwhile */
      if (m && m.ok) { is = m; token = m.token || ''; lost = ''; } else lost = (m && m.error) || 'This unit does not answer right now. It is asked again…';
      draw();
      if (open) timer = setTimeout(look, lost || is.busy || (!token && !is.running) ? SOON : LATER);
    });
  }
  function press(kind, op, of) {
    if (sending || !token) return;                          /* one at a time: a second click does nothing; and a guest has nothing to send */
    sending = true; no.software = no.system = ''; draw();
    const body = `token=${encodeURIComponent(token)}&op=${encodeURIComponent(op)}&of=${encodeURIComponent(of())}`;
    fetch(URL_, { method: 'POST', cache: 'no-store', credentials: 'same-origin', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body })
      .then(r => r.json().catch(() => ({ ok: false, error: r.status === 403 ? 'You are signed out of this unit. Nothing was done.' : 'The unit did not answer as expected.' })))
      .catch(() => ({ ok: false, error: 'The unit did not answer. Try again in a moment.' }))
      .then(m => { sending = false; if (!m.ok) no[kind] = m.error || 'That did not work.'; return look(); });
  }

  /* Which tab is open is app.js's business (it may ask first whether to save something): the button says it. */
  function turned() {
    const now = tab.classList.contains('active');
    if (now === open) return;
    open = now; page.hidden = !open;
    if (open) { draw(); look(); } else clearTimeout(timer);
  }
  new MutationObserver(turned).observe(tab, { attributes: true, attributeFilter: ['class'] });
  turned();
})();
