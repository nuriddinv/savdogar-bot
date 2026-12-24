import * as L from '../logic.js';
import { call } from '../api.js';
import { icon } from '../icons.js';
import { el, button, input, select, row, empty, sumText, baseText, qtyText, header } from '../ui.js';
import { t, setLang, getLang, LANGS, LANG_NAMES } from '../i18n.js';
import { app, go, toast, fail, submit, ask, refreshMe, isOwner, rateToday } from '../state.js';
import { stockScreen } from './stockdoc.js';
import { rateScreen } from './rate.js';

const head = (title, to = moreScreen) => header(title, () => go(to, 'more'));
const loading = (cls = '') => el('div', { class: cls }, el('p', { class: 'hint', text: t('loading') }));
// сумма в валюте оплаты чека
const payText = (amount, method, mode) => (method === 'cash_usd' || (method === 'debt' && mode === 'usd')
  ? L.formatUsd(amount) : sumText(amount));

function menu(ico, label, onclick, value) {
  return el('button', { type: 'button', class: 'menu-item', onclick }, icon(ico), el('span', { class: 'menu-label', text: label }),
    value ? el('span', { class: 'menu-value', text: value }) : null, icon('next'));
}
const group = (title, ...items) => el('section', { class: 'group' }, el('h3', { text: title }),
  el('div', { class: 'sheet-list' }, ...items));

app.moreScreen = (page, alive) => moreScreen(page, alive);
export function moreScreen(page) {
  const open = (screen) => () => go(screen, 'more');
  const owner = isOwner();
  const usd = app.me.mode === 'usd';
  page.append(
    header(t('tab_more'), null),
    group(t('g_trade'),
      menu('sales', t('sales'), open(salesScreen())),
      menu('debt', t('debts'), open(debtsScreen)),
      usd ? menu('rate', t('rate'), open(rateScreen), rateToday() ? L.formatSum(rateToday()) : '—') : null,
      menu('close_day', t('close_day'), () => ask(t('close_day'), () => submit('day/close', {}, fail),
        el('p', { class: 'hint', text: t('close_confirm') })))),
    ...(owner ? [
      group(t('g_stock'),
        menu('inventory', t('inventory'), open(stockScreen('inventory'))),
        menu('writeoff', t('writeoff'), open(stockScreen('writeoff')))),
      group(t('g_shop'),
        menu('reports', t('reports'), open(reportsScreen('day'))),
        menu('sellers', t('sellers'), open(sellersScreen)),
        menu('settings', t('settings'), open(settingsScreen))),
    ] : []),
  );
  const lang = select(t('language'), LANGS.map((l) => [l, LANG_NAMES[l]]), getLang(), async (e) => {
    setLang(e.target.value);
    try { await call('lang', { lang: e.target.value }); await refreshMe(); } catch (error) { fail(error); }
    go(moreScreen, 'more');
  });
  page.append(lang.node, el('p', { class: 'hint', text: app.me.name }));
}

app.done['day/close'] = (result) => {
  if (result.sent) toast(t('day_closed')); else toast(t('day_closed_unsent'), 'bad');
  go(moreScreen, 'more'); };

// ---- чеки и возврат
const salesScreen = (day) => (page, alive) => {
  const date = input(t('date'), { type: 'date', value: day || app.me.today });
  date.box.addEventListener('change', () => go(salesScreen(date.box.value), 'more'));
  const list = loading('sheet-list');
  page.append(head(t('sales')), date.node, list);
  call('sales/list', { day: day || null }).then(({ items }) => {
    if (!alive()) return;
    list.replaceChildren(...items.map((s) => el('button', {
      type: 'button', class: 'list-item', onclick: () => go(saleCard(s.sale_id), 'more'),
    },
    el('span', { class: 'li-title', text: `№${s.sale_id} · ${s.created_at.slice(11)}` }),
    el('span', { class: 'li-side', text: payText(s.paid, s.method, app.me.mode) }),
    el('span', { class: 'li-sub', text: `${t(s.method)} · ${s.seller}${s.has_return ? ` · ${t('has_return')}` : ''}` }))));
    if (!items.length) list.replaceChildren(empty(t('no_sales')));
  }, fail);
};

