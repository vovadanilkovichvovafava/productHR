// Канонический адрес — staffwise.club (30.10.2026: HR вынесен из Enceladus в
// отдельный продукт со своей базой и своим ключом подписи токенов). Вход в
// enceladus.site здесь не действует, поэтому его адресов в расширении больше нет.
const DEFAULT_SERVER_URL = 'https://staffwise.club';
const REQUEST_TIMEOUT_MS = 25000;

// Один и тот же бэк отвечает на двух доменах, и куки у них РАЗНЫЕ. Канон —
// staffwise.club, но веб-сессия может жить и на техническом адресе Saturn
// (new-hr-xnaalf.saturn.ac — по нему работали до подключения домена). Для
// фолбэка по куке перебираем оба, иначе он молча не найдёт сессию. Бэк и
// ключ подписи у них один, поэтому токен с любого из адресов валиден на другом.
const SESSION_ORIGINS = [
  'https://staffwise.club',
  'https://new-hr-xnaalf.saturn.ac',
];

// ---- Авторизация: единственный владелец токенов ----
// Токены живут в chrome.storage.local, и обновляет их ТОЛЬКО service worker.
// Раньше рефреш делал popup, а его JS-контекст Chrome убивает в момент закрытия
// попапа: ответ с новой парой токенов терялся, тогда как сервер уже сжёг старый
// refresh ротацией (auth.py rotate_refresh_token) — следующее открытие давало
// «Сессия истекла» на живой сессии. Worker переживает закрытие попапа, поэтому
// ротация здесь атомарна: получили новую пару — сразу записали в storage.

// Та же нормализация, что в popup.js: в chrome.storage у старых пользователей
// мог остаться прежний адрес (railway и т.п.). Без этого будильник продления
// сессии стучался бы в мёртвый домен у того, кто попап не открывает.
function normalizeServerUrl(raw) {
  const url = (raw || '').replace(/\/$/, '');
  if (!url) return DEFAULT_SERVER_URL;
  if (/localhost|127\.0\.0\.1/.test(url)) return url;
  // Прод-сервер у всех один, поэтому любой сохранённый прод-адрес (в т.ч.
  // технический saturn.ac или старый enceladus.site) приводим к канону: иначе
  // будильник продления сессии годами стучался бы в прежний домен.
  return DEFAULT_SERVER_URL;
}

async function readAuth() {
  const s = await chrome.storage.local.get(['serverUrl', 'authToken', 'refreshToken']);
  return {
    serverUrl: normalizeServerUrl(s.serverUrl),
    authToken: s.authToken || '',
    refreshToken: s.refreshToken || '',
  };
}

// refreshToken не трогаем, если он не передан явно.
async function writeAuth(authToken, refreshToken) {
  const patch = { authToken };
  if (refreshToken !== undefined) patch.refreshToken = refreshToken;
  await chrome.storage.local.set(patch);
}

// Читаем куку веб-сессии напрямую из cookie store браузера.
// fetch(credentials:'include') для этого не годится: сессионные куки выставлены
// с SameSite=Lax (auth.py:154,165), а chrome-extension://<id> — кросс-сайтовый
// origin, поэтому Lax-куки к такому запросу не прикрепляются никогда. Через
// chrome.cookies они читаются, включая httpOnly.
async function readSessionCookie(serverUrl, name, path) {
  if (!chrome.cookies) return '';
  try {
    const c = await chrome.cookies.get({ url: serverUrl + (path || '/'), name });
    return (c && c.value) || '';
  } catch (_) {
    return '';
  }
}

// 'refreshed' — новая пара получена; 'auth_failed' — сервер сказал, что токен
// мёртв; 'transient' — сеть/таймаут, сессия скорее всего жива.
async function postRefresh(serverUrl, token) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const r = await fetch(serverUrl + '/api/auth/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: token }),
      signal: controller.signal,
    });
    if (r.ok) {
      const data = await r.json().catch(() => null);
      if (data && data.access_token) return { outcome: 'refreshed', data };
      return { outcome: 'auth_failed' };
    }
    if (r.status === 401 || r.status === 403) return { outcome: 'auth_failed' };
    return { outcome: 'transient' };
  } catch (_) {
    return { outcome: 'transient' };
  } finally {
    clearTimeout(timer);
  }
}

