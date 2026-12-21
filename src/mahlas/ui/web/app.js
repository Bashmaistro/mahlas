// The page of the desktop window (ARCHITECTURE §10.6). `api` is pywebview's bridge to
// mahlas.ui.webapp.Api; every call returns a promise. Text from Claude, files or the model is
// put on the page with textContent only.
"use strict";

const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
};
const gb = (n) => (n / 1e9).toFixed(n >= 1e10 ? 0 : 1).replace(".", ",") + " GB";

let api = null;
let S = {};            // the last state from Python
let treeData = null;
let open = new Set(); // open folders
let selected = null;
let view = "real";
let started = 0;
let timer = null;

// ---------------------------------------------------------------- the mascot (13x9 pixels)
const SPRITE = ["..bbbbbbbbb..", ".bbbbbbbbbbb.", "bbbbbbbbbbbbb", "bmmmmmmmmmmmb", "bmmeemmmeemmb",
  "bmmmmmmmmmmmb", "bbbbbbbbbbbbb", ".bbbbbbbbbbb.", ".bb.bb.bb.bb."];
function mascotUrl() {
  const c = document.createElement("canvas");
  c.width = 13; c.height = 10;
  const g = c.getContext("2d");
  const col = { b: "#d97757", m: "#3a1f16", e: "#f4efe6" };
  SPRITE.forEach((row, y) => [...row].forEach((ch, x) => {
    if (ch === ".") return;
    g.fillStyle = col[ch];
    g.fillRect(x, y, 1, 1);
  }));
  return c.toDataURL();
}
function paintMascots() {
  const url = `url(${mascotUrl()})`;
  document.querySelectorAll(".mascot").forEach((m) => { m.style.backgroundImage = url; });
}

// ---------------------------------------------------------------- state and sidebar
async function refresh(state) {
  S = state || await api.state();
  $("project-name").textContent = S.projectName;
  $("project-path").textContent = S.project;
  $("project-full").textContent = S.project;
  $("claude-path").textContent = S.claude || "bulunamadı";
  const chip = $("model-chip");
  chip.textContent = S.model || "seçilmedi";
  chip.classList.toggle("missing", !S.model);
  $("opt-shadow").checked = S.shadow;
  $("opt-edits").checked = S.edits;
  $("chip-shadow").hidden = S.mode !== "mahlas";
  $("chip-edits").hidden = S.mode === "mahlas" && S.shadow;
  const chats = $("chats");
  chats.replaceChildren();
  for (const c of S.chats) {
    const b = el("button", c.id === S.chat ? "on" : "", c.title);
    if (c.mode !== "mahlas") b.append(el("small", "", S.labels[c.mode]));
    b.onclick = async () => { await refresh(await api.switch_chat(c.id)); await redraw(); };
    chats.append(b);
  }
  const current = S.chats.find((c) => c.id === S.chat);
  $("chat-title").textContent = current ? current.title : "Yeni sohbet";
  const modes = $("modes");
  modes.replaceChildren();
  for (const [k, label] of Object.entries(S.labels)) {
    const b = el("button", k === S.mode ? "on" : "", label);
    b.type = "button";
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(k === S.mode));
    b.onclick = async () => { await refresh(await api.set_mode(k)); await redraw(); };
    modes.append(b);
  }
  setBusy(S.busy);
}

function setBusy(busy) {
  $("send").disabled = busy;
  $("status").hidden = !busy;
  if (busy && !timer) {
    started = Date.now();
    timer = setInterval(() => { $("status-time").textContent = `${Math.round((Date.now() - started) / 1000)} sn`; }, 500);
  }
  if (!busy && timer) { clearInterval(timer); timer = null; }
}

