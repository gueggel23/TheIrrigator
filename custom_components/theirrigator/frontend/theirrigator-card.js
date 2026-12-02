/* TheIrrigator Lovelace card: status, programs and zones of one controller. */
const DOMAIN = "theirrigator";

const T = {
  de: {
    idle: "Bereit", watering: "Bewässert", paused: "Pausiert", rain_delay: "Regenverzögerung",
    blocked: "Gesperrt", disabled: "Deaktiviert", stop: "Alles stoppen", pause: "30 min Pause",
    resume: "Fortsetzen", programs: "Programme", zones: "Zonen", next: "nächster Lauf",
    run: "Start", open: "läuft", queued: "wartet", closed: "", level: "Wasserlevel",
    deficit: "Defizit", flowAlarm: "Durchflussalarm", none: "kein Termin", eto: "ETo gestern",
    notFound: "Keine TheIrrigator-Steuerung gefunden. Bitte `entity` auf den Status-Sensor setzen.",
    src_cistern: "Zisterne", src_mains: "Netzwasser", src_empty: "Zisterne leer", src_none: "",
    cost: "Wasserkosten", winter: "Winterbetrieb", until: "bis", pausedLeft: "pausiert, noch",
    start: "Starten", stopZone: "Stoppen", cancel: "Aus Warteschlange nehmen",
  },
  en: {
    idle: "Idle", watering: "Watering", paused: "Paused", rain_delay: "Rain delay",
    blocked: "Restricted", disabled: "Disabled", stop: "Stop all", pause: "Pause 30 min",
    resume: "Resume", programs: "Programs", zones: "Zones", next: "next run",
    run: "Run", open: "running", queued: "queued", closed: "", level: "Water level",
    deficit: "Deficit", flowAlarm: "Flow alarm", none: "nothing planned", eto: "ETo yesterday",
    notFound: "No TheIrrigator controller found. Set `entity` to its status sensor.",
    src_cistern: "Cistern", src_mains: "Mains", src_empty: "Cistern empty", src_none: "",
    cost: "Water cost", winter: "Winter mode", until: "until", pausedLeft: "paused,",
    start: "Start", stopZone: "Stop", cancel: "Remove from queue",
  },
};

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

const mmss = (sec) => {
  const s = Math.max(0, Math.round(sec));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};

