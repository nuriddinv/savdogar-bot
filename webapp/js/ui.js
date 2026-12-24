// Маленькие помощники DOM. Данные вставляются только через textContent.
import { t } from './i18n.js';
import * as L from './logic.js';
import { icon } from './icons.js';

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key in node && typeof value !== 'string') node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export const button = (label, onclick, cls = '') => el('button', { type: 'button', class: cls, text: label, onclick });

// кнопка с иконкой; без visible подпись слышит только экранный диктор
export function iconButton(name, label, onclick, cls = '', visible = false) {
  return el('button', { type: 'button', class: `with-ico ${cls}`, 'aria-label': visible ? null : label, onclick },
    icon(name), visible ? el('span', { text: label }) : null);
}

// шапка экрана: назад, заголовок, действия
export const header = (title, onBack, ...actions) => el('header', { class: 'head' },
  onBack ? iconButton('back', t('back'), onBack, 'icon-btn') : null, el('h2', { text: title }), ...actions);

let fieldSeq = 0;
export function input(label, props = {}) {
  const id = `f${(fieldSeq += 1)}`;
  const box = el('input', { id, autocomplete: 'off', ...props });
  return { box, node: el('div', { class: 'field' }, el('label', { for: id, text: label }), box) };
}

export function select(label, options, value, onchange) {
  const id = `f${(fieldSeq += 1)}`;
  const box = el('select', { id, onchange }, options.map(([v, text]) => el('option', { value: v, text })));
  box.value = String(value);
  return { box, node: el('div', { class: 'field' }, el('label', { for: id, text: label }), box) };
}

export const row = (label, value, cls = '') => el('div', { class: `kv ${cls}` },
  el('span', { class: 'k', text: label }), el('span', { class: 'v', text: value }));

export const empty = (title, hint, ico) => el('div', { class: 'empty' }, ico ? icon(ico) : null,
  el('p', { class: 'empty-title', text: title }), hint ? el('p', { class: 'hint', text: hint }) : null);

export function errorText(error) {
  const key = `err_${error.code}`;
  const text = t(key);
  return text === key ? t('err_internal') : text;
}

export const sumText = (v) => `${L.formatSum(v)} ${t('sum')}`;
// сумма в базовой валюте магазина
export const baseText = (v, mode) => (mode === 'usd' ? L.formatUsd(v) : sumText(v));
export const qtyText = (v, unit) => `${L.formatQty(v)} ${t(unit)}`;

export function haptic(kind) {
  try { window.Telegram.WebApp.HapticFeedback.notificationOccurred(kind); } catch { /* не в Telegram */ }
}
