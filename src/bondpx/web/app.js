"use strict";
const $ = (id) => document.getElementById(id);
let sample;

const fmt = (v, d = 4) => Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
const pct = (v) => fmt(v * 100, 4) + "%";

function el(tag, attrs = {}, text) {
  const ns = ["svg", "path", "rect", "text", "line"].includes(tag) ? "http://www.w3.org/2000/svg" : null;
  const n = ns ? document.createElementNS(ns, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (text !== undefined) n.textContent = text;
  return n;
}

function cards(target, items) {
  $(target).replaceChildren(...items.map(([k, v]) => {
    const c = el("div", { class: "card" });
    c.append(el("small", {}, k), el("b", {}, v));
    return c;
  }));
}

function table(target, head, rows) {
  const tr = (cells, tag) => {
    const r = el("tr");
    r.append(...cells.map((c) => el(tag, {}, c)));
    return r;
  };
  $(target).replaceChildren(tr(head, "th"), ...rows.map((r) => tr(r, "td")));
}

function lineChart(id, pts) {
  const svg = $(id);
  svg.replaceChildren();
  if (pts.length < 2) return;
  const xs = pts.map((p) => p.yield), ys = pts.map((p) => p.clean);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const X = (x) => 46 + ((x - x0) / (x1 - x0 || 1)) * 360, Y = (y) => 175 - ((y - y0) / (y1 - y0 || 1)) * 160;
  svg.append(el("line", { class: "a", x1: 46, x2: 406, y1: 175, y2: 175 }));
  svg.append(el("path", { class: "l", d: pts.map((p, i) => (i ? "L" : "M") + X(p.yield) + " " + Y(p.clean)).join("") }));
  svg.append(el("text", { x: 2, y: 18 }, fmt(y1, 1)), el("text", { x: 2, y: 175 }, fmt(y0, 1)));
  svg.append(el("text", { x: 46, y: 192 }, pct(x0)), el("text", { x: 350, y: 192 }, pct(x1)));
}

function barChart(id, bars) {
  const svg = $(id);
  svg.replaceChildren();
  if (!bars.length) return;
  const max = Math.max(...bars.map((b) => Math.abs(b.duration)), 1e-9), w = 370 / bars.length;
  svg.append(el("line", { class: "a", x1: 40, x2: 410, y1: 150, y2: 150 }), el("text", { x: 2, y: 18 }, fmt(max, 2)));
  bars.forEach((b, i) => {
    const h = (Math.abs(b.duration) / max) * 135;
    svg.append(el("rect", { class: "b", x: 40 + i * w + 2, width: Math.max(w - 4, 1), y: b.duration >= 0 ? 150 - h : 150, height: b.duration >= 0 ? h : Math.min(h, 25) }));
    svg.append(el("text", { x: 40 + i * w + 2, y: 188 }, b.tenor));
  });
}

async function call(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

function select(i) {
  const bond = sample.portfolio.bonds[i];
  const pos = sample.portfolio.positions.find((p) => p.bond_id === bond.id) || { quote_type: "yield", quote: 0.08 };
  $("sheet").value = JSON.stringify(bond, null, 2);
  $("qtype").value = pos.quote_type;
  $("quote").value = pos.quote;
}

async function runPrice() {
  $("err").textContent = "";
  try {
    const m = JSON.parse($("market").value);
    const d = await call("api/price", {
      market: m.market, calendars: m.calendars, bond: JSON.parse($("sheet").value),
      trade_date: $("trade").value, quote_type: $("qtype").value, quote: Number($("quote").value),
    });
    const r = d.result;
    cards("cards", [
      ["Settlement", r.settlement], ["Clean price", fmt(r.clean_price)], ["Dirty price", fmt(r.dirty_price)],
      ["Accrued" + (r.ex_interest ? " (ex-interest)" : ""), fmt(r.accrued_interest)], ["Yield", pct(r.yield)],
      ["Yield to worst", pct(r.yield_to_worst)], ["Z-spread (bp)", fmt((r.z_spread || 0) * 1e4, 1)],
      ["Modified duration", fmt(r.modified_duration)], ["Effective duration", fmt(r.effective_duration || 0)],
      ["Convexity", fmt(r.convexity, 2)], ["DV01 per 100", fmt(r.dv01, 5)], ["Price-yield elasticity", fmt(r.price_yield_elasticity)],
    ]);
    lineChart("py", d.price_yield);
    barChart("kr", d.key_rate_durations);
    $("workouts").replaceChildren();
    if (r.workouts) {
      $("workouts").append(el("h2", {}, "Option workouts"), el("table", { id: "wt" }));
      table("wt", ["Scenario", "Date", "Yield"], r.workouts.map((w) => [w.kind, w.date, pct(w.yield)]));
    }
    table("flows", ["Pay date", "Interest", "Principal", "Time (years)"],
      d.flows.map((f) => [f.pay_date, fmt(f.interest), fmt(f.principal), fmt(f.time)]));
  } catch (e) {
    $("err").textContent = e.message;
    ["cards", "py", "kr", "flows", "workouts"].forEach((i) => $(i).replaceChildren());
  }
}

async function runFit() {
  $("err2").textContent = "";
  try {
    const d = await call("api/elasticity", { csv: $("csv").value, issue_size: Number($("size").value), benchmark_yield: Number($("bench").value) });
    const m = d.model, c = d.clearing;
    cards("cards2", [
      ["Observations", String(m.observations)], ["Demand elasticity (2SLS)", fmt(m.two_stage_least_squares.elasticity, 3)],
      ["First-stage F", fmt(m.first_stage_f, 0)], ["Clearing price", c ? fmt(c.clearing_price, 3) : "refused"],
      ["95% interval", c ? fmt(c.ci95_low, 3) + " to " + fmt(c.ci95_high, 3) : "refused"],
    ]);
    $("err2").textContent = d.clearing_error || "";
    table("est", ["Method", "Elasticity", "Robust s.e.", "95% low", "95% high"],
      [m.ols, m.two_stage_least_squares].map((e) => [e.method, fmt(e.elasticity, 3), fmt(e.std_error, 3), fmt(e.ci95_low, 3), fmt(e.ci95_high, 3)]));
  } catch (e) {
    $("err2").textContent = e.message;
    ["cards2", "est"].forEach((i) => $(i).replaceChildren());
  }
}

document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("nav button").forEach((x) => x.classList.toggle("on", x === b));
  document.querySelectorAll(".tab").forEach((t) => (t.hidden = t.id !== b.dataset.tab));
  if (b.dataset.tab === "demand" && !$("est").childElementCount) runFit();
}));
$("run").addEventListener("click", runPrice);
$("fit").addEventListener("click", runFit);
$("pick").addEventListener("change", (e) => { select(Number(e.target.value)); runPrice(); });

(async () => {
  sample = await (await fetch("api/sample")).json();
  $("pick").replaceChildren(...sample.portfolio.bonds.map((b, i) => el("option", { value: i }, b.id + " · " + (b.description || ""))));
  $("market").value = JSON.stringify({ market: sample.market, calendars: sample.portfolio.calendars }, null, 1);
  $("trade").value = sample.trade_date;
  $("csv").value = sample.demand_csv;
  select(0);
  runPrice();
})();
