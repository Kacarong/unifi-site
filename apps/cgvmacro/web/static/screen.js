// 서버 크롬 화면 — noVNC 로 서버 가상 화면에 붙는다 (apps/cgvmacro/screen.py).
import { RFB, keysyms, KeyTable } from './vendor/novnc/novnc.min.js';

const $ = (id) => document.getElementById(id);
const WS_URL = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/cgvmacro/screen/ws`;

let rfb = null;
let control = true;
let retry = null;

function setState(text, cls = '') {
  $('state').textContent = text;
  $('state').className = cls;
}

function connect() {
  clearTimeout(retry);
  if (rfb) rfb.disconnect();
  setState('연결 중…');
  const conn = new RFB($('screen'), WS_URL, { shared: true });
  rfb = conn;
  rfb.scaleViewport = true;     // 휴대폰에서도 화면 전체가 보이게 줄인다
  rfb.resizeSession = false;    // 서버 화면 크기는 그대로 둔다
  rfb.viewOnly = !control;
  rfb.showDotCursor = true;
  rfb.addEventListener('connect', () => {
    if (rfb === conn) setState('연결됨', 'ok');
  });
  rfb.addEventListener('disconnect', (e) => {
    if (rfb !== conn) return; // '다시 연결'로 버린 이전 연결이 늦게 끊긴 것
    rfb = null;
    setState(e.detail.clean ? '연결 끊김' : '서버 화면에 붙지 못했습니다 — 잠시 뒤 다시 시도합니다', 'err');
    retry = setTimeout(connect, 3000);
  });
}

$('controlBtn').onclick = () => {
  control = !control;
  if (rfb) rfb.viewOnly = !control;
  $('controlBtn').textContent = control ? '조작 켜짐' : '보기만';
  $('controlBtn').classList.toggle('on', control);
  $('controlBtn').setAttribute('aria-pressed', String(control));
};

$('keysBtn').onclick = () => {
  const open = $('keys').classList.toggle('hidden') === false;
  $('keysBtn').setAttribute('aria-pressed', String(open));
  if (open) $('text').focus();
};

$('reconnectBtn').onclick = connect;

function sendKeysym(keysym) {
  if (!rfb || !control) return;
  rfb.sendKey(keysym, null);
}

$('keys').onsubmit = (e) => {
  e.preventDefault();
  for (const ch of $('text').value) sendKeysym(keysyms.lookup(ch.codePointAt(0)));
  $('text').value = '';
};

for (const btn of document.querySelectorAll('[data-key]')) {
  btn.onclick = () => sendKeysym(KeyTable[`XK_${btn.dataset.key}`]);
}

connect();
