/**
 * Main Instructor Operating Station (IOS) Application Coordinator
 * Unites PFD, ND, Engine Instruments, AI Alerts, and WebSocket Telemetry Stream.
 */

class InstructorPanelApp {
  static INSTRUCTOR_VIEWS = ['journal', 'settings', 'devices'];

  constructor() {
    this.ws = null;
    this.isConnected = false;
    this.reconnectTimer = null;

    // Latency & packet rate tracking. The probe measures UDP receive -> frame on screen
    // and reports it to the gateway (see js/latency_probe.js).
    this.latencyMs = 0;
    // ?embed=1: the instrument views inside the student page (student.html) - no header, no sound,
    // and the device list counts this frame as a student screen.
    this.embedded = new URLSearchParams(window.location.search).get('embed') === '1';
    if (this.embedded) document.body.classList.add('embedded');
    this.probe = new LatencyProbe({ getView: () => (this.embedded ? `student-${this.activeView}` : this.activeView) });
    this.packetCount = 0;
    this.currentHz = 0;
    this.lastHzTime = performance.now();

    // Microservice statuses
    this.serviceStatus = {
      telemetry: 'OFFLINE',
      analytics: 'OFFLINE',
    };

    // Instantiate sub-components
    this.pfd = new PrimaryFlightDisplay('pfd-canvas');
    this.nd = new NavigationDisplay('nd-map', 'nd-no-gps-alert');
    const engContainerId = document.getElementById('view-eis') ? 'view-eis' : 'engine-panel';
    this.engine = new EngineInstrumentsPanel(engContainerId);
    this.alerts = new AlertsAndScoringManager();
    this.settingsManager = typeof TelemetrySettingsManager !== 'undefined' ? new TelemetrySettingsManager() : null;

    // Standby Analog Gauges (if mounted on dashboard)
    if (document.getElementById('gauge-airspeed-dash')) {
      this.standby = new StandbyInstrumentsCluster({
        airspeedId: 'gauge-airspeed-dash',
        attitudeId: 'gauge-attitude-dash',
        altimeterId: 'gauge-altimeter-dash',
        turnCoordinatorId: 'gauge-turn-dash',
        headingId: 'gauge-heading-dash',
        vsiId: 'gauge-vsi-dash',
      });
    } else {
      this.standby = null;
    }

    // DOM Header Elements
    this.connBadge = document.getElementById('conn-status-badge');
    this.latencyVal = document.getElementById('stat-latency-val');
    this.hzVal = document.getElementById('stat-hz-val');
    this.telemetryPill = document.getElementById('pill-telemetry');
    this.analyticsPill = document.getElementById('pill-analytics');
    this.visionPill = document.getElementById('pill-vision');
    this.zuluClock = document.getElementById('header-zulu-clock');
    this.sessionTimer = document.getElementById('header-session-time');

    // Session start time
    this.sessionStartTime = Date.now();
    this.activeView = 'all'; // Default view: all 4 panels
    this.lastPayload = null; // Cached last telemetry payload for instant view transitions
    window.app = this;

    // Instructor-only views (journal, settings, devices) are hidden for tablets without a login;
    // the gateway enforces the same rule on its endpoints.
    this.isInstructor = true;

    if (this.embedded && window.cockpitAudio) window.cockpitAudio.isMuted = true;

    // Bind event listeners
    this.bindEvents();
    this.loadAuthSession();

    // Start clock timer
    setInterval(() => this.updateClocks(), 500);

    // Connect to WebSocket Gateway
    this.connect();
  }

