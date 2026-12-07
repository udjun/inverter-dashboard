"use strict";

const $ = (id) => document.getElementById(id);
const W = (w) => {
  if (w == null) return "—";
  if (Math.abs(w) >= 1000) return (w / 1000).toFixed(2).replace(".", ",") + " кВт";
  return Math.round(w) + " Вт";
};
let histHours = 24;

async function getJSON(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

/* ---------------- header ---------------- */
function renderHeader(d) {
  const now = new Date(d.server_time || Date.now());
  $("date").textContent = now.toLocaleDateString("uk-UA",
    { weekday: "long", day: "numeric", month: "long", year: "numeric" }) +
    ", " + now.toLocaleTimeString("uk-UA", { hour: "2-digit", minute: "2-digit" });
  $("source-badge").textContent = "джерело: " + d.source;
  $("source-badge").className = "badge " + (d.online ? "ok" : "bad");
  const tg = $("tg-badge");
  tg.textContent = "Telegram: " + (d.telegram_enabled ? "увімкнено" : "вимкнено");
  tg.className = "badge " + (d.telegram_enabled ? "ok" : "");
}

/* ---------------- light banner ---------------- */
function renderLight(d) {
  const st = $("light-state"), dot = $("light-dot");
  if (d.light.present === null) {
    st.textContent = "Немає даних"; st.className = "lb-state"; dot.className = "lb-dot";
  } else if (d.light.present) {
    st.textContent = "Світло є"; st.className = "lb-state on"; dot.className = "lb-dot on";
  } else {
    st.textContent = "Світла немає"; st.className = "lb-state off"; dot.className = "lb-dot off";
  }
  $("light-duration").textContent = d.light.duration ? "вже " + d.light.duration : "";
  $("lb-voltage").textContent = d.light.voltage != null ? `${Math.round(d.light.voltage)} В` : "—";
  const s = d.snapshot;
  $("lb-freq").textContent = s && s.grid_frequency != null ? `${s.grid_frequency.toFixed(2)} Гц` : "—";
}

/* ---------------- energy flow (animated) ---------------- */
function node(x, y, icon, label, valText, valColor, active) {
  const w = 146, h = 100, cx = x + w / 2;
  return `
    <rect class="fl-node-box ${active ? "active" : ""}" x="${x}" y="${y}" width="${w}" height="${h}" rx="16"/>
    <text class="fl-ic" x="${cx}" y="${y + 34}" text-anchor="middle">${icon}</text>
    <text class="fl-label" x="${cx}" y="${y + 62}" text-anchor="middle">${label}</text>
    <text class="fl-val" x="${cx}" y="${y + 88}" text-anchor="middle" fill="${valColor || "var(--text)"}">${valText}</text>`;
}

function renderFlow(d) {
  const s = d.snapshot;
  if (!s) { $("flow-wrap").innerHTML = '<p class="muted">Немає даних</p>'; return; }
  const pv = s.pv_power || 0, gp = s.grid_power || 0, bp = s.battery_power || 0, load = s.load_power || 0;
  const gen = s.gen_power || 0;
  const present = d.light.present;

  // Шляхи намальовано від вузла до інвертора; rev=true -> рух у зворотному
  // напрямку (інвертор -> вузол). Анімація — CSS (stroke-dashoffset), без SMIL.
  const legs = [
    { d: "M80,128 V200 H250",  active: pv > 20,                      color: "var(--yellow)", rev: false },
    { d: "M600,128 V200 H430", active: present && Math.abs(gp) > 10, color: "var(--accent)", rev: gp < 0 },
    { d: "M80,334 V240 H250",  active: Math.abs(bp) > 5,             color: bp > 0 ? "var(--orange)" : "var(--green)", rev: bp < 0 },
    { d: "M600,334 V240 H430", active: load > 10,                    color: "var(--teal)", rev: true },
    { d: "M340,128 V168",      active: gen > 10,                     color: "var(--purple)", rev: false },
  ];
  const lines = legs.map((l) => `<path class="fl-line ${l.active ? "active" : ""}" d="${l.d}"/>`).join("");
  const flows = legs.filter((l) => l.active)
    .map((l) => `<path class="flow-dash ${l.rev ? "rev" : ""}" style="color:${l.color}" d="${l.d}"/>`).join("");

  const gridVal = gp === 0 ? "—" : (gp > 0 ? "↓ " : "↑ ") + W(Math.abs(gp));
  const battVal = bp === 0 ? "спокій" : (bp > 0 ? "↑ " : "↓ ") + W(Math.abs(bp));
  const genVal = s.gen_power == null ? "—" : (gen > 10 ? W(gen) : "вимкнено");

  $("flow-wrap").innerHTML = `
  <svg viewBox="0 0 680 440" role="img">
    ${lines}
    ${flows}
    ${node(7, 28, "☀️", "Сонце", W(pv), "var(--yellow)", legs[0].active)}
    ${node(527, 28, "🏭", "Мережа", gridVal, present ? "var(--accent)" : "var(--muted)", legs[1].active)}
    ${node(7, 334, "🔋", "Батарея", battVal, bp > 0 ? "var(--orange)" : "var(--green)", legs[2].active)}
    ${node(527, 334, "🏠", "Будинок", W(load), "var(--teal)", legs[3].active)}
    ${node(267, 28, "⛽", "Генератор", genVal, "var(--purple)", legs[4].active)}

    <rect class="fl-inv-box" x="250" y="166" width="180" height="108" rx="16"/>
    <text x="340" y="205" text-anchor="middle" fill="var(--accent)" font-size="40">⚡</text>
    <text x="340" y="233" text-anchor="middle" fill="var(--text)" font-size="20" font-weight="700">ІНВЕРТОР</text>
    <text x="340" y="257" text-anchor="middle" fill="var(--muted)" font-size="18">${Math.round(s.battery_soc)}% батарея</text>
  </svg>`;
}

/* ---------------- battery ring ---------------- */
function renderBattery(d) {
  const s = d.snapshot; if (!s) return;
  const soc = Math.max(0, Math.min(100, s.battery_soc || 0));
  const reserve = d.battery_min_soc || 10;
  const R = 52, C = 2 * Math.PI * R, cx = 60, cy = 60;
  const color = soc <= 15 ? "var(--red)" : soc <= 30 ? "var(--yellow)" : "var(--green)";
  const dash = (C * soc / 100).toFixed(1);
  // маркер резерву
  const a = (reserve / 100) * 2 * Math.PI;
  const mx = cx + R * Math.cos(a), my = cy + R * Math.sin(a);
  $("bat-ring").innerHTML = `
    <circle cx="${cx}" cy="${cy}" r="${R}" fill="none" stroke="var(--border)" stroke-width="12"/>
    <circle cx="${cx}" cy="${cy}" r="${R}" fill="none" stroke="${color}" stroke-width="12"
      stroke-linecap="round" stroke-dasharray="${dash} ${(C - dash).toFixed(1)}"/>
    <circle cx="${mx.toFixed(1)}" cy="${my.toFixed(1)}" r="4" fill="var(--red)"/>`;
  $("bat-soc").textContent = Math.round(soc) + "%";
  $("bat-reserve").textContent = reserve;
  $("bat-kwh").textContent = s.battery_energy_kwh != null ? s.battery_energy_kwh + " кВт·год" : "—";
  $("bat-usable").textContent = d.usable_energy_kwh != null ? d.usable_energy_kwh + " кВт·год" : "—";
  const bp = s.battery_power || 0;
  $("bat-power").textContent = bp === 0 ? "спокій" : (bp > 0 ? "розряд " : "заряд ") + W(Math.abs(bp));
  $("bat-runtime").textContent = d.battery_runtime_h != null ? d.battery_runtime_h + " год" : "—";
}

/* ---------------- system status ---------------- */
function tile(name, valHtml, note, level) {
  return `<div class="st-tile">
    <div class="st-top"><span class="st-name">${name}</span><span class="st-dot ${level}"></span></div>
    <div class="st-val">${valHtml}</div><div class="st-note">${note}</div></div>`;
}
function lvlRange(v, lo, hi, warnPad) {
  if (v == null) return "off";
  if (v >= lo && v <= hi) return "ok";
  if (warnPad && v >= lo - warnPad && v <= hi + warnPad) return "warn";
  return "bad";
}
function renderStatus(d) {
  const s = d.snapshot; const el = $("status-tiles");
  if (!s) { el.innerHTML = '<p class="muted">Немає даних</p>'; return; }
  const rated = d.rated_power || 6000;
  const loadPct = Math.round((s.load_power || 0) / rated * 100);
  const loadLvl = loadPct < 80 ? "ok" : loadPct < 100 ? "warn" : "bad";
  const invLvl = lvlRange(s.inverter_temp, -10, 55, 15);
  const batTLvl = lvlRange(s.battery_temp, 0, 45, 10);
  const vLvl = d.light.present ? lvlRange(s.grid_voltage, 207, 253, 15) : "off";
  const fLvl = d.light.present ? lvlRange(s.grid_frequency, 49.5, 50.5, 0.5) : "off";
  const accLvl = lvlRange(s.battery_voltage, 44, 58, 3);

  const num = (v, dp = 0) => (v == null ? "—" : v.toFixed(dp));
  const tiles = [
    tile("Навантаження", `${loadPct}<span class="u">%</span>`, `з ${(rated / 1000).toFixed(0)} кВт інвертора`, loadLvl),
    tile("Інвертор", `${num(s.inverter_temp)}<span class="u">°C</span>`,
      invLvl === "ok" ? "температура в нормі" : "перевірте охолодження", invLvl),
    tile("Батарея", `${num(s.battery_temp)}<span class="u">°C</span>`,
      batTLvl === "ok" ? "температура в нормі" : "поза нормою", batTLvl),
    tile("Напруга мережі", `${num(s.grid_voltage)}<span class="u">В</span>`,
      d.light.present ? "норма 207–253 В" : "немає мережі", vLvl),
    tile("Частота", `${num(s.grid_frequency, 2)}<span class="u">Гц</span>`,
      d.light.present ? "норма 49.5–50.5" : "немає мережі", fLvl),
    tile("Акумулятор", `${num(s.battery_voltage, 1)}<span class="u">В</span>`,
      s.bms_voltage != null ? `BMS: ${s.bms_voltage.toFixed(1)} В` : "", accLvl),
    tile("Струм батареї",
      `${s.battery_current == null ? "—" : Math.abs(s.battery_current).toFixed(2)}<span class="u">А</span>`,
      s.battery_current == null ? "" : (s.battery_current > 0 ? "розряд" : s.battery_current < 0 ? "заряд" : "спокій"),
      s.battery_current == null ? "off" : "ok"),
    tile("Генератор",
      `${s.gen_power == null ? "—" : Math.round(s.gen_power)}<span class="u">Вт</span>`,
      s.gen_power != null && s.gen_power > 10
        ? ([s.gen_voltage ? `${s.gen_voltage.toFixed(0)} В` : null,
            s.gen_frequency ? `${s.gen_frequency.toFixed(1)} Гц` : null]
             .filter(Boolean).join(" · ") || "працює")
        : "вимкнено",
      s.gen_power != null && s.gen_power > 10 ? "ok" : "off"),
  ];
  el.innerHTML = tiles.join("");

  const levels = [loadLvl, invLvl, batTLvl, vLvl, fLvl, accLvl];
  const pill = $("status-overall");
  if (levels.includes("bad")) { pill.className = "pill bad"; pill.textContent = "⚠ Є відхилення"; }
  else if (levels.includes("warn")) { pill.className = "pill warn"; pill.textContent = "⚠ Увага"; }
  else { pill.className = "pill ok"; pill.textContent = "✓ Усе в нормі"; }
}

/* ---------------- daily energy ---------------- */
function renderDaily(d) {
  const s = d.snapshot; const el = $("daily-tiles");
  if (!s) { el.innerHTML = '<p class="muted">—</p>'; return; }
  const kwh = (v) => (v == null ? "—" : `${v.toFixed(1)}<span class="u">кВт·год</span>`);
  const t = (name, v, note) =>
    `<div class="st-tile"><div class="st-top"><span class="st-name">${name}</span></div>
     <div class="st-val">${kwh(v)}</div><div class="st-note">${note}</div></div>`;
  el.innerHTML = [
    t("Сонце", s.daily_pv_kwh, "вироблено"),
    t("Спожито", s.daily_consumption_kwh, "будинок"),
    t("Заряд", s.daily_charge_kwh, "у батарею"),
    t("Розряд", s.daily_discharge_kwh, "з батареї"),
    t("З мережі", s.daily_grid_import_kwh, "спожито"),
    t("У мережу", s.daily_grid_export_kwh, "віддано"),
  ].join("");
}

/* ---------------- battery detail (BMS) ---------------- */
function renderBms(d) {
  const s = d.snapshot; const el = $("bms-tiles");
  if (!el) return;
  if (!s) { el.innerHTML = '<p class="muted">Немає даних</p>'; return; }
  const t = (name, valHtml, note) =>
    `<div class="st-tile"><div class="st-top"><span class="st-name">${name}</span></div>
     <div class="st-val">${valHtml}</div><div class="st-note">${note || ""}</div></div>`;
  const num = (v, dp = 0, u = "") =>
    (v == null ? "—" : `${v.toFixed(dp)}${u ? `<span class="u">${u}</span>` : ""}`);
  el.innerHTML = [
    t("Цикли (оцінка)",
      s.equivalent_cycles == null ? "—" : `${s.equivalent_cycles.toFixed(1)}`,
      "сум. розряд ÷ ємність"),
    t("Всього заряджено", num(s.total_charge_kwh, 1, "кВт·год"), "за весь час"),
    t("Всього розряджено", num(s.total_discharge_kwh, 1, "кВт·год"), "за весь час"),
    t("Ємність банку", num(s.battery_rated_capacity_ah, 0, "А·год"), "номінальна"),
    t("Межа заряду", num(s.bms_charge_voltage, 1, "В"), "напруга BMS"),
    t("Дозволений струм заряду", num(s.bms_charge_current_limit, 0, "А"), "макс. зараз (BMS)"),
    t("Дозволений струм розряду", num(s.bms_discharge_current_limit, 0, "А"), "макс. зараз (BMS)"),
    t("Прошивка BMS", s.bms_firmware || "—", "версія"),
  ].join("");
}

/* ---------------- charger (EV) ---------------- */
function fmtDur(sec) {
  sec = Math.max(0, sec | 0);
  const h = (sec / 3600) | 0, m = ((sec % 3600) / 60) | 0;
  return h ? `${h} год ${m} хв` : `${m} хв`;
}
function renderCharger(d) {
  // --- верхня компактна картка авто (біля батареї) ---
  const carCard = $("car-card");
  if (carCard) {
    if (!d || !d.enabled) {
      carCard.hidden = true;
    } else {
      carCard.hidden = false;
      const cs = $("car-state");
      const setM = (id, v) => { const e = $(id); if (e) e.innerHTML = v; };
      if (d.online === false) {
        cs.className = "pill"; cs.textContent = "⚠ Недоступна";
        setM("car-power", "—"); setM("car-current", "—"); setM("car-voltage", "—");
      } else {
        if (d.status === "charging") { cs.className = "pill ok"; cs.textContent = "🟢🚗 Заряджається"; }
        else if (d.status === "locked") { cs.className = "pill bad"; cs.textContent = "⛔ Заблоковано"; }
        else { cs.className = "pill"; cs.textContent = "Вільно"; }
        setM("car-power", `${d.power_kw}<span class="u">кВт</span>`);
        setM("car-current", `${d.current_a}<span class="u">A</span>`);
        setM("car-voltage", `${d.voltage_v}<span class="u">В</span>`);
      }
    }
  }
  // --- нижня детальна картка ---
  const card = $("charger-card");
  if (!d || !d.enabled) { card.hidden = true; return; }
  card.hidden = false;
  const pill = $("charger-state"), note = $("charger-note"), el = $("charger-tiles");
  if (d.online === false) {
    pill.className = "pill"; pill.textContent = "⚠ Недоступна";
    note.textContent = d.locked_by_us
      ? "⛔ Остання дія: заблоковано (дім на акумуляторах)."
      : "Немає зв'язку зі станцією.";
    el.innerHTML = '<p class="muted">—</p>'; return;
  }
  if (d.status === "charging") { pill.className = "pill ok"; pill.textContent = "🟢🚗 Заряджається"; }
  else if (d.status === "locked") { pill.className = "pill bad"; pill.textContent = "⛔ Заблоковано"; }
  else { pill.className = "pill"; pill.textContent = "Вільно"; }
  note.textContent = d.locked_by_us
    ? "⛔ Заблоковано автоматикою: дім на акумуляторах."
    : (d.status === "locked" ? "Заблоковано вручну на станції." : "");
  const lvl = d.status === "charging" ? "ok" : (d.status === "locked" ? "warn" : "off");
  el.innerHTML = [
    tile("Струм", `${d.current_a}<span class="u">A</span>`, "", lvl),
    tile("Потужність", `${d.power_kw}<span class="u">кВт</span>`, "", lvl),
    tile("Напруга", `${d.voltage_v}<span class="u">В</span>`, "", "ok"),
    tile("Температура", `${d.temp_c}<span class="u">°C</span>`, "", "ok"),
    tile("Передано всього", `${d.total_kwh}<span class="u">кВт·г</span>`,
      d.elapsed_s > 0 ? ("сесія: " + fmtDur(d.elapsed_s)) : "", "ok"),
  ].join("");
}

function monthLabel(ym) {
  const [y, m] = ym.split("-").map(Number);
  if (!y || !m) return ym;
  const s = new Date(y, m - 1, 1).toLocaleDateString("uk-UA", { month: "long", year: "numeric" });
  return s.charAt(0).toUpperCase() + s.slice(1);
}
function renderCarMonthly(d) {
  const card = $("car-monthly-card");
  if (!card) return;
  if (!d || !d.enabled || !(d.months || []).length) { card.hidden = true; return; }
  card.hidden = false;
  const months = d.months;                 // найновіші зверху
  const el = $("car-monthly-tiles");
  el.innerHTML = months.map((m, i) => {
    const note = i === 0 ? "поточний місяць (триває)"
      : (i === months.length - 1 ? "з початку обліку" : "");
    const val = m.kwh.toFixed(1).replace(".", ",");
    return tile(monthLabel(m.month), `${val}<span class="u">кВт·г</span>`, note, "ok");
  }).join("");
  $("car-monthly-note").textContent =
    "Рахується з моменту ввімкнення обліку; поточний місяць ще не завершено.";
}

/* ---------------- schedule ---------------- */
function slotClass(st) {
  if (st === "yes") return "on"; if (st === "no") return "off";
  if (st === "first" || st === "second") return "half"; return "maybe";
}
function statusText(st) {
  return ({ yes: "світло є", no: "відключення", maybe: "можливо відключення",
    first: "немає перші 30 хв", second: "немає другі 30 хв",
    mfirst: "можливо перші 30 хв", msecond: "можливо другі 30 хв" })[st] || st;
}
function renderSchedule(d) {
  $("queue-label").textContent = d.queue ? "· черга " + d.queue : "";
  const m = [];
  if (d.dtek_updated) m.push("дані ДТЕК від " + d.dtek_updated);
  if (d.stale) m.push("⚠️ можливо застарілі");
  if (d.error) m.push("⚠️ " + d.error);
  $("schedule-meta").textContent = m.join(" · ");
  const wrap = $("schedule-days"); wrap.innerHTML = "";
  // Показуємо лише сьогодні — графік динамічний, завтрашній часто змінюється.
  (d.days || []).slice(0, 1).forEach((day) => {
    const bar = day.slots.map((x) =>
      `<div class="slot ${slotClass(x.status)}" title="${x.start}–${x.end}: ${statusText(x.status)}"></div>`).join("");
    const hours = Array.from({ length: 25 }, (_, h) => `<span>${String(h).padStart(2, "0")}</span>`).join("");
    const div = document.createElement("div"); div.className = "sched-day";
    div.innerHTML = `<div class="day-title">${day.label} <span class="muted small">(${day.date})</span></div>
      <div class="sched-bar">${bar}</div><div class="sched-hours">${hours}</div>`;
    wrap.appendChild(div);
  });
  if (!(d.days || []).length) wrap.innerHTML = '<div class="muted">Графік недоступний.</div>';
}

/* ---------------- history ---------------- */
function renderHistory(rows) {
  const cv = $("history-canvas");
  const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = 210;
  cv.width = w * dpr; cv.height = h * dpr;
  const ctx = cv.getContext("2d"); ctx.scale(dpr, dpr); ctx.clearRect(0, 0, w, h);
  if (!rows.length) { ctx.fillStyle = "#8a97a8"; ctx.font = "14px sans-serif";
    ctx.fillText("Дані накопичуються...", 10, 24); return; }
  const padL = 34, padB = 20, padT = 10, padR = 10, plotW = w - padL - padR, plotH = h - padT - padB;
  const t0 = new Date(rows[0].ts).getTime(), t1 = new Date(rows[rows.length - 1].ts).getTime();
  const span = Math.max(1, t1 - t0);
  const x = (ts) => padL + ((new Date(ts).getTime() - t0) / span) * plotW;
  const y = (v) => padT + (1 - v / 100) * plotH;
  ctx.fillStyle = "rgba(255,77,79,.22)";
  for (let i = 0; i < rows.length; i++) if (!rows[i].grid_present) {
    const xa = x(rows[i].ts), xb = i + 1 < rows.length ? x(rows[i + 1].ts) : xa + 2;
    ctx.fillRect(xa, padT, Math.max(1, xb - xa), plotH);
  }
  ctx.strokeStyle = "#2a3340"; ctx.fillStyle = "#8a97a8"; ctx.font = "11px sans-serif";
  [0, 25, 50, 75, 100].forEach((v) => { const yy = y(v);
    ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(w - padR, yy); ctx.stroke();
    ctx.fillText(v + "%", 6, yy + 3); });
  ctx.strokeStyle = "#3fb6ff"; ctx.lineWidth = 2; ctx.beginPath();
  rows.forEach((r, i) => { const xx = x(r.ts), yy = y(Math.max(0, Math.min(100, r.battery_soc || 0)));
    i ? ctx.lineTo(xx, yy) : ctx.moveTo(xx, yy); });
  ctx.stroke();
  const long = span > 36 * 3600 * 1000;
  const fmt = (t) => long ? new Date(t).toLocaleDateString("uk-UA", { day: "2-digit", month: "2-digit" })
    : new Date(t).toLocaleTimeString("uk-UA", { hour: "2-digit", minute: "2-digit" });
  ctx.fillStyle = "#8a97a8"; ctx.fillText(fmt(t0), padL, h - 6);
  ctx.fillText(fmt(t1), w - padR - 40, h - 6);
}
async function loadHistory() {
  try { renderHistory((await getJSON(`/api/history?hours=${histHours}`)).rows || []); }
  catch (e) { console.warn(e); }
}

/* ---------------- events (сповіщення) ---------------- */
function renderEvents(data) {
  const el = $("events-list");
  if (!el) return;
  const rows = (data && data.rows) || [];
  if (!rows.length) { el.innerHTML = '<p class="muted small">Подій ще немає</p>'; return; }
  el.innerHTML = rows.map((r) => {
    const dt = new Date(r.ts);
    const when = dt.toLocaleString("uk-UA",
      { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    const msg = (r.message || "").replace(/</g, "&lt;").replace(/\n/g, " · ");
    const mutedTag = r.muted ? ' <span class="ev-muted">🔕 беззвучно</span>' : "";
    return `<div class="ev-row"><span class="ev-when">${when}</span>` +
           `<span class="ev-msg">${msg}${mutedTag}</span></div>`;
  }).join("");
}
async function loadEvents() {
  try { renderEvents(await getJSON("/api/events?limit=50")); }
  catch (e) { console.warn(e); }
}

/* ---------------- refresh ---------------- */
async function refresh() {
  let ok = false;
  try {
    const d = await getJSON("/api/state");
    renderHeader(d); renderLight(d); renderFlow(d); renderBattery(d); renderStatus(d); renderDaily(d); renderBms(d);
    const s = d.snapshot;
    if (s) $("last-poll").textContent = "останнє опитування: " + new Date(s.ts).toLocaleTimeString("uk-UA");
    ok = true;
  } catch (e) { console.warn(e); }
  try { renderSchedule(await getJSON("/api/schedule")); } catch (e) { console.warn(e); }
  try { renderCharger(await getJSON("/api/charger")); } catch (e) { console.warn(e); }
  try { renderCarMonthly(await getJSON("/api/charger-monthly")); } catch (e) { console.warn(e); }
  loadHistory();
  loadEvents();
  return ok;
}

$("hist-seg").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  [...$("hist-seg").children].forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); histHours = +b.dataset.h; loadHistory();
});

// Оновлення раз на 60 с; якщо запит даних не вдався (напр. перезапуск сервера) —
// повторна спроба вже за 5 с, щоб дашборд швидко відновлювався.
(async function loop() {
  const ok = await refresh();
  setTimeout(loop, ok ? 60000 : 5000);
})();
