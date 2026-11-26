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
  const RENDER_INTERVAL_MS = 100; // 10 Hz is the readable limit for changing digits
  // Text scale range for fitting all values on one screen without scrolling.
  const MIN_SCALE = 0.75;
  const MAX_SCALE = 2.0;
  const FIT_STEPS = 10;
  const RECONNECT_DELAY_MS = 2000;
  const NA = '—';

  // [key, label, unit, format]. format: number of decimals, or 'ratio' | 'pct' | 'bool' |
  // 'mmss' | 'clock' | 'iso' | 'text'.
  const TELEMETRY_GROUPS = [
    ['status', 'Зв’язок із симулятором', [
      ['connection', 'Стан', '', 'text'],
      ['packet_rate_hz', 'Частота пакетів', 'Hz', 1],
      ['packets_received', 'Отримано пакетів', '', 0],
      ['packets_dropped', 'Відкинуто', '', 0],
      ['packets_corrupted', 'Пошкоджено', '', 0],
      ['packet_loss_rate', 'Втрати', '', 'ratio'],
      ['time_since_last_packet_sec', 'Від останнього пакета', 's', 1],
      ['last_packet_time', 'Останній пакет', '', 'iso'],
      ['replay_mode', 'Реплей', '', 'bool'],
      ['replay_progress_pct', 'Прогрес реплею', '', 'pct'],
      ['channel_freshness', 'Канали X-Plane', '', 'channels'],
      ['errors', 'Помилки', '', 'list'],
    ]],
    ['speeds', 'Швидкості', [
      ['indicated_airspeed_kt', 'IAS', 'kt', 0],
      ['true_airspeed_kt', 'TAS', 'kt', 0],
      ['equivalent_airspeed_kt', 'EAS', 'kt', 0],
      ['groundspeed_kt', 'GS', 'kt', 0],
      ['indicated_airspeed_mph', 'IAS, mph', 'mph', 0],
      ['true_airspeed_mph', 'TAS, mph', 'mph', 0],
      ['groundspeed_mph', 'GS, mph', 'mph', 0],
    ]],
    ['attitude', 'Положення', [
      ['pitch_deg', 'Тангаж', '°', 1],
      ['roll_deg', 'Крен', '°', 1],
      ['heading_mag_deg', 'Курс магн.', '°', 0],
      ['heading_true_deg', 'Курс істин.', '°', 0],
    ]],
    ['position', 'Висота і координати', [
      ['altitude_msl_ft', 'Висота MSL', 'ft', 0],
      ['altitude_agl_ft', 'Висота AGL', 'ft', 0],
      ['altitude_ind_ft', 'Висота прилад.', 'ft', 0],
      ['on_runway', 'Над ЗПС', '', 'bool'],
      ['barometer_setting_inhg', 'QNH, inHg', 'inHg', 2],
      ['barometer_setting_hpa', 'QNH, hPa', 'hPa', 0],
      ['latitude', 'Широта', '°', 5],
      ['longitude', 'Довгота', '°', 5],
    ]],
    ['dynamics', 'Динаміка', [
      ['vertical_speed_fpm', 'Верт. швидкість', 'fpm', 0],
      ['g_load_normal', 'Перевантаж. Nz', 'g', 2],
      ['g_load_axial', 'Перевантаж. Nx', 'g', 2],
      ['g_load_side', 'Перевантаж. Ny', 'g', 2],
      ['aoa_alpha_deg', 'Кут атаки', '°', 1],
      ['sideslip_beta_deg', 'Ковзання', '°', 1],
      ['hpath_deg', 'Шлях гориз.', '°', 0],
      ['vpath_deg', 'Шлях верт.', '°', 1],
      ['mach_number', 'Число Маха', 'M', 3],
    ]],
    ['controls', 'Органи керування', [
      ['elevator', 'Кермо висоти', '', 2],
      ['aileron', 'Елерони', '', 2],
      ['rudder', 'Кермо напрямку', '', 2],
      ['elevator_trim', 'Трим висоти', '', 2],
      ['aileron_trim', 'Трим елеронів', '', 2],
      ['rudder_trim', 'Трим напрямку', '', 2],
      ['flap_ratio', 'Закрилки', '', 'ratio'],
      ['gear_ratio', 'Шасі', '', 'ratio'],
      ['slat_ratio', 'Передкрилки', '', 'ratio'],
      ['speedbrake_ratio', 'Повітр. гальма', '', 'ratio'],
    ]],
    ['engine', 'Двигун', [
      ['throttle_ratio', 'РУД', '', 'ratio'],
      ['rpm', 'Оберти', 'rpm', 0],
      ['engine_power_ratio', 'Потужність', '', 'ratio'],
      ['egt_degc', 'EGT', '°C', 0],
      ['oil_temp_degc', 'Темп. оливи', '°C', 0],
      ['oil_pressure_psi', 'Тиск оливи', 'psi', 1],
      ['fuel_flow_gph', 'Витрата, gal/h', 'gal/h', 1],
      ['fuel_flow_pph', 'Витрата, lb/h', 'lb/h', 1],
      ['fuel_quantity_gal', 'Паливо', 'gal', 1],
    ]],
    ['autopilot', 'Автопілот і навігація', [
      ['ap_engaged', 'Автопілот', '', 'bool'],
      ['fd_active', 'Директор', '', 'bool'],
      ['heading_mode', 'Режим HDG', '', 'text'],
      ['altitude_mode', 'Режим ALT', '', 'text'],
      ['nav_mode', 'Режим NAV', '', 'text'],
      ['approach_mode', 'Режим APR', '', 'text'],
      ['target_altitude_ft', 'Задана висота', 'ft', 0],
      ['target_heading_deg', 'Заданий курс', '°', 0],
      ['target_course_deg', 'Курс CRS', '°', 0],
      ['target_speed_kt', 'Задана швидк.', 'kt', 0],
      ['target_vvi_fpm', 'Задана Vy', 'fpm', 0],
      ['fd_pitch_deg', 'FD тангаж', '°', 1],
      ['fd_roll_deg', 'FD крен', '°', 1],
      ['nav_id', 'Маяк', '', 'text'],
      ['nav_distance_nm', 'Відстань', 'NM', 1],
      ['nav_bearing_deg', 'Пеленг', '°', 0],
    ]],
    ['flight_times', 'Час', [
      ['total_time_sec', 'Час сесії', '', 'mmss'],
      ['zulu_time_sec', 'Час UTC', '', 'clock'],
      ['local_time_sec', 'Місцевий час', '', 'clock'],
      ['frame_rate_fps', 'FPS симулятора', '', 0],
    ]],
  ];

  // Per-group metadata (signal quality, timestamps), not shown to the student.
  const GROUP_META_KEYS = new Set(['quality', 'last_update']);
  // Flat compatibility aliases added by the gateway (see aggregator.normalize_telemetry).
  const FLAT_ALIASES = new Set([
    'engine_rpm', 'oil_temp_c', 'oil_press_psi', 'egt_c', 'fuel_qty_gal', 'time_sec',
    'elevator_stick', 'quality', 'last_update', 'timestamp',
  ]);

  const ANALYTICS_SECTIONS = [
    ['flight_phase', 'Фаза польоту'],
    ['stabilized_approach', 'Стабілізований захід'],
    ['warnings', 'Попередження'],
    ['landing_score', 'Оцінка посадки'],
  ];

  // Labels for analytics keys (path segments and leaves). Unknown keys are shown raw.
  const ANALYTICS_LABELS = {
    phase: 'Фаза', is_airborne: 'У повітрі', on_approach: 'На заході',
    status: 'Статус', evaluated: 'Оцінено', error: 'Помилка', message: 'Повідомлення',
    is_stabilized: 'Стабілізований', gate_applied: 'Ворота застосовано',
    gate_altitude_ft: 'Висота воріт', is_below_gate: 'Нижче воріт',
    altitude_agl_ft: 'Висота AGL', failed_rules: 'Порушені правила',
    missing_telemetry: 'Бракує даних', rules: 'Правило', pass: 'Виконано',
    sink_rate: 'Зниження', airspeed: 'Швидкість', flaps: 'Закрилки',
    landing_gear: 'Шасі', bank_angle: 'Крен',
    actual_vsi_fpm: 'Vy факт.', sink_rate_fpm: 'Зниження', max_allowed_fpm: 'Vy макс.',
    actual_ias_kt: 'IAS факт.', target_ias_kt: 'IAS цільова', min_allowed_kt: 'IAS мін.',
    max_allowed_kt: 'IAS макс.', actual_flap_ratio: 'Закрилки факт.',
    required_min_flap_ratio: 'Закрилки мін.', actual_gear_ratio: 'Шасі факт.',
    actual_roll_deg: 'Крен факт.', max_allowed_deg: 'Крен макс.',
    active_warnings: 'Активні', has_warnings: 'Є попередження', warning_count: 'Кількість',
    active: 'Активне', severity: 'Рівень', reason: 'Причина',
    vertical_speed_fpm: 'Vy', score: 'Бал', landing_score: 'Бал', rating: 'Оцінка',
    touchdown_time_sec: 'Час торкання', breakdown: 'Складова',
    vertical_speed: 'Верт. швидкість', vertical_g_force: 'Перевантаження',
    centerline_offset: 'Відхилення від осі', roll_angle: 'Крен',
    touchdown_vsi_fpm: 'Vy торкання', touchdown_g_load: 'G торкання',
    centerline_offset_m: 'Відхилення', roll_at_touchdown_deg: 'Крен торкання',
    category: 'Категорія', calculation_method: 'Метод',
    touchdown_id: 'Торкання №', detection_method: 'Метод виявлення',
    vfe_kt: 'VFE', flap_deg: 'Закрилки',
    ils_deviation: 'ILS', localizer_dots: 'Курсовий маяк, точки', glideslope_dots: 'Глісада, точки',
    max_allowed_dots: 'Допустимо, точки', min_agl_ft: 'Нижня межа',
  };
  // Path segments that only group children and add nothing to the label.
  const SILENT_SEGMENTS = new Set(['details', 'breakdown']);

  // Unit and decimals inferred from the analytics key suffix.
  const SUFFIX_FORMATS = [
    ['_fpm', 'fpm', 0], ['_kt', 'kt', 0], ['_deg', '°', 1], ['_ft', 'ft', 0],
    ['_m', 'm', 1], ['_sec', 's', 1], ['_g_load', 'g', 2], ['_ratio', '', 'ratio'],
  ];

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
      const header = h('div', 'sv-header');
      header.appendChild(h('span', 'sv-title', 'Параметри польоту'));
      const conn = h('span', 'sv-conn');
      this.dot = h('span', 'sv-dot');
      this.connText = h('span', '', 'підключення…');
      conn.append(this.dot, this.connText);
      header.appendChild(conn);

      const body = h('div', 'sv-body');
      root.replaceChildren(header, body);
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

    setConnection(state, text) {
      this.dot.dataset.state = state;
      this.connText.textContent = text;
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

  // ------------------------------------------------------------------ stream

  class TelemetryStream {
    constructor(panel) {
      this.panel = panel;
      this.ws = null;
      this.reconnectTimer = null;
      this.latest = null;
      this.dirty = true;
      this.lastRender = 0;
      // End-to-end latency of this screen; the page renders on its own schedule (tick).
      this.probe = typeof LatencyProbe !== 'undefined'
        ? new LatencyProbe({ getView: () => 'student', autoPaint: false })
        : null;
      this.tick = this.tick.bind(this);
      requestAnimationFrame(this.tick);
      this.connect();
    }

    connect() {
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const url = `${protocol}//${window.location.host}/ws/telemetry`;
      this.panel.setConnection('wait', 'підключення…');
      try {
        this.ws = new WebSocket(url);
      } catch (e) {
        console.error('[student] WebSocket creation failed:', e);
        this.panel.setConnection('bad', 'помилка з’єднання');
        this.scheduleReconnect();
        return;
      }
      this.ws.onopen = () => {
        this.panel.setConnection('ok', 'онлайн');
        if (this.probe) this.probe.attach(this.ws);
      };
      this.ws.onmessage = (event) => {
        let payload;
        try {
          payload = JSON.parse(event.data);
        } catch (e) {
          console.warn('[student] Malformed message ignored:', e);
          return;
        }
        if (payload && payload.type === 'pong') {
          if (this.probe) this.probe.onPong(payload);
          return;
        }
        if (!payload || payload.type !== 'telemetry_snapshot') return;
        if (this.probe) this.probe.onPayload(payload);
        this.latest = payload;
        this.dirty = true;
      };
      this.ws.onerror = (e) => console.warn('[student] WebSocket error:', e);
      this.ws.onclose = () => {
        if (this.probe) this.probe.detach();
        this.panel.setConnection('bad', 'немає з’єднання');
        // Never keep showing the last frame as if it were current.
        this.latest = null;
        this.dirty = true;
        this.scheduleReconnect();
      };
    }

    scheduleReconnect() {
      if (this.reconnectTimer) return;
      this.reconnectTimer = setTimeout(() => {
        this.reconnectTimer = null;
        this.connect();
      }, RECONNECT_DELAY_MS);
    }

    tick(now) {
      if (this.dirty && now - this.lastRender >= RENDER_INTERVAL_MS) {
        this.dirty = false;
        this.lastRender = now;
        try {
          this.panel.render(this.latest);
          if (this.probe) this.probe.markRendered();
        } catch (e) {
          console.error('[student] Render failed:', e);
        }
      }
      requestAnimationFrame(this.tick);
    }
  }

  const root = document.getElementById('stu-values');
  if (!root) {
    console.error('[student] #stu-values not found');
    return;
  }
  new TelemetryStream(new ValuesPanel(root));
})();
