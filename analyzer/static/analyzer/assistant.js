// ИИ-помощник «Тони»: окно чата поверх страницы.
// Переписка хранится на сервере в сессии; при повторном открытии/переходе загружается заново.
// Разбор прыжка идёт на сервере в фоне: Тони сразу пишет «смотрю видео», окно опрашивает
// /assistant/job/<id>/ и заменяет это сообщение ответом (можно закрыть окно и вернуться).
(function () {
  'use strict';
  const panel = document.getElementById('assistant-panel');
  const openBtn = document.getElementById('assistant-open');
  if (!panel || !openBtn) return;

  const t = JSON.parse(document.getElementById('assistant-i18n').textContent);
  const log = document.getElementById('assistant-log');
  const typing = document.getElementById('assistant-typing');
  const form = document.getElementById('assistant-form');
  const input = document.getElementById('assistant-input');
  const sendBtn = document.getElementById('assistant-send');
  const errBox = document.getElementById('assistant-error');
  const errText = document.getElementById('assistant-error-text');
  const retryBtn = document.getElementById('assistant-retry');
  const attach = document.getElementById('assistant-attach');          // <select> прыжка для разбора
  const noteFrames = document.getElementById('assistant-review-note');
  const noteNumbers = document.getElementById('assistant-review-note-numbers');
  const chips = document.getElementById('assistant-chips');
  // данные профиля (только разрешённые в настройках приватности) — к одному сообщению
  const attachProfile = document.getElementById('assistant-attach-profile');
  const greeting = log.firstElementChild;   // «Привет! Что хочешь сегодня спросить?»
  const POLL_MS = 1500;
  let loaded = false;
  let busy = false;
  let pending = null;     // неотправленное сообщение {text, attach, profile, el}
  let review = null;      // идущий разбор {job, el, timer}

  function csrf() {
    const m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    const el = document.querySelector('input[name=csrfmiddlewaretoken]');
    return el ? el.value : '';
  }

  function fill(div, text) {
    div.textContent = '';
    text.split(/\n{2,}/).forEach(function (para) {
      const p = document.createElement('p');
      p.textContent = para;           // только текст — без HTML из ответа модели
      div.appendChild(p);
    });
  }

  function bubble(role, text, tag) {
    const div = document.createElement('div');
    div.className = 'assistant-msg ' + (role === 'user' ? 'from-user' : 'from-assistant');
    fill(div, text);
    if (tag) {
      const span = document.createElement('span');
      span.className = 'assistant-tag';
      span.textContent = tag;
      div.appendChild(span);
    }
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
    return div;
  }

  function tagFor(m) {
    if (m.with_frames) return t.with_frames;
    return m.with_analysis ? t.with_analysis : '';
  }

  // ---- «смотрю видео и вернусь»: сообщение Тони с этапами разбора
  function reviewBubble(stage) {
    const div = document.createElement('div');
    div.className = 'assistant-msg from-assistant assistant-reviewing';
    div.setAttribute('aria-busy', 'true');
    const p = document.createElement('p');
    p.textContent = t.reviewing;
    const steps = document.createElement('ol');
    steps.className = 'assistant-steps';
    ['analysis', 'frames', 'writing'].forEach(function (key) {
      const li = document.createElement('li');
      li.dataset.stage = key;
      li.textContent = t['stage_' + key];
      steps.appendChild(li);
    });
    div.appendChild(p);
    div.appendChild(steps);
    log.appendChild(div);
    setStage(div, stage);
    log.scrollTop = log.scrollHeight;
    return div;
  }

  function setStage(div, stage) {
    const order = ['analysis', 'frames', 'writing'];
    const at = Math.max(0, order.indexOf(stage));
    div.querySelectorAll('.assistant-steps li').forEach(function (li, i) {
      li.className = i < at ? 'done' : (i === at ? 'now' : '');
    });
  }

  function watch(job, stage) {
    stopWatch();
    review = {job: job, el: reviewBubble(stage), timer: null};
    setBusy(true, true);
    poll();
  }

  function stopWatch() {
    if (review && review.timer) clearTimeout(review.timer);
    review = null;
  }

  async function poll() {
    if (!review) return;
    const current = review;
    let data = {};
    try {
      const r = await fetch(panel.dataset.jobUrl.replace(/0\/$/, current.job + '/'), {credentials: 'same-origin'});
      try { data = await r.json(); } catch (e) {}
    } catch (e) {
      current.timer = setTimeout(poll, POLL_MS * 2);   // сеть мигнула — пробуем ещё
      return;
    }
    if (review !== current) return;
    if (data.status === 'running') {
      setStage(current.el, data.stage);
      current.timer = setTimeout(poll, POLL_MS);
      return;
    }
    stopWatch();
    setBusy(false);
    if (data.status === 'done') {
      current.el.classList.remove('assistant-reviewing');
      current.el.removeAttribute('aria-busy');
      fill(current.el, data.reply);
      log.scrollTop = log.scrollHeight;
      pending = null;
    } else {
      current.el.remove();
      if (pending && pending.el) pending.el.classList.add('failed');
      if (!pending && data.text) pending = {text: data.text, attach: data.video, profile: false, el: null};
      if (pending && !input.value.trim()) input.value = pending.text;
      showError(data.message || t.network);
    }
  }

  async function loadHistory() {
    if (loaded) return;
    try {
      const r = await fetch(panel.dataset.historyUrl, {credentials: 'same-origin'});
      const data = await r.json();
      log.querySelectorAll('.assistant-msg').forEach(function (el) { if (el !== greeting) el.remove(); });
      (data.messages || []).forEach(function (m) { bubble(m.role, m.text, m.role === 'user' ? tagFor(m) : ''); });
      loaded = true;
      const p = data.pending;
      if (p && p.status === 'running') watch(p.job, p.stage);
      else if (p && p.status === 'failed') {
        if (!input.value.trim()) input.value = p.text || '';
        pending = {text: p.text || '', attach: p.video, profile: false, el: null};
        showError(p.message || t.network);
      }
    } catch (e) { /* без истории окно всё равно работает */ }
  }

  function setOpen(open) {
    panel.hidden = !open;
    openBtn.setAttribute('aria-expanded', String(open));
    document.body.classList.toggle('assistant-open', open);
    if (open) {
      loadHistory().then(function () { log.scrollTop = log.scrollHeight; });
      // на телефоне не открываем клавиатуру сразу — человек сначала видит переписку
      if (window.matchMedia('(min-width: 641px)').matches) input.focus();
      try { sessionStorage.setItem('fja-assistant-open', '1'); } catch (e) {}
    } else {
      openBtn.focus();
      try { sessionStorage.removeItem('fja-assistant-open'); } catch (e) {}
    }
  }

  function showError(message) {
    errText.textContent = message;
    errBox.hidden = false;
  }

  function setBusy(on, reviewing) {
    busy = on;
    typing.hidden = !on || !!reviewing;     // при разборе вместо «печатает…» — этапы в сообщении
    sendBtn.disabled = on;
    if (on) log.scrollTop = log.scrollHeight;
  }

  function selectedHasFrames() {
    const opt = attach && attach.selectedOptions[0];
    return !!(opt && opt.value && opt.dataset.frames === '1' &&
      document.getElementById('assistant-include-frames')?.checked);
  }

  document.getElementById('assistant-include-frames')?.addEventListener('change', updateReviewUi);

  function updateReviewUi() {
    if (!attach) return;
    const on = !!attach.value;
    if (chips) chips.hidden = !on;
    if (noteFrames) noteFrames.hidden = !(on && selectedHasFrames());
    if (noteNumbers) noteNumbers.hidden = !(on && !selectedHasFrames());
  }

  async function send(text, attachId, withProfile) {
    if (busy) return;
    errBox.hidden = true;
    const userEl = bubble('user', text, attachId ? (selectedHasFrames() ? t.with_frames : t.with_analysis) : '');
    pending = {text: text, attach: attachId, profile: withProfile, el: userEl};
    setBusy(true, !!attachId);
    try {
      const r = await fetch(panel.dataset.sendUrl, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
        body: JSON.stringify({text: text, attach_video: attachId || null,
                              attach_profile: !!withProfile,
                              allow_external_ai: !!document.getElementById('assistant-external-consent')?.checked,
                              include_frames: !!document.getElementById('assistant-include-frames')?.checked}),
      });
      let data = {};
      try { data = await r.json(); } catch (e) {}
      if (!r.ok || !data.ok) throw new Error(data.message || t.network);
      // прыжок прикладывается к одному сообщению; дальше разговор идёт по той же переписке
      if (attach) { attach.value = ''; updateReviewUi(); }
      if (attachProfile) attachProfile.checked = false;
      if (data.job) {
        if (data.status === 'done') {
          bubble('assistant', data.reply);
          pending = null;
          setBusy(false);
        } else {
          watch(data.job, data.stage);
        }
        return;
      }
      bubble('assistant', data.reply);
      pending = null;
      setBusy(false);
    } catch (e) {
      // Текст не теряется: возвращаем его в поле и даём отправить ещё раз
      userEl.classList.add('failed');
      if (!input.value.trim()) input.value = text;
      showError(e.message && e.message !== 'Failed to fetch' ? e.message : t.network);
      setBusy(false);
    }
  }

  form.addEventListener('submit', function (ev) {
    ev.preventDefault();
    const text = input.value.trim();
    if (!text || busy) return;
    if (pending && pending.el) pending.el.remove();    // старая неудачная копия
    input.value = '';
    send(text, attach && attach.value ? attach.value : null,
         attachProfile && attachProfile.checked);
  });

  retryBtn.addEventListener('click', function () {
    if (!pending || busy) return;
    const p = pending;
    if (p.el) p.el.remove();
    if (input.value.trim() === p.text) input.value = '';
    if (attach && p.attach) { attach.value = String(p.attach); updateReviewUi(); }
    send(p.text, p.attach, p.profile);
  });

  input.addEventListener('keydown', function (ev) {
    // Enter — отправить, Shift+Enter — новая строка (на телефоне Enter = перенос)
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing &&
        window.matchMedia('(pointer: fine)').matches) {
      ev.preventDefault();
      form.requestSubmit();
    }
  });

  if (attach) attach.addEventListener('change', updateReviewUi);
  if (chips) chips.addEventListener('click', function (ev) {
    const chip = ev.target.closest('[data-prompt]');
    if (!chip || busy) return;
    input.value = chip.dataset.prompt;
    form.requestSubmit();
  });

  // «Попросить Тони разобрать» на странице видео: открыть чат и сразу отправить просьбу о разборе
  document.querySelectorAll('[data-assistant-review]').forEach(function (btn) {
    btn.addEventListener('click', async function () {
      setOpen(true);
      await loadHistory();
      if (busy || !attach) return;
      attach.value = btn.dataset.assistantReview;
      updateReviewUi();
      if (!attach.value) return;
      input.value = t.review_prompt;
      form.requestSubmit();
    });
  });

  document.getElementById('assistant-reset').addEventListener('click', async function () {
    if (!window.confirm(t.reset_confirm)) return;
    try {
      await fetch(panel.dataset.resetUrl, {method: 'POST', credentials: 'same-origin',
                                           headers: {'X-CSRFToken': csrf()}});
    } catch (e) {}
    stopWatch();
    setBusy(false);
    log.querySelectorAll('.assistant-msg').forEach(function (el) { if (el !== greeting) el.remove(); });
    pending = null;
    errBox.hidden = true;
  });

  openBtn.addEventListener('click', function () { setOpen(panel.hidden); });
  document.getElementById('assistant-close').addEventListener('click', function () { setOpen(false); });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape' && !panel.hidden) setOpen(false);
  });

  updateReviewUi();
  // Окно было открыто на предыдущей странице этой сессии — открываем снова
  try { if (sessionStorage.getItem('fja-assistant-open')) setOpen(true); } catch (e) {}
})();