const saleCard = (saleId) => (page, alive) => {
  const box = loading();
  page.append(head(t('receipt_no', { n: saleId }), salesScreen()), box);
  call('sales/get', { sale_id: saleId }).then((sale) => {
    if (!alive()) return;
    const fields = [];
    const items = sale.items.map((item) => {
      const left = item.qty - item.returned;
      const node = el('div', { class: 'line' },
        el('div', { class: 'li-title', text: item.name }),
        row(t('qty'), qtyText(item.qty, item.unit)),
        row(t('line_total'), sumText(item.sum_uzs)),
        item.discount_uzs ? row(t('discount'), `−${sumText(item.discount_uzs)}`, 'cut') : null,
        item.returned ? row(t('returned'), qtyText(item.returned, item.unit)) : null);
      if (left > 0 && sale.can_return) {
        const f = input(t('return_qty'), { inputmode: 'decimal', placeholder: `0 – ${L.formatQty(left)}` });
        fields.push({ item, field: f.box });
        node.append(f.node);
      }
      return node;
    });
    function send() {
      const lines = [];
      for (const { item, field } of fields) {
        if (!field.value.trim()) continue;
        const qty = L.parseQty(field.value, item.unit);
        if (qty === null || qty > item.qty - item.returned) { toast(`${item.name}: ${t('err_bad_qty')}`, 'bad'); return; }
        if (qty) lines.push({ item_id: item.id, qty });
      }
      if (!lines.length) { toast(t('err_bad_qty'), 'bad'); return; }
      ask(t('return_confirm'), () => submit('return', { sale_id: sale.sale_id, lines }, fail));
    }
    box.replaceChildren(
      row(t('date'), sale.created_at), row(t('seller'), sale.seller), row(t('pay_method'), t(sale.method)),
      row(t('total'), payText(sale.paid, sale.method, sale.mode)),
      sale.rate ? el('p', { class: 'hint', text: t('rate_line', { v: L.formatSum(sale.rate) }) }) : '',
      ...items,
      fields.length ? button(t('do_return'), send) : '',
      sale.can_return ? '' : el('p', { class: 'hint', text: t('err_return_owner_only') }),
      sale.returns.length ? el('h3', { text: t('r_returns') }) : '',
      ...sale.returns.map((r) => row(`${r.at} · ${r.who}`, payText(r.refund, sale.method, sale.mode))),
    );
  }, fail);
};

app.done.return = (result) => {
  go((page) => {
    page.append(
      el('div', { class: 'center' }, el('div', { class: 'stamp' }, icon('back')),
        el('p', { class: 'big-sum words', text: t('refund_sum', { v: payText(result.refund, result.method, result.mode) }) }),
        result.debt_reduced ? el('p', { text: t('debt_reduced', { v: baseText(result.debt_reduced, result.mode) }) }) : null,
        result.cash_out_uzs ? el('p', { text: t('cash_out', { v: sumText(result.cash_out_uzs) }) }) : null,
        result.method === 'cash_usd' ? el('p', { text: t('cash_out', { v: L.formatUsd(result.refund) }) }) : null),
      button(t('done'), () => go(saleCard(result.sale_id), 'more'), 'primary-big'),
    );
  }, 'more');
};

// ---- долги
export function debtsScreen(page, alive) {
  const list = loading('sheet-list');
  page.append(head(t('debts')), list);
  call('debts/list').then(({ items }) => {
    if (!alive()) return;
    list.replaceChildren(...items.map((c) => el('button', {
      type: 'button', class: 'list-item', onclick: () => go(debtCard(c.id), 'more'),
    },
    el('span', { class: 'li-title', text: c.name }),
    el('span', { class: 'li-side', text: baseText(c.balance, app.me.mode) }),
    el('span', { class: 'li-sub', text: c.phone }))));
    if (!items.length) list.replaceChildren(empty(t('no_debts')));
  }, fail);
}

const debtCard = (id) => (page, alive) => {
  const box = loading();
  page.append(head(t('debts'), debtsScreen), box);
  call('debts/get', { customer_id: id }).then((card) => {
    if (!alive()) return;
    const { mode } = app.me;
    const nodes = [el('h2', { text: card.name }), card.phone ? el('p', { class: 'hint', text: card.phone }) : '',
      el('div', { class: 'balance' }, el('span', { text: t('balance') }), el('b', { text: baseText(card.balance, mode) }))];
    if (card.balance > 0) {
      const currency = select(t('currency'), mode === 'usd'
        ? [['uzs', t('cash_uzs')], ['usd', t('cash_usd')]] : [['uzs', t('cash_uzs')]], 'uzs');
      const amount = input(t('amount'), { inputmode: 'decimal', maxlength: '14' });
      nodes.push(el('h3', { text: t('pay_debt') }), currency.node, amount.node);
      if (card.full_uzs !== null) {
        nodes.push(button(t('pay_all', { v: sumText(card.full_uzs) }), () => {
          currency.box.value = 'uzs';
          amount.box.value = String(card.full_uzs);
        }, 'secondary'));
      }
      nodes.push(button(t('pay_debt'), () => {
        const cur = currency.box.value;
        const value = L.parsePrice(amount.box.value, cur === 'usd' ? 'usd' : 'uzs');
        if (!value) { toast(t('err_bad_price'), 'bad'); return; }
        if (mode === 'usd' && !rateToday()) { go(rateScreen); return; }
        ask(`${card.name}: ${cur === 'usd' ? L.formatUsd(value) : sumText(value)}`, () => submit('debts/pay', {
          customer_id: card.id, currency: cur, amount: value, rate: rateToday(),
        }, async (error) => {
          try { await refreshMe(); } catch (e) { fail(e); }
          go(error.code === 'rate_required' ? rateScreen : debtCard(id), 'more');
          fail(error);
        }));
      }, 'primary-big'));
    }
    if (card.history.length) {
      nodes.push(el('h3', { text: t('history') }), ...card.history.map((h) => row(
        `${h.at} · ${t(`h_${h.kind}`)}${h.who ? ` · ${h.who}` : ''}`, baseText(h.amount, mode))));
    }
    box.replaceChildren(...nodes);
  }, fail);
};

