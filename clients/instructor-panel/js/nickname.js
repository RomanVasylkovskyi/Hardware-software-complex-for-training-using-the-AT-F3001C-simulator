/**
 * Nickname field for student screens (/student, /charts). The name is kept in this browser and
 * sent to the gateway through the page's LatencyProbe, so it shows up in the instructor's
 * "ПРИСТРОЇ" tab. Usage: NicknameWidget.mount(containerElement).
 */
(function () {
  'use strict';

  const STATUS_CLEAR_MS = 2500;
  const DEVICE_LABEL_KEY = 'atf3001c.deviceLabel'; // same key as js/latency_probe.js

  /** The page may mount the widget before its LatencyProbe exists (store from js/latency_probe.js). */
  function storedNickname() {
    return window.DeviceLabelStore ? window.DeviceLabelStore.get() : '';
  }

  function mount(container) {
    if (!container) return;
    const label = document.createElement('label');
    label.className = 'nick-widget';
    const caption = document.createElement('span');
    caption.className = 'nick-caption';
    caption.textContent = 'Нікнейм:';
    const input = document.createElement('input');
    input.className = 'nick-input';
    input.type = 'text';
    input.maxLength = 64;
    input.placeholder = 'ваше ім’я';
    input.autocomplete = 'off';
    const button = document.createElement('button');
    button.className = 'nick-save';
    button.type = 'button';
    button.textContent = 'Зберегти';
    const status = document.createElement('span');
    status.className = 'nick-status';
    label.append(caption, input, button, status);
    container.replaceChildren(label);

    const probe = () => window.latencyProbe || null;
    input.value = probe() ? probe().device || '' : storedNickname();
    let clearTimer = null;

    function save() {
      const p = probe();
      if (!p) {
        status.textContent = 'недоступно';
        status.dataset.tone = 'bad';
        return;
      }
      const sent = p.setNickname(input.value);
      input.value = p.device;
      if (p.nicknameStored === false) {
        // The browser refuses to keep site data: the name lasts only until the page is reloaded.
        status.textContent = 'браузер не зберігає дані сайту, ім’я зникне після перезавантаження';
        status.dataset.tone = 'bad';
      } else {
        // Not connected yet: the name is remembered and sent with the next connection.
        status.textContent = sent ? 'збережено' : 'буде надіслано після підключення';
        status.dataset.tone = sent ? 'good' : 'warn';
      }
      clearTimeout(clearTimer);
      clearTimer = setTimeout(() => { status.textContent = ''; }, STATUS_CLEAR_MS);
    }

    // Renamed in another tab of this browser: show the new name here too.
    window.addEventListener('storage', (event) => {
      if (event.key === DEVICE_LABEL_KEY && document.activeElement !== input) input.value = event.newValue || '';
    });

    button.addEventListener('click', save);
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        save();
      }
    });
  }

  window.NicknameWidget = { mount };
})();
