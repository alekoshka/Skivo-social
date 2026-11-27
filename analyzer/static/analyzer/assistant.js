// ИИ-помощник «Тони»: окно чата поверх страницы.
// Переписка хранится на сервере в сессии; при повторном открытии/переходе загружается заново.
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
  const attach = document.getElementById('assistant-attach');
  const greeting = log.firstElementChild;   // «Привет! Что хочешь сегодня спросить?»
  let loaded = false;
  let busy = false;
  let pending = null;   // неотправленное сообщение {text, attach}

  function csrf() {
    const m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    const el = document.querySelector('input[name=csrfmiddlewaretoken]');
    return el ? el.value : '';
  }

  function bubble(role, text, withAnalysis) {
    const div = document.createElement('div');
    div.className = 'assistant-msg ' + (role === 'user' ? 'from-user' : 'from-assistant');
    text.split(/\n{2,}/).forEach(function (para) {
      const p = document.createElement('p');
      p.textContent = para;           // только текст — без HTML из ответа модели
      div.appendChild(p);
    });
    if (withAnalysis) {
      const tag = document.createElement('span');
      tag.className = 'assistant-tag';
      tag.textContent = t.with_analysis;
      div.appendChild(tag);
    }
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
    return div;
  }

  async function loadHistory() {
    if (loaded) return;
    try {
      const r = await fetch(panel.dataset.historyUrl, {credentials: 'same-origin'});
      const data = await r.json();
      log.querySelectorAll('.assistant-msg').forEach(function (el) { if (el !== greeting) el.remove(); });
      (data.messages || []).forEach(function (m) { bubble(m.role, m.text, m.with_analysis); });
      loaded = true;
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

  function setBusy(on) {
    busy = on;
    typing.hidden = !on;
    sendBtn.disabled = on;
    if (on) log.scrollTop = log.scrollHeight;
  }

  async function send(text, attachId) {
    if (busy) return;
    errBox.hidden = true;
    const userEl = bubble('user', text, !!attachId);
    pending = {text: text, attach: attachId, el: userEl};
    setBusy(true);
    try {
      const r = await fetch(panel.dataset.sendUrl, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
        body: JSON.stringify({text: text, attach_video: attachId || null}),
      });
      let data = {};
      try { data = await r.json(); } catch (e) {}
      if (!r.ok || !data.ok) throw new Error(data.message || t.network);
      bubble('assistant', data.reply);
      pending = null;
      if (attach) attach.checked = false;   // измерения прикладываются к одному сообщению
    } catch (e) {
      // Текст не теряется: возвращаем его в поле и даём отправить ещё раз
      userEl.classList.add('failed');
      if (!input.value.trim()) input.value = text;
      showError(e.message && e.message !== 'Failed to fetch' ? e.message : t.network);
    } finally {
      setBusy(false);
    }
  }

  form.addEventListener('submit', function (ev) {
    ev.preventDefault();
    const text = input.value.trim();
    if (!text || busy) return;
    if (pending && pending.el) pending.el.remove();    // старая неудачная копия
    input.value = '';
    send(text, attach && attach.checked ? attach.value : null);
  });

  retryBtn.addEventListener('click', function () {
    if (!pending || busy) return;
    const p = pending;
    p.el.remove();
    if (input.value.trim() === p.text) input.value = '';
    send(p.text, p.attach);
  });

  input.addEventListener('keydown', function (ev) {
    // Enter — отправить, Shift+Enter — новая строка (на телефоне Enter = перенос)
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing &&
        window.matchMedia('(pointer: fine)').matches) {
      ev.preventDefault();
      form.requestSubmit();
    }
  });

  document.getElementById('assistant-reset').addEventListener('click', async function () {
    if (busy || !window.confirm(t.reset_confirm)) return;
    try {
      await fetch(panel.dataset.resetUrl, {method: 'POST', credentials: 'same-origin',
                                           headers: {'X-CSRFToken': csrf()}});
    } catch (e) {}
    log.querySelectorAll('.assistant-msg').forEach(function (el) { if (el !== greeting) el.remove(); });
    pending = null;
    errBox.hidden = true;
  });

  openBtn.addEventListener('click', function () { setOpen(panel.hidden); });
  document.getElementById('assistant-close').addEventListener('click', function () { setOpen(false); });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape' && !panel.hidden) setOpen(false);
  });

  // Окно было открыто на предыдущей странице этой сессии — открываем снова
  try { if (sessionStorage.getItem('fja-assistant-open')) setOpen(true); } catch (e) {}
})();
