// Запросы к серверу. Повторы и решение «что делать с ошибкой» — в logic.js.
import { withRetry } from './logic.js';

const tg = window.Telegram && window.Telegram.WebApp;
const devId = new URLSearchParams(location.search).get('dev');

export const userId = (tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.id)
  || devId || 0;
const auth = tg && tg.initData ? `tma ${tg.initData}` : devId ? `dev ${devId}` : '';
export const hasAuth = Boolean(auth);

export let onWait = () => {};
export function setOnWait(fn) { onWait = fn; }

async function once(path, body) {
  const control = new AbortController();
  const timer = setTimeout(() => control.abort(), 25000);
  let response;
  let data;
  try {
    response = await fetch(`/api/${path}`, {
      method: 'POST',
      headers: { Authorization: auth, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: control.signal,
    });
    data = await response.json();
  } catch {
    // 502 от прокси приходит не в JSON; при 2xx без тела результат неизвестен
    const status = response && !response.ok ? response.status : 0;
    throw Object.assign(new Error('network'), { status, code: 'network', extra: {} });
  } finally {
    clearTimeout(timer);
  }
  if (!response.ok) {
    const error = (data && data.error) || { code: 'internal' };
    throw Object.assign(new Error(error.code), { status: response.status, code: error.code, extra: error });
  }
  return data;
}

export async function call(path, body = {}) {
  try {
    return await withRetry(() => once(path, body), () => onWait(true));
  } finally {
    onWait(false);
  }
}

export function newOpId() {
  const bytes = crypto.getRandomValues(new Uint8Array(12));
  return 'op_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}
