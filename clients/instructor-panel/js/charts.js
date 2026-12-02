/**
 * Charts view of the student page (/charts): any numeric value of the shared /ws/telemetry stream on a rolling
 * time chart. The parameter list is built from the stream itself (telemetry groups with the
 * labels from js/telemetry_fields.js, analytics flattened), so new backend fields appear here
 * without code changes. History is kept for every parameter (10 Hz, 5 min), so a chart that is
 * switched on already shows the recent past. Read-only: no control endpoints are called.
 */

'use strict';

(() => {
  const {
    TELEMETRY_GROUPS, GROUP_META_KEYS, FLAT_ALIASES, ANALYTICS_SECTIONS, ANALYTICS_LABELS,
    SILENT_SEGMENTS, SUFFIX_FORMATS,
  } = window.TelemetryFields;

  const SAMPLE_INTERVAL_MS = 100; // history resolution (10 Hz)
  const STALE_AFTER_MS = 1500; // no payload for this long = gap in every chart
  const RENDER_INTERVAL_MS = 150;
  const TRIM_INTERVAL_MS = 1000;
  const MAX_WINDOW_SEC = 300;
  const STORAGE_KEY = 'atf3001c.charts';
  const SKIP_ANALYTICS = new Set(['copilot', 'timestamp']);
  const NON_NUMERIC_FORMATS = new Set(['text', 'iso', 'list', 'channels', 'clock', 'mmss']);
  const PAD = { left: 56, right: 10, top: 10, bottom: 22 };

  const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

  // ------------------------------------------------------------------ parameters

  /** Chart value of a raw field, or null (= gap). Ratios are charted in percent. */
  function toNumber(raw, format) {
    if (typeof raw === 'boolean') return raw ? 1 : 0;
    if (typeof raw !== 'number' || !Number.isFinite(raw)) return null;
    return format === 'ratio' ? raw * 100 : raw;
  }

  function unitFor(unit, format) {
    if (format === 'ratio' || format === 'pct') return '%';
    if (format === 'bool') return '0/1';
    return unit || '';
  }

  function decimalsFor(format) {
    if (typeof format === 'number') return format;
    if (format === 'ratio' || format === 'bool') return 0;
    if (format === 'pct') return 1;
    return null; // chosen from the value range
  }

  function suffixFormat(key) {
    for (const [suffix, unit, format] of SUFFIX_FORMATS) {
      if (key.endsWith(suffix)) return [unit, format];
    }
    return ['', null];
  }

  function leafMeta(path, group, label, unit, format) {
    return { path, group, label, unit: unitFor(unit, format), decimals: decimalsFor(format), format };
  }

  /** Flattened analytics-style object: labels join the translated path segments. */
  function walk(node, segments, rootPath, group, emit) {
    for (const [key, value] of Object.entries(node)) {
      const next = segments.concat(key);
      if (isObj(value)) {
        walk(value, next, rootPath, group, emit);
        continue;
      }
      if (Array.isArray(value)) continue;
      const label = next
        .slice(1) // the first segment is the group title already
        .filter((seg) => !SILENT_SEGMENTS.has(seg))
        .map((seg) => ANALYTICS_LABELS[seg] || seg)
        .join(' · ') || ANALYTICS_LABELS[key] || key;
      const [unit, format] = suffixFormat(key);
      emit(leafMeta(`${rootPath}.${next.join('.')}`, group, label, unit, format), value);
    }
  }

  /** Calls emit(meta, rawValue) for every leaf field of the payload that could be charted. */
  function collect(payload, emit) {
    const tel = payload && isObj(payload.telemetry) ? payload.telemetry : null;
    if (tel) {
      const nested = new Set();
      for (const [gkey, title, fields] of TELEMETRY_GROUPS) {
        const group = isObj(tel[gkey]) ? tel[gkey] : null;
        if (!group) continue;
        Object.keys(group).forEach((k) => nested.add(k));
        const known = new Set();
        for (const [key, label, unit, format] of fields) {
          known.add(key);
          if (!(key in group) || NON_NUMERIC_FORMATS.has(format)) continue;
          emit(leafMeta(`telemetry.${gkey}.${key}`, title, label, unit, format), group[key]);
        }
        for (const [key, value] of Object.entries(group)) {
          if (known.has(key) || GROUP_META_KEYS.has(key) || isObj(value) || Array.isArray(value)) continue;
          emit(leafMeta(`telemetry.${gkey}.${key}`, title, key, '', null), value);
        }
      }
      const groupKeys = new Set(TELEMETRY_GROUPS.map((g) => g[0]));
      const other = {};
      for (const [key, value] of Object.entries(tel)) {
        if (!groupKeys.has(key) && !nested.has(key) && !FLAT_ALIASES.has(key)) other[key] = value;
      }
      walk(other, ['telemetry'], 'telemetry', 'Телеметрія · інше', emit);
    }

    const an = payload && isObj(payload.analytics) ? payload.analytics : null;
    if (an) {
      const titles = new Map(ANALYTICS_SECTIONS);
      for (const [key, value] of Object.entries(an)) {
        if (SKIP_ANALYTICS.has(key)) continue;
        const group = `Аналітика · ${titles.get(key) || key}`;
        if (isObj(value)) walk(value, [key], 'analytics', group, emit);
        else if (!Array.isArray(value)) {
          const [unit, format] = suffixFormat(key);
          emit(leafMeta(`analytics.${key}`, group, ANALYTICS_LABELS[key] || key, unit, format), value);
        }
      }
    }
  }

  // ------------------------------------------------------------------ history

  class HistoryStore {
    constructor() {
      this.meta = new Map(); // path -> meta, in the order the parameters first appeared
      this.series = new Map(); // path -> { t: number[], v: number[] }
      this.version = 0; // bumps when a new parameter appears
    }

    /** One history point per known parameter; payload null = gap everywhere. */
    sample(payload, t) {
      const seen = new Set();
      collect(payload, (meta, raw) => {
        const value = toNumber(raw, meta.format);
        let s = this.series.get(meta.path);
        if (!s) {
          if (value === null) return; // only numbers and booleans become chartable parameters
          s = { t: [], v: [] };
          this.series.set(meta.path, s);
          this.meta.set(meta.path, meta);
          this.version += 1;
        }
        s.t.push(t);
        s.v.push(value === null ? NaN : value);
        seen.add(meta.path);
      });
      for (const [path, s] of this.series) {
        if (seen.has(path)) continue;
        s.t.push(t);
        s.v.push(NaN);
      }
    }

    trim(now) {
      const cutoff = now - MAX_WINDOW_SEC * 1000;
      for (const s of this.series.values()) {
        let i = 0;
        while (i < s.t.length && s.t[i] < cutoff) i += 1;
        if (i > 0) {
          s.t.splice(0, i);
          s.v.splice(0, i);
        }
      }
    }
  }

  // ------------------------------------------------------------------ drawing

  function formatValue(v, decimals, range) {
    if (!Number.isFinite(v)) return '—';
    let d = decimals;
    if (d === null || d === undefined) {
      const scale = Math.max(Math.abs(v), range || 0);
      d = scale >= 100 ? 0 : scale >= 10 ? 1 : 2;
    }
    const text = v.toFixed(d);
    return /^-0(\.0+)?$/.test(text) ? text.slice(1) : text;
  }

  function unitSuffix(unit) {
    if (!unit || unit === '0/1') return '';
    return unit === '°' ? '°' : `\u00a0${unit}`;
  }

  function h(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  class ChartCard {
    constructor(meta, onClose) {
      this.meta = meta;
      this.root = h('section', 'ch-card');
      const head = h('div', 'ch-card-head');
      const title = h('span', 'ch-card-title', `${meta.group} · ${meta.label}${meta.unit ? `, ${meta.unit}` : ''}`);
      title.title = meta.path;
      this.valueEl = h('span', 'ch-card-value', '—');
      const close = h('button', 'ch-card-close', '×');
      close.type = 'button';
      close.title = 'Прибрати графік';
      close.addEventListener('click', () => onClose(meta.path));
      head.append(title, this.valueEl, close);
      const wrap = h('div', 'ch-canvas-wrap');
      this.canvas = document.createElement('canvas');
      wrap.appendChild(this.canvas);
      this.root.append(head, wrap);
    }

    draw(series, now, windowMs) {
      const canvas = this.canvas;
      const w = canvas.clientWidth;
      const hgt = canvas.clientHeight;
      if (!w || !hgt) return;
      const dpr = window.devicePixelRatio || 1;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(hgt * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(hgt * dpr);
      }
      const ctx = canvas.getContext('2d');
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, hgt);
      ctx.font = '11px system-ui, sans-serif';

      const t0 = now - windowMs;
      const ts = series ? series.t : [];
      const vs = series ? series.v : [];
      let start = 0;
      while (start < ts.length && ts[start] < t0) start += 1;
      start = Math.max(0, start - 1); // keep the line continuous at the left edge

      let min = Infinity;
      let max = -Infinity;
      for (let i = start; i < ts.length; i += 1) {
        const v = vs[i];
        if (Number.isFinite(v)) {
          if (v < min) min = v;
          if (v > max) max = v;
        }
      }
      let last = NaN;
      for (let i = vs.length - 1; i >= 0 && ts[i] >= t0; i -= 1) {
        if (Number.isFinite(vs[i])) {
          last = vs[i];
          break;
        }
      }
      const lastIsCurrent = vs.length > 0 && Number.isFinite(vs[vs.length - 1]);
      const range = Number.isFinite(min) ? max - min : 0;
      this.valueEl.textContent = lastIsCurrent
        ? `${formatValue(vs[vs.length - 1], this.meta.decimals, range)}${unitSuffix(this.meta.unit)}`
        : '—';

      const plotW = w - PAD.left - PAD.right;
      const plotH = hgt - PAD.top - PAD.bottom;
      if (plotW <= 0 || plotH <= 0) return;

      // Time axis: 4 intervals, labelled in seconds before now.
      ctx.strokeStyle = 'rgba(255,255,255,0.07)';
      ctx.fillStyle = '#6b7280';
      ctx.lineWidth = 1;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'top';
      for (let k = 0; k <= 4; k += 1) {
        const x = PAD.left + (plotW * k) / 4;
        ctx.beginPath();
        ctx.moveTo(Math.round(x) + 0.5, PAD.top);
        ctx.lineTo(Math.round(x) + 0.5, PAD.top + plotH);
        ctx.stroke();
        const secAgo = Math.round((windowMs / 1000) * (1 - k / 4));
        ctx.textAlign = k === 4 ? 'right' : 'center'; // keep "зараз" inside the canvas
        ctx.fillText(secAgo === 0 ? 'зараз' : `−${secAgo} с`, x, PAD.top + plotH + 5);
      }

      if (!Number.isFinite(min)) {
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(Number.isFinite(last) ? '' : 'немає даних за цей проміжок', PAD.left + plotW / 2, PAD.top + plotH / 2);
        return;
      }
      if (max - min < 1e-9) {
        const pad = Math.abs(max) > 1 ? Math.abs(max) * 0.05 : 1;
        min -= pad;
        max += pad;
      } else {
        const pad = (max - min) * 0.08;
        min -= pad;
        max += pad;
      }

      // Value axis: 4 intervals.
      // Decimals from the tick step, so neighbouring labels never print the same number.
      const step = (max - min) / 4;
      const axisDecimals = step >= 5 ? 0 : step >= 0.5 ? 1 : step >= 0.05 ? 2 : 3;
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      for (let k = 0; k <= 4; k += 1) {
        const y = PAD.top + (plotH * k) / 4;
        ctx.beginPath();
        ctx.moveTo(PAD.left, Math.round(y) + 0.5);
        ctx.lineTo(PAD.left + plotW, Math.round(y) + 0.5);
        ctx.stroke();
        ctx.fillText(formatValue(max - step * k, axisDecimals, 0), PAD.left - 6, y);
      }

      ctx.save();
      ctx.beginPath();
      ctx.rect(PAD.left, PAD.top, plotW, plotH);
      ctx.clip();
      ctx.strokeStyle = '#38bdf8';
      ctx.lineWidth = 1.6;
      ctx.lineJoin = 'round';
      ctx.beginPath();
      let penDown = false;
      for (let i = start; i < ts.length; i += 1) {
        const v = vs[i];
        if (!Number.isFinite(v)) {
          penDown = false; // a gap: offline, value unread or not reported
          continue;
        }
        const x = PAD.left + ((ts[i] - t0) / windowMs) * plotW;
        const y = PAD.top + ((max - v) / (max - min)) * plotH;
        if (penDown) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
        penDown = true;
      }
      ctx.stroke();
      ctx.restore();
    }
  }

  // ------------------------------------------------------------------ page

  function loadPrefs() {
    try {
      const prefs = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || '{}');
      return {
        selected: Array.isArray(prefs.selected) ? prefs.selected.filter((p) => typeof p === 'string') : [],
        windowSec: [30, 60, 120, 300].includes(prefs.windowSec) ? prefs.windowSec : 60,
      };
    } catch (e) {
      console.warn('[charts] saved selection unreadable, starting empty:', e);
      return { selected: [], windowSec: 60 };
    }
  }

  class ChartsPage {
    constructor() {
      this.store = new HistoryStore();
      const prefs = loadPrefs();
      this.selected = prefs.selected; // paths, in the order they were switched on
      this.windowSec = prefs.windowSec;
      this.cards = new Map(); // path -> ChartCard
      this.paused = false;
      this.pausedAt = 0;
      this.catalogVersion = -1;

      this.grid = document.getElementById('ch-grid');
      this.hint = this.grid.querySelector('.ch-hint');
      this.catalogEl = document.getElementById('ch-catalog');
      this.search = document.getElementById('ch-search');
      this.windowSelect = document.getElementById('ch-window');
      this.pauseBtn = document.getElementById('ch-pause');

      this.windowSelect.value = String(this.windowSec);
      this.windowSelect.addEventListener('change', () => {
        this.windowSec = Number(this.windowSelect.value);
        this.savePrefs();
      });
      this.pauseBtn.addEventListener('click', () => this.togglePause());
      this.search.addEventListener('input', () => this.renderCatalog());
      document.getElementById('ch-clear').addEventListener('click', () => {
        this.selected = [];
        this.savePrefs();
        this.syncCards();
        this.renderCatalog();
      });
    }

    savePrefs() {
      try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ selected: this.selected, windowSec: this.windowSec }));
      } catch (e) {
        console.warn('[charts] selection not saved:', e);
      }
    }

    togglePause() {
      this.paused = !this.paused;
      this.pausedAt = Date.now();
      this.pauseBtn.setAttribute('aria-pressed', String(this.paused));
      this.pauseBtn.textContent = this.paused ? 'Продовжити' : 'Пауза';
    }

    toggle(path, on) {
      const has = this.selected.includes(path);
      if (on && !has) this.selected.push(path);
      if (!on && has) this.selected = this.selected.filter((p) => p !== path);
      this.savePrefs();
      this.syncCards();
    }

    /** Cards follow the selection; a saved parameter gets its card once it appears in the stream. */
    syncCards() {
      for (const [path, card] of this.cards) {
        if (!this.selected.includes(path)) {
          card.root.remove();
          this.cards.delete(path);
        }
      }
      for (const path of this.selected) {
        if (this.cards.has(path)) continue;
        const meta = this.store.meta.get(path);
        if (!meta) continue;
        const card = new ChartCard(meta, (p) => {
          this.toggle(p, false);
          this.renderCatalog();
        });
        this.cards.set(path, card);
      }
      // Keep the DOM order equal to the selection order.
      const ordered = this.selected.filter((p) => this.cards.has(p)).map((p) => this.cards.get(p).root);
      this.grid.replaceChildren(...ordered);
      if (!ordered.length) this.grid.appendChild(this.hint);
    }

    renderCatalog() {
      const query = this.search.value.trim().toLowerCase();
      const groups = new Map();
      for (const meta of this.store.meta.values()) {
        const text = `${meta.group} ${meta.label} ${meta.path}`.toLowerCase();
        if (query && !text.includes(query)) continue;
        if (!groups.has(meta.group)) groups.set(meta.group, []);
        groups.get(meta.group).push(meta);
      }
      if (!groups.size) {
        this.catalogEl.replaceChildren(h('div', 'ch-empty', this.store.meta.size ? 'Нічого не знайдено' : 'Очікування даних із симулятора…'));
        return;
      }
      const nodes = [];
      for (const [group, metas] of groups) {
        nodes.push(h('div', 'ch-group-title', group));
        for (const meta of metas) {
          const row = h('label', 'ch-param');
          row.title = meta.path;
          const box = document.createElement('input');
          box.type = 'checkbox';
          box.checked = this.selected.includes(meta.path);
          box.addEventListener('change', () => this.toggle(meta.path, box.checked));
          row.append(box, h('span', '', meta.label), h('span', 'ch-param-unit', meta.unit));
          nodes.push(row);
        }
      }
      this.catalogEl.replaceChildren(...nodes);
    }

    render() {
      if (this.store.version !== this.catalogVersion) {
        this.catalogVersion = this.store.version;
        this.renderCatalog();
        this.syncCards();
      }
      const now = this.paused ? this.pausedAt : Date.now();
      const windowMs = this.windowSec * 1000;
      for (const [path, card] of this.cards) {
        try {
          card.draw(this.store.series.get(path), now, windowMs);
        } catch (e) {
          console.error(`[charts] drawing ${path} failed:`, e);
        }
      }
    }
  }

  // The page shell (js/student_app.js) owns the WebSocket, feeds store.sample() at 10 Hz and
  // calls render() while the charts tab is open.
  window.StudentChartsPage = ChartsPage;
  window.StudentCharts = { SAMPLE_INTERVAL_MS, STALE_AFTER_MS, RENDER_INTERVAL_MS, TRIM_INTERVAL_MS };
})();
