import * as L from '../logic.js';
import { call } from '../api.js';
import { icon } from '../icons.js';
import { el, button, iconButton, input, select, row, empty, sumText, baseText, qtyText, haptic } from '../ui.js';
import { t } from '../i18n.js';
import { app, save, go, toast, modal, fail, submit, refreshMe, isOwner, rateToday } from '../state.js';
import { picker } from './picker.js';
import { productForm } from './products.js';
import { receiptFor } from './stockdoc.js';
import { rateScreen } from './rate.js';
import { holdLastCode } from '../scanner.js';

const METHODS = ['cash_uzs', 'cash_usd', 'card', 'debt'];
let problem = null; // строка, на которой сервер отклонил продажу

export function addToCart(product) {
  const why = L.addItem(app.store.cart, product, app.me.allow_negative);
  save();
  if (why) {
    haptic('error');
    toast(`${product.name}: ${t(`err_${why}`)}`, 'bad');
    problem = { id: product.id, code: why, product };
  } else {
    haptic('success');
    problem = null;
  }
}

async function refreshCart() {
  if (!app.store.cart.items.length) return;
  const { items } = await call('products/list', { ids: app.store.cart.items.map((x) => x.id) });
  const byId = new Map(items.map((p) => [p.id, p]));
  for (const line of app.store.cart.items) {
    const fresh = byId.get(line.id);
    if (fresh) Object.assign(line, { price: fresh.price, stock: fresh.stock, name: fresh.name });
  }
  save();
}

