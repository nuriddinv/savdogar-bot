// Общее состояние: кто вошёл, что сохранено на устройстве, навигация и отправка операций.
import * as L from './logic.js';
import { call, newOpId, userId } from './api.js';
import { el, button, errorText, haptic } from './ui.js';
import { icon } from './icons.js';
import { t } from './i18n.js';
import { stopScanner } from './scanner.js';

const KEY = `dokon_${userId}`;

export const app = {
  me: null,
  store: { cart: L.emptyCart(), pending: null, drafts: {} },
  root: null,
  generation: 0,
  done: {}, // что делать после успешной операции: {path: (result, body) => void}
};

export function load() {
  try { app.store = L.restoreStore(localStorage.getItem(KEY)); } catch { /* хранилище недоступно */ }
}
export function save() {
  try { localStorage.setItem(KEY, JSON.stringify(app.store)); } catch { /* не критично */ }
}

export const isOwner = () => app.me.role === 'owner';
export const rateToday = () => (app.me.mode === 'usd' ? app.me.rate.today : null);

export async function refreshMe() {
  app.me = await call('me');
  return app.me;
}

// Показать экран. render получает функцию alive(): ответ сервера мог прийти после ухода с экрана.
export function go(render, tab) {
  stopScanner();
  app.generation += 1;
  const mine = app.generation;
  const page = el('main');
  app.root.replaceChildren(page);
  if (tab !== undefined) app.tab = tab;
  app.paintTabs();
  window.scrollTo(0, 0);
  render(page, () => mine === app.generation);
}

export function toast(text, kind = 'ok') {
  const node = document.getElementById('toast');
  node.textContent = text;
  node.className = `toast ${kind}`;
  node.hidden = false;
  clearTimeout(node.timer);
  node.timer = setTimeout(() => { node.hidden = true; }, kind === 'bad' ? 5000 : 2500);
}

export function fail(error) {
  haptic('error');
  toast(errorText(error), 'bad');
}

export function modal(...children) {
  const sheet = el('div', { class: 'sheet', role: 'dialog' }, ...children);
  const node = el('div', { class: 'modal' }, sheet);
  document.body.append(node);
  return () => node.remove();
}

export function ask(text, onYes, extra) {
  const close = modal(
    el('h2', { text }), extra || null,
    button(t('confirm'), () => { close(); onYes(); }),
    button(t('back'), () => close(), 'secondary'),
  );
}

// ---- изменяющие операции: сначала сохраняем на устройстве, потом отправляем
let sending = false;

export async function submit(path, fields, onRejected) {
  if (sending || app.store.pending) return;
  app.store.pending = { path, body: { ...fields, op_id: newOpId() } };
  save();
  await sendPending(onRejected);
}

export async function sendPending(onRejected) {
  if (sending || !app.store.pending) return;
  sending = true;
  const { path, body } = app.store.pending;
  const close = modal(el('p', { class: 'big-text', text: t('sending') }));
  try {
    const result = await call(path, body);
    L.finishOperation(app.store, path);
    save();
    close();
    haptic('success');
    // повтор после сбоя запуска: данных о пользователе ещё нет
    if (!app.me) { location.reload(); return; }
    app.done[path](result, body);
  } catch (error) {
    close();
    haptic('error');
    if (L.outcome(error.status) === 'rejected') {
      app.store.pending = null;
      save();
      if (!app.me) location.reload();
      else if (onRejected) onRejected(error);
      else { app.home(); fail(error); }
    } else {
      pendingScreen(error);
    }
  } finally {
    sending = false;
  }
}

export function pendingScreen(error) {
  go((page) => {
    page.append(
      el('div', { class: 'center' }, el('div', { class: 'stamp warn' }, icon('warn')), el('p', { text: t('unknown') }),
        error ? el('p', { class: 'error', text: errorText(error) }) : null),
      button(t('retry'), () => sendPending()),
      // сервер сломался на этой операции или доступ изменился: даём выйти, но только осознанно
      error && (error.status === 500 || error.status === 403) ? button(t('discard'), () => ask(t('discard_confirm'), () => {
        app.store.pending = null;
        save();
        if (app.me) app.home(); else location.reload();
      }), 'link') : '',
    );
  });
}