class TheIrrigatorCard extends HTMLElement {
  setConfig(config) {
    this._config = config || {};
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      this.shadowRoot.addEventListener("click", (ev) => this._click(ev));
    }
  }

  static getStubConfig(hass) {
    const status = Object.values(hass.entities || {}).find(
      (e) => e.platform === DOMAIN && e.translation_key === "status",
    );
    return { entity: status ? status.entity_id : "" };
  }

  getCardSize() {
    return 3 + (this._zones ? this._zones.length : 0);
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  connectedCallback() {
    // HA only pushes a new state when something changes, so the remaining
    // time is counted down here from the absolute end time.
    if (!this._timer) this._timer = setInterval(() => this._tick(), 1000);
    this._tick();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    this._timer = undefined;
  }

  _tick() {
    if (!this.shadowRoot) return;
    const now = Date.now();
    for (const el of this.shadowRoot.querySelectorAll("[data-ends]")) {
      el.textContent = `${this._t("open")} ${mmss((Number(el.dataset.ends) - now) / 1000)}`;
    }
  }

  _t(key) {
    const lang = (this._hass && this._hass.language || "en").startsWith("de") ? "de" : "en";
    return T[lang][key] ?? key;
  }

  _collect() {
    const hass = this._hass;
    const all = Object.values(hass.entities || {}).filter((e) => e.platform === DOMAIN);
    let statusId = this._config.entity;
    if (!statusId) {
      const s = all.find((e) => e.translation_key === "status");
      statusId = s && s.entity_id;
    }
    const statusEntry = hass.entities[statusId];
    if (!statusEntry) return null;
    const mine = all.filter((e) => e.device_id === statusEntry.device_id);
    const by = (tk) => mine.filter((e) => e.translation_key === tk).map((e) => e.entity_id);
    const valves = mine.filter((e) => e.entity_id.startsWith("valve.")).map((e) => e.entity_id);
    const deficits = {};
    for (const id of by("deficit")) {
      const st = hass.states[id];
      if (st) deficits[st.attributes.zone_id] = st;
    }
    return {
      status: statusId,
      device: hass.devices && hass.devices[statusEntry.device_id],
      level: by("water_level")[0],
      eto: by("eto")[0],
      restricted: by("restricted")[0],
      flowAlarm: by("flow_alarm")[0],
      runButtons: by("run_program"),
      nextRuns: by("next_run"),
      stop: by("stop_all")[0],
      source: by("source")[0],
      cost: by("water_cost")[0],
      winter: by("winter")[0],
      valves,
      deficits,
    };
  }

  _render() {
    if (!this.shadowRoot || !this._hass) return;
    const hass = this._hass;
    const c = this._collect();
    if (!c) {
      this.shadowRoot.innerHTML = `<ha-card><div class="pad">${esc(this._t("notFound"))}</div></ha-card>`;
      return;
    }
    const st = (id) => (id ? hass.states[id] : undefined);
    const status = st(c.status);
    const state = status ? status.state : "unknown";
    const title = this._config.title || (c.device && (c.device.name_by_user || c.device.name)) || "TheIrrigator";
    const restricted = st(c.restricted);
    const flowAlarm = st(c.flowAlarm);
    const level = st(c.level);
    const eto = st(c.eto);
    const now = Date.now();

    const programs = c.runButtons.map((btn, i) => {
      const next = st(c.nextRuns[i]);
      const when = next && next.state && !["unknown", "unavailable"].includes(next.state)
        ? new Date(next.state).toLocaleString(hass.language, { weekday: "short", hour: "2-digit", minute: "2-digit" })
        : this._t("none");
      return `<div class="row"><span class="name">${esc(this._programName(btn))}</span>
        <span class="muted">${esc(this._t("next"))}: ${esc(when)}</span>
        <button data-action="press" data-entity="${esc(btn)}">${esc(this._t("run"))}</button></div>`;
    }).join("");

    this._zones = c.valves;
    const zones = c.valves.map((id) => {
      const v = st(id);
      if (!v) return "";
      const a = v.attributes;
      const open = v.state === "open";
      const queued = !open && a.queued;
      let info = "";
      // Prefer the absolute end time; fall back to the snapshot for older backends.
      const ends = open && a.ends_at ? Date.parse(a.ends_at) : NaN;
      if (open) info = `${this._t("open")} ${mmss(Number.isNaN(ends) ? a.remaining : (ends - now) / 1000)}`;
      else if (a.paused_remaining > 0) info = `${this._t("pausedLeft")} ${mmss(a.paused_remaining)}`;
      else if (queued) info = `${this._t("queued")} ${new Date(a.queued).toLocaleTimeString(hass.language, { hour: "2-digit", minute: "2-digit" })}`;
      const d = c.deficits[a.zone_id];
      const cap = d ? d.attributes.capacity : 0;
      const pct = d && cap ? Math.min(100, (Number(d.state) / cap) * 100) : 0;
      const trig = d && cap ? Math.min(100, (d.attributes.trigger_at / cap) * 100) : 0;
      const bar = d ? `<div class="bar" title="${esc(this._t("deficit"))} ${esc(d.state)} mm">
          <div class="fill ${d.attributes.needs_water ? "dry" : ""}" style="width:${pct}%"></div>
          <div class="mark" style="left:${trig}%"></div></div>` : "";
      return `<div class="zone ${open ? "on" : ""}">
        <button class="dot" data-action="${open || queued ? "close" : "open"}" data-entity="${esc(id)}"
          title="${esc(this._t(open ? "stopZone" : queued ? "cancel" : "start"))}">${open ? "■" : queued ? "✕" : "▶"}</button>
        <span class="name">${esc(a.friendly_name?.replace(title, "").trim() || id)}</span>
        <span class="muted"${Number.isNaN(ends) ? "" : ` data-ends="${ends}"`}>${esc(info)}</span>${bar}</div>`;
    }).join("");

    const reasons = restricted && restricted.state === "on" ? restricted.attributes.reasons || [] : [];
    const alarms = flowAlarm && flowAlarm.state === "on" ? flowAlarm.attributes.alarms || [] : [];
    const paused = state === "paused";
    const pausedUntil = paused && status.attributes.paused_until ? new Date(status.attributes.paused_until) : null;
    const chip = pausedUntil && !Number.isNaN(pausedUntil.getTime())
      ? `${this._t("paused")} ${this._t("until")} ${pausedUntil.toLocaleTimeString(hass.language, { hour: "2-digit", minute: "2-digit" })}`
      : this._t(state);

    this.shadowRoot.innerHTML = `
      <style>
        ha-card { padding: 12px 16px; }
        .head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
        .title { font-size: 1.2em; font-weight: 600; }
        .chip { padding: 2px 10px; border-radius: 12px; background: var(--secondary-background-color); font-size: .9em; }
        .chip.watering { background: var(--info-color, #039be5); color: #fff; }
        .chip.blocked, .chip.rain_delay, .chip.paused { background: var(--warning-color, #ffa600); color: #fff; }
        .chip.disabled { opacity: .6; }
        .warn { margin: 8px 0; padding: 6px 10px; border-radius: 8px; background: rgba(255,166,0,.15); }
        .err { background: rgba(219,68,55,.15); }
        .meta, .actions { display: flex; gap: 12px; flex-wrap: wrap; margin: 8px 0; color: var(--secondary-text-color); }
        h4 { margin: 12px 0 4px; }
        .row, .zone { display: grid; grid-template-columns: 1fr auto auto; gap: 8px; align-items: center; padding: 4px 0; }
        .zone { grid-template-columns: auto 1fr auto 80px; }
        .zone.on .name { font-weight: 600; color: var(--info-color, #039be5); }
        .muted { color: var(--secondary-text-color); font-size: .9em; }
        button { cursor: pointer; border: 1px solid var(--divider-color); background: none; color: var(--primary-text-color); border-radius: 6px; padding: 3px 10px; }
        button.dot { width: 28px; padding: 3px 0; }
        .bar { position: relative; height: 6px; border-radius: 3px; background: var(--secondary-background-color); }
        .fill { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 3px; background: var(--success-color, #43a047); }
        .fill.dry { background: var(--warning-color, #ffa600); }
        .mark { position: absolute; top: -2px; bottom: -2px; width: 2px; background: var(--secondary-text-color); }
        .pad { padding: 8px; }
      </style>
      <ha-card>
        <div class="head"><span class="title">${esc(title)}</span>
          <span class="chip ${esc(state)}">${esc(chip)}</span></div>
        ${reasons.map((r) => `<div class="warn">${esc(r)}</div>`).join("")}
        ${alarms.map((a) => `<div class="warn err">${esc(this._t("flowAlarm"))}: ${esc(a.kind)} ${esc((a.names || []).join(", "))} (${esc(a.measured)} L/min)</div>`).join("")}
        <div class="meta">
          ${level ? `<span>${esc(this._t("level"))}: ${esc(level.state)} %</span>` : ""}
          ${st(c.source) ? `<span>${esc(this._t("src_" + st(c.source).state))}${st(c.source).attributes.cistern_level != null ? ` (${esc(st(c.source).attributes.cistern_level)})` : ""}</span>` : ""}
          ${st(c.cost) && Number(st(c.cost).state) > 0 ? `<span>${esc(this._t("cost"))}: ${esc(Number(st(c.cost).state).toFixed(2))} ${esc(st(c.cost).attributes.unit_of_measurement || "")}</span>` : ""}
          ${st(c.winter) && st(c.winter).attributes.winter_now ? `<span>❄ ${esc(this._t("winter"))}</span>` : ""}
          ${eto && eto.state !== "unknown" ? `<span>${esc(this._t("eto"))}: ${esc(Number(eto.state).toFixed(1))} mm</span>` : ""}
        </div>
        <div class="actions">
          ${c.stop ? `<button data-action="press" data-entity="${esc(c.stop)}">${esc(this._t("stop"))}</button>` : ""}
          <button data-action="${paused ? "resume" : "pause"}">${esc(this._t(paused ? "resume" : "pause"))}</button>
        </div>
        ${programs ? `<h4>${esc(this._t("programs"))}</h4>${programs}` : ""}
        <h4>${esc(this._t("zones"))}</h4>${zones}
      </ha-card>`;
  }

  _programName(buttonId) {
    const sw = this._hass.states[buttonId];
    const name = sw ? sw.attributes.friendly_name || "" : buttonId;
    return name.replace(/\b(starten|Run)\b/g, "").replace(this._collect()?.device?.name || "", "").trim();
  }

  _click(ev) {
    const el = ev.composedPath().find((n) => n.dataset && n.dataset.action);
    if (!el) return;
    const { action, entity } = el.dataset;
    const h = this._hass;
    if (action === "press") h.callService("button", "press", { entity_id: entity });
    else if (action === "open") h.callService("valve", "open_valve", { entity_id: entity });
    else if (action === "close") h.callService("valve", "close_valve", { entity_id: entity });
    else if (action === "pause") h.callService(DOMAIN, "pause", { minutes: 30 });
    else if (action === "resume") h.callService(DOMAIN, "resume", {});
  }
}

if (!customElements.get("theirrigator-card")) {
  customElements.define("theirrigator-card", TheIrrigatorCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "theirrigator-card",
    name: "TheIrrigator",
    description: "Status, Programme und Zonen der Bewässerung",
  });
}