let _refreshing = null;

// Пытается добыть рабочий access-токен. Single-flight: параллельные 401 не
// должны рефрешить наперегонки и сжигать друг другу ротированный токен.
async function ensureFreshToken() {
  if (_refreshing) return _refreshing;
  _refreshing = (async () => {
    const auth = await readAuth();

    if (auth.refreshToken) {
      const r = await postRefresh(auth.serverUrl, auth.refreshToken);
      if (r.outcome === 'refreshed') {
        await writeAuth(r.data.access_token, r.data.refresh_token || auth.refreshToken);
        return 'refreshed';
      }
      if (r.outcome === 'transient') return 'transient';
    }

    // Фолбэк — живая веб-сессия в браузере. Берём ТОЛЬКО access_token: он
    // read-only и ничего не ломает. Refresh-куку веб-клиента трогать нельзя —
    // ротация сожгла бы её и разлогинила пользователя на самом сайте.
    // Текущий сервер проверяем первым, затем остальные известные домены.
    const origins = [auth.serverUrl, ...SESSION_ORIGINS.filter((o) => o !== auth.serverUrl)];
    for (const origin of origins) {
      const cookieAccess = await readSessionCookie(origin, 'access_token', '/');
      if (cookieAccess) {
        // Свой refresh-токен сюда доводит только отказ сервера — чистим, чтобы
        // не дёргать его впустую на каждом следующем обновлении.
        await writeAuth(cookieAccess, '');
        return 'refreshed';
      }
    }

    return 'auth_failed';
  })();
  try {
    return await _refreshing;
  } finally {
    _refreshing = null;
  }
}

function apiFetch(url, method, body, token) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  const headers = { 'Content-Type': 'application/json' };
  if (token) headers['Authorization'] = `Bearer ${token}`;

  return fetch(url, {
    method: method || 'GET',
    headers,
    credentials: 'include',
    body: body ? JSON.stringify(body) : undefined,
    signal: controller.signal,
  })
    .then((r) => {
      clearTimeout(timeoutId);
      if (!r.ok) {
        return r.text().then((text) => {
          let detail = `HTTP ${r.status}`;
          try {
            const json = JSON.parse(text);
            detail = json.detail || detail;
          } catch (_) {}
          return { success: false, error: detail, status: r.status };
        });
      }
      const contentType = r.headers.get('content-type') || '';
      if (contentType.includes('application/json')) {
        return r.json().then((data) => ({ success: true, data }));
      }
      return r.text().then((text) => ({
        success: false,
        error: 'Non-JSON response: ' + text.substring(0, 200),
      }));
    })
    .catch((err) => {
      clearTimeout(timeoutId);
      const msg = err && err.name === 'AbortError'
        ? 'Сервер не ответил за 25 сек. Проверь сеть и попробуй ещё раз.'
        : (err && err.message ? err.message : 'Сетевая ошибка');
      // transient: сеть/таймаут — это НЕ повод разлогинивать.
      return { success: false, error: msg };
    });
}

// Refresh-токен живёт 7 дней и продлевается только при обращении к серверу.
// Тот, кто открывает расширение реже раза в неделю, раньше каждый раз попадал
// на экран входа. Будим воркер раз в 6 часов и молча продлеваем сессию, чтобы
// окно всегда откатывалось вперёд.
const KEEPALIVE_ALARM = 'auth-keepalive';