  bindEvents() {
    // ND Controls
    const layerSelect = document.getElementById('nd-layer-select');
    if (layerSelect) {
      layerSelect.addEventListener('change', (e) => this.nd.setLayer(e.target.value));
    }

    const btnFollow = document.getElementById('btn-nd-follow');
    if (btnFollow) btnFollow.addEventListener('click', () => this.nd.toggleAutoFollow());

    const btnFit = document.getElementById('btn-nd-fit');
    if (btnFit) btnFit.addEventListener('click', () => this.nd.fitTrack());

    const btnReset = document.getElementById('btn-nd-reset');
    if (btnReset) btnReset.addEventListener('click', () => this.nd.resetTrack());

    // Audio Mute Toggle
    const btnAudio = document.getElementById('btn-audio-mute');
    if (btnAudio) btnAudio.addEventListener('click', () => window.cockpitAudio.toggleMute());

    // Close Landing Report Modal
    const btnCloseRpt = document.getElementById('btn-close-report');
    if (btnCloseRpt) btnCloseRpt.addEventListener('click', () => this.alerts.closeLandingReport());
    const btnCloseRptX = document.getElementById('btn-close-report-x');
    if (btnCloseRptX) btnCloseRptX.addEventListener('click', () => this.alerts.closeLandingReport());

    const btnResetRpt = document.getElementById('btn-reset-report');
    if (btnResetRpt) btnResetRpt.addEventListener('click', () => this.alerts.resetLandingReport());

    // Fullscreen buttons
    document.querySelectorAll('.btn-fullscreen').forEach(btn => {
      btn.addEventListener('click', (e) => {
        const targetId = btn.dataset.target;
        const targetEl = document.getElementById(targetId);
        if (targetEl) {
          if (!document.fullscreenElement) {
            targetEl.requestFullscreen().catch(err => console.warn(err));
          } else {
            document.exitFullscreen().catch(err => console.warn(err));
          }
        }
      });
    });



    // Global SPA Navigation Tabs & Section Switchers
    document.querySelectorAll('.nav-tab-btn, .btn-switch-view').forEach(btn => {
      btn.addEventListener('click', (e) => {
        const view = btn.dataset.view;
        if (!view) return; // plain links (e.g. ГРАФІКИ) open normally
        e.preventDefault();
        this.setView(view);
      });
    });

    // Header Fullscreen Button
    const btnHdrFs = document.getElementById('btn-header-fullscreen');
    if (btnHdrFs) {
      btnHdrFs.addEventListener('click', () => {
        if (!document.fullscreenElement) {
          document.documentElement.requestFullscreen().catch(err => console.warn(err));
        } else {
          document.exitFullscreen().catch(err => console.warn(err));
        }
      });
    }

    // Listen to hashchange for seamless browser history support without page refresh
    window.addEventListener('hashchange', () => {
      const hashView = (location.hash || '#all').replace('#', '');
      if (hashView && hashView !== this.activeView) {
        this.setView(hashView);
      }
    });

    // Responsive window resize & mobile/tablet orientation change handlers
    this._resizeDebounceTimer = null;
    window.addEventListener('resize', () => {
      clearTimeout(this._resizeDebounceTimer);
      this._resizeDebounceTimer = setTimeout(() => this.handleResize(), 80);
    });

    window.addEventListener('orientationchange', () => {
      setTimeout(() => this.handleResize(), 150);
    });

    // Initialize active view from hash or query param (default 'all')
    const urlParams = new URLSearchParams(window.location.search);
    const viewParam = urlParams.get('view');
    const hashParam = (location.hash || '').replace('#', '');
    const initialView = viewParam || hashParam || 'all';
    this.setView(initialView);
  }

  handleResize() {
    requestAnimationFrame(() => {
      if (this.activeView === 'pfd' || this.activeView === 'all') {
        if (this.pfd) this.pfd.resize();
      }
      if (this.activeView === 'nd' || this.activeView === 'all') {
        if (this.nd && this.nd.map) {
          this.nd.map.invalidateSize();
        }
      }
      if (this.activeView === 'standby' || this.activeView === 'all') {
        if (this.standby) {
          this.standby.resize();
        }
      }
    });
  }

