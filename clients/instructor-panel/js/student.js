/**
 * Student dashboard (/student): read-only view of the shared /ws/telemetry stream.
 *
 * Three panels: Telemetry (readouts + airspeed/altimeter), Map / Navigation (shared ND
 * module) and AI Analysis (flight phase, stabilized-approach verdict with reasons,
 * active warnings, vertical-speed history). This page never calls control endpoints:
 * replay / live / upload stay on the instructor station.
 */

'use strict';

const VS_HISTORY_SEC = 90;
const VS_LIMIT_FPM = -1000; // stabilized-approach sink-rate limit (ICAO / FAA)
const CHART_MIN_REDRAW_MS = 100;
const RECONNECT_DELAY_MS = 2000;
const PING_INTERVAL_MS = 1000;

const PHASE_TEXT = {
  GROUND: 'НА ЗЕМЛІ',
  CLIMB: 'НАБІР ВИСОТИ',
  CRUISE: 'ПОЛІТ',
  APPROACH: 'ЗАХІД НА ПОСАДКУ',
  LANDING_ROLL: 'ПРОБІГ',
  UNKNOWN: '--',
};

const WARNING_TEXT = {
  'PULL UP': ['Небезпечне зниження біля землі', 'stu-bad'],
  'SINK RATE': ['Завелика вертикальна швидкість зниження', 'stu-bad'],
  'GLIDESLOPE UNSTABLE': ['Нестабільна глісада', 'stu-caution'],
  'TOO HIGH SPEED': ['Завелика швидкість', 'stu-caution'],
  'BANK ANGLE': ['Завеликий крен', 'stu-caution'],
  'UNSTABILIZED - GO AROUND': ['Захід нестабілізований нижче воріт: відхід на друге коло', 'stu-bad'],
};

function isNum(v) {
  return typeof v === 'number' && Number.isFinite(v);
}

function fmt(v, digits = 0) {
  return isNum(v) ? v.toFixed(digits) : '--';
}

function pct(v) {
  return isNum(v) ? `${Math.round(v * 100)}%` : '--';
}

/** Human-readable reason for a failed stabilized-approach rule (analytics `rules[name]`). */
function ruleText(name, r = {}) {
  switch (name) {
    case 'sink_rate':
      return `Вертикальна швидкість ${fmt(r.sink_rate_fpm)} fpm, допустимо до ${fmt(r.max_allowed_fpm)} fpm`;
    case 'airspeed':
      return `Швидкість ${fmt(r.actual_ias_kt)} kt, потрібно ${fmt(r.min_allowed_kt)}–${fmt(r.max_allowed_kt)} kt`;
    case 'flaps':
      return `Закрилки ${pct(r.actual_flap_ratio)}, потрібно не менше ${pct(r.required_min_flap_ratio)}`;
    case 'landing_gear':
      return 'Шасі не випущено';
    case 'bank_angle':
      return `Крен ${isNum(r.actual_roll_deg) ? Math.abs(r.actual_roll_deg).toFixed(1) : '--'}°, допустимо до ${fmt(r.max_allowed_deg)}°`;
    default:
      return name;
  }
}

/** Same rule as the instructor panel: data is live only while packets keep arriving (or a replay runs). */
function isSimulatorDataFlowing(status) {
  if (!status) return false;
  if (status.replay_mode === true) return true;
  const connected = status.connection === 'CONNECTED' || status.connection === 'ONLINE';
  const receiving = (status.packet_rate_hz || 0) > 0 || (status.packets_received || 0) > 0;
  const fresh = status.time_since_last_packet_sec === undefined || status.time_since_last_packet_sec < 4.0;
  return connected && receiving && fresh;
}

