// Метки в выдаче hh (04.12.2026). На странице поиска резюме и откликов у
// каждого, кто у нас уже был, прямо под названием резюме стоит метка:
// «Был отказ 12 окт. · «Трафик» · Мария», «Сейчас у нас · Практика · Влада».
// Рекрутёр отсеивает знакомых ещё в списке, не открывая каждое резюме.
//
// Метка должна быть на странице С ПЕРВОГО КАДРА, а не «проявляться» после неё
// (владелец: «HR не должны видеть, что метки у них на глазах появляются»).
// Поэтому:
// - запроса к серверу при открытии нет: список «кого знаем» уже лежит в
//   chrome.storage ({номер резюме: [тон, текст]}), его держит в свежести
//   background.js (known-index);
// - скрипт стартует до разметки (run_at: document_start) и следит за
//   строящейся страницей MutationObserver'ом — его вызовы идут ДО отрисовки;
// - метка — не наш элемент в разметке hh, а правило стиля (::after у блока
//   с названием резюме) в нашем <style>. Страницу hh собирает React и
//   перерисовывает карточки (при смене ширины окна, «показать ещё»): вставленный
//   элемент он выкидывает, и метка мигала бы; правило стиля переживает любые
//   перерисовки и не ломает React сверкой разметки.
// Метка некликабельна: подробности — окно «Уже был(а) у нас» на странице резюме.
(function () {
  if (window.__ENC_LIST__) return;
  window.__ENC_LIST__ = true;

  const KEY = 'knownIndex';
  const TONES = {
    off: ['#fbe4e6', '#9b1c28'],
    live: ['#ece7ff', '#4b2fa0'],
    was: ['#eceef2', '#4a4d57'],
  };
  // Значок «S» расширения — фоном метки (в ::after свой элемент не вставить).
  const LOGO = 'url("data:image/svg+xml,' + encodeURIComponent(
    "<svg xmlns='http://www.w3.org/2000/svg' width='16' height='16'>" +
    "<rect width='16' height='16' rx='5' fill='#2a2a3a'/>" +
    "<text x='8' y='12' font-size='10' font-weight='600' text-anchor='middle' fill='#a9a9ff' " +
    "font-family='-apple-system,Arial,sans-serif'>S</text></svg>") + '")';

  let items = null;        // {номер резюме: [тон, текст]}
  const shown = new Map(); // номер → селектор ссылки-названия на этой странице
  let style = null;

  function hashOf(a) {
    const m = (a.getAttribute('href') || '').match(/\/resume\/([0-9a-f]{16,})/i);
    return m ? m[1].toLowerCase() : '';
  }

  function cssString(text) {
    return '"' + String(text).replace(/[\\"]/g, '\\$&').replace(/[\n\r\f]/g, ' ') + '"';
  }

  // Ссылка-название резюме: в поиске у неё data-qa="serp-item__title". У карточки
  // бывает вторая ссылка на то же резюме (фото, «ещё»), поэтому правило строим
  // по data-qa той ссылки, у которой есть текст, — иначе метки было бы две.
  function linkSelector(a, hash) {
    const qa = a.getAttribute('data-qa');
    return 'a' + (qa ? `[data-qa="${qa.replace(/"/g, '')}"]` : '') +
      `[href*="/resume/${hash}" i]`;
  }

  function rule(sel, tone, text) {
    const [bg, fg] = TONES[tone] || TONES.was;
    const host = `:where(span, div, h3, h2, p):has(> ${sel})`;
    // Блок с названием у hh на узком окне — строчный; блочным он ставит метку
    // своей строкой под названием.
    return `${host}{display:block!important}` +
      `${host}::after{content:${cssString(text)};display:block;width:fit-content;max-width:100%;` +
      'box-sizing:border-box;margin:6px 0 2px;padding:3px 10px 3px 26px;border-radius:999px;' +
      `background:${bg} ${LOGO} no-repeat 5px center;color:${fg};` +
      "font:400 12px/1.4 -apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;" +
      'letter-spacing:normal;text-transform:none;text-decoration:none;' +
      'white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}';
  }

  function ensureStyle() {
    if (style && style.isConnected) return;
    if (!style) {
      style = document.createElement('style');
      style.id = 'staffwise-known-labels';
    }
    // documentElement есть с первого мгновения, <head> — ещё нет.
    document.documentElement.appendChild(style);
  }

  function render() {
    ensureStyle();
    let css = '';
    for (const [hash, sel] of shown) {
      const it = items && items[hash];
      if (it) css += rule(sel, it[0], it[1]) + '\n';
    }
    style.textContent = css;
  }

  // Новые ссылки на резюме в куске страницы → правила для знакомых.
  function scan(root) {
    if (!items || !root || !root.querySelectorAll) return false;
    let added = false;
    const links = root.matches && root.matches('a[href*="/resume/"]')
      ? [root] : root.querySelectorAll('a[href*="/resume/"]');
    for (const a of links) {
      const hash = hashOf(a);
      if (!hash || shown.has(hash) || !items[hash]) continue;
      if (!(a.textContent || '').trim()) continue;  // фото/иконка — не название
      shown.set(hash, linkSelector(a, hash));
      added = true;
    }
    return added;
  }

  new MutationObserver((records) => {
    if (!items) return;
    let added = false;
    for (const r of records) {
      for (const n of r.addedNodes) {
        if (n.nodeType === 1 && scan(n)) added = true;
      }
    }
    // Кто-то пересобрал <html> и выкинул наш <style> — вернуть, пока не отрисовано.
    if (added || !style || !style.isConnected) render();
  }).observe(document.documentElement, { childList: true, subtree: true });

  function apply(next) {
    items = (next && next.items) || {};
    // Список обновился (добавили кандидата, сменился этап) — перерисовать то, что
    // уже на странице, и подобрать тех, кто стал знакомым.
    for (const hash of [...shown.keys()]) if (!items[hash]) shown.delete(hash);
    scan(document);
    render();
  }

  try {
    chrome.storage.local.get(KEY, (s) => {
      void chrome.runtime.lastError;
      apply(s && s[KEY]);
      // Обновить список в фоне (если ему больше пары минут) — для СЛЕДУЮЩИХ страниц.
      chrome.runtime.sendMessage({ type: 'KNOWN_INDEX_TOUCH' }, () => void chrome.runtime.lastError);
    });
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === 'local' && changes[KEY]) apply(changes[KEY].newValue);
    });
  } catch (_) {
    // Расширение обновили, а вкладку не перезагрузили — молчим.
  }
})();
