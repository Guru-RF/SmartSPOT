#!/usr/bin/env node
/* wsurl_test.js — where the dashboard's WebSocket goes (web/app.js, WS_URL): to the host the page came from, over wss://
   when the page came over https://, to /dashboard/ws behind the unit's setup pages and to / on the control port itself. A
   page with no host (opened as a file) goes to the control port's default bind, 127.0.0.1:9999 (src/config.c and
   config/smartspotd.conf.example, [control] bind), on the machine it was opened on, and never to a host named in app.js.

     node tests/web/wsurl_test.js

   The two lines of app.js that make the address are taken from the file as they are and run on their own, once per page. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const WEB = process.env.WEB_DIR || path.join(__dirname, '../../web');
const ROOT = process.env.SRC_DIR || path.join(__dirname, '../..');
const js = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8').split('\n');

let checks = 0, failed = 0;
function eq(got, want, text) {
  checks++;
  if (got !== want) { failed++; console.log(`FAIL ${text}: got ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`); }
}
const line = (start) => { const l = js.filter(x => x.startsWith(start)); eq(l.length, 1, `lines of app.js that start with "${start}"`); return l[0] || ''; };
const PROXIED = line('const PROXIED ='), WS_URL = line('const WS_URL =');
const url = (location) => vm.runInNewContext(`${PROXIED}\n${WS_URL}\nWS_URL`, { location });

eq(url({ protocol: 'http:', host: 'smartspot.local', pathname: '/dashboard/' }), 'ws://smartspot.local/dashboard/ws', 'behind the setup pages');
eq(url({ protocol: 'https:', host: 'unit.example.net', pathname: '/dashboard/' }), 'wss://unit.example.net/dashboard/ws', 'behind HTTPS');
eq(url({ protocol: 'http:', host: '192.0.2.10:9999', pathname: '/' }), 'ws://192.0.2.10:9999/', 'on the control port');
eq(url({ protocol: 'http:', host: '[2001:db8::1]:9999', pathname: '/index.html' }), 'ws://[2001:db8::1]:9999/', 'on the control port, IPv6');
eq(url({ protocol: 'file:', host: '', pathname: '/home/somebody/web/index.html' }), 'ws://127.0.0.1:9999/', 'a page opened as a file');

/* the fallback is the daemon's own default bind, as the daemon and the example configuration say it */
const conf = fs.readFileSync(path.join(ROOT, 'config/smartspotd.conf.example'), 'utf8');
const bind = (conf.match(/^bind\s*=\s*(\S+)/m) || [])[1];
const cdef = (fs.readFileSync(path.join(ROOT, 'src/config.c'), 'utf8').match(/control\.bind, sizeof cfg->control\.bind, "([^"]+)"\);/) || [])[1];
eq(bind, '127.0.0.1:9999', '[control] bind in the example configuration');
eq(cdef, '127.0.0.1:9999', 'the default bind in src/config.c');
eq(url({ protocol: 'file:', host: '', pathname: '/' }), `ws://${cdef}/`, 'the fallback is the default bind');

console.log(failed ? `wsurl_test: ${failed} of ${checks} checks failed` : `wsurl_test: all ${checks} checks pass`);
process.exit(failed ? 1 : 0);