app.done['debts/pay'] = (result) => { toast(t('saved')); go(debtCard(result.customer_id), 'more'); };

// ---- отчёты
const reportsScreen = (period) => (page, alive) => {
  const box = loading();
  page.append(
    head(t('reports')),
    el('div', { class: 'chips' }, ['day', 'week', 'month'].map((p) => button(t(p),
      () => go(reportsScreen(p), 'more'), p === period ? 'chip on' : 'chip'))),
    box,
  );
  call('reports', { period }).then((r) => {
    if (!alive()) return;
    const usd = r.mode === 'usd';
    const figure = (label, u, s, cls = '') => el('div', { class: `figure ${cls}` }, el('span', { text: label }),
      el('b', { text: usd ? L.formatUsd(u) : L.formatSum(s) }), el('small', { text: usd ? sumText(s) : t('sum') }));
    box.replaceChildren(
      el('div', { class: 'pair figures' }, figure(t('r_revenue'), r.revenue_usd, r.revenue_uzs),
        figure(t('r_profit'), r.profit_usd, r.profit_uzs, 'profit')),
      row(t('r_count'), String(r.sales_count)),
      ...['cash_uzs', 'cash_usd', 'card', 'debt'].filter((m) => usd || m !== 'cash_usd')
        .map((m) => row(t(m), payText(r.methods[m], m, r.mode))),
      row(t('r_discounts'), sumText(r.discounts_uzs)),
      row(t('r_returns'), String(r.returns.count)),
      ...['cash_uzs', 'cash_usd', 'card', 'debt'].filter((m) => r.returns[m])
        .map((m) => row(`↩ ${t(m)}`, payText(r.returns[m], m, r.mode))),
      row(t('r_payments'), sumText(r.payments.uzs) + (r.payments.usd ? ` + ${L.formatUsd(r.payments.usd)}` : '')),
      r.top.length ? el('h3', { text: t('r_top') }) : '',
      ...r.top.map((p) => row(`${p.name} · ${qtyText(p.qty, p.unit)}`, sumText(p.uzs))),
    );
  }, fail);
};

// ---- настройки и продавцы
function settingsScreen(page) {
  const steps = [1, 100, 500, 1000, 5000, 10000];
  const step = select(t('round_step'), steps.map((s) => [String(s), L.formatSum(s)]), app.me.round_step);
  const percents = [...new Set([0, 5, 10, 15, 20, 30, 50, 100, app.me.seller_discount])].sort((a, b) => a - b);
  const discount = select(t('seller_discount'), percents.map((p) => [String(p), `${p}%`]), app.me.seller_discount);
  const negative = el('input', { type: 'checkbox', id: 'negative', checked: app.me.allow_negative });
  page.append(
    head(t('settings')), step.node, discount.node,
    el('label', { class: 'check', for: 'negative' }, negative, el('span', { text: t('allow_negative') })),
    button(t('save'), async () => {
      try {
        await call('settings/save', { round_step: Number(step.box.value), allow_negative: negative.checked,
          seller_discount: Number(discount.box.value) });
        await refreshMe();
        toast(t('saved'));
      } catch (error) { fail(error); }
    }, 'primary-big'),
    button(t('export_excel'), async () => {
      try { await call('export'); toast(t('sent_to_chat')); } catch (error) { fail(error); }
    }, 'secondary'),
    el('p', { class: 'hint', text: t('import_hint') }),
  );
}

function sellersScreen(page, alive) {
  const list = loading('sheet-list');
  const link = el('div');
  page.append(head(t('sellers')), list, button(t('invite'), async () => {
    try {
      const data = await call('users/invite');
      const field = input(t('invite'), { value: data.link, readonly: true });
      field.box.addEventListener('focus', () => field.box.select());
      link.replaceChildren(field.node, el('p', { class: 'hint', text: t('invite_hint') }));
    } catch (error) { fail(error); }
  }), link);
  call('users/list').then(({ items }) => {
    if (!alive()) return;
    list.replaceChildren(...items.map((u) => el('div', { class: 'line' },
      el('div', { class: 'li-title', text: u.active ? u.name : `${u.name} (${t('disabled')})` }),
      button(t(u.active ? 'disable' : 'enable'), async () => {
        try {
          await call('users/active', { user_id: u.id, active: !u.active });
          go(sellersScreen, 'more');
        } catch (error) { fail(error); }
      }, 'secondary'))));
    if (!items.length) list.replaceChildren(empty(t('no_sellers')));
  }, fail);
}