// Создаём и при пробуждении воркера: onInstalled/onStartup не сработают у тех,
// у кого расширение уже стоит, а браузер не перезапускался.
chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 360 });
chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 360 });
});
chrome.runtime.onStartup.addListener(() => {
  chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 360 });
});

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== KEEPALIVE_ALARM) return;
  const auth = await readAuth();
  // Без своего refresh-токена продлевать нечего: не трогаем куку веб-сессии и
  // не шлём лишних запросов.
  if (auth.refreshToken) await ensureFreshToken();
});

// Запрос с токеном: при 401 обновляет токен и повторяет. Общий для попапа
// (API_REQUEST) и фоновой проверки «Уже был(а) у нас».
async function authedRequest(url, method, body) {
  let auth = await readAuth();
  let resp = await apiFetch(url, method, body, auth.authToken);

  if (resp.status !== 401) return resp;

  const outcome = await ensureFreshToken();
  if (outcome === 'refreshed') {
    auth = await readAuth();
    resp = await apiFetch(url, method, body, auth.authToken);
    // Свежий токен, и всё равно 401 → сессия действительно мертва.
    if (resp.status === 401) {
      await chrome.storage.local.remove(['authToken', 'refreshToken']);
      resp.authExpired = true;
    }
  } else if (outcome === 'auth_failed') {
    await chrome.storage.local.remove(['authToken', 'refreshToken']);
    resp.authExpired = true;
  }
  // outcome === 'transient': рефреш сорвался на сети/таймауте/сне воркера.
  // Сессия скорее всего жива — НЕ разлогиниваем, попап просто покажет
  // ошибку запроса, а следующий вызов повторит попытку.
  return resp;
}

// ---- Окно «Уже был(а) у нас» (04.12.2026) ----
// Каждый парсер при открытии резюме сам присылает PARSE_RESULT. По нему тихо
// спрашиваем сервер, был ли человек у нас ТОЧНО, и если да — просим вкладку
// показать окно в правом верхнем углу (content/known.js). Выключается
// кнопкой в самом окне или галочкой в попапе (knownAlertsOff).
const KNOWN_OFF_KEY = 'knownAlertsOff';
// Вкладка → по какому разбору уже спрашивали. Парсер шлёт результат и при
// «↻»/открытии попапа, LinkedIn — дважды; одно и то же резюме — один запрос,
// и окно, закрытое крестиком, не всплывает снова, пока не открыли другое.
const knownAsked = new Map();
chrome.tabs.onRemoved.addListener((tabId) => knownAsked.delete(tabId));

async function checkKnownCandidate(tabId, pageUrl, data) {
  if (!tabId || !data) return;
  const signature = JSON.stringify([
    (data.source_url || pageUrl || '').split('#')[0], data.full_name, data.email, data.phone, data.telegram,
  ]);
  if (knownAsked.get(tabId) === signature) return;
  knownAsked.set(tabId, signature);

  const s = await chrome.storage.local.get([KNOWN_OFF_KEY, 'authToken']);
  if (s[KNOWN_OFF_KEY]) return;
  // Нет своего токена — пробуем живую веб-сессию (как при открытии попапа).
  // Не вошёл нигде — молчим: окно входа здесь не к месту.
  if (!s.authToken && (await ensureFreshToken()) !== 'refreshed') {
    knownAsked.delete(tabId);
    return;
  }
  const { serverUrl } = await readAuth();
  const resp = await authedRequest(serverUrl + '/api/magic-button/known-candidate', 'POST', {
    full_name: data.name_is_placeholder ? '' : (data.full_name || ''),
    email: data.email || null,
    phone: data.phone || null,
    telegram: data.telegram || null,
    source_url: data.source_url || pageUrl || null,
  });
  if (!resp.success) {
    knownAsked.delete(tabId);  // сеть подвела — следующий разбор спросит снова
    return;
  }
  if (!resp.data || !resp.data.known) return;
  chrome.tabs.sendMessage(tabId, {
    type: 'SHOW_KNOWN_CANDIDATE', candidate: resp.data.candidate, base: serverUrl, pageUrl,
  }, () => void chrome.runtime.lastError);
}

