// Выбор товара: камера, код или название.
import * as L from '../logic.js';
import { call } from '../api.js';
import { el, iconButton, input, empty, baseText, qtyText, haptic } from '../ui.js';
import { t } from '../i18n.js';
import { scanner } from '../scanner.js';
import { app, fail } from '../state.js';

export function productRow(product, onclick) {
  return el('button', { type: 'button', class: 'list-item', onclick },
    el('span', { class: 'li-title', text: product.name }),
    el('span', { class: 'li-side', text: baseText(product.price, app.me.mode) }),
    el('span', { class: 'li-sub', text: `${t('stock')}: ${qtyText(product.stock, product.unit)}` }),
  );
}

// onProduct(product), onUnknown(code)
export function picker(onProduct, onUnknown) {
  const results = el('div', { class: 'results' });
  const field = input(t('search'), { type: 'search', enterkeyhint: 'search', maxlength: '64', placeholder: t('search') });
  let busy = false;
  const waiting = []; // коды, считанные, пока сервер отвечает на предыдущий

  async function byCode(code) {
    if (busy) { waiting.push(code); return; }
    busy = true;
    try {
      const { items } = await call('products/by_code', { code });
      if (!results.isConnected) return;
      results.replaceChildren();
      if (items.length) onProduct(items[0]);
      else { haptic('error'); onUnknown(code); }
    } catch (error) { fail(error); } finally {
      busy = false;
      if (results.isConnected && waiting.length) byCode(waiting.shift());
    }
  }

  async function search() {
    const text = field.box.value.trim();
    if (!text) { results.replaceChildren(); return; }
    try {
      const { items } = await call('products/list', { q: text });
      if (!results.isConnected) return;
      const exact = items.find((p) => p.active && p.barcode === L.normBarcode(text));
      if (exact) { field.box.value = ''; results.replaceChildren(); onProduct(exact); return; }
      if (!items.length && /^\d{4,32}$/.test(text)) { results.replaceChildren(); onUnknown(text); return; }
      results.replaceChildren(...(items.length
        ? items.filter((p) => p.active).slice(0, 20).map((p) => productRow(p, () => {
          field.box.value = '';
          results.replaceChildren();
          onProduct(p);
        }))
        : [empty(t('not_found'))]));
    } catch (error) { fail(error); }
  }

  field.box.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); search(); } });
  const camera = scanner(byCode);
  const node = el('div', { class: 'picker' }, camera.node,
    el('div', { class: 'search' }, field.node, iconButton('search', t('find'), search, 'find')), results);
  return { node, autostart: camera.autostart };
}