class StudentDashboard {
  constructor() {
    this.el = (id) => document.getElementById(id);
    this.ws = null;
    this.reconnectTimer = null;
    this.pingTimer = null;
    this.lastPingSent = 0;

    this.vsHistory = []; // [{t: seconds (client clock), vs: fpm}]
    this.chartDirty = false;
    this.lastChartDraw = 0;

    this.nd = new NavigationDisplay('nd-map', 'nd-no-gps-alert');
    this.asi = new StandbyAirspeedGauge('stu-gauge-asi');
    this.alt = new StandbyAltimeterGauge('stu-gauge-alt');

    this.bindMapControls();
    this.chartCanvas = this.el('stu-vs-chart');
    window.addEventListener('resize', () => {
      this.chartDirty = true;
      if (this.nd && this.nd.map) this.nd.map.invalidateSize();
    });
    requestAnimationFrame(() => this.renderLoop());

    this.renderOffline();
    this.connect();
  }

  bindMapControls() {
    const follow = this.el('btn-nd-follow');
    if (follow) follow.addEventListener('click', () => this.nd.toggleAutoFollow());
    const fit = this.el('btn-nd-fit');
    if (fit) fit.addEventListener('click', () => this.nd.fitTrack());
  }

  // ------------------------------------------------------------------ connection
  connect() {
    if (this.ws) {
      this.ws.onopen = this.ws.onmessage = this.ws.onclose = this.ws.onerror = null;
      if (this.ws.readyState === WebSocket.CONNECTING || this.ws.readyState === WebSocket.OPEN) {
        this.ws.close();
      }
    }
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = `${protocol}//${window.location.host}/ws/telemetry`;
    this.setConn('CONNECTING', '#eab308');

    try {
      this.ws = new WebSocket(url);
    } catch (e) {
      console.error('[Student] WebSocket creation failed:', e);
      this.scheduleReconnect();
      return;
    }

    this.ws.onopen = () => {
      this.setConn('CONNECTED', '#22c55e');
      this.startPing();
    };
    this.ws.onmessage = (event) => {
      let payload;
      try {
        payload = JSON.parse(event.data);
      } catch (e) {
        console.warn('[Student] Ignoring malformed message:', e);
        return;
      }
      this.handlePayload(payload);
    };
    this.ws.onerror = (e) => {
      console.warn('[Student] WebSocket error:', e);
    };
    this.ws.onclose = () => {
      this.stopPing();
      this.setConn('DISCONNECTED', '#ef4444');
      this.renderOffline();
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

  startPing() {
    this.stopPing();
    this.pingTimer = setInterval(() => {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) {
        this.lastPingSent = performance.now();
        this.ws.send(JSON.stringify({ type: 'ping', t: this.lastPingSent }));
      }
    }, PING_INTERVAL_MS);
  }

  stopPing() {
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  setConn(text, color) {
    const badge = this.el('stu-conn');
    if (!badge) return;
    badge.textContent = text;
    badge.style.backgroundColor = color;
  }

  // ------------------------------------------------------------------ data
  handlePayload(payload) {
    if (!payload || typeof payload !== 'object') return;
    if (payload.type === 'pong') {
      const rtt = performance.now() - this.lastPingSent;
      this.el('stu-latency').textContent = `${Math.max(0, Math.round(rtt / 2))} ms`;
      return;
    }
    if (payload.type !== 'telemetry_snapshot') return;

    const services = payload.service_status || {};
    const telemetry = payload.telemetry;
    const telemetryOnline = services.telemetry === 'ONLINE' && isSimulatorDataFlowing(telemetry && telemetry.status);
    const analyticsOnline = telemetryOnline && services.analytics === 'ONLINE' && Boolean(payload.analytics);

    this.renderSource(telemetry && telemetry.status, telemetryOnline);
    this.renderTelemetry(telemetryOnline ? telemetry : null);
    this.nd.update(telemetry, telemetryOnline);
    this.renderAnalysis(analyticsOnline ? payload.analytics : null, telemetryOnline);

    if (telemetryOnline && isNum(telemetry.vertical_speed_fpm)) {
      this.pushVs(telemetry.vertical_speed_fpm);
    }
  }

  renderOffline() {
    this.renderSource(null, false);
    this.renderTelemetry(null);
    if (this.nd) this.nd.update(null, false);
    this.renderAnalysis(null, false);
  }

  renderSource(status, online) {
    const el = this.el('stu-source');
    if (!el) return;
    if (!online || !status) {
      el.textContent = 'ДЖЕРЕЛО: НЕМАЄ ДАНИХ';
    } else if (status.replay_mode) {
      el.textContent = `ДЖЕРЕЛО: РЕПЛЕЙ${isNum(status.replay_progress_pct) ? ` (${Math.round(status.replay_progress_pct)}%)` : ''}`;
    } else {
      el.textContent = 'ДЖЕРЕЛО: X-PLANE (LIVE)';
    }
  }

  renderTelemetry(t) {
    const set = (id, value) => {
      const node = this.el(id);
      if (node) node.textContent = value;
    };
    const altitude = t ? (t.altitude_ind_ft ?? t.altitude_msl_ft) : null;
    const heading = t ? (t.heading_mag_deg ?? t.heading_true_deg) : null;
    const ias = t ? t.indicated_airspeed_kt : null;

    set('stu-ias', fmt(isNum(ias) ? Math.max(0, ias) : null));
    set('stu-alt', fmt(altitude));
    set('stu-agl', fmt(t && t.altitude_agl_ft));
    set('stu-vs', fmt(t && t.vertical_speed_fpm));
    set('stu-hdg', isNum(heading) ? String(Math.round(heading) % 360).padStart(3, '0') : '--');
    set('stu-gs', fmt(t && t.groundspeed_kt));
    set('stu-pitch', fmt(t && t.pitch_deg, 1));
    set('stu-roll', fmt(t && t.roll_deg, 1));

    this.asi.update(isNum(ias) ? Math.max(0, ias) : null, Boolean(t));
    this.alt.update(altitude, t ? (t.barometer_setting_inhg ?? null) : null, Boolean(t));
  }

  renderAnalysis(a, telemetryOnline) {
    const phaseEl = this.el('stu-phase');
    const approachEl = this.el('stu-approach');
    const gateEl = this.el('stu-approach-gate');
    const reasonsEl = this.el('stu-reasons');
    const warningsEl = this.el('stu-warnings');

    if (!a) {
      phaseEl.textContent = '--';
      this.setApproach(approachEl, telemetryOnline ? 'АНАЛІТИКА НЕДОСТУПНА' : 'НЕМАЄ ДАНИХ', 'stu-neutral');
      gateEl.textContent = '';
      this.fillList(reasonsEl, []);
      this.fillList(warningsEl, [], 'Немає даних');
      return;
    }

    const phase = a.flight_phase && a.flight_phase.phase;
    phaseEl.textContent = PHASE_TEXT[phase] || phase || '--';

    const sa = a.stabilized_approach || {};
    const reasons = [];
    gateEl.textContent = '';
    switch (sa.status) {
      case 'STABILIZED':
        this.setApproach(approachEl, 'APPROACH STABLE', 'stu-good');
        break;
      case 'UNSTABILIZED':
        this.setApproach(approachEl, 'APPROACH UNSTABLE', 'stu-bad');
        (sa.failed_rules || []).forEach((name) => {
          reasons.push({ text: ruleText(name, (sa.rules || {})[name]), cls: 'stu-bad' });
        });
        break;
      case 'MONITORING':
        this.setApproach(approachEl, 'ABOVE GATE', 'stu-caution');
        break;
      case 'UNABLE_TO_EVALUATE_MISSING_DATA':
        this.setApproach(approachEl, 'NO DATA', 'stu-neutral');
        (sa.missing_telemetry || []).forEach((m) => reasons.push({ text: m, cls: '' }));
        break;
      default:
        this.setApproach(approachEl, 'NOT ON APPROACH', 'stu-neutral');
    }
    if (isNum(sa.gate_altitude_ft) && sa.status !== 'NOT_ON_APPROACH') {
      gateEl.textContent = `Ворота стабілізації: ${Math.round(sa.gate_altitude_ft)} ft AGL`;
    }
    this.fillList(reasonsEl, reasons);

    const active = (a.warnings && a.warnings.active_warnings) || [];
    this.fillList(
      warningsEl,
      active.map((key) => {
        const [text, cls] = WARNING_TEXT[key] || [key, 'stu-caution'];
        return { text: `${key}: ${text}`, cls };
      }),
      'Немає активних попереджень',
    );
  }

  setApproach(el, text, cls) {
    el.textContent = text;
    el.className = `stu-approach ${cls}`;
  }

  /** Replace list items with text nodes only (values come from the network). */
  fillList(listEl, items, emptyText = null) {
    const nodes = items.map(({ text, cls }) => {
      const li = document.createElement('li');
      if (cls) li.className = cls;
      li.textContent = text;
      return li;
    });
    if (!nodes.length && emptyText) {
      const li = document.createElement('li');
      li.className = 'stu-empty';
      li.textContent = emptyText;
      nodes.push(li);
    }
    listEl.replaceChildren(...nodes);
  }

  // ------------------------------------------------------------------ VS chart
  pushVs(vs) {
    const now = performance.now() / 1000;
    this.vsHistory.push({ t: now, vs });
    const cutoff = now - VS_HISTORY_SEC;
    while (this.vsHistory.length && this.vsHistory[0].t < cutoff) this.vsHistory.shift();
    this.chartDirty = true;
  }

  renderLoop() {
    const now = performance.now();
    if (this.chartDirty && now - this.lastChartDraw >= CHART_MIN_REDRAW_MS) {
      this.drawChart();
      this.chartDirty = false;
      this.lastChartDraw = now;
    }
    requestAnimationFrame(() => this.renderLoop());
  }

  drawChart() {
    const canvas = this.chartCanvas;
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    if (!w || !h) return;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const padL = 44;
    const padR = 8;
    const padT = 8;
    const padB = 18;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;

    const values = this.vsHistory.map((p) => p.vs);
    const top = Math.max(500, ...values.map((v) => Math.ceil(v / 500) * 500));
    const bottom = Math.min(-1500, ...values.map((v) => Math.floor(v / 500) * 500));
    const y = (v) => padT + ((top - v) / (top - bottom)) * plotH;
    const now = performance.now() / 1000;
    const x = (t) => padL + plotW - ((now - t) / VS_HISTORY_SEC) * plotW;

    // Grid and axis labels every 500 fpm
    ctx.font = '10px Consolas, monospace';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    const step = (top - bottom) > 4000 ? 1000 : 500;
    // Ticks on multiples of the step so that 0 fpm is always a gridline
    for (let v = Math.ceil(bottom / step) * step; v <= top; v += step) {
      ctx.strokeStyle = v === 0 ? '#475569' : '#1e293b';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y(v));
      ctx.lineTo(padL + plotW, y(v));
      ctx.stroke();
      ctx.fillStyle = '#64748b';
      ctx.fillText(String(v), padL - 4, y(v));
    }

    // Sink-rate limit
    ctx.strokeStyle = '#ef4444';
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(padL, y(VS_LIMIT_FPM));
    ctx.lineTo(padL + plotW, y(VS_LIMIT_FPM));
    ctx.stroke();
    ctx.setLineDash([]);

    // Time axis
    ctx.textBaseline = 'alphabetic';
    ctx.fillStyle = '#64748b';
    [90, 60, 30, 0].forEach((s) => {
      // Edge labels are anchored inward so they are not clipped by the canvas
      ctx.textAlign = s === 0 ? 'right' : (s === VS_HISTORY_SEC ? 'left' : 'center');
      ctx.fillText(s === 0 ? 'зараз' : `-${s} с`, padL + plotW - (s / VS_HISTORY_SEC) * plotW, h - 4);
    });

    if (this.vsHistory.length < 2) return;

    ctx.strokeStyle = '#38bdf8';
    ctx.lineWidth = 2;
    ctx.beginPath();
    this.vsHistory.forEach((p, i) => {
      if (i === 0) ctx.moveTo(x(p.t), y(p.vs));
      else ctx.lineTo(x(p.t), y(p.vs));
    });
    ctx.stroke();

    const last = this.vsHistory[this.vsHistory.length - 1];
    ctx.fillStyle = last.vs < VS_LIMIT_FPM ? '#ef4444' : '#38bdf8';
    ctx.beginPath();
    ctx.arc(x(last.t), y(last.vs), 3, 0, Math.PI * 2);
    ctx.fill();
  }
}

document.addEventListener('DOMContentLoaded', () => {
  window.studentDashboard = new StudentDashboard();
});