// ---- Метки в выдаче hh (content/hh-list.js) ----
// Список «кого мы знаем» ({номер резюме hh: [тон, текст метки]}) лежит в
// chrome.storage заранее, и страница выдачи рисует метки из него, пока браузер
// её строит. Запрос к серверу при открытии выдачи метки бы «проявлял» на
// глазах у рекрутёра через полсекунды (владелец, 04.12.2026: так нельзя).
// Обновляем в фоне: раз в 30 минут, при заходе на выдачу (если старше 2 минут),
// сразу после «Добавить» и после входа. Вышел — список стираем.
const KNOWN_INDEX_KEY = 'knownIndex';
const KNOWN_INDEX_ALARM = 'known-index';
const KNOWN_INDEX_FRESH_MS = 2 * 60 * 1000;
let knownIndexInFlight = null;

chrome.alarms.create(KNOWN_INDEX_ALARM, { periodInMinutes: 30 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === KNOWN_INDEX_ALARM) refreshKnownIndex();
});
chrome.runtime.onInstalled.addListener(() => refreshKnownIndex({ force: true }));
chrome.runtime.onStartup.addListener(() => refreshKnownIndex({ force: true }));

// Вход и выход. Смена токена при продлении сессии (был → стал) — не повод.
chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== 'local' || !changes.authToken) return;
  const { oldValue, newValue } = changes.authToken;
  if (!newValue) chrome.storage.local.remove(KNOWN_INDEX_KEY);
  else if (!oldValue) refreshKnownIndex({ force: true });
});

function refreshKnownIndex({ force = false } = {}) {
  if (knownIndexInFlight) return knownIndexInFlight;
  knownIndexInFlight = (async () => {
    const s = await chrome.storage.local.get([KNOWN_INDEX_KEY, 'authToken']);
    const cur = s[KNOWN_INDEX_KEY];
    if (!force && cur && Date.now() - (cur.at || 0) < KNOWN_INDEX_FRESH_MS) return;
    // Нет своего токена — пробуем веб-сессию; не вошёл нигде — меток нет.
    if (!s.authToken && (await ensureFreshToken()) !== 'refreshed') return;
    const { serverUrl } = await readAuth();
    const fp = cur && cur.server === serverUrl ? cur.fp : '';
    const resp = await authedRequest(
      serverUrl + '/api/magic-button/known-index' + (fp ? '?fp=' + encodeURIComponent(fp) : ''), 'GET');
    if (!resp.success || !resp.data) return;  // сеть подвела — остаётся прежний список
    if (resp.data.same && cur) {
      await chrome.storage.local.set({ [KNOWN_INDEX_KEY]: Object.assign({}, cur, { at: Date.now() }) });
    } else if (resp.data.items) {
      await chrome.storage.local.set({
        [KNOWN_INDEX_KEY]: { fp: resp.data.fp || '', at: Date.now(), server: serverUrl, items: resp.data.items },
      });
    }
  })().catch(() => {}).finally(() => { knownIndexInFlight = null; });
  return knownIndexInFlight;
}