// ---------------------------------------------------------------- transcript
function welcome() {
  const t = $("transcript");
  const w = el("div", "welcome");
  const m = el("span", "mascot");
  w.append(m, el("h1", "", "Bugün ne yapalım?"),
    el("p", "", S.mode === "mahlas"
      ? "Yazdığın görev, Claude'a gitmeden önce bu bilgisayarda takma adlarla değiştirilir. Claude yalnızca gereken dosyaları görür."
      : `${S.labels[S.mode]} kipi: mahlas araya girmez. Karşılaştırma için.`));
  t.append(w);
  if (S.mode === "mahlas" && !S.model) {
    const b = el("div", "banner", "Yerel model seçilmedi. mahlas kipi için bir model gerekli.");
    const go = el("button", "", "Modeller");
    go.onclick = openModels;
    b.append(go);
    t.append(b);
  }
  paintMascots();
}

function add(kind, d) {
  const t = $("transcript");
  t.querySelector(".welcome")?.remove();
  t.querySelector(".banner")?.remove();
  if (kind === "user") t.append(el("div", "msg-user", d.text));
  else if (kind === "note") {
    const n = el("details", "note");
    n.append(el("summary", "", d.title));
    if (d.lines && d.lines.length) {
      const ul = el("ul");
      d.lines.forEach((l) => ul.append(el("li", "", l)));
      n.append(ul);
    }
    t.append(n);
  } else if (d.kind === "text") t.append(renderMarkdown(d.text));
  else if (d.kind === "tool") t.append(el("div", "msg-tool", d.text));
  else if (d.kind === "error") t.append(el("div", "msg-error", d.text));
  else if (d.kind === "cost") t.append(el("div", "msg-cost", d.text));
  t.scrollTop = t.scrollHeight;
}

async function redraw() {
  $("transcript").replaceChildren();
  const log = await api.chat_log();
  if (!log.length) welcome();
  log.forEach((x) => add(x.kind, x.data));
  await loadPlan();
  await loadTree();
}

// events from Python
window.mahlas = {
  on(ev) {
    const { kind, data } = ev;
    if (data.chat && data.chat !== S.chat && !["pull", "pulled"].includes(kind)) return;
    if (kind === "status") { $("status-text").textContent = data.text; setBusy(true); }
    else if (kind === "user" || kind === "item" || kind === "note") add(kind, data);
    else if (kind === "chats") refresh();
    else if (kind === "plan") { showPlan(data.changes); if (data.changes.length) tab("changes"); }
    else if (kind === "sent") showSent(data);
    else if (kind === "files") loadTree();
    else if (kind === "done") { refresh(); $("input").focus(); }
    else if (kind === "pull") pullProgress(data);
    else if (kind === "pulled") pullDone(data);
  },
};

// ---------------------------------------------------------------- composer
const input = $("input");
const grow = () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 240) + "px"; };
input.addEventListener("input", grow);
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("composer").requestSubmit(); }
});
$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text || S.busy) return;
  if (await api.send(text)) {
    input.value = "";
    grow();
    S.busy = true;
    $("status-text").textContent = "Başlıyor...";
    setBusy(true);
  }
});
$("opt-shadow").onchange = async (e) => refresh(await api.set_option("shadow", e.target.checked));
$("opt-edits").onchange = async (e) => refresh(await api.set_option("edits", e.target.checked));
$("new-chat").onclick = async () => { await refresh(await api.new_chat()); await redraw(); input.focus(); };
$("project").onclick = $("pick-project").onclick = async () => { await refresh(await api.pick_project()); await redraw(); };
$("pick-claude").onclick = async () => refresh(await api.pick_claude());

// ---------------------------------------------------------------- file area
function tab(name) {
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  ["tree", "changes", "sent"].forEach((p) => { $(`pane-${p}`).hidden = p !== name; });
  if ($("app").classList.contains("no-files")) $("app").classList.remove("no-files");
}
document.querySelectorAll(".tab").forEach((b) => { b.onclick = () => tab(b.dataset.tab); });
$("toggle-files").onclick = () => $("app").classList.toggle("no-files");
$("close-files").onclick = () => $("app").classList.add("no-files");

