// Страница результата: плеер, оверлей, вкладки «Разбор / История / Заметки»,
// «Показать момент» (перемотка + пауза), навигация по фазам, привязка к моменту видео.
// Все отметки времени — секунды ИСХОДНОГО видео; плеер может показывать замедленную
// версию (×factor), поэтому время видео = время исходника × factor.
(function () {
  'use strict';

  // --- Прогресс обработки -------------------------------------------------
  const processing = document.getElementById('processing');
  if (processing) {
    const url = processing.dataset.statusUrl;
    const bar = document.getElementById('progress-bar');
    const label = document.getElementById('status-label');
    const poll = async () => {
      try {
        const r = await fetch(url, { cache: 'no-store' });
        const s = await r.json();
        bar.style.width = s.progress + '%';
        label.textContent = s.status_label + ' — ' + s.progress + '%';
        if (s.done) { window.location.reload(); return; }
      } catch (e) { /* сеть моргнула — пробуем ещё */ }
      setTimeout(poll, 1500);
    };
    poll();
  }

  // --- Вкладки (работают и без JS — через ?tab=) ----------------------------
  const tabs = document.querySelectorAll('.tabs .tab');
  tabs.forEach((tab) => {
    tab.addEventListener('click', (ev) => {
      ev.preventDefault();
      const name = tab.dataset.tab;
      tabs.forEach((t) => {
        t.classList.toggle('active', t === tab);
        t.setAttribute('aria-selected', t === tab ? 'true' : 'false');
      });
      document.querySelectorAll('.tab-panel').forEach((p) => { p.hidden = p.id !== 'tab-' + name; });
      const url = new URL(window.location.href);
      url.searchParams.set('tab', name);
      history.replaceState(null, '', url);
    });
  });

  const video = document.getElementById('player');
  if (!video) return;

  const ov = JSON.parse(document.getElementById('overlay-data')?.textContent || '{}');
  const T = ov.text || {};
  const hud = document.getElementById('hud');
  const hudAlert = document.getElementById('hud-alert');
  const slowFactor = parseFloat(video.dataset.factor) || 1;   // замедление файла в плеере
  const duration = parseFloat(video.dataset.duration) || 0;   // длительность исходника, с
  const srcFps = parseFloat(ov.fps) || 0;
  let mode = video.dataset.mode || 'slowed';
  let loop = null;

  // Время исходника ↔ время текущего файла (оригинал не замедлен)
  const scale = () => (mode === 'original' ? 1 : slowFactor);
  const toVideo = (tReal) => tReal * scale();
  const toReal = (tVideo) => tVideo / scale();
  const realNow = () => toReal(video.currentTime);

  // --- Переключение источника с сохранением момента -------------------------
  document.querySelectorAll('.seg-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (btn.dataset.mode === mode) return;
      const tReal = realNow();
      const wasPlaying = !video.paused;
      document.querySelectorAll('.seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
      if (loop) loop = { start: toReal(loop.start), end: toReal(loop.end) };
      mode = btn.dataset.mode;
      if (loop) loop = { start: toVideo(loop.start), end: toVideo(loop.end) };
      video.src = btn.dataset.src;
      video.addEventListener('loadedmetadata', function once() {
        video.removeEventListener('loadedmetadata', once);
        video.currentTime = toVideo(tReal);
        if (wasPlaying) video.play();
      });
    });
  });

  // --- Скорость, обычная скорость, покадровый шаг ---------------------------
  const setRate = (rate, btn) => {
    video.playbackRate = rate;
    document.querySelectorAll('.rate, #normal-speed').forEach((b) => b.classList.toggle('active', b === btn));
  };
  document.querySelectorAll('.rate').forEach((btn) => {
    btn.addEventListener('click', () => setRate(parseFloat(btn.dataset.rate), btn));
  });
  // «Сначала посмотреть прыжок целиком в обычной скорости»: замедленный файл × factor
  document.getElementById('normal-speed')?.addEventListener('click', (ev) => {
    loop = null;
    setRate(Math.min(16, scale()), ev.currentTarget);
    const start = (ov.phases && ov.phases.approach) ? ov.phases.approach[0] : 0;
    video.currentTime = toVideo(start);
    video.play();
  });
  // Шаг = один кадр ИСХОДНОГО видео
  const step = (dir) => {
    video.pause();
    const dt = srcFps ? 1 / srcFps : 1 / 30;
    video.currentTime = Math.max(0, toVideo(realNow() + dir * dt));
  };
  document.getElementById('step-back')?.addEventListener('click', () => step(-1));
  document.getElementById('step-fwd')?.addEventListener('click', () => step(1));

  // --- «Показать момент»: перемотать на отметку и поставить на паузу ---------
  function showMoment(tReal) {
    loop = null;
    clearActive();
    video.pause();
    const go = () => { video.currentTime = toVideo(Math.max(0, tReal)); };
    if (video.readyState >= 1) go(); else video.addEventListener('loadedmetadata', go, { once: true });
    video.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest('.show-moment');
    if (!btn) return;
    ev.preventDefault();
    showMoment(parseFloat(btn.dataset.t));
  });

  // Навигация по фазам: заход → толчок → полёт → приземление → выезд
  document.querySelectorAll('.phase-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const span = (ov.phases || {})[btn.dataset.phase];
      if (span) showMoment(span[0]);
    });
  });

  // --- Шкала времени и оверлей ----------------------------------------------
  const head = document.getElementById('tl-head');
  const readout = document.getElementById('time-readout');
  const timeline = document.getElementById('timeline');
  function renderHud(tReal) {
    let phase = '';
    for (const [key, span] of Object.entries(ov.phases || {})) {
      if (tReal >= span[0] && tReal <= span[1]) { phase = (ov.phaseLabels || {})[key] || key; break; }
    }
    const headTxt = tReal.toFixed(2) + ' ' + (T.realTime || '') + (mode === 'original' ? '' : ' · ' + (T.slow || ''));
    hud.textContent = headTxt + (phase ? '\n' + (T.phase || '') + ': ' + phase : '');
    const els = (ov.elements || []).filter((e) => tReal >= e.start && tReal <= e.end).map((e) => e.title);
    if (els.length) hud.textContent += '\n' + els.join(' · ');
    const active = (ov.errors || []).filter((e) => tReal >= e.start && tReal <= e.end).map((e) => e.title);
    hudAlert.hidden = !active.length;
    hudAlert.textContent = active.join(' · ');
  }
  video.addEventListener('timeupdate', () => {
    const tReal = realNow();
    if (duration && head) head.style.left = Math.min(100, (100 * tReal) / duration) + '%';
    if (readout) {
      readout.textContent = tReal.toFixed(2) + ' ' + (T.realTime || '') +
        (srcFps ? ' · ' + (T.frame || '') + ' ' + Math.round(tReal * srcFps) : '');
    }
    renderHud(tReal);
    if (loop && (video.currentTime >= loop.end || video.currentTime < loop.start - 0.5)) {
      video.currentTime = loop.start;
    }
  });
  renderHud(0);
  timeline?.addEventListener('click', (ev) => {
    if (ev.target.closest('.tl-mark') || !duration) return;
    const rect = timeline.getBoundingClientRect();
    showMoment(((ev.clientX - rect.left) / rect.width) * duration);
  });

  // --- Ошибки ISU: «Показать в замедлении» — повтор фрагмента ---------------
  function clearActive() {
    document.querySelectorAll('.error-card.playing, .tl-mark.playing').forEach((el) => el.classList.remove('playing'));
  }
  function playSegment(startReal, endReal, card) {
    const margin = 0.25;
    loop = { start: toVideo(Math.max(0, startReal - margin)), end: toVideo(endReal + margin) };
    clearActive();
    if (card) {
      card.classList.add('playing');
      document.querySelector(`.tl-mark[data-error="${card.id.replace('error-', '')}"]`)?.classList.add('playing');
    }
    video.currentTime = loop.start;
    video.play();
  }
  document.querySelectorAll('.play-error').forEach((btn) => {
    btn.addEventListener('click', () => {
      const card = btn.closest('.error-card');
      if (card && card.classList.contains('playing')) { loop = null; clearActive(); video.pause(); return; }
      playSegment(parseFloat(btn.dataset.start), parseFloat(btn.dataset.end), card);
    });
  });
  document.querySelectorAll('.tl-mark').forEach((mark) => {
    mark.addEventListener('click', () => {
      const card = document.getElementById('error-' + mark.dataset.error);
      const btn = card?.querySelector('.play-error, .show-moment');
      btn?.click();
    });
  });

  // --- Привязка к текущему моменту видео (заметки, отметки, отрыв) ----------
  const fmt = (t) => {
    const m = Math.floor(t / 60);
    return String(m).padStart(2, '0') + ':' + (t - m * 60).toFixed(2).padStart(5, '0');
  };
  document.querySelectorAll('.js-bind-time').forEach((box) => {
    const form = box.closest('form');
    const field = form.querySelector('input[name="time_s"]');
    const preview = form.querySelector('.js-time-preview');
    const sync = () => {
      if (box.checked) {
        // при редактировании сохраняем прежнюю отметку, пока пользователь не перемотает видео
        if (!field.value || field.dataset.fresh === '1') field.value = realNow().toFixed(3);
        field.dataset.fresh = '1';
        if (preview) preview.textContent = fmt(parseFloat(field.value));
      } else {
        field.value = '';
        if (preview) preview.textContent = '';
      }
    };
    box.addEventListener('change', () => { field.dataset.fresh = '1'; sync(); });
    video.addEventListener('pause', () => { if (box.checked && field.dataset.fresh === '1') sync(); });
    form.addEventListener('submit', () => { if (box.checked && field.dataset.fresh === '1') field.value = realNow().toFixed(3); if (!box.checked) field.value = ''; });
    if (box.checked && preview && field.value) preview.textContent = fmt(parseFloat(field.value));
  });
  document.querySelectorAll('form.js-current-time').forEach((form) => {
    form.addEventListener('submit', () => {
      form.querySelector('input[name="time_s"]').value = realNow().toFixed(3);
    });
  });
})();
