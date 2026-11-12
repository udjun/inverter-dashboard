"use strict";

const $ = (id) => document.getElementById(id);
const W = (w) => (w == null ? "—" : `${Math.round(w)} Вт`);

async function getJSON(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

function renderState(d) {
  // бейджі
  $("source-badge").textContent = "джерело: " + d.source;
  const tg = $("tg-badge");
  tg.textContent = "Telegram: " + (d.telegram_enabled ? "увімкнено" : "вимкнено");
  tg.className = "badge " + (d.telegram_enabled ? "ok" : "");
  const src = $("source-badge");
  src.className = "badge " + (d.online ? "ok" : "bad");

  const card = $("light-card");
  const st = $("light-state");
  if (d.light.present === null) {
    st.textContent = "немає даних"; st.className = "light-state";
  } else if (d.light.present) {
    st.textContent = "СВІТЛО Є"; st.className = "light-state on";
  } else {
    st.textContent = "СВІТЛА НЕМАЄ"; st.className = "light-state off";
  }
  $("light-duration").textContent = d.light.duration ? "вже " + d.light.duration : "";
  $("voltage").textContent = d.light.voltage != null ? `${Math.round(d.light.voltage)} В` : "—";

  const s = d.snapshot;
  if (!s) return;
  $("load").textContent = W(s.load_power);

  // батарея
  const soc = Math.max(0, Math.min(100, s.battery_soc || 0));
  $("battery-fill").style.width = soc + "%";
  $("battery-fill").style.background = soc <= 15
    ? "linear-gradient(90deg,#a11,#ff4d4f)"
    : soc <= 30 ? "linear-gradient(90deg,#b8860b,#f5c542)"
    : "linear-gradient(90deg,#2e9e4a,#35c759)";
  $("battery-soc").textContent = Math.round(soc) + "%";
  $("battery-kwh").textContent = s.battery_energy_kwh != null ? s.battery_energy_kwh + " кВт·год" : "—";
  const bp = s.battery_power || 0;
  $("battery-power").textContent = bp === 0 ? "спокій" : (bp > 0 ? "розряд " : "заряд ") + W(Math.abs(bp));
  $("battery-runtime").textContent = d.battery_runtime_h != null ? d.battery_runtime_h + " год" : "—";

  // потоки
  $("flow-pv").textContent = W(s.pv_power);
  $("flow-load").textContent = W(s.load_power);
  const g = $("flow-grid"), gp = s.grid_power || 0;
  g.textContent = gp === 0 ? "—" : (gp > 0 ? "↓ " : "↑ ") + W(Math.abs(gp));
  g.className = "pw " + (gp > 0 ? "import" : gp < 0 ? "export" : "");
  const b = $("flow-batt");
  b.textContent = bp === 0 ? "—" : (bp > 0 ? "↑ " : "↓ ") + W(Math.abs(bp));
  b.className = "pw " + (bp > 0 ? "discharge" : bp < 0 ? "charge" : "");

  document.querySelector(".flow-node.sun").classList.toggle("active", (s.pv_power || 0) > 20);
  document.querySelector(".flow-node.grid").classList.toggle("active", gp !== 0 && d.light.present);
  document.querySelector(".flow-node.batt").classList.toggle("active", bp !== 0);

  $("last-poll").textContent = "останнє опитування: " + new Date(s.ts).toLocaleTimeString("uk-UA");
}

function slotClass(st) {
  if (st === "yes") return "on";
  if (st === "no") return "off";
  if (st === "first" || st === "second") return "half";
  return "maybe";
}

function renderSchedule(d) {
  $("queue-label").textContent = d.queue ? "· черга " + d.queue : "";
  const meta = $("schedule-meta");
  let m = [];
  if (d.dtek_updated) m.push("дані ДТЕК від " + d.dtek_updated);
  if (d.stale) m.push("⚠️ можливо застарілі");
  if (d.error) m.push("⚠️ " + d.error);
  meta.textContent = m.join(" · ");

  const wrap = $("schedule-days");
  wrap.innerHTML = "";
  (d.days || []).forEach((day) => {
    const div = document.createElement("div");
    div.className = "sched-day";
    const bar = day.slots.map((s) =>
      `<div class="slot ${slotClass(s.status)}" title="${s.start}–${s.end}: ${statusText(s.status)}"></div>`
    ).join("");
    const hours = [0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) =>
      `<span>${String(h).padStart(2, "0")}</span>`).join("");
    div.innerHTML = `<div class="day-title">${day.label} <span class="muted small">(${day.date})</span></div>
      <div class="sched-bar">${bar}</div><div class="sched-hours">${hours}</div>`;
    wrap.appendChild(div);
  });
  if (!(d.days || []).length) wrap.innerHTML = '<div class="muted">Графік недоступний.</div>';
}