// Handle messages from content scripts and popup
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.type === 'PARSE_RESULT') {
    // Store parsed data for popup to read; включаем URL-тег и timestamp,
    // чтобы popup мог отличить свежий парс от устаревшего после нав-ии.
    const tagged = Object.assign({}, message.data, {
      _captured_url: (sender && sender.tab && sender.tab.url) || message.data.source_url || '',
      _captured_at: Date.now(),
    });
    chrome.storage.local.set({ parsedData: tagged });
    if (sender && sender.tab && sender.tab.id) {
      checkKnownCandidate(sender.tab.id, sender.tab.url || '', message.data).catch(() => {});
    }
  }
  if (message.type === 'GET_PARSED_DATA') {
    chrome.storage.local.get('parsedData', (result) => {
      sendResponse(result.parsedData || null);
    });
    return true; // async response
  }
  if (message.type === 'CLEAR_PARSED_DATA') {
    chrome.storage.local.remove('parsedData', () => sendResponse({ success: true }));
    return true;
  }
  if (message.type === 'RE_PARSE_ACTIVE_TAB') {
    // Просим content-скрипт активной вкладки перепарсить DOM повторно.
    // Если он не зарегистрирован (страница не подходит под matches в манифесте)
    // — инжектим программно через chrome.scripting. Это покрывает кейсы вроде
    // hh.ru/employer/vacancy?...resumeId=... где manifest matches не сработал.
    chrome.tabs.query({ active: true, currentWindow: true }, async (tabs) => {
      const tab = tabs[0];
      if (!tab || !tab.id) { sendResponse({ success: false, error: 'no active tab' }); return; }

      const sendRePerse = () => new Promise((resolve) => {
        chrome.tabs.sendMessage(tab.id, { type: 'RE_PARSE' }, (resp) => {
          if (chrome.runtime.lastError) {
            resolve({ ok: false, err: chrome.runtime.lastError.message });
          } else {
            resolve({ ok: true, data: resp });
          }
        });
      });

      // Первая попытка — может скрипт уже зарегистрирован
      let result = await sendRePerse();

      if (!result.ok && result.err && /Receiving end does not exist/i.test(result.err)) {
        // Контент-скрипт не на странице — определяем какой инжектить по URL.
        const url = tab.url || '';
        let scriptFile = null;
        if (url.includes('hh.ru')) scriptFile = 'content/hh.js';
        else if (url.includes('career.habr.com')) scriptFile = 'content/habr.js';
        else if (url.includes('linkedin.com')) scriptFile = 'content/linkedin.js';

        if (!scriptFile || !chrome.scripting) {
          sendResponse({ success: false, error: result.err });
          return;
        }

        try {
          await chrome.scripting.executeScript({
            target: { tabId: tab.id },
            // common.js первым — парсеры зависят от window.__ENC__.
            files: ['content/common.js', 'content/known.js', scriptFile],
          });
          // После инжекта content-скрипт сам вызовет PARSE_RESULT, либо
          // RE_PARSE listener зарегистрируется и ответит на повторный запрос.
          // Даём ему 200мс чтобы листенер был готов.
          await new Promise((r) => setTimeout(r, 200));
          result = await sendRePerse();
        } catch (injectErr) {
          sendResponse({
            success: false,
            error: 'Не удалось внедрить парсер: ' + (injectErr && injectErr.message),
          });
          return;
        }
      }

      if (result.ok) {
        sendResponse({ success: true, data: result.data });
      } else {
        sendResponse({ success: false, error: result.err || 'unknown' });
      }
    });
    return true;
  }
  // Восстановить авторизацию до открытия попапа: обновить свой токен либо
  // подхватить живую веб-сессию из куки. Возвращает { authorized }.
  if (message.type === 'ENSURE_AUTH') {
    (async () => {
      const auth = await readAuth();
      if (auth.authToken) { sendResponse({ authorized: true }); return; }
      const outcome = await ensureFreshToken();
      // 'transient' — сеть подвела; не считаем сессию мёртвой, но и токена нет.
      sendResponse({ authorized: outcome === 'refreshed', outcome });
    })();
    return true;
  }

  // PDF профиля LinkedIn (2.6.0). Content-скрипт сам жмёт «Ещё → Сохранить в
  // формате PDF», а файл LinkedIn отдаёт обычным скачиванием — его адрес
  // ловим здесь (chrome.downloads), скачивание отменяем, чтобы у рекрутёра в
  // «Загрузках» не копились Profile (N).pdf.
  if (message.type === 'LI_PDF_ARM') {
    armLinkedinPdfCatch();
    sendResponse({ armed: true });
    return false;
  }
  if (message.type === 'LI_PDF_WAIT') {
    waitLinkedinPdf(message.timeoutMs || 15000).then(sendResponse);
    return true;
  }
  if (message.type === 'LI_PDF_FETCH') {
    // Запасной путь, если content-скрипту адрес не отдался (другой домен).
    fetchPdfAsBase64(message.url).then(sendResponse);
    return true;
  }

  if (message.type === 'KNOWN_INDEX_TOUCH') {
    refreshKnownIndex();
    return false;
  }
  if (message.type === 'API_REQUEST') {
    // Запрос идёт отсюда: у service worker нет CORS-ограничений попапа, и он
    // переживает закрытие попапа, поэтому обновление токена не теряется.
    authedRequest(message.url, message.method, message.body).then((resp) => {
      sendResponse(resp);
      // Добавили кандидата — пусть вернувшись в выдачу, рекрутёр сразу увидит метку.
      if (resp && resp.success && /\/api\/magic-button\/parse$/.test(message.url || '')) {
        refreshKnownIndex({ force: true });
      }
    });
    return true;
  }
});


