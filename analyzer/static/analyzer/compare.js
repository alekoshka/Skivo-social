// Сравнение двух попыток с синхронизацией по отрыву.
// Время «относительно отрыва» rel одинаково для обоих видео: каждое показывает момент
// (свой_отрыв + rel) по времени СВОЕГО исходного видео. Файл в плеере может быть
// замедлен (×factor), поэтому время файла = (takeoff + rel) × factor. Так сравнение
// работает и при разном FPS, и при разном замедлении.
(function () {
  'use strict';
  const data = JSON.parse(document.getElementById('players-data')?.textContent || 'null');
  const text = JSON.parse(document.getElementById('compare-text')?.textContent || '{}');

  // «Отметить отрыв»: текущий момент видео этой колонки → секунды исходника
  document.querySelectorAll('form.js-mark-takeoff').forEach((form) => {
    form.addEventListener('submit', () => {
      const slot = form.dataset.slot;
      const el = document.getElementById('cmp-' + slot);
      const factor = (data && data[slot] && data[slot].factor) || 1;
      form.querySelector('input[name="time_s"]').value = el ? (el.currentTime / factor).toFixed(3) : '';
    });
  });
  if (!data || !data.a || !data.b) return;

  const P = ['a', 'b'].map((slot) => ({ ...data[slot], el: document.getElementById('cmp-' + slot) }));
  const slider = document.getElementById('sync-slider');
  const readout = document.getElementById('sync-readout');
  const toggle = document.getElementById('sync-toggle');
  const speedSel = document.getElementById('sync-speed');
  const ready = P.every((p) => p.takeoff !== null && p.takeoff !== undefined && p.el);

  const fmt = (rel) => (rel >= 0 ? '+' : '−') + Math.abs(rel).toFixed(2) + ' ' + (text.s || 's');
  const videoTime = (p, rel) => (p.takeoff + rel) * p.factor;          // время файла
  const relOf = (p) => p.el.currentTime / p.factor - p.takeoff;         // rel из положения видео

  // Общий промежуток, доступный у обоих видео (секунды относительно отрыва)
  const durationOf = (p) => (p.duration || (p.el.duration / p.factor) || 0);
  function range() {
    const lo = Math.max(...P.map((p) => -p.takeoff));
    const hi = Math.min(...P.map((p) => durationOf(p) - p.takeoff));
    return [lo, Math.max(lo, hi)];
  }

  function syncOn() { return ready && toggle.checked; }

  if (!ready) {
    toggle.checked = false;
    toggle.disabled = true;
    document.getElementById('sync-missing').hidden = false;
    slider.disabled = true;
    document.getElementById('sync-zero').disabled = true;
  }

  function setupSlider() {
    if (!ready) return;
    const [lo, hi] = range();
    slider.min = lo.toFixed(2);
    slider.max = hi.toFixed(2);
    slider.value = Math.min(Math.max(0, lo), hi).toFixed(2);
    readout.textContent = fmt(parseFloat(slider.value));
  }
  P.forEach((p) => p.el.addEventListener('loadedmetadata', setupSlider));
  setupSlider();

  function seek(rel) {
    const [lo, hi] = range();
    rel = Math.min(Math.max(rel, lo), hi);
    P.forEach((p) => { p.el.currentTime = Math.max(0, videoTime(p, rel)); });
    slider.value = rel.toFixed(2);
    readout.textContent = fmt(rel);
  }

  function pauseAll() { P.forEach((p) => p.el.pause()); }

  function play() {
    const speed = parseFloat(speedSel.value) || 0.25;      // скорость относительно реального времени
    P.forEach((p) => { p.el.playbackRate = Math.min(16, Math.max(0.0625, speed * p.factor)); });
    if (syncOn()) {
      const [, hi] = range();
      if (parseFloat(slider.value) >= hi - 0.01) seek(range()[0]);
      else seek(parseFloat(slider.value));
    }
    P.forEach((p) => p.el.play());
  }

  document.getElementById('sync-play').addEventListener('click', play);
  document.getElementById('sync-pause').addEventListener('click', pauseAll);
  document.getElementById('sync-zero').addEventListener('click', () => { pauseAll(); seek(0); });
  slider.addEventListener('input', () => { pauseAll(); seek(parseFloat(slider.value)); });
  speedSel.addEventListener('change', () => { if (!P[0].el.paused) play(); });

  // Ведущее видео — первое: второе подтягиваем, если разошлись больше чем на ~1 кадр
  P[0].el.addEventListener('timeupdate', () => {
    if (!syncOn()) return;
    const rel = relOf(P[0]);
    const [, hi] = range();
    slider.value = rel.toFixed(2);
    readout.textContent = fmt(rel);
    if (rel >= hi) { pauseAll(); return; }
    const b = P[1];
    const expected = videoTime(b, rel);
    if (!P[0].el.paused && Math.abs(b.el.currentTime - expected) > 0.04 * b.factor) b.el.currentTime = expected;
  });

  // Для проверки и отладки: текущее время каждого видео относительно его отрыва
  window.fjaCompare = { seek, relOf: () => P.map(relOf), range };
})();
