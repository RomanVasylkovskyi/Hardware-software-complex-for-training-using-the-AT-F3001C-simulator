/**
 * End-to-end latency probe for every screen (instructor panel, tablets, student page).
 *
 * For each fresh telemetry frame (payload.source_time changes) it records:
 *   source_time  - UDP datagram received by telemetry-service   (server clock, from the payload)
 *   gateway_time - payload sent by the gateway                  (server clock, payload.timestamp)
 *   client_rx    - WebSocket message received here              (converted to the server clock)
 *   client_paint - first animation frame after the frame was drawn (converted to the server clock)
 * and sends batches to the gateway ("latency_report"), which aggregates them per screen and
 * writes them to the flight journal.
 *
 * The client/server clock offset is estimated from ping/pong (NTP-style midpoint) using the
 * sample with the smallest round trip in the last PING_WINDOW pings, so its error is at most
 * half of that round trip; the probe reports it as rtt_min_ms.
 */
(function () {
  'use strict';

  const PING_INTERVAL_MS = 1000;
  const PING_WINDOW = 20;
  // Pongs that arrive while the page is still loading are delayed on the client side and skew
  // the offset; frames are measured only after this many round trips have been seen.
  const MIN_PINGS_FOR_SYNC = 5;
  const REPORT_INTERVAL_MS = 2000;
  const MAX_SAMPLES_PER_REPORT = 600; // gateway limit
  const DISPLAY_WINDOW = 60; // samples behind the on-screen average
  const CLIENT_ID_KEY = 'atf3001c.latencyClientId';
  const DEVICE_LABEL_KEY = 'atf3001c.deviceLabel';
  const MACHINE_ID_KEY = 'atf3001c.machineId';

  function wallNowMs() {
    return performance.timeOrigin + performance.now();
  }

  function readStorage(storage, key) {
    try {
      return storage.getItem(key) || '';
    } catch (e) {
      console.warn('[LatencyProbe] storage unavailable:', e);
      return '';
    }
  }

  function writeStorage(storage, key, value) {
    try {
      storage.setItem(key, value);
    } catch (e) {
      console.warn('[LatencyProbe] storage unavailable:', e);
    }
  }

  function clientId() {
    // crypto.randomUUID() needs a secure context, which a LAN http:// page is not.
    let id = readStorage(window.sessionStorage, CLIENT_ID_KEY);
    if (!id) {
      id = `c${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
      writeStorage(window.sessionStorage, CLIENT_ID_KEY, id);
    }
    return id;
  }

  /**
   * One id per browser profile, shared by all its tabs: the instructor's device list groups the
   * screens of one PC by it. The IP alone cannot do that behind Docker Desktop's port forwarding,
   * where every client shows up with the address of the Docker network gateway.
   */
  function machineId() {
    let id = readStorage(window.localStorage, MACHINE_ID_KEY);
    if (!id) {
      id = `m${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
      writeStorage(window.localStorage, MACHINE_ID_KEY, id);
    }
    return id;
  }

  /**
   * The screen name is kept in localStorage and mirrored in a cookie: some browser privacy settings
   * (e.g. Firefox with site data blocked or cleared) drop one of them, and the name must survive a
   * reload and a browser restart.
   */
  const LABEL_COOKIE = 'atf3001c_device_label';
  const LABEL_COOKIE_MAX_AGE = 60 * 60 * 24 * 365 * 5;

  function readLabelCookie() {
    try {
      const pair = document.cookie.split('; ').find((c) => c.startsWith(`${LABEL_COOKIE}=`));
      return pair ? decodeURIComponent(pair.slice(LABEL_COOKIE.length + 1)) : '';
    } catch (e) {
      console.warn('[LatencyProbe] cookie unavailable:', e);
      return '';
    }
  }

  function writeLabelCookie(value) {
    try {
      document.cookie = value
        ? `${LABEL_COOKIE}=${encodeURIComponent(value)}; Max-Age=${LABEL_COOKIE_MAX_AGE}; Path=/; SameSite=Lax`
        : `${LABEL_COOKIE}=; Max-Age=0; Path=/; SameSite=Lax`;
    } catch (e) {
      console.warn('[LatencyProbe] cookie unavailable:', e);
    }
  }

  const DeviceLabelStore = {
    get() {
      return (readStorage(window.localStorage, DEVICE_LABEL_KEY) || readLabelCookie()).slice(0, 64);
    },
    /** Returns true when the browser kept the name (in either place). */
    set(value) {
      const label = String(value || '').trim().slice(0, 64);
      if (label) writeStorage(window.localStorage, DEVICE_LABEL_KEY, label);
      else {
        try {
          window.localStorage.removeItem(DEVICE_LABEL_KEY);
        } catch (e) {
          console.warn('[LatencyProbe] storage unavailable:', e);
        }
      }
      writeLabelCookie(label);
      return DeviceLabelStore.get() === label;
    },
  };
  window.DeviceLabelStore = DeviceLabelStore;

  /** Device label: ?device=... (remembered in this browser) or the previously remembered one. */
  function deviceLabel() {
    const fromUrl = new URLSearchParams(window.location.search).get('device');
    if (fromUrl) {
      DeviceLabelStore.set(fromUrl);
      return fromUrl.slice(0, 64);
    }
    return DeviceLabelStore.get();
  }

  class LatencyProbe {
    /**
     * @param {object} opts
     * @param {() => string} opts.getView  current screen name (pfd, nd, all, student...)
     * @param {boolean} [opts.autoPaint=true]  stamp the paint time on the next animation frame;
     *        pass false when the page renders on its own schedule and call markRendered() itself.
     */
    constructor({ getView, autoPaint = true }) {
      this.getView = getView;
      this.autoPaint = autoPaint;
      this.clientId = clientId();
      this.machineId = machineId();
      this.device = deviceLabel();
      this.ws = null;
      this.pingTimer = null;
      this.reportTimer = null;

      this.offsetMs = null; // server clock - client clock
      this.pings = []; // { rtt, offset }
      this.rttMs = null;
      this.rttMinMs = null;

      this.lastSourceTime = null;
      this.pending = null; // fresh frame received, not painted yet
      this.superseded = 0; // fresh frames replaced before they were painted
      this.outbox = [];
      this.recentE2e = [];
      this.paintScheduled = false;

      this.payloadCount = 0;
      this.freshCount = 0;
      this.windowStart = performance.now();
      this.hzPayload = null;
      this.hzFresh = null;
      // One probe per page; the nickname widget (js/nickname.js) renames this screen through it.
      window.latencyProbe = this;
      // A rename in another tab of this browser renames this screen too (same PC, same nickname).
      window.addEventListener('storage', (event) => {
        if (event.key !== DEVICE_LABEL_KEY) return;
        this.device = event.newValue || '';
        this.sendHello();
      });
    }

    /** Rename this screen: remembered in this browser and shown in the instructor's device list. */
    setNickname(name) {
      const nickname = String(name || '').trim().slice(0, 64);
      this.nicknameStored = DeviceLabelStore.set(nickname);
      this.device = nickname;
      return this.sendHello();
    }

    /** Register this screen with the gateway (device list). Returns false when not connected. */
    sendHello() {
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
      try {
        this.ws.send(JSON.stringify({
          type: 'hello',
          client_id: this.clientId,
          machine_id: this.machineId,
          view: (this.getView && this.getView()) || 'unknown',
          nickname: this.device,
        }));
        return true;
      } catch (e) {
        console.warn('[LatencyProbe] hello not sent:', e);
        return false;
      }
    }

    /** Start pinging and reporting on an open WebSocket. */
    attach(ws) {
      this.detach();
      this.ws = ws;
      this.pings = [];
      this.offsetMs = null;
      this.rttMinMs = null;
      this.pingTimer = setInterval(() => this.sendPing(), PING_INTERVAL_MS);
      this.reportTimer = setInterval(() => this.sendReport(), REPORT_INTERVAL_MS);
      this.sendHello();
      this.sendPing();
    }

    detach() {
      if (this.pingTimer) clearInterval(this.pingTimer);
      if (this.reportTimer) clearInterval(this.reportTimer);
      this.pingTimer = null;
      this.reportTimer = null;
      this.ws = null;
      this.pending = null;
      this.outbox = [];
    }

    sendPing() {
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
      this.ws.send(JSON.stringify({ type: 'ping', t: performance.now() }));
    }

    /** Handle a pong; returns the round trip in ms or null. */
    onPong(msg) {
      const sentPerf = Number(msg.client_t);
      const serverSec = Number(msg.server_t);
      if (!Number.isFinite(sentPerf) || !Number.isFinite(serverSec)) return null;
      const recvPerf = performance.now();
      const rtt = recvPerf - sentPerf;
      if (rtt < 0) return null;
      const midWall = performance.timeOrigin + (sentPerf + recvPerf) / 2;
      this.pings.push({ rtt, offset: serverSec * 1000 - midWall });
      if (this.pings.length > PING_WINDOW) this.pings.shift();
      this.rttMs = rtt;
      if (this.pings.length < MIN_PINGS_FOR_SYNC) return rtt;
      const best = this.pings.reduce((a, b) => (b.rtt < a.rtt ? b : a));
      this.offsetMs = best.offset;
      this.rttMinMs = best.rtt;
      return rtt;
    }

    /** Call for every telemetry_snapshot as soon as it is received. */
    onPayload(payload) {
      const rxWall = wallNowMs();
      this.payloadCount++;
      this.updateRates();
      const src = payload && payload.source_time;
      const gw = payload && payload.timestamp;
      if (typeof src !== 'number' || typeof gw !== 'number' || src === this.lastSourceTime) return;
      this.lastSourceTime = src;
      this.freshCount++;
      if (this.offsetMs === null) return; // clock not synchronised yet
      if (this.pending) this.superseded++;
      this.pending = { src, gw, rx: (rxWall + this.offsetMs) / 1000 };
      if (this.autoPaint && !this.paintScheduled) {
        this.paintScheduled = true;
        requestAnimationFrame(() => {
          this.paintScheduled = false;
          this.markRendered();
        });
      }
    }

    /** The latest received frame is now on screen. */
    markRendered() {
      if (!this.pending || this.offsetMs === null) return;
      const paint = (wallNowMs() + this.offsetMs) / 1000;
      const s = this.pending;
      this.pending = null;
      this.outbox.push([s.src, s.gw, s.rx, paint]);
      if (this.outbox.length > MAX_SAMPLES_PER_REPORT) this.outbox.shift();
      this.recentE2e.push((paint - s.src) * 1000);
      if (this.recentE2e.length > DISPLAY_WINDOW) this.recentE2e.shift();
    }

    updateRates() {
      const now = performance.now();
      const dt = now - this.windowStart;
      if (dt >= 1000) {
        this.hzPayload = Math.round((this.payloadCount * 10000) / dt) / 10;
        this.hzFresh = Math.round((this.freshCount * 10000) / dt) / 10;
        this.payloadCount = 0;
        this.freshCount = 0;
        this.windowStart = now;
      }
    }

    /** Mean end-to-end latency of the last few frames (ms) or null. */
    recentMeanE2e() {
      if (!this.recentE2e.length) return null;
      return this.recentE2e.reduce((a, b) => a + b, 0) / this.recentE2e.length;
    }

    sendReport() {
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
      const samples = this.outbox;
      this.outbox = [];
      const report = {
        type: 'latency_report',
        client_id: this.clientId,
        machine_id: this.machineId,
        device: this.device,
        view: (this.getView && this.getView()) || 'unknown',
        user_agent: navigator.userAgent,
        rtt_ms: this.rttMs,
        rtt_min_ms: this.rttMinMs,
        hz_payload: this.hzPayload,
        hz_fresh: this.hzFresh,
        superseded: this.superseded,
        samples,
      };
      try {
        this.ws.send(JSON.stringify(report));
      } catch (e) {
        console.warn('[LatencyProbe] report not sent:', e);
      }
    }
  }

  window.LatencyProbe = LatencyProbe;
})();
