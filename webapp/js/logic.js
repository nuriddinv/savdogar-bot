// Чистая логика без DOM: деньги, корзина, повторы. Проверяется через node --test.
// Суммы совпадают с сервером (app/money.py): считаем в BigInt, float не используется.

export const QTY = 1000;
export const MAX_LINES = 100;
export const MAX_QTY = 1000000000;
export const MAX_MONEY = 100000000000;

const divHalfUp = (a, b) => (2n * a + b) / (2n * b);
const ceilTo = (a, b, step) => ((a + b * step - 1n) / (b * step)) * step;

export function parseDecimal(text, decimals) {
  const clean = String(text).replace(/\s+/g, '').replace(',', '.');
  const match = /^(\d{1,12})(?:\.(\d*))?$/.exec(clean);
  if (!match) return null;
  const frac = match[2] || '';
  if (frac.length > decimals) return null;
  return Number(match[1] + frac.padEnd(decimals, '0'));
}

export function parseQty(text, unit) {
  const value = parseDecimal(text, unit === 'kg' ? 3 : 0);
  if (value === null) return null;
  const milli = unit === 'kg' ? value : value * QTY;
  return milli <= MAX_QTY ? milli : null;
}

export function parsePrice(text, mode) {
  const value = parseDecimal(text, mode === 'usd' ? 2 : 0);
  return value !== null && value <= MAX_MONEY ? value : null;
}

const group = (digits) => digits.replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
export function formatSum(n) {
  return (n < 0 ? '-' : '') + group(String(Math.abs(n)));
}
export function formatUsd(cents) {
  const abs = Math.abs(cents);
  return (cents < 0 ? '-' : '') + '$' + group(String(Math.floor(abs / 100))) + '.' + String(abs % 100).padStart(2, '0');
}
export function formatQty(milli) {
  const abs = Math.abs(milli);
  const frac = String(abs % QTY).padStart(3, '0').replace(/0+$/, '');
  return (milli < 0 ? '-' : '') + group(String(Math.floor(abs / QTY))) + (frac ? '.' + frac : '');
}
// значение для поля ввода
export function inputMoney(value, mode) {
  if (mode !== 'usd') return String(value);
  return Math.floor(value / 100) + (value % 100 ? '.' + String(value % 100).padStart(2, '0') : '');
}

export function toUzs(price, mode, rate) {
  if (mode !== 'usd') return price;
  return rate ? Number(divHalfUp(BigInt(price) * BigInt(rate), 100n)) : null;
}

export function lineWeight(item, mode, rate) {
  const qty = BigInt(item.qty);
  if (item.priceUzs !== null) return BigInt(item.priceUzs) * qty * 100n;
  if (mode === 'usd') return BigInt(item.price) * BigInt(rate) * qty;
  return BigInt(item.price) * qty * 100n;
}

// null, если курса нет
export function totals(items, mode, rate, step) {
  if (mode === 'usd' && !rate) return null;
  const weight = items.reduce((sum, item) => sum + lineWeight(item, mode, rate), 0n);
  return {
    uzs: Number(ceilTo(weight, 100000n, BigInt(step))),
    usd: mode === 'usd' ? Number(divHalfUp(weight, BigInt(rate) * 1000n)) : 0,
  };
}

export function paidAmount(method, mode, total) {
  return method === 'cash_usd' || (method === 'debt' && mode === 'usd') ? total.usd : total.uzs;
}

// UPC-A (12 цифр) и EAN-13 с ведущим нулём — один код (как app/stock.py)
export function normBarcode(code) {
  return /^\d{12}$/.test(code) ? `0${code}` : code;
}

// Похоже на опечатку: курс отличается от прошлого больше чем на 20%
export function rateLooksWrong(value, last) {
  return Boolean(last) && Math.abs(value - last) * 5 > last;
}

// ---- корзина
export function emptyCart() {
  return { items: [], method: null, customerId: null, customerName: '', customerPhone: '' };
}
const find = (cart, id) => cart.items.find((x) => x.id === id);

