/**
 * AI Copilot screen (tablet view /?view=copilot or the COPILOT tab of the instructor panel).
 * Shows the hints produced by analytics-service/copilot.py: the most urgent one large, the rest
 * as a list. Everything comes from the analytics stream; nothing is computed or invented here.
 */
(function () {
  'use strict';

  const LEVELS = {
    CRITICAL: { label: 'НЕГАЙНО', cls: 'cp-critical' },
    CORRECT: { label: 'ВИПРАВТЕ', cls: 'cp-correct' },
    ADVISE: { label: 'ПОРАДА', cls: 'cp-advise' },
  };

  const PHASES = {
    GROUND: 'НА ЗЕМЛІ',
    CLIMB: 'НАБІР ВИСОТИ',
    CRUISE: 'ПОЛІТ',
    APPROACH: 'ЗАХІД НА ПОСАДКУ',
    LANDING_ROLL: 'ПРОБІГ',
    UNKNOWN: '--',
  };

  const APPROACH = {
    STABILIZED: ['СТАБІЛІЗОВАНИЙ', 'cp-good'],
    UNSTABILIZED: ['НЕСТАБІЛІЗОВАНИЙ', 'cp-bad'],
    MONITORING: ['КОНТРОЛЬ ДО ВОРІТ', 'cp-warn'],
    NOT_ON_APPROACH: ['НЕ НА ЗАХОДІ', ''],
    UNABLE_TO_EVALUATE_MISSING_DATA: ['БРАКУЄ ДАНИХ', 'cp-warn'],
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  class CopilotPanel {
    constructor() {
      this.phaseEl = document.getElementById('cp-phase');
      this.approachEl = document.getElementById('cp-approach');
      this.primaryEl = document.getElementById('cp-primary');
      this.listEl = document.getElementById('cp-list');
      this.visionEl = document.getElementById('cp-vision');
      this.lastSignature = null;
    }

    /**
     * @param {object|null} analytics  payload.analytics
     * @param {boolean} online        analytics and telemetry are both live
     */
    update(analytics, online, payload) {
      if (!this.primaryEl) return;
      this.updateVision(payload);
      const copilot = online && analytics ? analytics.copilot : null;

      const phase = online && analytics && analytics.flight_phase ? analytics.flight_phase.phase : null;
      this.phaseEl.textContent = phase ? (PHASES[phase] || phase) : '--';

      const stab = online && analytics ? analytics.stabilized_approach : null;
      const [approachText, approachCls] = stab && stab.status ? (APPROACH[stab.status] || [stab.status, '']) : ['--', ''];
      this.approachEl.textContent = approachText;
      this.approachEl.className = `cp-chip ${approachCls}`;

      if (!copilot || !Array.isArray(copilot.hints)) {
        this.render(null, [], online ? 'Аналітика не надіслала підказок' : 'Аналітика недоступна');
        return;
      }
      this.render(copilot.primary, copilot.hints.slice(1), 'Порушень немає — продовжуйте політ');
    }

    /** Runway centerline from the camera (only when the gateway has vision enabled). */
    updateVision(payload) {
      if (!this.visionEl) return;
      const enabled = Boolean(payload && payload.service_status && typeof payload.service_status.vision === 'string');
      this.visionEl.classList.toggle('hidden', !enabled);
      if (!enabled) return;
      const v = payload.vision;
      let text = 'ЗІР: НЕМАЄ ДАНИХ';
      let cls = 'cp-warn';
      if (v && v.detected && v.geometry) {
        const g = v.geometry;
        const side = g.centerline_offset_norm < 0 ? 'ліворуч' : 'праворуч';
        text = typeof g.lateral_offset_m === 'number'
          ? `ЗІР: ВІСЬ ЗПС ${side.toUpperCase()}, ${Math.abs(g.lateral_offset_m).toFixed(1)} м`
          : `ЗІР: ВІСЬ ЗПС ${side.toUpperCase()}, ${Math.abs(g.centerline_offset_norm * 100).toFixed(0)}% півкадру`;
        cls = '';
      } else if (v) {
        text = 'ЗІР: ЗПС НЕ ВИЯВЛЕНО';
      }
      this.visionEl.textContent = text;
      this.visionEl.className = `cp-chip ${cls}`;
    }

    render(primary, others, emptyText) {
      // Rebuild only when the set of hints or their texts change (texts carry live numbers).
      const signature = JSON.stringify([primary && [primary.id, primary.text], others.map((h) => [h.id, h.text]), emptyText]);
      if (signature === this.lastSignature) return;
      this.lastSignature = signature;

      if (!primary) {
        const box = el('div', 'cp-primary-box cp-none');
        box.appendChild(el('div', 'cp-primary-text', emptyText));
        this.primaryEl.replaceChildren(box);
      } else {
        const level = LEVELS[primary.level] || { label: primary.level || '', cls: '' };
        const box = el('div', `cp-primary-box ${level.cls}`);
        box.setAttribute('role', 'alert');
        box.append(el('div', 'cp-level', level.label), el('div', 'cp-primary-text', primary.text));
        this.primaryEl.replaceChildren(box);
      }

      this.listEl.replaceChildren(...others.map((hint) => {
        const level = LEVELS[hint.level] || { label: hint.level || '', cls: '' };
        const item = el('li', `cp-item ${level.cls}`);
        item.append(el('span', 'cp-item-level', level.label), el('span', 'cp-item-text', hint.text));
        return item;
      }));
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    window.copilotPanel = new CopilotPanel();
  });
})();
