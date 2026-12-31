import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import * as L from '../../webapp/js/logic.js';
import { DICT, LANGS, t, setLang } from '../../webapp/js/i18n.js';

const vectors = JSON.parse(readFileSync(new URL('../vectors.json', import.meta.url)));
const product = (over = {}) => ({ id: 1, name: 'Choy', unit: 'pcs', price: 200, stock: 3000, ...over });

test('totals match server vectors', () => {
  for (const v of vectors) {
    const items = v.lines.map((l) => ({ price: l.price, qty: l.qty, priceUzs: l.price_uzs }));
    assert.deepEqual(L.totals(items, v.mode, v.rate, v.step), { uzs: v.uzs, usd: v.usd }, JSON.stringify(v));
  }
});

test('no total without rate in usd mode', () => {
  assert.equal(L.totals([], 'usd', null, 1000), null);
});

test('parsing has no float surprises', () => {
  assert.equal(L.parsePrice('1.15', 'usd'), 115);
  assert.equal(L.parsePrice('1,5', 'usd'), 150);
  assert.equal(L.parsePrice('12 500', 'uzs'), 12500);
  assert.equal(L.parsePrice('1.005', 'usd'), null);
  assert.equal(L.parsePrice('-1', 'usd'), null);
  assert.equal(L.parseQty('1.25', 'kg'), 1250);
  assert.equal(L.parseQty('1.5', 'pcs'), null);
  assert.equal(L.formatUsd(123456), '$1 234.56');
  assert.equal(L.formatQty(1500), '1.5');
});

test('cart respects stock unless negative sales allowed', () => {
  const cart = L.emptyCart();
  assert.equal(L.addItem(cart, product({ stock: 0 }), false), 'no_stock');
  assert.equal(L.addItem(cart, product({ stock: 2000 }), false), null);
  assert.equal(L.addItem(cart, product({ stock: 2000 }), false), null);
  assert.equal(L.addItem(cart, product({ stock: 2000 }), false), 'no_stock');
  assert.equal(L.addItem(cart, product({ stock: 2000 }), true), null);
  assert.equal(cart.items[0].qty, 3000);
  assert.equal(L.setQty(cart, 1, 1500, true), 'bad_qty');
  const kg = L.emptyCart();
  L.addItem(kg, product({ unit: 'kg', stock: 400 }), false);
  assert.equal(kg.items[0].qty, 400);
});

test('sale payload and readiness', () => {
  const cart = L.emptyCart();
  L.addItem(cart, product(), false);
  assert.equal(L.canSell(cart, 'usd', 12800), false);
  cart.method = 'debt';
  assert.equal(L.canSell(cart, 'usd', 12800), false);
  cart.customerName = ' Ali ';
  assert.equal(L.canSell(cart, 'usd', 12800), true);
  assert.equal(L.canSell(cart, 'usd', null), false);
  const body = L.salePayload(cart, 'usd', 12800, 1000, 'op_1');
  assert.equal(body.expected_total, 200);
  assert.deepEqual(body.customer, { name: 'Ali', phone: '' });
  L.setPriceUzs(cart, 1, '0');
  assert.equal(L.canSell(cart, 'usd', 12800), false);
  L.setPriceUzs(cart, 1, '');
  cart.method = 'cash_uzs';
  assert.equal(L.salePayload(cart, 'usd', 12800, 1000, 'x').expected_total, 26000);
});

test('retries on 502 and network errors with the same request, then gives up', async () => {
  let calls = 0;
  const waits = [];
  const result = await L.withRetry(async () => {
    calls += 1;
    if (calls < 3) throw { status: calls === 1 ? 502 : 0 };
    return 'ok';
  }, (n) => waits.push(n), async () => {});
  assert.equal(result, 'ok');
  assert.deepEqual(waits, [0, 1]);
  calls = 0;
  await assert.rejects(L.withRetry(async () => { calls += 1; throw { status: 422 }; }, () => {}, async () => {}));
  assert.equal(calls, 1);
  calls = 0;
  await assert.rejects(L.withRetry(async () => { calls += 1; throw { status: 502 }; }, () => {}, async () => {}, [1, 1]));
  assert.equal(calls, 3);
});

test('outcome keeps the operation unless the server surely refused', () => {
  assert.equal(L.outcome(422), 'rejected');
  assert.equal(L.outcome(500), 'unknown');
  assert.equal(L.outcome(429), 'unknown');
  assert.equal(L.outcome(401), 'unknown');
  assert.equal(L.outcome(0), 'retry');
});

test('cart and pending operation survive reload; garbage does not', () => {
  const cart = L.emptyCart();
  L.addItem(cart, product(), false);
  const pending = { path: 'sale', body: { op_id: 'op_1' } };
  const back = L.restoreStore(JSON.stringify({ cart, pending, drafts: { receipt: [{ id: 1 }] } }));
  assert.deepEqual(back.cart, cart);
  assert.deepEqual(back.pending, pending);
  assert.equal(back.drafts.receipt.length, 1);
  for (const raw of [null, '{', '{"cart":{"items":[{"id":"x"}]}}']) {
    assert.deepEqual(L.restoreStore(raw).cart, L.emptyCart());
  }
});

test('dictionaries are complete and every used key exists', () => {
  for (const [key, values] of Object.entries(DICT)) {
    assert.equal(values.length, LANGS.length, key);
    assert.ok(values.every((v) => typeof v === 'string' && v), key);
    const marks = values.map((v) => (v.match(/\{\w+\}/g) || []).sort().join());
    assert.equal(new Set(marks).size, 1, key);
  }
  const root = new URL('../../webapp/js/', import.meta.url);
  const files = readdirSync(root, { recursive: true }).filter((f) => f.endsWith('.js'));
  for (const file of files) {
    const source = readFileSync(new URL(file, root), 'utf8');
    for (const [, key] of source.matchAll(/\bt\('([\w]+)'/g)) assert.ok(DICT[key], `${file}: ${key}`);
  }
  setLang('ru');
  assert.equal(t('receipt_no', { n: 5 }), 'Чек №5');
});

test('UPC-A equals EAN-13 with a leading zero; suspicious rate is noticed', () => {
  assert.equal(L.normBarcode('036000291452'), '0036000291452');
  assert.equal(L.normBarcode('4780000000001'), '4780000000001');
  assert.equal(L.rateLooksWrong(122000, 12200), true);
  assert.equal(L.rateLooksWrong(12350, 12200), false);
  assert.equal(L.rateLooksWrong(12200, null), false);
});

test('a finished operation cannot be sent again from the same cart or draft', () => {
  const cart = L.emptyCart();
  L.addItem(cart, product(), false);
  const store = { cart, pending: { path: 'sale' }, drafts: { receipt: [{ id: 1 }] } };
  L.finishOperation(store, 'sale');
  assert.deepEqual(store, { cart: L.emptyCart(), pending: null, drafts: { receipt: [{ id: 1 }] } });
  L.finishOperation(store, 'receipt');
  assert.deepEqual(store.drafts, {});
});
