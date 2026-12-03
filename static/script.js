"use strict";

const $ = (id) => document.getElementById(id);
const NAMES = {
  none: "No cache", cache_aside: "Cache-Aside",
  write_through: "Write-Through", write_behind: "Write-Behind",
};
const HELP = {
  cache_aside: "Update: SQLite is changed, then the old Redis copy is deleted.",
  write_through: "Update: SQLite and Redis are both changed before the reply.",
  write_behind: "Update: Redis is changed now; SQLite is changed later by the background worker.",
};

let editingId = null;
let lastStats = null;
let lastEvent = 0;
let settingsLoaded = false;
let polling = false;

// ---------- helpers ----------
async function api(url, method = "GET", body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error("Cannot reach the server. Is app.py still running?");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

// textContent (not innerHTML) keeps typed text from being run as code
function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function row(cells) {
  const tr = element("tr");
  for (const cell of cells) {
    const td = element("td");
    td.append(cell instanceof Node ? cell : String(cell));
    tr.append(td);
  }
  return tr;
}

function emptyRow(columns, text) {
  const tr = element("tr");
  const td = element("td", text, "hint");
  td.colSpan = columns;
  tr.append(td);
  return tr;
}

function notify(text, isError = false) {
  const box = $("message");
  box.textContent = text;
  box.className = isError ? "error" : "";
  box.hidden = false;
  clearTimeout(notify.timer);
  notify.timer = setTimeout(() => (box.hidden = true), 5000);
}

function addLog(title, steps = [], kind = "") {
  const log = $("log");
  const hint = log.querySelector(".hint");
  if (hint) hint.remove();
  const item = element("li", undefined, kind);
  item.append(element("strong", `${new Date().toLocaleTimeString()}  ${title}`));
  if (steps.length) item.append(element("div", steps.join(" → ")));
  log.prepend(item);
  while (log.children.length > 50) log.lastChild.remove();
}

// Runs a button action, shows errors, then refreshes the screen
async function run(action, button) {
  if (button) button.disabled = true;
  try {
    await action();
  } catch (error) {
    notify(error.message, true);
    addLog(error.message, [], "error");
  } finally {
    if (button) button.disabled = false;
    await refresh();
  }
}

const strategyQuery = () => `?strategy=${$("strategy").value}`;

function logResult(action, result) {
  const outcome = result.outcome ? ` — ${result.outcome.toUpperCase()}` : "";
  addLog(`${NAMES[result.strategy]}: ${action}${outcome} (${result.time_ms} ms)`,
         result.steps, result.outcome || "");
}

// ---------- products ----------
async function loadProducts() {
  const products = await api("/api/products");
  const body = $("products");
  body.replaceChildren();
  if (!products.length) body.append(emptyRow(6, "No products. Add one below."));

  for (const p of products) {
    const actions = element("span");
    const read = element("button", "Read", "small");
    read.onclick = () => run(async () => {
      logResult(`read #${p.id}`, await api(`/api/products/${p.id}${strategyQuery()}`));
    }, read);

    const edit = element("button", "Edit", "small secondary");
    edit.onclick = () => startEdit(p);

    const remove = element("button", "Delete", "small danger");
    remove.onclick = () => {
      if (!confirm(`Delete "${p.name}"?`)) return;
      run(async () => {
        logResult(`delete #${p.id}`, await api(`/api/products/${p.id}${strategyQuery()}`, "DELETE"));
        if (editingId === p.id) stopEdit();
      }, remove);
    };
    actions.append(read, edit, remove);

    const name = element("span", p.name);
    if (p.pending) name.append(" ", element("span", "waiting", "tag wait"));
    body.append(row([p.id, name, p.category, p.price.toFixed(2), p.stock, actions]));
  }
}

function startEdit(p) {
  editingId = p.id;
  $("f-name").value = p.name;
  $("f-category").value = p.category;
  $("f-price").value = p.price;
  $("f-stock").value = p.stock;
  $("form-title").textContent = `Edit product #${p.id}`;
  $("cancel").hidden = false;
  $("f-name").focus();
}

function stopEdit() {
  editingId = null;
  $("product-form").reset();
  $("form-title").textContent = "Add a product";
  $("cancel").hidden = true;
}

$("cancel").onclick = stopEdit;

$("product-form").onsubmit = (event) => {
  event.preventDefault();
  const data = {
    name: $("f-name").value,
    category: $("f-category").value,
    price: $("f-price").value,
    stock: $("f-stock").value,
  };
  run(async () => {
    const result = editingId === null
      ? await api(`/api/products${strategyQuery()}`, "POST", data)
      : await api(`/api/products/${editingId}${strategyQuery()}`, "PUT", data);
    logResult(`${editingId === null ? "add" : "update"} #${result.product.id}`, result);
    stopEdit();
  }, event.submitter);
};

// ---------- statistics, cache viewer and charts ----------
function barChart(container, rows, unit = "") {
  const max = Math.max(1, ...rows.map((r) => r.value));
  container.replaceChildren(...rows.map((r) => {
    const line = element("div", undefined, "bar-row");
    const track = element("div", undefined, "bar-track");
    const bar = element("div", undefined, `bar ${r.colour || ""}`);
    bar.style.width = `${(100 * r.value) / max}%`;
    track.append(bar);
    line.append(element("span", r.label), track, element("span", `${r.value}${unit}`));
    return line;
  }));
}

function showCards() {
  if (!lastStats) return;
  const s = lastStats.strategies[$("strategy").value];
  $("hits").textContent = s.hits;
  $("misses").textContent = s.misses;
  $("ratio").textContent = `${s.hit_ratio}%`;
  $("read-ms").textContent = `${s.avg_read_ms} ms`;
  $("write-ms").textContent = `${s.avg_write_ms} ms`;
  $("pending").textContent = lastStats.pending;
  $("strategy-help").textContent =
    `${HELP[$("strategy").value]} The worker saves every ${lastStats.settings.flush_interval} s.`;
}

function showEntries(entries) {
  const body = $("entries");
  body.replaceChildren();
  if (!entries.length) body.append(emptyRow(5, "The cache is empty."));
  const short = (p) => (p ? `${p.price.toFixed(2)} / ${p.stock}` : "—");
  for (const e of entries) {
    const differs = !e.database || short(e.cache) !== short(e.database)
      || e.cache.name !== e.database.name || e.cache.category !== e.database.category;
    const state = e.pending
      ? element("span", "Waiting to be saved", "tag wait")
      : element("span", differs ? "Different" : "Same", differs ? "tag wait" : "tag");
    body.append(row([`#${e.id} ${e.cache.name}`, e.ttl < 0 ? "no expiry" : `${e.ttl} s`,
                     short(e.cache), short(e.database), state]));
  }
}

function showCharts(strategies) {
  const hits = [];
  const times = [];
  for (const [key, s] of Object.entries(strategies)) {
    hits.push({ label: `${NAMES[key]} hits`, value: s.hits, colour: "green" });
    hits.push({ label: `${NAMES[key]} misses`, value: s.misses, colour: "orange" });
    times.push({ label: `${NAMES[key]} read`, value: s.avg_read_ms });
    times.push({ label: `${NAMES[key]} write`, value: s.avg_write_ms, colour: "orange" });
  }
  barChart($("hit-chart"), hits);
  barChart($("time-chart"), times);
}

function setBadge(id, text, kind) {
  $(id).textContent = text;
  $(id).className = `badge ${kind}`;
}

async function loadStats() {
  const data = await api("/api/stats");
  lastStats = data;
  if (data.simulated) {
    setBadge("redis-status", "SIMULATION MODE (no real Redis)", "warn");
    $("redis-status").title = data.cache_message;
  } else {
    setBadge("redis-status", "Redis: connected", "ok");
  }
  setBadge("db-status", "SQLite: connected", "ok");
  if (!settingsLoaded) {
    $("ttl").value = data.settings.ttl;
    $("delay").value = data.settings.db_delay_ms;
    settingsLoaded = true;
  }
  showCards();
  showEntries(data.entries);
  showCharts(data.strategies);

  // report new background saves once
  const newest = data.events.length ? data.events[data.events.length - 1].number : 0;
  if (newest < lastEvent) lastEvent = 0;
  const fresh = data.events.filter((e) => e.number > lastEvent);
  for (const e of fresh) addLog(e.message);
  lastEvent = newest;
  return fresh.length > 0;
}

async function refresh() {
  try {
    await loadStats();
    await loadProducts();
  } catch (error) {
    setBadge("redis-status", "Cache: unavailable", "bad");
    notify(error.message, true);
  }
}

// every second: update the TTL countdown
setInterval(async () => {
  if (polling) return;
  polling = true;
  try {
    if (await loadStats()) await loadProducts();
  } catch (error) {
    setBadge("redis-status", "Cache: unavailable", "bad");
  } finally {
    polling = false;
  }
}, 1000);

// ---------- buttons ----------
$("strategy").onchange = showCards;

$("apply").onclick = () => run(async () => {
  await api("/api/settings", "PUT", { ttl: $("ttl").value, db_delay_ms: $("delay").value });
  notify("Settings applied. The new TTL affects new cache entries.");
}, $("apply"));

$("flush").onclick = () => run(async () => {
  const r = await api("/api/flush", "POST", {});
  notify(`Saved ${r.saved} waiting change(s).`);
}, $("flush"));

$("clear").onclick = () => run(async () => {
  const r = await api("/api/cache/clear", "POST", {});
  addLog(`Cache cleared (${r.removed} item(s) removed)`);
}, $("clear"));

$("reset").onclick = () => {
  if (!confirm("Restore the example data and erase the cache and statistics?")) return;
  run(async () => {
    await api("/api/reset", "POST", {});
    stopEdit();
    $("log").replaceChildren();
    addLog("Everything was reset");
  }, $("reset"));
};

$("benchmark").onclick = () => run(async () => {
  $("benchmark").textContent = "Running…";
  try {
    const data = await api("/api/benchmark", "POST",
      { operations: $("ops").value, read_percent: $("read-percent").value });
    $("results").replaceChildren(...data.results.map((r) => row([
      NAMES[r.mode], r.avg_read_ms, r.avg_write_ms, r.db_reads, r.db_writes,
      `${r.hit_ratio}%`, r.request_ms, r.flush_ms,
    ])));
    barChart($("benchmark-chart"), data.results.map((r) => ({
      label: `${NAMES[r.mode]} total`,
      value: Math.round(r.request_ms),
      colour: r.mode === "none" ? "orange" : "",
    })), " ms");
    addLog(`Comparison finished: ${data.operations} operations, ${data.db_delay_ms} ms delay`);
  } finally {
    $("benchmark").textContent = "Run comparison";
  }
}, $("benchmark"));

refresh();