// ── PDF профиля LinkedIn (2.6.0) ──
// Эльвира, 17.12.2026: «вместо резюме (документа) скачивается скрин профиля».
// У LinkedIn нет прямой ссылки на PDF: «Сохранить в формате PDF» шлёт
// внутренний запрос, и файл приходит скачиванием. Ловим его 20 с после
// нажатия: адрес — с linkedin.com/licdn.com (или blob: страницы), похоже на PDF.
let liPdfCatch = null; // { until, url, waiters: [] }

function looksLikeLinkedinPdf(item) {
  const url = (item && (item.finalUrl || item.url)) || '';
  const hay = `${url} ${item.filename || ''} ${item.mime || ''}`;
  const fromLinkedin = /^blob:https:\/\/www\.linkedin\.com\//.test(url)
    || /^data:application\/pdf/.test(url)
    || /^https:\/\/([a-z0-9-]+\.)*(linkedin\.com|licdn\.com)\//i.test(url);
  return fromLinkedin && (/pdf|ambry/i.test(hay));
}

function armLinkedinPdfCatch() {
  liPdfCatch = { until: Date.now() + 20000, url: null, waiters: [] };
}

function finishLinkedinPdf(result) {
  const c = liPdfCatch;
  liPdfCatch = null;
  if (c) c.waiters.forEach((w) => w(result));
}

function waitLinkedinPdf(timeoutMs) {
  return new Promise((resolve) => {
    const c = liPdfCatch;
    if (!c) { resolve({ ok: false, reason: 'not-armed' }); return; }
    if (c.url) { finishLinkedinPdf({ ok: true, url: c.url }); resolve({ ok: true, url: c.url }); return; }
    c.waiters.push(resolve);
    setTimeout(() => {
      if (liPdfCatch === c) finishLinkedinPdf({ ok: false, reason: 'no-download' });
    }, timeoutMs);
  });
}

if (chrome.downloads && chrome.downloads.onCreated) {
  chrome.downloads.onCreated.addListener((item) => {
    const c = liPdfCatch;
    if (!c || Date.now() > c.until || !looksLikeLinkedinPdf(item)) return;
    const url = item.finalUrl || item.url;
    // Свой файл рекрутёру не нужен — карточка получит PDF сама.
    chrome.downloads.cancel(item.id, () => {
      void chrome.runtime.lastError;
      chrome.downloads.erase({ id: item.id }, () => void chrome.runtime.lastError);
    });
    if (c.waiters.length) finishLinkedinPdf({ ok: true, url });
    else c.url = url;
  });
}

async function fetchPdfAsBase64(url) {
  try {
    const resp = await fetch(url, { credentials: 'include' });
    if (!resp.ok) return { ok: false, reason: 'http ' + resp.status };
    const buf = await resp.arrayBuffer();
    const bytes = new Uint8Array(buf);
    if (String.fromCharCode(...bytes.slice(0, 4)) !== '%PDF') return { ok: false, reason: 'not-pdf' };
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    }
    return { ok: true, base64: btoa(bin), size: bytes.length };
  } catch (e) {
    return { ok: false, reason: String((e && e.message) || e) };
  }
}