(function splitter() {
  const sp = $("splitter");
  sp.addEventListener("pointerdown", (e) => {
    sp.setPointerCapture(e.pointerId);
    sp.classList.add("drag");
    const move = (ev) => {
      const w = Math.max(280, Math.min(window.innerWidth - 600, window.innerWidth - ev.clientX));
      document.documentElement.style.setProperty("--files-w", `${w}px`);
    };
    const up = () => { sp.classList.remove("drag"); sp.removeEventListener("pointermove", move); };
    sp.addEventListener("pointermove", move);
    sp.addEventListener("pointerup", up, { once: true });
  });
})();

async function loadTree() {
  treeData = await api.tree();
  drawTree();
}

function drawTree() {
  if (!treeData) return;
  const q = $("filter").value.trim().toLowerCase();
  const onlyGiven = $("only-given").checked;
  const files = treeData.files.filter((f) => (!q || f.path.toLowerCase().includes(q))
    && (!onlyGiven || f.state === "given" || f.state === "part" || f.change));
  const root = {};
  for (const f of files) {
    const parts = f.path.split("/");
    let node = root;
    parts.slice(0, -1).forEach((p) => { node = node[p] = node[p] || {}; });
    node[parts[parts.length - 1]] = f;
  }
  const box = $("tree");
  box.replaceChildren();
  const expandAll = Boolean(q) || onlyGiven;
  const walk = (node, prefix, depth) => {
    const keys = Object.keys(node).sort((a, b) => {
      const da = !node[a].path, db = !node[b].path;
      return da === db ? a.localeCompare(b) : (da ? -1 : 1);
    });
    for (const k of keys) {
      const v = node[k];
      const path = prefix ? `${prefix}/${k}` : k;
      const row = el("div", "node");
      row.style.paddingLeft = `${6 + depth * 14}px`;
      if (!v.path) {
        const isOpen = expandAll || open.has(path);
        row.classList.add("dir");
        row.append(el("span", "twisty", isOpen ? "▾" : "▸"), el("span", "name", k));
        row.onclick = () => { open.has(path) ? open.delete(path) : open.add(path); drawTree(); };
        box.append(row);
        if (isOpen) walk(v, path, depth + 1);
      } else {
        row.append(el("span", "twisty", ""));
        if (v.state) row.append(el("i", `dot ${v.state}`));
        row.append(el("span", "name", k));
        if (v.state === "never") row.classList.add("never");
        if (v.change) row.append(el("span", `tag ${v.change}`, { modify: "M", create: "A", delete: "D", conflict: "!" }[v.change]));
        if (v.path === selected) row.classList.add("sel");
        row.title = { given: "Claude'a verildi", part: "Claude'a parça parça verildi", never: "Claude'a asla verilmez", "": "Claude'a verilmedi" }[v.state];
        row.onclick = () => openFile(v.path);
        box.append(row);
      }
    }
  };
  walk(root, "", 0);
  if (!files.length) box.append(el("p", "muted", q ? "Eşleşen dosya yok." : "Dosya yok."));
}
$("filter").oninput = drawTree;
$("only-given").onchange = drawTree;

async function openFile(path) {
  selected = path;
  drawTree();
  $("viewer").hidden = false;
  $("viewer-path").textContent = path;
  $("viewer-path").title = path;
  await showFile();
}

async function showFile() {
  document.querySelectorAll("#viewer-views button").forEach((b) => b.classList.toggle("on", b.dataset.view === view));
  const r = await api.read_file(selected, view);
  const code = $("viewer-code");
  code.replaceChildren();
  $("viewer-note").hidden = !r.note && !r.cut;
  $("viewer-note").textContent = r.note || (r.cut ? "Dosya uzun, ilk 400 KB gösteriliyor." : "");
  if (r.text === undefined) { code.hidden = true; return; }
  code.hidden = false;
  const lines = r.text.replace(/\n$/, "").split("\n");
  const frag = document.createDocumentFragment();
  for (const l of lines) {
    const s = el("span", /^\s*\[\[ \d+ lines hidden, part \d+ \]\]\s*$/.test(l) ? "hidden-part" : "", l || " ");
    frag.append(s);
  }
  code.append(frag);
  if (view === "claude" && r.shadow_path && r.shadow_path !== selected) {
    $("viewer-note").hidden = false;
    $("viewer-note").textContent = `Claude'un gördüğü yol: ${r.shadow_path}`;
  }
}
document.querySelectorAll("#viewer-views button").forEach((b) => { b.onclick = () => { view = b.dataset.view; showFile(); }; });
$("viewer-close").onclick = () => { $("viewer").hidden = true; selected = null; drawTree(); };

