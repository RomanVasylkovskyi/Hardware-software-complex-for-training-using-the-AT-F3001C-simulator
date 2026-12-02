/**
 * Student page (/student): every value of the shared /ws/telemetry stream as plain text.
 *
 * Telemetry is read from its nested subsystem objects (speeds, attitude, ...); the flat
 * aliases the gateway adds for the instructor panel are skipped so nothing is shown twice.
 * Any field not listed in TELEMETRY_GROUPS is still shown under its raw key, and analytics
 * is rendered generically (nested objects flattened), so new backend fields appear without
 * changes here. Read-only: this page never calls control endpoints.
 */

'use strict';

(() => {
    // Text scale range for fitting all values on one screen without scrolling.
  const MIN_SCALE = 0.75;
  const MAX_SCALE = 2.0;
  const FIT_STEPS = 10;
  const NA = '—';

  // Field labels, units and formats: js/telemetry_fields.js (shared with the charts page).
  const {
    TELEMETRY_GROUPS, GROUP_META_KEYS, FLAT_ALIASES, ANALYTICS_SECTIONS, ANALYTICS_LABELS, SILENT_SEGMENTS, SUFFIX_FORMATS,
  } = window.TelemetryFields;

  const TONE_BY_TEXT = {
    STABILIZED: 'good', UNSTABILIZED: 'bad', MONITORING: 'warn',
    WARNING: 'bad', CAUTION: 'warn', CRITICAL: 'bad',
    CONNECTED: 'good', REPLAY: 'good', STALE: 'warn', OFFLINE: 'bad', ERROR: 'bad',
  };

  // ------------------------------------------------------------------ formatting

  const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
  const pad2 = (n) => String(n).padStart(2, '0');

  function trimNumber(v) {
    // Unknown numeric fields: at most 3 decimals, no trailing zeros.
    return String(Math.round(v * 1000) / 1000);
  }

  /** @returns {{text: string, tone: string}} */
  function formatValue(value, unit, format) {
    if (value === null || value === undefined) return { text: NA, tone: 'na' };

    if (format === 'channels') {
      if (typeof value !== 'object') return { text: String(value), tone: '' };
      const entries = Object.entries(value);
      if (entries.length === 0) return { text: NA, tone: 'na' };
      const bad = entries.filter(([, q]) => q !== 'GOOD').map(([ch, q]) => `${ch}:${q}`);
      const good = entries.length - bad.length;
      return {
        text: bad.length ? `${good}/${entries.length} · ${bad.join(' ')}` : `${good}/${entries.length} OK`,
        tone: bad.length ? 'warn' : 'good',
      };
    }

    if (Array.isArray(value)) {
      if (value.length === 0) return { text: NA, tone: 'na' };
      const text = value
        .map((x) => (x !== null && typeof x === 'object' ? JSON.stringify(x) : String(x)))
        .join(', ');
      return { text, tone: '' };
    }

    if (typeof value === 'boolean') return { text: value ? 'так' : 'ні', tone: '' };

    if (typeof value === 'string') {
      if (format === 'iso') {
        const d = new Date(value);
        if (!Number.isNaN(d.getTime())) {
          return { text: `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`, tone: '' };
        }
      }
      // Zero-width space after '_' lets long enum codes wrap at word boundaries.
      return { text: value.replace(/_/g, '_\u200b'), tone: TONE_BY_TEXT[value] || '' };
    }

    if (isNum(value)) {
      let text;
      switch (format) {
        case 'ratio': text = `${Math.round(value * 100)}%`; break;
        case 'pct': text = `${value.toFixed(1)}%`; break;
        case 'bool': text = value ? 'так' : 'ні'; break;
        case 'mmss': {
          const s = Math.max(0, Math.floor(value));
          text = `${pad2(Math.floor(s / 60))}:${pad2(s % 60)}`;
          break;
        }
        case 'clock': {
          const s = ((Math.floor(value) % 86400) + 86400) % 86400;
          text = `${pad2(Math.floor(s / 3600))}:${pad2(Math.floor((s % 3600) / 60))}:${pad2(s % 60)}`;
          break;
        }
        default: {
          // Rounding can produce "-0.0"; show it as 0.
          const rounded = typeof format === 'number' ? Number(value.toFixed(format)) : value;
          const v = Object.is(rounded, -0) ? 0 : rounded;
          text = typeof format === 'number' ? v.toFixed(format) : trimNumber(v);
        }
      }
      if (!unit) return { text, tone: '' };
      return { text: unit === '°' ? `${text}°` : `${text}\u00a0${unit}`, tone: '' };
    }

    if (typeof value === 'object') return { text: JSON.stringify(value), tone: '' };
    return { text: String(value), tone: '' };
  }

  // ------------------------------------------------------------------ DOM

  function h(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  /** A titled block of label/value rows; DOM is rebuilt only when the set of keys changes. */
  class Section {
    constructor(parent, title) {
      this.root = h('section', 'sv-section');
      const head = h('div', 'sv-section-head');
      head.appendChild(h('span', '', title));
      this.rowsEl = h('div', 'sv-rows');
      this.root.append(head, this.rowsEl);
      parent.appendChild(this.root);
      this.signature = null;
      this.cells = new Map();
    }

    /** @returns {boolean} true when the section's visibility changed */
    setHidden(hidden) {
      if (this.root.hidden === hidden) return false;
      this.root.hidden = hidden;
      return true;
    }

    /**
     * @param {Array<{key: string, label: string, text: string, tone: string}>} rows
     * @returns {boolean} true when the set of rows changed (layout must be re-fitted)
     */
    setRows(rows, emptyText = 'немає даних') {
      let rebuilt = false;
      const signature = rows.length ? rows.map((r) => r.key).join('\u0001') : `empty:${emptyText}`;
      if (signature !== this.signature) {
        this.signature = signature;
        rebuilt = true;
        this.cells.clear();
        this.rowsEl.replaceChildren();
        if (!rows.length) {
          this.rowsEl.appendChild(h('div', 'sv-empty', emptyText));
        }
        for (const r of rows) {
          const row = h('div', 'sv-row');
          const label = h('span', 'sv-label', r.label);
          label.title = r.label;
          const value = h('span', 'sv-value');
          row.append(label, value);
          this.rowsEl.appendChild(row);
          this.cells.set(r.key, value);
        }
      }
      for (const r of rows) {
        const el = this.cells.get(r.key);
        if (el.textContent !== r.text) el.textContent = r.text;
        if ((el.dataset.tone || '') !== r.tone) el.dataset.tone = r.tone;
      }
      return rebuilt;
    }
  }

  // ------------------------------------------------------------------ row builders

  function telemetryGroupRows(fields, obj) {
    const rows = [];
    const known = new Set();
    for (const [key, label, unit, format] of fields) {
      known.add(key);
      if (!(key in obj)) continue;
      rows.push({ key, label, ...formatValue(obj[key], unit, format) });
    }
    for (const [key, value] of Object.entries(obj)) {
      if (known.has(key) || GROUP_META_KEYS.has(key)) continue;
      rows.push({ key, label: key, ...formatValue(value, '', null) });
    }
    return rows;
  }

  function suffixFormat(key) {
    for (const [suffix, unit, format] of SUFFIX_FORMATS) {
      if (key.endsWith(suffix)) return [unit, format];
    }
    return ['', null];
  }

  /** Flattens a nested analytics object into rows; labels join translated path segments. */
  function analyticsRows(obj) {
    const rows = [];
    const walk = (node, path) => {
      for (const [key, value] of Object.entries(node)) {
        const nextPath = path.concat(key);
        if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
          walk(value, nextPath);
          continue;
        }
        const label = nextPath
          .filter((seg) => !SILENT_SEGMENTS.has(seg))
          .map((seg) => ANALYTICS_LABELS[seg] || seg)
          .join(' · ');
        const [unit, format] = suffixFormat(key);
        const f = formatValue(value, unit, format);
        if (key === 'active' && value === true) f.tone = 'bad';
        if (key === 'pass') f.tone = value === true ? 'good' : value === false ? 'bad' : f.tone;
        rows.push({ key: nextPath.join('.'), label, ...f });
      }
    };
    walk(obj, []);
    return rows;
  }

  const COPILOT_LEVELS = {
    CRITICAL: ['Негайно', 'bad'],
    CORRECT: ['Виправте', 'warn'],
    ADVISE: ['Порада', ''],
  };

  /** One row per active copilot hint, most urgent first (order comes from the server). */
  function copilotRows(copilot) {
    if (!copilot || !Array.isArray(copilot.hints)) return [];
    return copilot.hints.map((hint) => {
      const [label, tone] = COPILOT_LEVELS[hint.level] || [hint.level || '—', ''];
      return { key: `copilot.${hint.id}`, label, text: String(hint.text || ''), tone };
    });
  }

  // ------------------------------------------------------------------ panel

  class ValuesPanel {
    constructor(root) {
      const body = h('div', 'sv-body');
      root.replaceChildren(body);
      this.root = root;
      this.body = body;
      new ResizeObserver(() => this.fit()).observe(root);

      this.telemetry = TELEMETRY_GROUPS.map(([key, title, fields]) => ({
        key, fields, section: new Section(body, title),
      }));
      this.other = new Section(body, 'Інше');
      this.copilot = new Section(body, 'AI Copilot · підказки');
      this.analytics = ANALYTICS_SECTIONS.map(([key, title]) => ({
        key, section: new Section(body, `Аналітика · ${title}`),
      }));
      this.analyticsOther = new Section(body, 'Аналітика · Інше');
    }

    render(payload) {
      let layoutChanged = false;

      const tel = payload && payload.telemetry && typeof payload.telemetry === 'object' ? payload.telemetry : null;
      const nestedKeys = new Set();
      for (const g of this.telemetry) {
        const obj = tel && tel[g.key] && typeof tel[g.key] === 'object' ? tel[g.key] : null;
        if (obj) {
          Object.keys(obj).forEach((k) => nestedKeys.add(k));
          layoutChanged = g.section.setRows(telemetryGroupRows(g.fields, obj)) || layoutChanged;
        } else {
          layoutChanged = g.section.setRows([], tel ? 'немає даних' : 'телеметрія недоступна') || layoutChanged;
        }
      }

      // Top-level telemetry fields that are neither a known group nor a flat alias.
      const knownGroups = new Set(this.telemetry.map((g) => g.key));
      const otherRows = [];
      if (tel) {
        for (const [key, value] of Object.entries(tel)) {
          if (knownGroups.has(key) || nestedKeys.has(key) || FLAT_ALIASES.has(key)) continue;
          if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
            otherRows.push(...analyticsRows({ [key]: value }));
          } else {
            otherRows.push({ key, label: key, ...formatValue(value, '', null) });
          }
        }
      }
      layoutChanged = this.other.setHidden(otherRows.length === 0) || layoutChanged;
      layoutChanged = this.other.setRows(otherRows) || layoutChanged;

      const an = payload && payload.analytics && typeof payload.analytics === 'object' ? payload.analytics : null;
      const knownAnalytics = new Set(this.analytics.map((a) => a.key));
      knownAnalytics.add('copilot');
      layoutChanged = this.copilot.setRows(
        copilotRows(an && an.copilot),
        an ? 'підказок немає' : 'аналітика недоступна',
      ) || layoutChanged;
      for (const a of this.analytics) {
        const obj = an && an[a.key] && typeof an[a.key] === 'object' ? an[a.key] : null;
        layoutChanged = a.section.setRows(obj ? analyticsRows(obj) : [], an ? 'немає даних' : 'аналітика недоступна') || layoutChanged;
      }
      const restAnalytics = {};
      if (an) {
        for (const [key, value] of Object.entries(an)) {
          // `timestamp` is the sim time, already shown under Час.
          if (!knownAnalytics.has(key) && key !== 'timestamp') restAnalytics[key] = value;
        }
      }
      const restRows = analyticsRows(restAnalytics);
      layoutChanged = this.analyticsOther.setHidden(restRows.length === 0) || layoutChanged;
      layoutChanged = this.analyticsOther.setRows(restRows) || layoutChanged;

      // Value widths change too (e.g. a long status string), so also re-fit on overflow.
      if (layoutChanged || this.overflows()) this.fit();
    }

    overflows() {
      const b = this.body;
      return b.scrollHeight > b.clientHeight + 1 || b.scrollWidth > b.clientWidth + 1;
    }

    /** Largest text scale at which every value fits on screen (binary search). */
    fit() {
      let lo = MIN_SCALE;
      let hi = MAX_SCALE;
      for (let i = 0; i < FIT_STEPS; i += 1) {
        const mid = (lo + hi) / 2;
        this.root.style.setProperty('--sv-scale', mid.toFixed(3));
        if (this.overflows()) hi = mid;
        else lo = mid;
      }
      this.root.style.setProperty('--sv-scale', lo.toFixed(3));
    }
  }

  // The page shell (js/student_app.js) owns the WebSocket and calls render() at 10 Hz.
  window.StudentValuesPanel = ValuesPanel;
})();
