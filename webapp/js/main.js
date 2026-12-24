import { call, hasAuth, setOnWait } from './api.js';
import { el, button, iconButton, errorText } from './ui.js';
import { t, setLang } from './i18n.js';
import { app, load, go, refreshMe, sendPending, pendingScreen, fail, isOwner } from './state.js';
import { saleScreen } from './screens/sale.js';
import { productsScreen } from './screens/products.js';
import { stockScreen } from './screens/stockdoc.js';
import { moreScreen } from './screens/more.js';
import { openRateIfNeeded } from './screens/rate.js';

const tg = window.Telegram && window.Telegram.WebApp;
if (tg && tg.initData) { try { tg.ready(); tg.expand(); if (tg.isVersionAtLeast('7.7')) tg.disableVerticalSwipes(); } catch { /* старый клиент */ } }

// тема Telegram: свои цвета, но светлая или тёмная — как у пользователя
const dark = window.matchMedia('(prefers-color-scheme: dark)');
function paintTheme() {
  const scheme = tg && tg.initData ? tg.colorScheme : (dark.matches ? 'dark' : 'light');
  document.documentElement.dataset.theme = scheme;
  if (!tg || !tg.initData) return;
  const color = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
  try { tg.setHeaderColor(color); tg.setBackgroundColor(color); } catch { /* старый клиент */ }
  try { tg.setBottomBarColor(color); } catch { /* старый клиент */ }
}
paintTheme();
dark.addEventListener('change', paintTheme);
if (tg && tg.initData) tg.onEvent('themeChanged', paintTheme);

// при вводе клавиатура закрывает пол-экрана: нижние панели уходят в поток
let typingTimer = null;
const isTyping = (node) => node.matches && node.matches('input:not([type=checkbox]):not([type=date])');
document.addEventListener('focusin', (e) => {
  if (!isTyping(e.target)) return; // уход с поля обрабатывает focusout
  clearTimeout(typingTimer);
  document.body.classList.add('typing');
});
document.addEventListener('focusout', () => {
  clearTimeout(typingTimer); // с задержкой: иначе кнопка уедет из-под пальца до нажатия
  typingTimer = setTimeout(() => document.body.classList.remove('typing'), 250);
});

app.root = document.getElementById('root');
const tabs = document.getElementById('tabs');
const waiting = document.getElementById('waiting');

setOnWait((on) => {
  waiting.textContent = t('starting');
  waiting.hidden = !on;
});

app.paintTabs = () => {
  if (!app.me || !app.me.mode || app.store.pending) { tabs.hidden = true; return; }
  const list = [['sale', saleScreen], ['products', productsScreen]];
  if (isOwner()) list.push(['receipt', stockScreen('receipt')]);
  list.push(['more', moreScreen]);
  tabs.hidden = false;
  tabs.replaceChildren(...list.map(([id, screen]) => iconButton(id, t(`tab_${id}`), () => go(screen, id),
    app.tab === id ? 'tab on' : 'tab', true)));
};
app.home = () => go(saleScreen, 'sale');

function setupScreen(page) {
  if (!isOwner()) { page.append(el('div', { class: 'center', text: t('setup_wait') })); return; }
  const choose = async (mode) => {
    try {
      await call('setup', { mode });
      await refreshMe();
      if (!openRateIfNeeded()) app.home();
    } catch (error) { fail(error); }
  };
  page.append(
    el('h2', { text: t('setup_q') }),
    iconButton('cash_usd', t('setup_usd'), () => choose('usd'), 'choice', true),
    iconButton('cash_uzs', t('setup_uzs'), () => choose('uzs'), 'choice', true),
    el('p', { class: 'hint', text: t('setup_hint') }),
  );
}

async function start() {
  go((page) => page.append(el('p', { class: 'center', text: t('loading') })));
  try {
    await refreshMe();
  } catch (error) {
    // незавершённую операцию можно повторить и без этого запроса
    if (app.store.pending) { pendingScreen(error); return; }
    go((page) => page.append(el('div', { class: 'center' }, el('p', { text: errorText(error) })), button(t('retry'), start)));
    return;
  }
  setLang(app.me.lang);
  document.documentElement.lang = app.me.lang;
  document.title = t('title');
  if (app.store.pending) { pendingScreen(); sendPending(); return; }
  if (!app.me.mode) { go(setupScreen); return; }
  app.tab = 'sale';
  if (!openRateIfNeeded()) app.home();
}

// мини-апп могли не закрывать со вчера: дата и курс обновляются при возвращении
document.addEventListener('visibilitychange', async () => {
  if (document.visibilityState !== 'visible' || !app.me || app.store.pending) return;
  const before = app.me.today;
  try {
    await refreshMe();
    if (app.me.today !== before && app.me.mode) { if (!openRateIfNeeded()) app.home(); }
  } catch { /* следующий запрос покажет ошибку */ }
});

if (!hasAuth) {
  app.root.replaceChildren(el('p', { class: 'center', text: t('noauth') }));
} else {
  load();
  start();
}