  async loadAuthSession() {
    try {
      const res = await fetch('/api/auth/session', { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const session = await res.json();
      window.instructorAuth = session; // read by controlFetch (js/settings.js)
      this.isInstructor = Boolean(session.instructor);
    } catch (e) {
      // Unknown: keep the tabs; every instructor endpoint still answers 401 without a login.
      console.warn('[IOS] Cannot read the login state:', e);
      return;
    }
    document.body.classList.toggle('not-instructor', !this.isInstructor);
    if (!this.isInstructor && InstructorPanelApp.INSTRUCTOR_VIEWS.includes(this.activeView)) this.setView('all');
  }

  setView(viewName) {
    const validViews = ['all', 'pfd', 'nd', 'standby', 'engine', 'settings', 'journal', 'copilot', 'devices', 'charts'];
    if (!validViews.includes(viewName)) viewName = 'all';
    if (!this.isInstructor && InstructorPanelApp.INSTRUCTOR_VIEWS.includes(viewName)) viewName = 'all';

    this.activeView = viewName;

    // 1. Highlight active navigation tab in fixed header
    document.querySelectorAll('.nav-tab-btn').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.view === viewName);
    });

    // 2. Set body mode class for full-screen view layout
    validViews.forEach(v => document.body.classList.remove(`mode-${v}`));
    document.body.classList.add(`mode-${viewName}`);

    // Notify settings manager if active
    if (viewName === 'settings' && this.settingsManager) {
      this.settingsManager.onViewActivated();
    }

    // Journal and device pages poll the gateway only while they are open
    if (window.flightJournal) {
      if (viewName === 'journal') window.flightJournal.onViewActivated();
      else window.flightJournal.onViewDeactivated();
    }
    if (window.devicesPanel) {
      if (viewName === 'devices') window.devicesPanel.onViewActivated();
      else window.devicesPanel.onViewDeactivated();
    }
    if (window.panelCharts) {
      if (viewName === 'charts') window.panelCharts.onViewActivated();
      else window.panelCharts.onViewDeactivated();
    }



    // 4. Force resize on active canvas or Leaflet map so it fills available screen immediately
    this.handleResize();

    // 5. Instantly render latest telemetry onto the newly visible section
    if (this.lastPayload) {
      const telemStatus = this.lastPayload.telemetry?.status;
      const isSimulatorDataFlowing = Boolean(
        telemStatus && (
          telemStatus.replay_mode === true ||
          ((telemStatus.connection === 'CONNECTED' || telemStatus.connection === 'ONLINE') &&
           ((telemStatus.packet_rate_hz || 0) > 0 || (telemStatus.packets_received || 0) > 0) &&
           (telemStatus.time_since_last_packet_sec === undefined || telemStatus.time_since_last_packet_sec < 4.0))
        )
      );
      const isTelemetryOnline = (this.serviceStatus.telemetry === 'ONLINE') && isSimulatorDataFlowing;
      if (viewName === 'pfd' || viewName === 'all') {
        this.pfd.update(this.lastPayload.telemetry, isTelemetryOnline);
      }
      if (viewName === 'nd' || viewName === 'all') {
        this.nd.update(this.lastPayload.telemetry, isTelemetryOnline);
      }
      if (viewName === 'standby' || viewName === 'all') {
        if (this.standby) this.standby.update(this.lastPayload.telemetry, isTelemetryOnline);
      }
      if (viewName === 'engine' || viewName === 'all') {
        this.engine.update(this.lastPayload.telemetry, isTelemetryOnline);
      }
      if (viewName === 'copilot' && window.copilotPanel) {
        const analyticsOnline = (this.serviceStatus.analytics === 'ONLINE') && isTelemetryOnline;
        window.copilotPanel.update(this.lastPayload.analytics, analyticsOnline, this.lastPayload);
      }
    }