export function saleScreen(page, alive) {
  const cart = app.store.cart;
  const { mode, round_step: step } = app.me;
  const lines = el('div');
  const paper = el('section', { class: 'paper' });
  const dock = el('div', { class: 'dock' });
  const totalBox = el('div', { class: 'total', 'aria-live': 'polite' });
  const methods = el('div', { class: 'chips pay', role: 'group', 'aria-label': t('pay_method') });
  const debtBox = el('div');
  const sell = button(t('sell'), confirmSale, 'primary-big');

  function paintTotal() {
    const total = L.totals(cart.items, mode, rateToday(), step);
    totalBox.replaceChildren(el('span', { text: t('total') }));
    if (total) {
      totalBox.append(el('span', { class: 'total-sum' }, sumText(total.uzs),
        mode === 'usd' ? el('small', { text: L.formatUsd(total.usd) }) : null));
      sell.textContent = `${t('sell')} · ${cart.method
        ? baseOrUzs(cart.method, total) : sumText(total.uzs)}`;
    } else {
      totalBox.append(el('span', { class: 'total-sum', text: t('err_rate_required') }));
      sell.textContent = t('sell');
    }
    // без способа оплаты кнопка показывает итог и ведёт к выбору
    if (!cart.method && total) sell.textContent = `${sumText(total.uzs)} · ${t('pick_method')}`;
    sell.disabled = Boolean(cart.method) && !L.canSell(cart, mode, rateToday());
    dock.hidden = !cart.items.length;
    page.classList.toggle('has-dock', !dock.hidden);
    totalBox.hidden = !cart.items.length;
    debtBox.hidden = !cart.items.length || cart.method !== 'debt';
  }

  function baseOrUzs(method, total) {
    const paid = L.paidAmount(method, mode, total);
    if (method === 'cash_usd' || (method === 'debt' && mode === 'usd')) return L.formatUsd(paid);
    return sumText(paid);
  }

  function paintMethods() {
    methods.replaceChildren(...METHODS.filter((m) => mode === 'usd' || m !== 'cash_usd').map((m) => iconButton(m, t(m), () => {
      cart.method = m;
      save();
      paintMethods();
      paintTotal();
      if (m === 'debt') paintDebt().then(() => debtBox.scrollIntoView({ block: 'center', behavior: 'smooth' }));
    }, cart.method === m ? 'pay-chip on' : 'pay-chip', true)));
  }

  async function paintDebt() {
    let customers = [];
    try { customers = (await call('debts/list')).items; } catch (error) { fail(error); }
    if (!alive()) return;
    if (cart.customerId && !customers.some((c) => c.id === cart.customerId)) cart.customerId = null;
    const name = input(t('customer_name'), { value: cart.customerName, maxlength: '80' });
    const phone = input(t('customer_phone'), { value: cart.customerPhone, type: 'tel', maxlength: '32' });
    const fresh = el('div', {}, name.node, phone.node);
    fresh.hidden = Boolean(cart.customerId);
    name.box.addEventListener('input', () => { cart.customerName = name.box.value; save(); paintTotal(); });
    phone.box.addEventListener('input', () => { cart.customerPhone = phone.box.value; save(); });
    const choose = select(t('customer'),
      [['', t('customer_new')], ...customers.map((c) => [String(c.id), `${c.name} · ${baseText(c.balance, mode)}`])],
      cart.customerId || '', (e) => {
        cart.customerId = e.target.value ? Number(e.target.value) : null;
        fresh.hidden = Boolean(cart.customerId);
        save();
        paintTotal();
      });
    debtBox.replaceChildren(choose.node, fresh);
  }

  function lineNode(item) {
    const bad = problem && problem.id === item.id;
    const box = el('div', { class: bad ? 'line bad' : 'line' });
    const change = (milli) => {
      const why = L.setQty(cart, item.id, milli, app.me.allow_negative);
      if (why) { toast(t(`err_${why}`), 'bad'); problem = { id: item.id, code: why }; } else problem = null;
      save();
      paintLines();
    };
    const qty = el('input', {
      class: 'qty', value: L.formatQty(item.qty).replace(/ /g, ''), inputmode: 'decimal',
      'aria-label': t('qty'), onchange: (e) => change(L.parseQty(e.target.value, item.unit)),
    });
    const shown = L.toUzs(item.price, mode, rateToday());
    const price = input(t('unit_price'), {
      value: item.priceUzs === null ? '' : String(item.priceUzs), inputmode: 'numeric', maxlength: '12',
      placeholder: shown === null ? '' : L.formatSum(shown),
    });
    price.node.classList.add('price');
    const lineSum = el('span', { class: 'line-sum' });
    const paintSum = () => {
      const one = L.totals([item], mode, rateToday(), 1);
      lineSum.textContent = one ? L.formatSum(one.uzs) : '';
      price.node.classList.toggle('changed', item.priceUzs !== null);
    };
    price.box.addEventListener('input', () => {
      L.setPriceUzs(cart, item.id, price.box.value);
      problem = null;
      box.className = 'line';
      save();
      paintSum();
      paintTotal();
    });
    paintSum();
    box.append(
      el('div', { class: 'line-head' }, el('span', { class: 'li-title', text: item.name }), lineSum),
      el('div', { class: 'line-stock', text: `${t('stock')}: ${qtyText(item.stock, item.unit)}` }),
      el('div', { class: 'line-edit' },
        el('div', { class: 'stepper' },
          button('−', () => change(item.qty - L.QTY), 'step'), qty,
          button('+', () => change(item.qty + L.QTY), 'step')),
        el('span', { class: 'times', text: '×' }), price.node,
        iconButton('close', t('del'), () => { L.removeItem(cart, item.id); save(); paintLines(); }, 'icon-btn')),
    );
    if (bad) {
      box.append(el('p', { class: 'error', text: t(`err_${problem.code}`) }));
      if (problem.code === 'no_stock' && isOwner()) box.append(addStockButton(item.id));
    }
    return box;
  }

  const addStockButton = (id) => button(t('add_stock'), () => receiptFor(id), 'secondary');

  function paintLines() {
    const nodes = cart.items.map(lineNode).reverse(); // последний скан сверху
    // товара без остатка ещё нет в корзине
    if (problem && problem.code === 'no_stock' && !cart.items.some((x) => x.id === problem.id) && problem.product) {
      nodes.unshift(el('div', { class: 'line bad' }, el('span', { class: 'li-title', text: problem.product.name }),
        el('p', { class: 'error', text: t('err_no_stock') }), isOwner() ? addStockButton(problem.id) : null));
    }
    if (!nodes.length) nodes.push(empty(t('cart_empty'), null, 'camera'));
    paper.classList.toggle('blank', !cart.items.length);
    lines.replaceChildren(...nodes);
    paintTotal();
  }

  function confirmSale() {
    const rate = rateToday();
    if (!cart.method) {
      methods.classList.remove('nudge');
      requestAnimationFrame(() => methods.classList.add('nudge'));
      haptic('warning');
      return;
    }
    if (!L.canSell(cart, mode, rate)) return;
    const body = L.salePayload(cart, mode, rate, step, '');
    delete body.op_id;
    const total = L.totals(cart.items, mode, rate, step);
    const close = modal(
      el('h2', { text: t('confirm_sale') }),
      el('p', { class: 'big-sum', text: baseOrUzs(cart.method, total) }),
      row(t('pay_method'), t(cart.method)),
      mode === 'usd' ? el('p', { class: 'hint', text: t('rate_line', { v: L.formatSum(rate) }) }) : null,
      button(t('confirm'), () => { close(); submit('sale', body, rejected); }, 'primary-big'),
      button(t('back'), () => close(), 'secondary'),
    );
  }

  async function rejected(error) {
    problem = error.extra.product_id ? { id: error.extra.product_id, code: error.code } : null;
    try {
      if (['rate_changed', 'rate_required', 'total_changed', 'no_stock'].includes(error.code)) {
        await refreshMe();
        await refreshCart();
      }
    } catch (e) { fail(e); }
    if (error.code === 'rate_required') { go(rateScreen); return; }
    go(saleScreen, 'sale');
    fail(error);
  }

  const search = picker(
    (product) => { addToCart(product); paintLines(); },
    (code) => {
      if (isOwner()) go((p, a) => productForm(p, a, { barcode: code }, (saved) => {
        addToCart(saved);
        holdLastCode();
        go(saleScreen, 'sale');
      }, app.home));
      else toast(`${t('not_found')}: ${code}`, 'bad');
    },
  );

  if (mode === 'usd') {
    page.append(iconButton('rate', rateToday() ? t('rate_today', { v: L.formatSum(rateToday()) }) : t('rate_q'),
      () => go(rateScreen), rateToday() ? 'rate-bar' : 'rate-bar warn', true));
  }
  paper.append(lines, totalBox, debtBox);
  dock.append(methods, sell);
  page.append(search.node, paper, dock);
  paintMethods();
  paintLines();
  if (cart.method === 'debt') paintDebt();
  search.autostart();
  if (cart.items.length) refreshCart().then(() => { if (alive()) paintLines(); }).catch(fail);
}

export function soldScreen(result) {
  go((page) => {
    const paid = result.method === 'cash_usd' || (result.method === 'debt' && result.mode === 'usd')
      ? L.formatUsd(result.paid) : sumText(result.paid);
    page.append(
      el('div', { class: 'printer' }),
      el('div', { class: 'print-window' }, el('section', { class: 'paper sold' },
        el('div', { class: 'stamp' }, icon('check')),
        el('h2', { text: t('sold') }),
        el('p', { class: 'hint', text: `${t('receipt_no', { n: result.sale_id })} · ${result.created_at.slice(11)}` }),
        ...result.items.map((i) => row(i.name, qtyText(i.qty, i.unit))),
        el('p', { class: 'big-sum', text: paid }),
        el('p', { class: 'hint', text: t(result.method) }))),
      button(t('new_sale'), () => go(saleScreen, 'sale'), 'primary-big'),
    );
  }, 'sale');
}

app.done.sale = (result) => {
  app.store.cart = L.emptyCart();
  problem = null;
  save();
  soldScreen(result);
};
