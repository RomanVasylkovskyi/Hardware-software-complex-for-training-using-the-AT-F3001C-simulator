/**
 * "ГРАФІКИ" tab of the instructor panel: the same charts view as the student page (/charts,
 * js/charts.js), fed from the panel's own WebSocket (js/app.js calls onPayload/onDisconnect).
 * History is recorded all the time; the charts are drawn only while the tab is open.
 */
(function () {
  'use strict';

  const { SAMPLE_INTERVAL_MS, STALE_AFTER_MS, RENDER_INTERVAL_MS, TRIM_INTERVAL_MS } = window.StudentCharts;

  class PanelCharts {
    constructor() {
      this.page = new window.StudentChartsPage();
      this.latest = null;
      this.latestAt = 0;
      this.active = false;
      this.lastRender = 0;
      this.tick = this.tick.bind(this);

      setInterval(() => {
        const fresh = this.latest && Date.now() - this.latestAt < STALE_AFTER_MS;
        this.page.store.sample(fresh ? this.latest : null, Date.now());
      }, SAMPLE_INTERVAL_MS);
      setInterval(() => this.page.store.trim(Date.now()), TRIM_INTERVAL_MS);
    }

    onPayload(payload) {
      if (!payload || payload.type !== 'telemetry_snapshot') return;
      this.latest = payload;
      this.latestAt = Date.now();
    }

    onDisconnect() {
      this.latest = null; // a gap in the charts, never the last frame shown as current
    }

    onViewActivated() {
      if (this.active) return;
      this.active = true;
      requestAnimationFrame(this.tick);
    }

    onViewDeactivated() {
      this.active = false;
    }

    tick(now) {
      if (!this.active) return;
      if (now - this.lastRender >= RENDER_INTERVAL_MS) {
        this.lastRender = now;
        try {
          this.page.render();
        } catch (e) {
          console.error('[IOS charts] Render failed:', e);
        }
      }
      requestAnimationFrame(this.tick);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    window.panelCharts = new PanelCharts();
  });
})();
