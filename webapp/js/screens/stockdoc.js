// Приход, инвентаризация, списание: один список строк, разные поля.
import * as L from '../logic.js';
import { call } from '../api.js';
import { el, button, iconButton, input, empty, qtyText, header } from '../ui.js';
import { t } from '../i18n.js';
import { app, save, go, toast, fail, submit, ask } from '../state.js';
import { picker } from './picker.js';
import { productForm } from './products.js';
import { holdLastCode } from '../scanner.js';

const TITLES = { receipt: 'tab_receipt', inventory: 'inventory', writeoff: 'writeoff' };

function addLine(kind, product) {
  const lines = (app.store.drafts[kind] ||= []);
  let line = lines.find((x) => x.id === product.id);
  if (!line) {
    line = {
      id: product.id, name: product.name, unit: product.unit, stock: product.stock, qty: '',
      cost: product.cost ? L.inputMoney(product.cost, app.me.mode) : '', price: '',
    };
    lines.unshift(line);
  }
  // повторный скан штучного товара в приходе и инвентаризации увеличивает количество
  if (line.unit === 'pcs') line.qty = String((Number(line.qty) || 0) + 1);
  line.stock = product.stock;
  save();
}

// из корзины: «нет остатка» -> приход этого товара
export async function receiptFor(productId) {
  try {
    const { items } = await call('products/list', { ids: [productId] });
    const product = items[0];
    if (product) addLine('receipt', product);
    go(stockScreen('receipt'), 'receipt');
  } catch (error) { fail(error); }
}

export const stockScreen = (kind) => (page) => {
  const { mode } = app.me;
  const lines = (app.store.drafts[kind] ||= []);
  const list = el('div');
  const note = input(t('note'), { maxlength: '200' });
  const saveButton = button(t('save'), confirmSave, 'primary-big');

  function field(line, key, label) {
    const f = input(label, { value: line[key], inputmode: 'decimal', maxlength: '14' });
    f.box.addEventListener('input', () => { line[key] = f.box.value; save(); });
    return f.node;
  }

  function paint() {
    list.replaceChildren(...lines.map((line) => el('div', { class: 'line' },
      el('div', { class: 'line-head' }, el('span', { class: 'li-title', text: line.name }),
        iconButton('close', t('del'), () => { lines.splice(lines.indexOf(line), 1); save(); paint(); }, 'icon-btn')),
      el('div', { class: 'hint', text: `${t('stock')}: ${qtyText(line.stock, line.unit)}` }),
      el('div', { class: 'pair' },
        field(line, 'qty', `${t(kind === 'inventory' ? 'counted' : 'qty')}, ${t(line.unit)}`),
        kind === 'receipt' ? field(line, 'cost', t(mode === 'usd' ? 'buy_cost_usd' : 'buy_cost_uzs')) : null),
      kind === 'receipt' ? field(line, 'price', t('new_price')) : null,
    )));
    if (!lines.length) list.replaceChildren(empty(t('lines_empty'), null, kind));
    saveButton.hidden = !lines.length;
    note.node.hidden = kind !== 'writeoff' || !lines.length;
  }

  function confirmSave() {
    const out = [];
    for (const line of lines) {
      const qty = L.parseQty(line.qty, line.unit);
      if (qty === null || (qty === 0 && kind !== 'inventory')) { toast(`${line.name}: ${t('check_fields')}`, 'bad'); return; }
      if (kind === 'inventory') out.push({ product_id: line.id, counted: qty });
      else if (kind === 'writeoff') out.push({ product_id: line.id, qty });
      else {
        const cost = L.parsePrice(line.cost, mode);
        const price = line.price.trim() ? L.parsePrice(line.price, mode) : null;
        if (cost === null || (line.price.trim() && price === null)) { toast(`${line.name}: ${t('check_fields')}`, 'bad'); return; }
        out.push({ product_id: line.id, qty, cost, price });
      }
    }
    const fields = kind === 'writeoff' ? { lines: out, note: note.box.value.trim() } : { lines: out };
    ask(`${t(TITLES[kind])}: ${out.length}`, () => submit(kind, fields, fail));
  }

  const search = picker(
    (product) => {
      // в поиске владельца есть себестоимость, по коду — тоже
      addLine(kind, product);
      paint();
    },
    (code) => {
      const here = () => go(stockScreen(kind), app.tab);
      go((p, a) => productForm(p, a, { barcode: code, noInitial: true }, (saved) => {
        addLine(kind, { ...saved, cost: 0 });
        holdLastCode();
        here();
      }, here));
    },
  );
  page.append(header(t(TITLES[kind]), kind === 'receipt' ? null : () => go(app.moreScreen, 'more')), search.node, list, note.node, saveButton);
  paint();
  search.autostart();
};

for (const kind of Object.keys(TITLES)) {
  app.done[kind] = () => {
    delete app.store.drafts[kind];
    save();
    toast(t('saved'));
    go(stockScreen(kind), app.tab);
  };
}
