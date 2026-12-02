/**
 * Student page shell (/student, /charts, /student#pfd...): one header for every tab. The values
 * and charts views share one /ws/telemetry connection and LatencyProbe; the instrument tabs
 * (Головна, PFD, ND, Дублюючі, Двигун) show the panel's own views in an embedded frame. Switching tabs only changes the content under the header, so
 * the chart history keeps recording while the values view is open (and the other way round).
 */

'use strict';

(() => {
  const VALUES_RENDER_MS = 100; // 10 Hz is the readable limit for changing digits
  const RECONNECT_DELAY_MS = 2000;
  // Instrument tabs show the panel's views (PFD, ND...) embedded; the rest are this page's own views.
  const INSTRUMENT_TABS = new Set(['all', 'pfd', 'nd', 'standby', 'engine']);
  const TITLES = {
    all: 'Головна', pfd: 'PFD', nd: 'ND карта', standby: 'Дублюючі прилади', engine: 'Двигун (EIS)',
    values: 'Параметри польоту', charts: 'Графіки',
  };
  const urlFor = (tab) => (tab === 'charts' ? '/charts' : tab === 'values' ? '/student' : `/student#${tab}`);
  const { SAMPLE_INTERVAL_MS, STALE_AFTER_MS, RENDER_INTERVAL_MS: CHARTS_RENDER_MS, TRIM_INTERVAL_MS } =
    window.StudentCharts;

  const values = new window.StudentValuesPanel(document.getElementById('stu-values'));
  const charts = new window.StudentChartsPage();
  const tabs = Array.from(document.querySelectorAll('.st-tab'));
  const views = Array.from(document.querySelectorAll('.st-view'));
  const chartControls = document.getElementById('st-chart-controls');
  const dot = document.getElementById('st-dot');
  const connText = document.getElementById('st-conn-text');
  if (window.NicknameWidget) window.NicknameWidget.mount(document.getElementById('st-nick'));

  function tabFromLocation() {
    if (window.location.pathname.startsWith('/charts') || window.location.hash === '#charts') return 'charts';
    const hash = window.location.hash.replace('#', '');
    return INSTRUMENT_TABS.has(hash) ? hash : 'values';
  }

  let active = tabFromLocation();
  // The instructor's device list shows which view this screen has open.
  const probe = typeof LatencyProbe !== 'undefined'
    ? new LatencyProbe({ getView: () => (active === 'charts' ? 'charts' : 'student'), autoPaint: false })
    : null;

  let latest = null;
  let latestAt = 0;
  let valuesDirty = true;

  // ------------------------------------------------------------------ instrument frame

  const instrumentsEl = document.getElementById('st-instruments');
  let frame = null;
  let frameReady = false;
  let frameView = 'all';

  /** Switch the embedded panel to `view` through its hash router (no reload). */
  function applyFrameView() {
    if (!frameReady) return; // applied on load
    try {
      if (frame.contentWindow.location.hash !== `#${frameView}`) frame.contentWindow.location.hash = frameView;
    } catch (e) {
      console.error('[student] Cannot switch the instrument view:', e);
    }
  }

  function showInstruments(view) {
    frameView = view;
    if (!frame) {
      // Created on first use: the frame opens its own stream connection only when needed.
      frame = document.createElement('iframe');
      frame.className = 'st-frame';
      frame.title = 'Пілотажно-навігаційні прилади';
      frame.addEventListener('load', () => {
        frameReady = true;
        applyFrameView();
      });
      frame.src = `/?view=${encodeURIComponent(view)}&embed=1`;
      instrumentsEl.appendChild(frame);
      return;
    }
    applyFrameView();
  }

  function show(view, push) {
    active = view;
    const section = INSTRUMENT_TABS.has(view) ? 'instruments' : view;
    for (const tab of tabs) {
      if (tab.dataset.tab === view) tab.setAttribute('aria-current', 'page');
      else tab.removeAttribute('aria-current');
    }
    for (const el of views) el.hidden = el.dataset.view !== section;
    if (section === 'instruments') showInstruments(view);
    chartControls.hidden = view !== 'charts';
    document.title = `AT-F3001C | ${TITLES[view]}`;
    const url = urlFor(view);
    if (push && window.location.pathname + window.location.hash !== url) window.history.pushState({ view }, '', url);
    valuesDirty = true;
    if (probe) probe.sendHello(); // the device list updates at once, not with the next report
  }

  for (const tab of tabs) {
    tab.addEventListener('click', (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return; // new tab/window
      event.preventDefault();
      show(tab.dataset.tab, true);
    });
  }
  window.addEventListener('popstate', () => show(tabFromLocation(), false));
  show(active, false);

  // ------------------------------------------------------------------ stream

  function setConnection(state, text) {
    dot.dataset.state = state;
    connText.textContent = text;
  }

  let ws = null;
  let reconnectTimer = null;

  function scheduleReconnect() {
    if (reconnectTimer) return;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      connect();
    }, RECONNECT_DELAY_MS);
  }

  function connect() {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    setConnection('wait', 'підключення…');
    try {
      ws = new WebSocket(`${protocol}//${window.location.host}/ws/telemetry`);
    } catch (e) {
      console.error('[student] WebSocket creation failed:', e);
      setConnection('bad', 'помилка з’єднання');
      scheduleReconnect();
      return;
    }
    ws.onopen = () => {
      setConnection('ok', 'онлайн');
      if (probe) probe.attach(ws);
    };
    ws.onmessage = (event) => {
      let payload;
      try {
        payload = JSON.parse(event.data);
      } catch (e) {
        console.warn('[student] Malformed message ignored:', e);
        return;
      }
      if (payload && payload.type === 'pong') {
        if (probe) probe.onPong(payload);
        return;
      }
      if (!payload || payload.type !== 'telemetry_snapshot') return;
      if (probe) probe.onPayload(payload);
      latest = payload;
      latestAt = Date.now();
      valuesDirty = true;
    };
    ws.onerror = (e) => console.warn('[student] WebSocket error:', e);
    ws.onclose = () => {
      if (probe) probe.detach();
      setConnection('bad', 'немає з’єднання');
      // Never keep showing the last frame as if it were current.
      latest = null;
      valuesDirty = true;
      scheduleReconnect();
    };
  }

  // Chart history is recorded whichever view is open.
  setInterval(() => {
    const fresh = latest && Date.now() - latestAt < STALE_AFTER_MS;
    charts.store.sample(fresh ? latest : null, Date.now());
  }, SAMPLE_INTERVAL_MS);
  setInterval(() => charts.store.trim(Date.now()), TRIM_INTERVAL_MS);

  let lastRender = 0;
  function tick(now) {
    try {
      if (active === 'values' && valuesDirty && now - lastRender >= VALUES_RENDER_MS) {
        valuesDirty = false;
        lastRender = now;
        values.render(latest);
        if (probe) probe.markRendered();
      } else if (active === 'charts' && now - lastRender >= CHARTS_RENDER_MS) {
        lastRender = now;
        charts.render();
        if (probe) probe.markRendered();
      }
    } catch (e) {
      console.error(`[student] Rendering the ${active} view failed:`, e);
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
  connect();
})();