// changes
async function loadPlan() { showPlan(await api.plan()); }
function showPlan(changes) {
  const box = $("changes");
  box.replaceChildren();
  $("changes-count").hidden = !changes.length;
  $("changes-count").textContent = changes.length;
  if (!changes.length) {
    box.append(el("p", "muted", "Bekleyen değişiklik yok. mahlas kipinde Claude bir dosyayı değiştirince burada gerçek adlarıyla görünür ve sen uygulayana kadar gerçek dosyalara yazılmaz."));
    return;
  }
  const label = { modify: "Değişti", create: "Yeni", delete: "Silinecek", conflict: "Çakışma" };
  for (const c of changes) {
    const card = el("div", "change");
    const head = el("header");
    head.append(el("span", `tag ${c.kind}`, label[c.kind]), el("b", "", c.path));
    card.append(head);
    if (c.reason) card.append(el("div", "reason", c.reason));
    if (c.diff) {
      const pre = el("pre", "diff");
      c.diff.split("\n").slice(2).forEach((l) => {
        const cls = l.startsWith("+") ? "a" : l.startsWith("-") ? "d" : l.startsWith("@@") ? "h" : "";
        pre.append(el("span", cls, l || " "));
      });
      card.append(pre);
    }
    box.append(card);
  }
  const act = el("div", "actions");
  const drop = el("button", "secondary", "At");
  const apply = el("button", "primary", "Gerçek dosyalara uygula");
  drop.onclick = async () => { await api.drop(); showPlan([]); };
  apply.onclick = async () => {
    const deletes = changes.filter((c) => c.kind === "delete").map((c) => c.path);
    let allow = false;
    if (deletes.length) allow = await confirmBox("Dosyalar silinsin mi?", `Şu dosyalar silinecek:\n${deletes.join("\n")}`);
    const r = await api.apply(allow);
    showPlan([]);
    if (r.applied.length) tab("tree");
  };
  act.append(drop, apply);
  box.append(act);
}

function showSent(d) {
  const box = $("sent");
  box.replaceChildren();
  box.append(el("p", "muted", `${d.requests} istek. Gerçek adlar solda, Claude'a giden karşılıkları sağda. Bu liste yalnızca bu bilgisayarda.`));
  if (d.replacements.length) {
    const tbl = el("table", "rep");
    const h = el("tr");
    h.append(el("th", "", "Gerçek"), el("th", "", "Giden"), el("th", "", "Tür"), el("th", "", "Kez"));
    tbl.append(h);
    for (const r of d.replacements) {
      const tr = el("tr");
      tr.append(el("td", "", r.local), el("td", "", r.sent), el("td", "", r.kind), el("td", "", String(r.count)));
      tbl.append(tr);
    }
    box.append(tbl);
  }
  if (d.lines.length) {
    box.append(el("b", "", "Giden satırlardan örnekler"));
    d.lines.forEach((l) => box.append(el("div", "sample", l)));
  }
}

// ---------------------------------------------------------------- dialogs
document.querySelectorAll("[data-close]").forEach((b) => { b.onclick = () => b.closest("dialog").close(); });
function confirmBox(title, text) {
  return new Promise((resolve) => {
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text;
    $("confirm-text").style.whiteSpace = "pre-wrap";
    const d = $("dlg-confirm");
    $("confirm-yes").onclick = () => { d.close(); resolve(true); };
    $("confirm-no").onclick = () => { d.close(); resolve(false); };
    d.showModal();
  });
}
$("open-settings").onclick = () => $("dlg-settings").showModal();

