/* Skivo — общие улучшения интерфейса. Всё работает и без JS (обычные формы и ссылки);
   скрипт добавляет: показ пароля, проверку имени пользователя, предпросмотр фото,
   «Поделиться», автосохранение настроек и закрытие меню аккаунта. */
(function () {
  'use strict';

  function toast(text, isError) {
    var el = document.getElementById('sk-saved');
    if (!el) {
      el = document.createElement('div');
      el.id = 'sk-saved';
      el.className = 'sk-saved';
      el.setAttribute('role', 'status');
      el.setAttribute('aria-live', 'polite');
      document.body.appendChild(el);
    }
    el.textContent = text;
    el.classList.toggle('error', !!isError);
    el.classList.add('show');
    clearTimeout(el._t);
    el._t = setTimeout(function () { el.classList.remove('show'); }, 2200);
  }

  // --- выбор в выпадающем списке сразу отправляет форму (язык) ---
  document.addEventListener('change', function (e) {
    var t = e.target;
    if (t.matches && t.matches('select[data-autosubmit]') && t.form && !t.form.hasAttribute('data-autosave')) t.form.submit();
  });

  // --- «Показать / Скрыть» пароль ---
  document.querySelectorAll('.sk-pw').forEach(function (box) {
    var input = box.querySelector('input'), btn = box.querySelector('.sk-pw-toggle');
    if (!input || !btn) return;
    btn.hidden = false;
    btn.addEventListener('click', function () {
      var show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      btn.textContent = show ? btn.dataset.hide : btn.dataset.show;
      btn.setAttribute('aria-label', show ? btn.dataset.hideLabel : btn.dataset.showLabel);
      btn.setAttribute('aria-pressed', show ? 'true' : 'false');
    });
  });

  // --- проверка «имя свободно» (сервер: GET ?u=) ---
  document.querySelectorAll('input[data-username-check]').forEach(function (input) {
    var out = document.getElementById(input.dataset.statusId), timer = null, last = input.value;
    if (!out) return;
    function check() {
      var v = input.value.trim();
      if (v === last) return;
      last = v;
      if (!v) { out.textContent = ''; out.className = 'sk-un-status'; return; }
      out.textContent = out.dataset.wait || '…';
      out.className = 'sk-un-status wait';
      fetch(input.dataset.usernameCheck + '?u=' + encodeURIComponent(v), { headers: { 'Accept': 'application/json' } })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (input.value.trim() !== v) return;
          out.textContent = d.message || '';
          out.className = 'sk-un-status ' + (d.ok ? 'ok' : 'bad');
          input.setAttribute('aria-invalid', d.ok ? 'false' : 'true');
        })
        .catch(function () { out.textContent = ''; out.className = 'sk-un-status'; });
    }
    input.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(check, 400); });
  });

  // --- предпросмотр выбранного фото: <input type=file data-preview="id"> ---
  document.addEventListener('change', function (e) {
    var input = e.target;
    if (!input.matches || !input.matches('input[type=file][data-preview]') || !input.files || !input.files[0]) return;
    var target = document.getElementById(input.dataset.preview);
    if (!target || !/^image\//.test(input.files[0].type)) return;
    var img = target.tagName === 'IMG' ? target : document.createElement('img');
    if (img !== target) {
      img.id = target.id;
      img.className = target.className;
      img.alt = '';
      target.replaceWith(img);
    }
    img.src = URL.createObjectURL(input.files[0]);
    var hint = document.getElementById(input.dataset.previewHint || '');
    if (hint) hint.hidden = false;
  });

  // --- «Поделиться»: системное меню или копирование ссылки ---
  document.querySelectorAll('[data-share]').forEach(function (btn) {
    btn.addEventListener('click', function (e) {
      var url = new URL(btn.dataset.share || btn.getAttribute('href'), location.href).href;
      if (navigator.share) {
        e.preventDefault();
        navigator.share({ title: btn.dataset.shareTitle || document.title, url: url }).catch(function () {});
      } else if (navigator.clipboard) {
        e.preventDefault();
        navigator.clipboard.writeText(url).then(function () { toast(btn.dataset.copied || 'OK'); });
      }
    });
  });

  // --- автосохранение настроек: <form data-autosave> (сервер отвечает JSON) ---
  function applyTheme(value) {
    var root = document.documentElement, m = window.matchMedia && matchMedia('(prefers-color-scheme: dark)');
    root.dataset.theme = value;
    root.dataset.mode = value === 'dark' || (value === 'system' && m && m.matches) ? 'dark' : 'light';
  }
  document.querySelectorAll('form[data-autosave]').forEach(function (form) {
    form.addEventListener('change', function (e) {
      var field = e.target;
      if (!field.name) return;
      var data = new FormData(form);
      form.setAttribute('aria-busy', 'true');
      fetch(form.action || location.href, {
        method: 'POST', body: data, credentials: 'same-origin',
        headers: { 'X-Requested-With': 'fetch', 'Accept': 'application/json' }
      }).then(function (r) {
        return r.json().then(function (d) { return { ok: r.ok && d.ok, d: d }; });
      }).then(function (res) {
        form.removeAttribute('aria-busy');
        if (!res.ok) {
          toast(res.d.message || form.dataset.error || 'Error', true);
          if (field.type === 'checkbox') field.checked = !field.checked;
          return;
        }
        if (/theme$/.test(field.name)) applyTheme(field.value);
        if (res.d.reload) { location.reload(); return; }
        toast(res.d.message || form.dataset.saved || 'OK');
      }).catch(function () {
        form.removeAttribute('aria-busy');
        form.submit();      // сеть/сервер недоступны для fetch — обычная отправка формы
      });
    });
  });

  // --- меню аккаунта: закрыть по клику мимо и по Esc ---
  document.addEventListener('click', function (e) {
    document.querySelectorAll('details.sk-account[open]').forEach(function (d) {
      if (!d.contains(e.target)) d.removeAttribute('open');
    });
  });
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    document.querySelectorAll('details.sk-account[open]').forEach(function (d) {
      d.removeAttribute('open');
      var s = d.querySelector('summary');
      if (s) s.focus();
    });
  });
})();
