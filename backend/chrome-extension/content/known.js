// Окно «Уже был(а) у нас» (04.12.2026). Рекрутёр открывает резюме человека,
// который у нас ТОЧНО был (сервер: /api/magic-button/known-candidate — ≥2
// признака личности или та же ссылка на резюме), и в правом верхнем углу,
// под значком расширения, всплывает окно: что с ним было — воронки с этапами,
// отказ, кто добавил. Проверку запускает background.js сам, по разбору
// страницы; сюда приходит готовый ответ (SHOW_KNOWN_CANDIDATE).
// «Не показывать такие уведомления» выключает окна насовсем (knownAlertsOff в
// chrome.storage); включить обратно — галочкой в окне расширения.
(function () {
  if (window.__ENC_KNOWN__) return;
  window.__ENC_KNOWN__ = true;

  const OFF_KEY = 'knownAlertsOff';
  const HOST_ID = 'staffwise-known-candidate';

  const TONE = {
    new: 'new', applied: 'new',
    hired: 'done', transferred: 'done', probation: 'done',
    rejected: 'off', withdrawn: 'off', dismissed: 'off', quit: 'off',
    reserve: 'muted', other: 'muted',
  };

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  // Сервер отдаёт время UTC без пояса («2026-10-12T08:41:00») — дописываем Z.
  function fmtDate(iso) {
    if (!iso) return '';
    const d = new Date(/Z|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + 'Z');
    if (isNaN(d)) return '';
    const sameYear = d.getFullYear() === new Date().getFullYear();
    return d.toLocaleDateString('ru', sameYear
      ? { day: 'numeric', month: 'short' }
      : { day: 'numeric', month: 'short', year: 'numeric' });
  }

  function chip(label, key) {
    return `<span class="chip ${TONE[key] || ''}">${esc(label || key)}</span>`;
  }

  const CSS = `
    :host { all: initial; }
    .box { position: fixed; top: 12px; right: 12px; z-index: 2147483647; width: 340px; max-width: calc(100vw - 24px);
      max-height: calc(100vh - 24px); overflow-y: auto; box-sizing: border-box;
      font: 13px/1.45 -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; color: #ececf3;
      background: #15151d; border-radius: 18px; padding: 12px 14px 10px;
      box-shadow: 0 12px 32px rgba(0,0,0,.35), 0 0 0 1px rgba(255,255,255,.06);
      animation: in .22s cubic-bezier(.2,.9,.3,1.2) both; }
    @keyframes in { from { opacity: 0; transform: translateY(-8px) scale(.98); } to { opacity: 1; transform: none; } }
    @media (prefers-reduced-motion: reduce) { .box { animation: none; } }
    .top { display: flex; align-items: center; gap: 8px; }
    .logo { width: 22px; height: 22px; border-radius: 7px; background: #2a2a3a; color: #a9a9ff;
      display: flex; align-items: center; justify-content: center; font-weight: 600; font-size: 12px; flex-shrink: 0; }
    .title { font-weight: 600; font-size: 13.5px; }
    .x { margin-left: auto; background: transparent; border: 0; color: #6c6c84; font-size: 18px; line-height: 1;
      padding: 2px 6px; border-radius: 8px; cursor: pointer; font-family: inherit; }
    .x:hover { color: #b9b9d0; background: #262636; }
    .name { display: block; margin-top: 8px; font-weight: 600; font-size: 14px; color: #a9a9ff; text-decoration: none; }
    .name:hover { text-decoration: underline; }
    .why { margin-top: 2px; color: #8a8aa0; font-size: 11.5px; }
    .rej { margin-top: 10px; padding: 8px 11px; border-radius: 13px; background: #3a2226; color: #f4a7ad; }
    .rej b { font-weight: 600; }
    .rej div + div { margin-top: 2px; color: #d99aa0; font-size: 12px; }
    .apps { margin-top: 10px; background: #1f1f2a; border-radius: 13px; padding: 6px 11px; }
    .row { padding: 5px 0; }
    .row + .row { border-top: 1px solid #2c2c3c; }
    .line { display: flex; align-items: center; gap: 8px; }
    .vac { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .meta { margin-top: 1px; color: #8a8aa0; font-size: 11px; }
    .more { color: #8a8aa0; font-size: 11px; padding: 2px 0 3px; }
    .chip { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px; background: #33284a; color: #d8c4ff; white-space: nowrap; }
    .chip.new { background: #1e2a44; color: #93c5fd; }
    .chip.done { background: #183326; color: #86d9a8; }
    .chip.off { background: #3a2226; color: #f4a7ad; }
    .chip.muted { background: #262636; color: #b9b9d0; }
    .added { margin-top: 8px; color: #8a8aa0; font-size: 11.5px; }
    .open { display: block; margin-top: 10px; padding: 9px; border-radius: 12px; text-align: center;
      background: #8b8cf8; color: #15151d; font-weight: 600; text-decoration: none; }
    .open:hover { background: #9d9efa; }
    .mute { display: block; width: 100%; margin-top: 6px; padding: 6px; background: transparent; border: 0;
      color: #6c6c84; font: inherit; font-size: 11.5px; cursor: pointer; border-radius: 10px; }
    .mute:hover { color: #b9b9d0; background: #1f1f2a; }
    .bye { color: #b9b9d0; font-size: 12.5px; padding: 2px 0; }
    .bye small { display: block; margin-top: 3px; color: #8a8aa0; font-size: 11.5px; }
  `;

  function rejectionHtml(pr) {
    if (!pr) return '';
    const when = fmtDate(pr.date);
    const head = (pr.kind === 'no_show' ? 'Не пришёл(а)' : 'Был отказ') + (when ? ' ' + when : '') +
      (pr.vacancy_title ? ` · «${pr.vacancy_title}»` : '');
    const who = [
      pr.recruiter_name,
      pr.source === 'archive' ? `ClickUp: ${pr.from_stage || 'архив'}` : (pr.from_stage ? `с этапа «${pr.from_stage}»` : ''),
    ].filter(Boolean).join(' · ');
    return `<div class="rej"><div><b>${esc(head)}</b>${(pr.count || 0) > 1 ? esc(' · всего ' + pr.count) : ''}</div>` +
      (who ? `<div>${esc(who)}</div>` : '') +
      (pr.reason ? `<div>Причина: ${esc(pr.reason)}</div>` : '') +
      (pr.comment ? `<div>«${esc(pr.comment)}»</div>` : '') + '</div>';
  }

  function render(c, base) {
    const url = `${base}/all-candidates?entity=${Number(c.entity_id)}${c.archived ? '&archived=1' : ''}`;
    const apps = c.applications || [];
    const extra = (c.applications_total || apps.length) - apps.length;
    const appsHtml = apps.length
      ? `<div class="apps">${apps.map((a) => {
          const meta = [fmtDate(a.date), a.recruiter_name].filter(Boolean).join(' · ');
          return `<div class="row"><div class="line"><span class="vac">${esc(a.vacancy_title)}</span>${chip(a.stage, a.stage_key)}</div>` +
            (meta ? `<div class="meta">${esc(meta)}</div>` : '') + '</div>';
        }).join('')}${extra > 0 ? `<div class="more">и ещё ${extra}</div>` : ''}</div>`
      : (c.archived ? '' : `<div class="apps"><div class="row"><div class="line"><span class="vac">Ни в одной воронке</span>${chip(c.status, c.status_key)}</div></div></div>`);
    // У архивной карточки (ClickUp) строку «Добавлен…» не пишем вовсе.
    const added = c.archived
      ? ''
      : ['Добавлен', fmtDate(c.added_at), c.added_by ? '· ' + c.added_by : ''].filter(Boolean).join(' ');
    return `
      <div class="box" role="dialog" aria-label="Кандидат уже был(а) у нас">
        <div class="top">
          <div class="logo">S</div>
          <div class="title">Уже был(а) у нас</div>
          <button class="x" type="button" data-act="close" title="Закрыть" aria-label="Закрыть">×</button>
        </div>
        <a class="name" href="${url}" target="_blank" rel="noopener">${esc(c.name)}</a>
        ${(c.reasons || []).length ? `<div class="why">Совпало: ${esc(c.reasons.join(' · '))}</div>` : ''}
        ${rejectionHtml(c.prior_rejection)}
        ${appsHtml}
        ${added ? `<div class="added">${esc(added)}</div>` : ''}
        <a class="open" href="${url}" target="_blank" rel="noopener">Открыть карточку в Staffwise</a>
        <button class="mute" type="button" data-act="off">Не показывать такие уведомления</button>
      </div>`;
  }

  function remove() {
    const old = document.getElementById(HOST_ID);
    if (old) old.remove();
  }

  function show(c, base) {
    remove();
    const host = document.createElement('div');
    host.id = HOST_ID;
    const root = host.attachShadow({ mode: 'open' });
    root.innerHTML = `<style>${CSS}</style>${render(c, base)}`;
    root.addEventListener('click', (e) => {
      const act = e.target && e.target.closest && e.target.closest('[data-act]');
      if (!act) return;
      if (act.dataset.act === 'close') { remove(); return; }
      if (act.dataset.act === 'off') {
        try { chrome.storage.local.set({ [OFF_KEY]: true }); } catch (_) {}
        const box = root.querySelector('.box');
        box.innerHTML = '<div class="bye">Больше не будем показывать.' +
          '<small>Включить обратно — в окне расширения, галочка внизу.</small></div>';
        setTimeout(remove, 4000);
      }
    });
    (document.body || document.documentElement).appendChild(host);
  }

  chrome.runtime.onMessage.addListener((msg) => {
    if (!msg || msg.type !== 'SHOW_KNOWN_CANDIDATE' || !msg.candidate) return;
    // LinkedIn — одностраничное приложение: пока шла проверка, рекрутёр мог
    // уйти на другой профиль. Окно чужого человека хуже, чем никакого.
    if (msg.pageUrl && msg.pageUrl.split('#')[0] !== location.href.split('#')[0]) return;
    show(msg.candidate, msg.base || 'https://staffwise.club');
  });
})();