// names
$("open-names").onclick = async () => {
  const box = $("names");
  box.replaceChildren();
  const rows = await api.names();
  if (!rows.length) box.append(el("p", "muted", "Henüz tahminle gizlenen ad yok. İlk mahlas mesajında proje taranır."));
  for (const r of rows) {
    const it = el("div", "item");
    const lab = el("label");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = true;
    cb.dataset.name = r.name;
    lab.append(cb, el("span", "", r.name), el("small", "muted", `×${r.count}`));
    it.append(lab);
    box.append(it);
  }
  $("dlg-names").showModal();
};
$("names-save").onclick = async () => {
  const boxes = [...document.querySelectorAll("#names input")];
  const hide = boxes.filter((b) => b.checked).map((b) => b.dataset.name)
    .concat($("names-extra").value.split(",").map((x) => x.trim()).filter((x) => x.length >= 3));
  const show = boxes.filter((b) => !b.checked).map((b) => b.dataset.name);
  await refresh(await api.decide_names(hide, show));
  $("names-extra").value = "";
  $("dlg-names").close();
  await redraw();
};

// models
let pullTarget = null;
async function openModels() {
  $("dlg-models").showModal();
  drawModels(await api.models());
}
$("open-models").onclick = openModels;

function drawModels(m) {
  const card = $("ollama-card");
  card.replaceChildren();
  if (m.running) {
    card.append(el("div", "row", ""));
    card.firstChild.append(el("span", "pill ok", "Ollama çalışıyor"), el("span", "muted", `sürüm ${m.version}, ${m.url}`));
  } else if (m.binary) {
    const row = el("div", "row");
    const b = el("button", "primary", "Ollama'yı başlat");
    b.onclick = async () => { b.disabled = true; b.textContent = "Başlatılıyor..."; drawModels(await api.start_ollama()); };
    row.append(el("span", "pill warn", "Kurulu ama çalışmıyor"), el("span", "grow"), b);
    card.append(row);
  } else {
    const row = el("div", "row");
    const b = el("button", "primary", "Ollama'yı indir");
    b.onclick = () => api.open_download();
    const again = el("button", "secondary", "Kurdum, tekrar bak");
    again.onclick = async () => drawModels(await api.models());
    row.append(el("span", "pill warn", "Ollama bulunamadı"), el("span", "grow"), again, b);
    card.append(row, el("p", "muted", "İndirme sayfası resmi Ollama sitesinde açılır. Kurulumu sen yaparsın; mahlas kurulum dosyası çalıştırmaz."));
  }
  card.append(el("small", "muted", `Boş disk alanı: ${gb(m.free)}`));

  const inst = $("installed");
  inst.replaceChildren();
  if (!m.running) inst.append(el("p", "muted", "Ollama çalışınca burada görünür."));
  else if (!m.installed.length) inst.append(el("p", "muted", "Henüz model yok. Aşağıdan birini indir."));
  for (const x of m.installed) {
    const it = el("div", "item" + (x.name === m.active ? " on" : ""));
    const info = el("div", "info");
    info.append(el("b", "", x.name), el("small", "", [gb(x.size), x.params, x.quant].filter(Boolean).join(" · ")));
    it.append(info);
    if (x.name === m.active) it.append(el("span", "pill ok", "kullanılıyor"));
    else {
      const use = el("button", "secondary", "Kullan");
      use.onclick = async () => { drawModels(await api.use_model(x.name)); refresh(); };
      it.append(use);
    }
    const del = el("button", "ghost", "Sil");
    del.onclick = async () => {
      if (await confirmBox("Model silinsin mi?", `${x.name} bu bilgisayardan silinecek (${gb(x.size)}). Tekrar kullanmak için yeniden indirmen gerekir.`)) {
        drawModels(await api.delete_model(x.name));
        refresh();
      }
    };
    it.append(del);
    inst.append(it);
  }
  if (m.active && !m.installed.some((x) => x.name === m.active) && m.running) {
    inst.append(el("p", "muted", `Bu proje ${m.active} modelini kullanıyor (mahlas.toml).`));
  }

  const sug = $("suggested");
  sug.replaceChildren();
  const have = new Set(m.installed.map((x) => x.name));
  for (const s of m.suggested) {
    const it = el("div", "item");
    const info = el("div", "info");
    const title = el("b", "", s.name);
    info.append(title, el("small", "", s.note));
    it.append(info, el("span", `pill ${s.tested ? "ok" : ""}`, s.tested ? "denendi" : "denenmedi"));
    if (have.has(s.name)) it.append(el("span", "pill", "kurulu"));
    else {
      const b = el("button", "secondary", "İndir…");
      b.disabled = !m.running || m.pulling;
      b.onclick = () => askPull(s.name);
      it.append(b);
    }
    sug.append(it);
  }
  $("custom-size").disabled = !m.running || m.pulling;
}