// -> null при успехе, иначе код причины
export function addItem(cart, product, allowNegative) {
  const unitQty = QTY;
  let item = find(cart, product.id);
  if (item) {
    item.stock = product.stock;
    item.price = product.price;
    if (item.qty + unitQty > MAX_QTY) return 'bad_qty';
    if (!allowNegative && item.qty + unitQty > item.stock) return 'no_stock';
    item.qty += unitQty;
    return null;
  }
  if (cart.items.length >= MAX_LINES) return 'max_lines';
  if (!allowNegative && product.stock <= 0) return 'no_stock';
  // весового товара может оставаться меньше килограмма
  const qty = allowNegative ? unitQty : Math.min(unitQty, product.stock);
  item = {
    id: product.id, name: product.name, unit: product.unit, barcode: product.barcode || '',
    qty, price: product.price, priceUzs: null, stock: product.stock,
  };
  cart.items.push(item);
  return null;
}

export function setQty(cart, id, qty, allowNegative) {
  const item = find(cart, id);
  if (!item) return null;
  if (!qty || qty < 1 || qty > MAX_QTY || (item.unit === 'pcs' && qty % QTY)) return 'bad_qty';
  if (!allowNegative && qty > item.stock && qty > item.qty) return 'no_stock';
  item.qty = qty;
  return null;
}

export function setPriceUzs(cart, id, text) {
  const item = find(cart, id);
  if (!item) return;
  if (String(text).trim() === '') { item.priceUzs = null; return; }
  const value = parseDecimal(text, 0);
  item.priceUzs = value !== null && value <= MAX_MONEY ? value : 0;
}

export function removeItem(cart, id) {
  cart.items = cart.items.filter((x) => x.id !== id);
}

export function canSell(cart, mode, rate) {
  if (!cart.items.length || !cart.method) return false;
  if (mode === 'usd' && !rate) return false;
  if (cart.method === 'debt' && !cart.customerId && !cart.customerName.trim()) return false;
  return cart.items.every((x) => x.qty >= 1 && (x.priceUzs === null ? x.price > 0 : x.priceUzs > 0));
}

export function salePayload(cart, mode, rate, step, opId) {
  const total = totals(cart.items, mode, rate, step);
  const debt = cart.method === 'debt';
  return {
    op_id: opId,
    method: cart.method,
    rate: mode === 'usd' ? rate : null,
    expected_total: paidAmount(cart.method, mode, total),
    lines: cart.items.map((x) => ({ product_id: x.id, qty: x.qty, price_uzs: x.priceUzs })),
    customer_id: debt ? cart.customerId : null,
    customer: debt && !cart.customerId
      ? { name: cart.customerName.trim(), phone: cart.customerPhone.trim() } : null,
  };
}

// ---- повторы
// 'retry' — сервер мог не получить запрос (сон, обрыв): повторять тем же телом;
// 'rejected' — операции точно нет; 'unknown' — могла выполниться, повтор только с тем же op_id.
export function outcome(status) {
  if (status === 0 || status === 502 || status === 503 || status === 504) return 'retry';
  if (status === 400 || status === 413 || status === 422) return 'rejected';
  return 'unknown';
}

// Операция прошла: то, из чего она собрана, больше не нужно, иначе её можно отправить второй раз.
export function finishOperation(store, path) {
  store.pending = null;
  if (path === 'sale') store.cart = emptyCart();
  delete store.drafts[path];
}

export const RETRY_DELAYS = [1000, 2000, 3000, 5000, 8000, 10000];

export async function withRetry(send, onWait, sleep = (ms) => new Promise((r) => setTimeout(r, ms)),
  delays = RETRY_DELAYS) {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await send();
    } catch (error) {
      if (outcome(error.status) !== 'retry' || attempt >= delays.length) throw error;
      onWait(attempt);
      await sleep(delays[attempt]);
    }
  }
}

export function restoreStore(raw) {
  const clean = { cart: emptyCart(), pending: null, drafts: {} };
  try {
    const data = JSON.parse(raw);
    const okItem = (x) => x && Number.isInteger(x.id) && typeof x.name === 'string'
      && Number.isInteger(x.qty) && x.qty >= 1 && Number.isInteger(x.price)
      && (x.priceUzs === null || Number.isInteger(x.priceUzs));
    if (data.cart && Array.isArray(data.cart.items) && data.cart.items.every(okItem)) {
      clean.cart = { ...emptyCart(), ...data.cart };
    }
    const p = data.pending;
    if (p && typeof p.path === 'string' && p.body && typeof p.body.op_id === 'string') clean.pending = p;
    for (const [key, value] of Object.entries(data.drafts || {})) {
      if (Array.isArray(value) && value.every((x) => x && Number.isInteger(x.id))) clean.drafts[key] = value;
    }
  } catch { /* повреждённое хранилище: начинаем заново */ }
  return clean;
}