    // 6. Update URL hash without reloading page
    try {
      if (location.hash.replace('#', '') !== viewName) {
        history.replaceState(null, '', `#${viewName}`);
      }
    } catch (e) {}
  }

  connect() {
    if (this.ws) {
      // Detach handlers first so closing the old socket cannot schedule another reconnect.
      this.ws.onopen = this.ws.onmessage = this.ws.onclose = this.ws.onerror = null;
      if (this.ws.readyState === WebSocket.CONNECTING || this.ws.readyState === WebSocket.OPEN) {
        this.ws.close();
      }
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const host = window.location.host || 'localhost:8000';
    const wsUrl = `${protocol}//${host}/ws/telemetry`;

    console.log(`[IOS Gateway] Connecting to: ${wsUrl}`);
    this.updateConnectionUI('CONNECTING', '#eab308');

    try {
      this.ws = new WebSocket(wsUrl);
    } catch (e) {
      console.error('[IOS Gateway] WebSocket instantiation failed:', e);
      this.scheduleReconnect();
      return;
    }

    this.ws.onopen = () => {
      console.log('[IOS Gateway] Connected.');
      this.isConnected = true;
      this.updateConnectionUI('CONNECTED', '#22c55e');

      // Start ping loop for latency measurement
      this.startPingLoop();
    };

    this.ws.onmessage = (event) => {
      this.handleMessage(event.data);
    };

    this.ws.onclose = () => {
      console.warn('[IOS Gateway] Disconnected.');
      this.isConnected = false;
      this.stopPingLoop();
      if (window.panelCharts) window.panelCharts.onDisconnect();
      this.updateConnectionUI('DISCONNECTED', '#ef4444');
      this.markAllOffline();
      this.scheduleReconnect();
    };

    this.ws.onerror = (err) => {
      console.error('[IOS Gateway] Socket error:', err);
      this.ws.close();
    };
  }

  scheduleReconnect() {
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = setTimeout(() => {
      console.log('[IOS Gateway] Attempting reconnect...');
      this.connect();
    }, 1500);
  }

  startPingLoop() {
    // One ping/report timer pair per connection (attach() clears the previous one).
    this.probe.attach(this.ws);
  }

  stopPingLoop() {
    this.probe.detach();
  }

  handleMessage(dataStr) {
    let payload;
    try {
      payload = JSON.parse(dataStr);
    } catch (e) {
      console.warn('[IOS Gateway] Failed to parse message JSON:', e);
      return;
    }

    // Check for pong
    if (payload.type === 'pong') {
      this.probe.onPong(payload);
      this.updateLatencyUI();
      return;
    }

    this.probe.onPayload(payload);

    // Packet rate counting
    this.packetCount++;
    const now = performance.now();
    const dt = now - this.lastHzTime;
    if (dt >= 1000) {
      this.currentHz = Math.round((this.packetCount / dt) * 1000);
      this.packetCount = 0;
      this.lastHzTime = now;
      if (this.hzVal) {
        this.hzVal.innerText = `${this.currentHz} Hz`;
      }
    }

    // Cache latest payload for fast transitions
    this.lastPayload = payload;
    if (window.panelCharts) window.panelCharts.onPayload(payload);

    // Update Service Statuses
    if (payload.service_status) {
      this.serviceStatus = payload.service_status;
      this.updateServicePills();
    }

    const telemStatus = payload.telemetry?.status;
    const isSimulatorDataFlowing = Boolean(
      telemStatus && (
        telemStatus.replay_mode === true ||
        ((telemStatus.connection === 'CONNECTED' || telemStatus.connection === 'ONLINE') &&
         ((telemStatus.packet_rate_hz || 0) > 0 || (telemStatus.packets_received || 0) > 0) &&
         (telemStatus.time_since_last_packet_sec === undefined || telemStatus.time_since_last_packet_sec < 4.0))
      )
    );
    const isTelemetryOnline = (this.serviceStatus.telemetry === 'ONLINE') && isSimulatorDataFlowing;
    const isAnalyticsOnline = (this.serviceStatus.analytics === 'ONLINE') && isTelemetryOnline;

    // Master Warning / Caution & Annunciator Bar always updates
    this.alerts.update(payload.analytics, payload.telemetry, isAnalyticsOnline);

    // Sync Telemetry Source & Replay Progress
    if (this.settingsManager && payload.telemetry) {
      this.settingsManager.updateFromTelemetry(payload.telemetry);
    }

    // RESOURCE OPTIMIZATION (Економія ресурсів):
    // Only execute heavy DOM, Canvas, and Leaflet redraws for the ACTIVE section!
    const active = this.activeView;

    if (active === 'all') {
      this.pfd.update(payload.telemetry, isTelemetryOnline);
      this.nd.update(payload.telemetry, isTelemetryOnline);
      if (this.standby) this.standby.update(payload.telemetry, isTelemetryOnline);
      this.engine.update(payload.telemetry, isTelemetryOnline);
    } else if (active === 'pfd') {
      this.pfd.update(payload.telemetry, isTelemetryOnline);
    } else if (active === 'nd') {
      this.nd.update(payload.telemetry, isTelemetryOnline);
    } else if (active === 'standby') {
      if (this.standby) this.standby.update(payload.telemetry, isTelemetryOnline);
    } else if (active === 'engine') {
      this.engine.update(payload.telemetry, isTelemetryOnline);
    } else if (active === 'copilot' && window.copilotPanel) {
      window.copilotPanel.update(payload.analytics, isAnalyticsOnline, payload);
    }
  }

  /**
   * Header latency: end-to-end (UDP packet received by the server -> frame on this screen),
   * mean of the last frames; falls back to half the WebSocket round trip until frames arrive.
   */
  updateLatencyUI() {
    if (!this.latencyVal) return;
    const e2e = this.probe.recentMeanE2e();
    const rtt = this.probe.rttMs;
    if (e2e !== null) {
      this.latencyMs = Math.round(e2e);
      this.latencyVal.textContent = `${this.latencyMs} ms`;
      this.latencyVal.title = `Затримка UDP-пакет → кадр на екрані (середнє за останні кадри). RTT: ${rtt === null ? '--' : rtt.toFixed(1)} ms`;
    } else if (rtt !== null) {
      this.latencyMs = Math.round(rtt / 2);
      this.latencyVal.textContent = `${this.latencyMs} ms`;
      this.latencyVal.title = 'Затримка до сервера (RTT/2); телеметрії ще немає';
    } else {
      return;
    }
    this.latencyVal.style.color = this.latencyMs < 50 ? '#22c55e' : (this.latencyMs < 100 ? '#eab308' : '#ef4444');
  }

  updateServicePills() {
    this.setPill(this.telemetryPill, 'Телеметрія', this.serviceStatus.telemetry);
    this.setPill(this.analyticsPill, 'Аналітика', this.serviceStatus.analytics);
    // Vision is optional: the pill exists only when the gateway reports the service at all.
    if (this.visionPill) {
      const hasVision = typeof this.serviceStatus.vision === 'string';
      this.visionPill.classList.toggle('hidden', !hasVision);
      if (hasVision) this.setPill(this.visionPill, "Комп'ютерний зір", this.serviceStatus.vision);
    }
  }

  setPill(element, label, status) {
    if (!element) return;
    const isOnline = status === 'ONLINE';
    element.className = `service-pill ${isOnline ? 'online' : 'offline'}`;
    element.title = `${label}: ${status}`;
  }

  updateConnectionUI(statusText, color) {
    if (this.connBadge) {
      this.connBadge.innerText = statusText;
      this.connBadge.style.backgroundColor = color;
    }
  }

  markAllOffline() {
    this.serviceStatus.telemetry = 'OFFLINE';
    this.serviceStatus.analytics = 'OFFLINE';
    this.updateServicePills();

    // Propagate offline status to all displays
    this.pfd.update(null, false);
    this.nd.update(null, false);
    this.engine.update(null, false);
    if (this.standby) {
      this.standby.update(null, false);
    }
    this.alerts.update(null, null, false);
    if (window.copilotPanel) window.copilotPanel.update(null, false);
  }

  updateClocks() {
    const now = new Date();
    // Zulu Clock
    const zHours = String(now.getUTCHours()).padStart(2, '0');
    const zMinutes = String(now.getUTCMinutes()).padStart(2, '0');
    const zSeconds = String(now.getUTCSeconds()).padStart(2, '0');
    if (this.zuluClock) {
      this.zuluClock.innerText = `${zHours}:${zMinutes}:${zSeconds} Z`;
    }

    // Session Timer
    const elapsedSec = Math.floor((Date.now() - this.sessionStartTime) / 1000);
    const sMin = String(Math.floor(elapsedSec / 60)).padStart(2, '0');
    const sSec = String(elapsedSec % 60).padStart(2, '0');
    if (this.sessionTimer) {
      this.sessionTimer.innerText = `${sMin}:${sSec}`;
    }
  }
}

// Bootstrap application on DOM ready
document.addEventListener('DOMContentLoaded', () => {
  window.app = new InstructorPanelApp();
});
