import * as L from '../logic.js';
import { call } from '../api.js';
import { el, button, iconButton, input, select, empty, header } from '../ui.js';
import { t } from '../i18n.js';
import { app, go, toast, fail, submit, isOwner, rateToday } from '../state.js';
import { picker, productRow } from './picker.js';
import { scanner } from '../scanner.js';

let lowOnly = false;

export function productsScreen(page, alive) {
  const list = el('div', { class: 'sheet-list' }, el('p', { class: 'hint', text: t('loading') }));
  const filter = input(t('search'), { type: 'search', maxlength: '64', placeholder: t('search') });
  filter.node.classList.add('quiet');
  let items = [];
  let request = 0;
  let timer = null;

  function open(product) {
    if (isOwner()) go((p, a) => productForm(p, a, product));
  }
  function paint() {
    const shown = items;
    list.replaceChildren(...shown.map((p) => {
      const node = productRow(p, () => open(p));
      if (p.min_qty > 0 && p.stock <= p.min_qty) node.classList.add('low');
      if (!p.active) node.append(el('span', { class: 'li-sub', text: t('p_hidden') }));
      const uzs = app.me.mode === 'usd' ? L.toUzs(p.price, 'usd', rateToday()) : null;
      const extra = [];
      if (uzs !== null) extra.push(`${L.formatSum(uzs)} ${t('sum')}`);
      if (isOwner() && p.cost > 0) extra.push(`${t('markup')}: ${Math.round((p.price - p.cost) * 100 / p.cost)}%`);
      if (extra.length) node.append(el('span', { class: 'li-sub right', text: extra.join(' · ') }));
      return node;
    }));
    if (!shown.length) {
      list.replaceChildren(filter.box.value.trim() || lowOnly || !isOwner()
        ? empty(t('not_found')) : empty(t('no_products'), t('no_products_hint'), 'products'));
    }
  }

  // ищет сервер: товаров может быть больше, чем помещается в один ответ
  async function find() {
    request += 1;
    const mine = request;
    try {
      const data = await call('products/list', { low: lowOnly, q: filter.box.value.trim() });
      if (!alive() || mine !== request) return;
      items = data.items;
      paint();
      if (data.more) list.append(el('p', { class: 'hint', text: t('more_products') }));
    } catch (error) { fail(error); }
  }
  filter.box.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(find, 300); });
  page.append(
    header(t('tab_products'), null, isOwner()
      ? iconButton('plus', t('new_product'), () => go((p, a) => productForm(p, a, {})), 'add') : null),
    filter.node,
    el('div', { class: 'chips' },
      button(t('all_products'), () => { lowOnly = false; go(productsScreen, 'products'); }, lowOnly ? 'chip' : 'chip on'),
      button(t('low_only'), () => { lowOnly = true; go(productsScreen, 'products'); }, lowOnly ? 'chip on' : 'chip')),
    list,
  );
  find();
}

// product: {} для нового, {barcode} для неизвестного кода. after(товар) — куда вернуться после сохранения.
export function productForm(page, alive, product, after, onBack) {
  const { mode } = app.me;
  const isNew = !product.id;
  // из прихода и инвентаризации начальный остаток не спрашиваем: количество вводят в документе
  const withInitial = isNew && !product.noInitial;
  const unit = product.unit || 'pcs';
  const money = (value) => (value ? L.inputMoney(value, mode) : '');
  const name = input(t('p_name'), { value: product.name || '', maxlength: '120' });
  const barcode = input(t('p_barcode'), { value: product.barcode || '', maxlength: '32' });
  const unitSelect = select(t('p_unit'), [['pcs', t('pcs')], ['kg', t('kg')]], unit);
  const price = input(t(mode === 'usd' ? 'p_price_usd' : 'p_price_uzs'), { value: money(product.price), inputmode: 'decimal' });
  const cost = input(t(mode === 'usd' ? 'p_cost_usd' : 'p_cost_uzs'), { value: money(product.cost), inputmode: 'decimal' });
  const min = input(t('p_min'), { value: product.min_qty ? L.formatQty(product.min_qty) : '', inputmode: 'decimal' });
  const initial = input(t('p_initial'), { inputmode: 'decimal' });
  const active = el('input', { type: 'checkbox', id: 'active', checked: product.active !== false });
  const hint = el('p', { class: 'hint' });

  function paintHint() {
    const p = L.parsePrice(price.box.value, mode);
    const c = L.parsePrice(cost.box.value, mode);
    const parts = [];
    if (p !== null && mode === 'usd' && rateToday()) parts.push(`${L.formatSum(L.toUzs(p, mode, rateToday()))} ${t('sum')}`);
    if (p !== null && c) parts.push(`${t('markup')}: ${Math.round((p - c) * 100 / c)}%`);
    hint.textContent = parts.join(' · ');
  }
  price.box.addEventListener('input', paintHint);
  cost.box.addEventListener('input', paintHint);
  paintHint();

  const camera = el('div');
  const scanButton = iconButton('camera', t('scan_code'), () => {
    const cam = scanner((code) => { barcode.box.value = code; camera.replaceChildren(); });
    camera.replaceChildren(cam.node);
    cam.autostart();
  }, 'secondary', true);

  function store() {
    const u = unitSelect.box.value;
    const fields = {
      id: product.id || null, name: name.box.value.trim(), barcode: barcode.box.value.trim(), unit: u,
      price: L.parsePrice(price.box.value, mode), cost: L.parsePrice(cost.box.value || '0', mode),
      min_qty: L.parseQty(min.box.value || '0', u), initial_qty: withInitial ? L.parseQty(initial.box.value || '0', u) : 0,
      active: active.checked,
    };
    if (!fields.name) { toast(t('err_bad_name'), 'bad'); return; }
    if (fields.price === null || fields.cost === null) { toast(t('err_bad_price'), 'bad'); return; }
    if (fields.min_qty === null || fields.initial_qty === null) { toast(t('err_bad_qty'), 'bad'); return; }
    app.afterProduct = after ? (id) => after({
      id, name: fields.name, barcode: fields.barcode, unit: u, price: fields.price, stock: fields.initial_qty,
    }) : null;
    submit('products/save', fields, fail);
  }

  page.append(...[
    header(t(isNew ? 'new_product' : 'edit_product'), () => (onBack ? onBack() : go(productsScreen, 'products'))),
    name.node, barcode.node, scanButton, camera, unitSelect.node,
    el('div', { class: 'pair' }, price.node, cost.node), hint,
    el('div', { class: 'pair' }, min.node, withInitial ? initial.node : null),
    isNew ? null : el('p', { class: 'hint', text: `${t('stock')}: ${L.formatQty(product.stock)} ${t(unit)}` }),
    el('label', { class: 'check', for: 'active' }, active, el('span', { text: t('p_active') })),
    button(t('save'), store, 'primary-big'),
  ].filter(Boolean));
}

app.done['products/save'] = (result) => {
  toast(t('saved'));
  const after = app.afterProduct;
  app.afterProduct = null;
  if (after) after(result.id); else go(productsScreen, 'products');
};
