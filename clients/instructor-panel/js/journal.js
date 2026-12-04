/**
 * Flight journal (CSV) & end-to-end latency page of the instructor panel.
 * - start / stop a recording session on the gateway (instructor token via controlFetch)
 * - list recorded sessions with download links
 * - show per-screen latency statistics reported by the LatencyProbe of every connected screen
 * The header REC indicator reflects the recording state on every view.
 */
(function () {
  'use strict';

  const STATUS_POLL_MS = 2000;
  const VIEW_POLL_MS = 2000;
  const SESSIONS_POLL_MS = 10000;

  function fmtNum(v, digits = 1) {
    return typeof v === 'number' && Number.isFinite(v) ? v.toFixed(digits) : '--';
  }

  function fmtDuration(sec) {
    if (typeof sec !== 'number' || !Number.isFinite(sec)) return '--';
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  function cell(text, cls) {
    const td = document.createElement('td');
    td.textContent = text;
    if (cls) td.className = cls;
    return td;
  }

  function emptyRow(tbody, cols, text) {
    const tr = document.createElement('tr');
    const td = cell(text, 'empty');
    td.colSpan = cols;
    tr.appendChild(td);
    tbody.replaceChildren(tr);
  }

  async function readError(res) {
    try {
      const body = await res.json();
      return body && body.detail ? String(body.detail) : `HTTP ${res.status}`;
    } catch (e) {
      return `HTTP ${res.status}`;
    }
  }

  class FlightJournalManager {
    constructor() {
      this.recBtn = document.getElementById('btn-journal-rec');
      this.startBtn = document.getElementById('btn-journal-start');
      this.stopBtn = document.getElementById('btn-journal-stop');
      this.resetBtn = document.getElementById('btn-latency-reset');
      this.stateEl = document.getElementById('journal-state');
      this.countsEl = document.getElementById('journal-counts');
      this.errorEl = document.getElementById('journal-error');
      this.inputs = ['journal-student', 'journal-scenario', 'journal-notes']
        .map(id => document.getElementById(id));
      this.sessionsBody = document.getElementById('journal-sessions-body');
      this.latencyBody = document.getElementById('latency-clients-body');
      this.ingestEl = document.getElementById('latency-ingest');

      this.status = null;
      this.viewActive = false;
      this.viewTimer = null;
      this.lastSessionsFetch = 0;
      this.busy = false;

      this.bindEvents();
      this.pollStatus();
      setInterval(() => this.pollStatus(), STATUS_POLL_MS);
    }

    bindEvents() {
      if (this.recBtn) {
        this.recBtn.addEventListener('click', () => {
          if (window.app && typeof window.app.setView === 'function') window.app.setView('journal');
        });
      }
      if (this.startBtn) this.startBtn.addEventListener('click', () => this.start());
      if (this.stopBtn) this.stopBtn.addEventListener('click', () => this.stop());
      if (this.resetBtn) this.resetBtn.addEventListener('click', () => this.resetLatency());
    }

    onViewActivated() {
      this.viewActive = true;
      this.refreshView(true);
      if (!this.viewTimer) this.viewTimer = setInterval(() => this.refreshView(false), VIEW_POLL_MS);
    }

    onViewDeactivated() {
      this.viewActive = false;
      if (this.viewTimer) clearInterval(this.viewTimer);
      this.viewTimer = null;
    }

    showError(message) {
      if (!this.errorEl) return;
      this.errorEl.textContent = message || '';
      this.errorEl.classList.toggle('hidden', !message);
    }

    // ---------------------------------------------------------------- status

    async pollStatus() {
      try {
        const res = await fetch('/api/journal/status', { cache: 'no-store' });
        if (!res.ok) throw new Error(await readError(res));
        this.status = await res.json();
        this.renderStatus(null);
      } catch (e) {
        this.status = null;
        this.renderStatus(`Немає зв'язку зі шлюзом: ${e.message}`);
      }
    }

    renderStatus(errorText) {
      const s = this.status;
      const recording = Boolean(s && s.recording);

      if (this.recBtn) {
        this.recBtn.classList.toggle('recording', recording);
        this.recBtn.textContent = recording ? `● REC ${fmtDuration(s.elapsed_sec)}` : 'REC';
        this.recBtn.title = errorText
          ? errorText
          : (recording
            ? `Іде запис журналу польоту (сесія ${s.session_id}). Натисніть, щоб відкрити журнал`
            : 'Журнал польоту не записується. Натисніть, щоб відкрити журнал');
      }
      if (this.stateEl) {
        this.stateEl.textContent = errorText
          ? errorText
          : (recording ? `ЗАПИС ● ${s.session_id} (${fmtDuration(s.elapsed_sec)})` : 'не записується');
        this.stateEl.style.color = recording ? 'var(--avionics-red)' : '';
      }
      if (this.countsEl) {
        this.countsEl.textContent = recording
          ? `${s.telemetry_rows} / ${s.event_rows} / ${s.latency_rows}`
          : '--';
      }
      if (this.startBtn) this.startBtn.disabled = this.busy || recording || Boolean(errorText);
      if (this.stopBtn) this.stopBtn.disabled = this.busy || !recording;
      this.inputs.forEach(el => { if (el) el.disabled = recording; });
    }

    // ---------------------------------------------------------- start / stop

    async start() {
      const [student, scenario, notes] = this.inputs.map(el => (el ? el.value.trim() : ''));
      await this.control('/api/journal/start', { student, scenario, notes });
    }

    async stop() {
      await this.control('/api/journal/stop', null);
    }

    async control(url, body) {
      this.busy = true;
      this.renderStatus(null);
      this.showError('');
      try {
        const options = { method: 'POST' };
        if (body) {
          options.headers = { 'Content-Type': 'application/json' };
          options.body = JSON.stringify(body);
        }
        const res = await controlFetch(url, options);
        if (!res.ok) {
          this.showError(`Помилка журналу: ${await readError(res)}`);
        }
      } catch (e) {
        this.showError(`Помилка журналу: ${e.message}`);
      } finally {
        this.busy = false;
        await this.pollStatus();
        this.lastSessionsFetch = 0;
        if (this.viewActive) this.refreshView(true);
      }
    }

    async resetLatency() {
      try {
        const res = await controlFetch('/api/latency/reset', { method: 'POST' });
        if (!res.ok) {
          this.showError(`Не вдалося скинути статистику: ${await readError(res)}`);
          return;
        }
        this.showError('');
        this.refreshView(false);
      } catch (e) {
        this.showError(`Не вдалося скинути статистику: ${e.message}`);
      }
    }

    async deleteSession(sessionId, label) {
      if (!window.confirm(`Видалити запис ${label} разом з усіма файлами? Відновити його буде неможливо.`)) return;
      try {
        const res = await controlFetch(`/api/journal/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });
        if (!res.ok && res.status !== 404) {
          this.showError(`Не вдалося видалити запис: ${await readError(res)}`);
          return;
        }
        this.lastSessionsFetch = 0;
        this.showError('');
        this.refreshView(false);
      } catch (e) {
        this.showError(`Не вдалося видалити запис: ${e.message}`);
      }
    }

    // ------------------------------------------------------------------ view

    async refreshView(force) {
      if (!this.viewActive) return;
      const now = Date.now();
      const tasks = [this.loadLatency()];
      const recording = Boolean(this.status && this.status.recording);
      if (force || recording || now - this.lastSessionsFetch >= SESSIONS_POLL_MS) {
        this.lastSessionsFetch = now;
        tasks.push(this.loadSessions());
      }
      await Promise.all(tasks);
    }

    async loadSessions() {
      if (!this.sessionsBody) return;
      try {
        const res = await fetch('/api/journal/sessions', { cache: 'no-store' });
        if (!res.ok) throw new Error(await readError(res));
        const data = await res.json();
        this.renderSessions(Array.isArray(data.sessions) ? data.sessions : []);
      } catch (e) {
        emptyRow(this.sessionsBody, 8, `Не вдалося отримати список сесій: ${e.message}`);
      }
    }

    renderSessions(sessions) {
      if (!sessions.length) {
        emptyRow(this.sessionsBody, 8, 'Записаних сесій ще немає');
        return;
      }
      const rows = sessions.map(s => {
        const tr = document.createElement('tr');
        if (s.recording) tr.className = 'recording';
        const started = typeof s.started_utc === 'string' ? s.started_utc.replace('T', ' ').slice(0, 19) : s.session_id;
        tr.appendChild(cell(s.recording ? `● ${started}` : started));
        tr.appendChild(cell(s.student || '—'));
        tr.appendChild(cell(s.scenario || '—'));
        tr.appendChild(cell(s.recording ? 'запис' : fmtNum(s.duration_sec, 0), 'num'));
        tr.appendChild(cell(typeof s.telemetry_rows === 'number' ? String(s.telemetry_rows) : '--', 'num'));
        const scores = Array.isArray(s.touchdowns)
          ? s.touchdowns.map(t => `${fmtNum(t.landing_score, 1)}${t.rating ? ` (${t.rating})` : ''}`).join(', ')
          : '';
        tr.appendChild(cell(scores || (s.error ? s.error : '—')));

        const links = document.createElement('td');
        const base = `/api/journal/sessions/${encodeURIComponent(s.session_id)}`;
        const addLink = (href, text) => {
          const a = document.createElement('a');
          a.href = href;
          a.textContent = text;
          a.setAttribute('download', '');
          links.appendChild(a);
        };
        addLink(`${base}/archive`, 'ZIP');
        Object.keys(s.files || {}).forEach(name => addLink(`${base}/files/${encodeURIComponent(name)}`, name));
        tr.appendChild(links);

        const actions = document.createElement('td');
        if (!s.recording) {
          const del = document.createElement('button');
          del.type = 'button';
          del.className = 'btn-action danger btn-row';
          del.textContent = 'ВИДАЛИТИ';
          del.title = 'Видалити запис і всі його файли';
          del.addEventListener('click', () => this.deleteSession(s.session_id, started));
          actions.appendChild(del);
        }
        tr.appendChild(actions);
        return tr;
      });
      this.sessionsBody.replaceChildren(...rows);
    }

    async loadLatency() {
      if (!this.latencyBody) return;
      try {
        const res = await fetch('/api/latency', { cache: 'no-store' });
        if (!res.ok) throw new Error(await readError(res));
        this.renderLatency(await res.json());
      } catch (e) {
        emptyRow(this.latencyBody, 12, `Не вдалося отримати статистику затримки: ${e.message}`);
      }
    }

    renderLatency(data) {
      const ingest = data && data.ingest_ms;
      if (this.ingestEl) {
        this.ingestEl.textContent = ingest
          ? `${ingest.n} / ${fmtNum(ingest.mean, 2)} / ${fmtNum(ingest.p95, 2)} / ${fmtNum(ingest.max, 2)}`
          : 'немає даних';
      }
      const clients = (data && Array.isArray(data.clients)) ? data.clients : [];
      if (!clients.length) {
        emptyRow(this.latencyBody, 12, (this.status && this.status.recording)
          ? 'Жоден екран ще не надіслав заміри'
          : 'Заміри затримки ведуться лише під час запису: натисніть «Почати запис»');
        return;
      }
      const rows = clients.map(c => {
        const tr = document.createElement('tr');
        const e2e = c.e2e_ms || {};
        tr.appendChild(cell(c.device || c.client_id));
        tr.appendChild(cell(c.view || '--'));
        tr.appendChild(cell(e2e.n ? String(e2e.n) : '0', 'num'));
        tr.appendChild(cell(fmtNum(e2e.mean), 'num'));
        tr.appendChild(cell(fmtNum(e2e.p50), 'num'));
        tr.appendChild(cell(fmtNum(e2e.p95), 'num'));
        tr.appendChild(cell(fmtNum(e2e.max), 'num'));
        tr.appendChild(cell(fmtNum(c.server_ms && c.server_ms.mean), 'num'));
        tr.appendChild(cell(fmtNum(c.network_ms && c.network_ms.mean), 'num'));
        tr.appendChild(cell(fmtNum(c.render_ms && c.render_ms.mean), 'num'));
        tr.appendChild(cell(fmtNum(c.hz_fresh), 'num'));
        tr.appendChild(cell(fmtNum(c.sync_uncertainty_ms), 'num'));
        tr.title = c.user_agent || '';
        return tr;
      });
      this.latencyBody.replaceChildren(...rows);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    window.flightJournal = new FlightJournalManager();
  });
})();