async function askPull(name) {
  const box = $("pull-confirm");
  box.hidden = false;
  box.replaceChildren(el("span", "muted", `${name} boyutuna bakılıyor...`));
  const r = await api.model_size(name);
  box.replaceChildren();
  if (r.size == null) {
    box.append(el("p", "", `${name} Ollama kütüphanesinde bulunamadı ya da boyutu öğrenilemedi. Adı kontrol et.`));
    return;
  }
  const enough = r.size * 1.1 < r.free;
  box.append(el("p", "", `${name}: ${gb(r.size)} indirilecek. Boş alan: ${gb(r.free)}.`));
  if (!enough) box.append(el("p", "", "Yeterli boş alan yok."));
  const row = el("div", "actions");
  const no = el("button", "secondary", "Vazgeç");
  const yes = el("button", "primary", "İndir");
  yes.disabled = !enough;
  no.onclick = () => { box.hidden = true; };
  yes.onclick = async () => {
    box.hidden = true;
    pullTarget = name;
    if (await api.pull(name)) {
      $("pull-progress").hidden = false;
      $("pull-name").textContent = name;
      $("pull-status").textContent = "Başlıyor...";
      $("pull-bar").parentElement.classList.add("indeterminate");
    }
  };
  row.append(no, yes);
  box.append(row);
}
$("custom-size").onclick = () => { const n = $("custom-model").value.trim(); if (n) askPull(n); };
$("pull-cancel").onclick = () => api.cancel_pull();
function pullProgress(d) {
  $("pull-progress").hidden = false;
  $("pull-name").textContent = d.name;
  const bar = $("pull-bar");
  if (d.fraction == null) bar.parentElement.classList.add("indeterminate");
  else { bar.parentElement.classList.remove("indeterminate"); bar.style.width = `${(d.fraction * 100).toFixed(1)}%`; }
  $("pull-status").textContent = d.fraction == null ? d.status : `${d.status} · %${Math.floor(d.fraction * 100)}`;
}
async function pullDone(d) {
  $("pull-progress").hidden = true;
  const m = await api.models();
  if (d.ok && !m.chosen) await api.use_model(d.name);
  drawModels(await api.models());
  refresh();
  const box = $("pull-confirm");
  box.hidden = false;
  box.replaceChildren(el("p", "", d.ok ? `${d.name} indirildi.` : (d.error ? `İndirme başarısız: ${d.error}` : "İndirme durduruldu.")));
}

// ---------------------------------------------------------------- start
async function startApp(bridge) {
  api = bridge;
  paintMascots();
  await refresh();
  await redraw();
  input.focus();
}
window.startApp = startApp;
if (window.pywebview && window.pywebview.api) startApp(window.pywebview.api);
else window.addEventListener("pywebviewready", () => startApp(window.pywebview.api));
