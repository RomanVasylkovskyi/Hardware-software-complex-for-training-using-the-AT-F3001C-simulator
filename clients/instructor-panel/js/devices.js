/**
 * "ПРИСТРОЇ" tab of the instructor panel: the PCs connected to /ws/telemetry, one row each with
 * its nickname and the screens (tabs) it has open. Polls the gateway only while the tab is open.
 */
(function () {
  'use strict';

  const POLL_MS = 2000;
  const VIEW_NAMES = {
    all: 'Панель (головна)',
    pfd: 'PFD',
    nd: 'ND карта',
    standby: 'Дублюючі прилади',
    engine: 'Двигун',
    copilot: 'Copilot',
    journal: 'Панель (журнал)',
    settings: 'Панель (налаштування)',
    devices: 'Панель (пристрої)',
    student: 'Сторінка студента',
    charts: 'Графіки',
  };

  /** Instrument tabs of the student page report "student-<view>". */
  function viewName(view) {
    if (view && view.startsWith('student-')) {
      const inner = view.slice(8);
      return `Студент · ${inner === 'all' ? 'Головна' : VIEW_NAMES[inner] || inner}`;
    }
    return VIEW_NAMES[view] || view || 'підключається…';
  }

  function fmtAge(sec) {
    if (typeof sec !== 'number' || !Number.isFinite(sec)) return '--';
    if (sec < 60) return `${Math.floor(sec)} с`;
    const m = Math.floor(sec / 60);
    if (m < 60) return `${m} хв`;
    return `${Math.floor(m / 60)} год ${m % 60} хв`;
  }

  /** "Chrome · Android" from a user-agent string; the full string goes to the tooltip. */
  function shortAgent(ua) {
    if (!ua) return '--';
    const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome'
      : /Safari\//.test(ua) ? 'Safari' : 'Браузер';
    const os = /Android/.test(ua) ? 'Android' : /iPhone|iPad/.test(ua) ? 'iOS' : /Windows/.test(ua) ? 'Windows'
      : /Mac OS/.test(ua) ? 'macOS' : /Linux/.test(ua) ? 'Linux' : '';
    return os ? `${browser} · ${os}` : browser;
  }

  const TABLET_VIEWS = new Set(['pfd', 'nd', 'standby', 'engine', 'copilot']);
  const STUDENT_VIEWS = new Set(['student', 'charts']);

  /**
   * What a screen is: the instructor panel (login, or this panel's own browser), a student page
   * or an instrument screen. Screens of one PC with different roles get separate rows, so the
   * instructor's own tabs never hide a student tab opened in the same browser.
   */
  function screenRole(c, ownMachine) {
    if (STUDENT_VIEWS.has(c.view) || (c.view || '').startsWith('student-')) return 'student';
    if (c.instructor || (ownMachine && c.machine_id === ownMachine)) return 'instructor';
    if (TABLET_VIEWS.has(c.view)) return 'tablet';
    return 'unknown';
  }

  const machineKey = (c) => (c.machine_id ? `m:${c.machine_id}` : `ip:${c.ip}`);

  const ROLE_TEXT = { instructor: 'Викладач', student: 'Студент', tablet: 'Екран приладів', unknown: '—' };
  const ROLE_ORDER = { instructor: 0, student: 1, tablet: 2, unknown: 3 };

  function cell(text, cls) {
    const td = document.createElement('td');
    td.textContent = text;
    if (cls) td.className = cls;
    return td;
  }

  class DevicesPanel {
    constructor() {
      this.body = document.getElementById('devices-body');
      this.countEl = document.getElementById('devices-count');
      this.screensEl = document.getElementById('devices-screens');
      this.errorEl = document.getElementById('devices-error');
      this.timer = null;
    }

    onViewActivated() {
      this.refresh();
      if (!this.timer) this.timer = setInterval(() => this.refresh(), POLL_MS);
    }

    onViewDeactivated() {
      if (this.timer) clearInterval(this.timer);
      this.timer = null;
    }

    showError(message) {
      if (!this.errorEl) return;
      this.errorEl.textContent = message || '';
      this.errorEl.classList.toggle('hidden', !message);
    }

    async refresh() {
      if (!this.body) return;
      let res;
      try {
        res = await fetch('/api/clients', { cache: 'no-store' });
      } catch (e) {
        this.showError(`Шлюз недоступний: ${e.message}`);
        return;
      }
      if (res.status === 401) {
        // The login expired: same handling as the control buttons.
        const back = window.location.pathname + window.location.search + window.location.hash;
        window.location.assign(`/login.html?next=${encodeURIComponent(back)}`);
        return;
      }
      if (!res.ok) {
        this.showError(`Не вдалося отримати список пристроїв (HTTP ${res.status})`);
        return;
      }
      try {
        const data = await res.json();
        this.showError('');
        this.render(Array.isArray(data.clients) ? data.clients : []);
      } catch (e) {
        this.showError(`Некоректна відповідь шлюзу: ${e.message}`);
      }
    }

    /**
     * One row per PC and role: screens are grouped by the browser id they report (all tabs of one
     * browser share it, or the IP for a screen that has not reported one yet) and by screenRole().
     */
    groupByMachine(clients) {
      // This panel's own browser: the instructor always sees which row is their PC.
      const ownMachine = window.latencyProbe ? window.latencyProbe.machineId : '';
      const groups = new Map();
      for (const c of clients) {
        const role = screenRole(c, ownMachine);
        const key = `${machineKey(c)}|${role}`;
        if (!groups.has(key)) groups.set(key, { role, screens: [] });
        groups.get(key).screens.push(c);
      }
      return Array.from(groups.values(), ({ role, screens }) => {
        // Every tab of a browser shares the nickname; take the newest one that has it.
        const named = screens.filter((c) => c.nickname).sort((a, b) => a.connected_sec - b.connected_sec);
        const views = new Map();
        for (const c of screens) {
          const name = viewName(c.view);
          views.set(name, (views.get(name) || 0) + 1);
        }
        return {
          role,
          self: role === 'instructor' && Boolean(ownMachine) && screens.some((c) => c.machine_id === ownMachine),
          nickname: named.length ? named[0].nickname : '',
          ips: Array.from(new Set(screens.map((c) => c.ip).filter(Boolean))),
          userAgent: screens[0].user_agent || '',
          views: Array.from(views, ([name, n]) => (n > 1 ? `${name} ×${n}` : name)),
          screens: screens.length,
          connectedSec: Math.max(...screens.map((c) => c.connected_sec || 0)),
          idleSec: Math.min(...screens.map((c) => (typeof c.idle_sec === 'number' ? c.idle_sec : Infinity))),
        };
      }).sort((a, b) => ROLE_ORDER[a.role] - ROLE_ORDER[b.role] || b.self - a.self
        || (a.nickname === '') - (b.nickname === '')
        || a.nickname.localeCompare(b.nickname, 'uk') || a.ips.join().localeCompare(b.ips.join()));
    }

    render(clients) {
      const machines = this.groupByMachine(clients);
      // A PC with the panel and a student tab open is two rows but one PC.
      if (this.countEl) this.countEl.textContent = String(new Set(clients.map(machineKey)).size);
      if (this.screensEl) this.screensEl.textContent = String(clients.length);
      if (!machines.length) {
        const tr = document.createElement('tr');
        const td = cell('Жоден пристрій не підключений', 'empty');
        td.colSpan = 7;
        tr.appendChild(td);
        this.body.replaceChildren(tr);
        return;
      }
      const rows = machines.map((m) => {
        const tr = document.createElement('tr');
        tr.className = `devices-row devices-${m.role}${m.self ? ' devices-self' : ''}`;
        const role = cell('');
        const badge = document.createElement('span');
        badge.className = `devices-role devices-role-${m.role}`;
        badge.textContent = m.self ? `${ROLE_TEXT[m.role]} · ви` : ROLE_TEXT[m.role];
        role.appendChild(badge);
        tr.appendChild(role);
        tr.appendChild(m.nickname ? cell(m.nickname) : cell('без нікнейму', 'devices-unnamed'));
        tr.appendChild(cell(m.ips.join(', ') || '--'));
        const agent = cell(shortAgent(m.userAgent));
        agent.title = m.userAgent;
        tr.appendChild(agent);
        const views = cell(`${m.screens}: ${m.views.join(', ')}`);
        views.title = m.views.join('\n');
        tr.appendChild(views);
        tr.appendChild(cell(fmtAge(m.connectedSec), 'num'));
        tr.appendChild(cell(Number.isFinite(m.idleSec) ? `${fmtAge(m.idleSec)} тому` : '--', 'num'));
        return tr;
      });
      this.body.replaceChildren(...rows);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    window.devicesPanel = new DevicesPanel();
  });
})();