function statusText(st) {
  return ({ yes: "світло є", no: "відключення", maybe: "можливо відключення",
    first: "немає перші 30 хв", second: "немає другі 30 хв",
    mfirst: "можливо перші 30 хв", msecond: "можливо другі 30 хв" })[st] || st;
}

function renderHistory(rows) {
  const cv = $("history-canvas");
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth, h = 200;
  cv.width = w * dpr; cv.height = h * dpr;
  const ctx = cv.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  if (!rows.length) {
    ctx.fillStyle = "#8b97a7"; ctx.font = "14px sans-serif";
    ctx.fillText("Дані накопичуються...", 10, 24); return;
  }
  const padL = 34, padB = 20, padT = 10, padR = 10;
  const plotW = w - padL - padR, plotH = h - padT - padB;
  const t0 = new Date(rows[0].ts).getTime();
  const t1 = new Date(rows[rows.length - 1].ts).getTime();
  const span = Math.max(1, t1 - t0);
  const x = (ts) => padL + ((new Date(ts).getTime() - t0) / span) * plotW;
  const y = (v) => padT + (1 - v / 100) * plotH;

  // смуги відключень
  ctx.fillStyle = "rgba(255,77,79,.22)";
  for (let i = 0; i < rows.length; i++) {
    if (!rows[i].grid_present) {
      const xa = x(rows[i].ts);
      const xb = i + 1 < rows.length ? x(rows[i + 1].ts) : xa + 2;
      ctx.fillRect(xa, padT, Math.max(1, xb - xa), plotH);
    }
  }
  // сітка
  ctx.strokeStyle = "#2a3240"; ctx.fillStyle = "#8b97a7"; ctx.font = "11px sans-serif";
  [0, 25, 50, 75, 100].forEach((v) => {
    const yy = y(v);
    ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(w - padR, yy); ctx.stroke();
    ctx.fillText(v + "%", 6, yy + 3);
  });
  // лінія SOC
  ctx.strokeStyle = "#3fb6ff"; ctx.lineWidth = 2; ctx.beginPath();
  rows.forEach((r, i) => {
    const xx = x(r.ts), yy = y(Math.max(0, Math.min(100, r.battery_soc || 0)));
    i ? ctx.lineTo(xx, yy) : ctx.moveTo(xx, yy);
  });
  ctx.stroke();
  // підписи часу
  ctx.fillStyle = "#8b97a7";
  ctx.fillText(new Date(t0).toLocaleTimeString("uk-UA", { hour: "2-digit", minute: "2-digit" }), padL, h - 6);
  ctx.fillText(new Date(t1).toLocaleTimeString("uk-UA", { hour: "2-digit", minute: "2-digit" }), w - padR - 34, h - 6);
}

async function refresh() {
  try { renderState(await getJSON("/api/state")); } catch (e) { console.warn(e); }
  try { renderSchedule(await getJSON("/api/schedule")); } catch (e) { console.warn(e); }
  try { renderHistory((await getJSON("/api/history?hours=24")).rows || []); } catch (e) { console.warn(e); }
}

$("test-btn").addEventListener("click", async () => {
  const btn = $("test-btn"), res = $("test-result");
  btn.disabled = true; res.textContent = "Надсилаю...";
  try {
    const d = await getJSON("/api/test-notification", { method: "POST" });
    res.textContent = d.message || (d.ok ? "Надіслано ✅" : "Помилка");
  } catch (e) { res.textContent = "Помилка: " + e.message; }
  finally { btn.disabled = false; }
});

refresh();
setInterval(refresh, 60000);
