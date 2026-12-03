// Профиль: подсказки на графиках, состояние «Сохраняем…», подтверждения, автоотправка фильтров.
// Всё работает и без JS (формы — обычные POST/GET), скрипт только улучшает удобство.
(function () {
  'use strict';

  // Подсказка при наведении / фокусе на точку или столбец графика
  document.querySelectorAll('.pf-chart').forEach(function (fig) {
    const tip = fig.querySelector('.pf-tip');
    if (!tip) return;
    function show(el) {
      const box = fig.getBoundingClientRect();
      const r = el.getBoundingClientRect();
      tip.textContent = el.dataset.tip;
      tip.hidden = false;
      let x = r.left + r.width / 2 - box.left;
      x = Math.max(70, Math.min(box.width - 70, x));
      tip.style.left = x + 'px';
      tip.style.top = (r.top - box.top) + 'px';
    }
    function hide() { tip.hidden = true; }
    fig.querySelectorAll('[data-tip]').forEach(function (el) {
      el.addEventListener('mouseenter', function () { show(el); });
      el.addEventListener('focus', function () { show(el); });
      el.addEventListener('mouseleave', hide);
      el.addEventListener('blur', hide);
    });
  });

  // Кнопка отправки: «занято», чтобы не отправить форму дважды
  document.querySelectorAll('form').forEach(function (form) {
    form.addEventListener('submit', function (ev) {
      const btn = ev.submitter;
      if (!btn || form.dataset.noBusy !== undefined) return;
      if (btn.dataset.confirm && !window.confirm(btn.dataset.confirm)) {
        ev.preventDefault();
        return;
      }
      // блокируем после того, как браузер собрал данные формы (значение кнопки уже в них)
      setTimeout(function () { btn.setAttribute('aria-busy', 'true'); btn.disabled = true; }, 0);
    });
  });

  // Фильтры (прыжок на графике) — сразу при выборе
  document.querySelectorAll('select[data-autosubmit]').forEach(function (sel) {
    sel.addEventListener('change', function () { sel.form.requestSubmit(); });
  });

  // Предпросмотр аватара перед загрузкой
  document.querySelectorAll('input[type=file][data-preview]').forEach(function (input) {
    input.addEventListener('change', function () {
      const img = document.getElementById(input.dataset.preview);
      const file = input.files && input.files[0];
      if (!img || !file || !file.type.startsWith('image/')) return;
      const url = URL.createObjectURL(file);
      if (img.tagName === 'IMG') { img.src = url; } else {
        const el = document.createElement('img');
        el.className = img.className; el.src = url; el.alt = ''; el.id = img.id;
        img.replaceWith(el);
      }
    });
  });
})();
