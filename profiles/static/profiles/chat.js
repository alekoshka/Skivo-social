// Переписка: отправка без перезагрузки и опрос новых сообщений (без JS форма работает обычным POST).
(function () {
  'use strict';
  var log = document.getElementById('chat-log');
  if (!log) return;
  var form = document.getElementById('chat-form');
  var last = parseInt(log.dataset.last || '0', 10);
  var busy = false;

  function scrollDown() { log.scrollTop = log.scrollHeight; }

  function add(m) {
    if (m.id <= last || log.querySelector('[data-id="' + m.id + '"]')) return;
    var empty = log.querySelector('.sk-msg-empty');
    if (empty) empty.remove();
    var li = document.createElement('li');
    li.className = 'sk-msg' + (m.mine ? ' mine' : '');
    li.dataset.id = m.id;
    var text = document.createElement('span');
    text.className = 'sk-msg-text';
    text.textContent = m.text;                 // только текст — без HTML
    var time = document.createElement('time');
    time.textContent = m.date + ' ' + m.time;
    li.appendChild(text);
    li.appendChild(time);
    log.appendChild(li);
    last = Math.max(last, m.id);
  }

  function poll() {
    if (busy || document.hidden) return;
    busy = true;
    fetch(log.dataset.poll + '?after=' + last, { headers: { 'Accept': 'application/json' }, credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
        (d.messages || []).forEach(add);
        if (atBottom) scrollDown();
      })
      .catch(function () {})
      .then(function () { busy = false; });
  }

  scrollDown();
  setInterval(poll, 5000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });

  if (!form) return;
  var input = form.querySelector('textarea');
  function grow() { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 160) + 'px'; }
  input.addEventListener('input', grow);
  input.addEventListener('keydown', function (e) {
    // Enter — отправить, Shift+Enter — новая строка
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  form.addEventListener('submit', function (e) {
    if (!input.value.trim()) { e.preventDefault(); return; }
    e.preventDefault();
    var data = new FormData(form);
    var btn = form.querySelector('button');
    btn.disabled = true;
    fetch(location.pathname, { method: 'POST', body: data, credentials: 'same-origin',
      headers: { 'X-Requested-With': 'fetch', 'Accept': 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok) { alert(d.error || form.dataset.error); return; }
        add(d.message);
        input.value = '';
        grow();
        scrollDown();
      })
      .catch(function () { form.submit(); })
      .then(function () { btn.disabled = false; input.focus(); });
  });
})();
