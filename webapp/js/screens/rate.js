import * as L from '../logic.js';
import { call } from '../api.js';
import { el, button, input, header } from '../ui.js';
import { t } from '../i18n.js';
import { app, go, toast, fail, ask, refreshMe, isOwner } from '../state.js';

export function rateScreen(page) {
  const { rate } = app.me;
  async function apply(path, body) {
    try {
      await call(path, body);
      await refreshMe();
      toast(t('saved'));
      app.home();
    } catch (error) { fail(error); }
  }
  page.append(header(rate.today ? t('rate_today', { v: L.formatSum(rate.today) }) : t('rate_q'), () => app.home()));
  page.append(el('div', { class: 'rate-hero' }, el('span', { text: '1 $' }),
    el('b', { text: rate.today || rate.last ? L.formatSum(rate.today || rate.last) : '?' }), el('span', { text: t('sum') })));
  if (!rate.today && rate.last) {
    page.append(button(t('rate_keep', { v: L.formatSum(rate.last) }), () => apply('rate/confirm'), 'primary-big'));
  }
  if (isOwner()) {
    const field = input(t('rate_new'), { inputmode: 'numeric', maxlength: '8' });
    page.append(field.node, button(t('rate_set'), () => {
      const value = L.parseDecimal(field.box.value, 0);
      if (!value) { toast(t('err_bad_price'), 'bad'); return; }
      const send = () => apply('rate/set', { rate: value });
      const known = rate.today || rate.last;
      if (L.rateLooksWrong(value, known)) {
        ask(t('rate_check', { v: L.formatSum(value) }), send,
          el('p', { class: 'hint', text: t('rate_was', { v: L.formatSum(known) }) }));
      } else send();
    }, rate.today || !rate.last ? 'primary-big' : ''));
  } else if (!rate.today && !rate.last) {
    page.append(el('p', { class: 'hint', text: t('rate_owner_only') }));
    call('rate/ask').catch(fail);
  }
  page.append(button(t(rate.today ? 'back' : 'later'), () => app.home(), 'secondary'));
}

export const openRateIfNeeded = () => {
  if (app.me.mode === 'usd' && !app.me.rate.today) { go(rateScreen); return true; }
  return false;
};
