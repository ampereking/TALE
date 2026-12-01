/* TALE 桌上剧团 - 前端逻辑（零依赖，原生 JS） */
"use strict";

const $ = (id) => document.getElementById(id);

/* ---------------- 角色配色 ---------------- */
const PALETTE = ["#c9a55c", "#8a6fd8", "#5ca8c9", "#7fc97f", "#d87f9a", "#c9845c", "#9ac95c", "#c95c5c"];
function charColor(name) {
  let h = 0;
  for (const ch of String(name)) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}

/* ---------------- 程序设置（localStorage） ---------------- */
const PROG_KEYS = ["cfg-base-url", "cfg-api-key", "cfg-model", "cfg-aux-model",
                   "cfg-temperature", "cfg-guided", "cfg-default-rating",
                   "cfg-context-window", "cfg-ctx-scene", "cfg-ctx-profile"];

function collectProg() {
  const o = {};
  for (const k of PROG_KEYS) {
    const e = $(k);
    o[k] = e.type === "range" ? e.value : e.value;
  }
  return o;
}

function applyProg(o) {
  for (const k of PROG_KEYS) {
    if (o[k] != null && $(k)) $(k).value = o[k];
  }
  $("temp-val").textContent = $("cfg-temperature").value;
}

$("btn-save-prog").addEventListener("click", () => {
  localStorage.setItem("tale_prog", JSON.stringify(collectProg()));
  flashModuleMsg("程序设置已保存到浏览器。");
});
$("btn-load-prog").addEventListener("click", () => {
  const raw = localStorage.getItem("tale_prog");
  if (!raw) { flashModuleMsg("浏览器中没有已保存的程序设置。"); return; }
  applyProg(JSON.parse(raw));
  syncRatingFromDefault();
  updateStall();
  flashModuleMsg("程序设置已载入。");
});
$("btn-reset-prog").addEventListener("click", () => {
  localStorage.removeItem("tale_prog");
  flashModuleMsg("已清除保存的程序设置（当前输入未改动）。");
});
(function restoreProg() {
  const raw = localStorage.getItem("tale_prog");
  if (raw) { try { applyProg(JSON.parse(raw)); } catch (e) {} }
})();

/* ---------------- 内容边界（程序默认 → 对局分级联动） ---------------- */
let ratingDirty = false;
function syncRatingFromDefault() {
  if (!ratingDirty) $("cfg-rating").value = $("cfg-default-rating").value;
}
$("cfg-default-rating").addEventListener("change", syncRatingFromDefault);
let prevRating = $("cfg-rating").value;
$("cfg-rating").addEventListener("change", (e) => {
  const v = e.target.value;
  if (v !== "全年龄向") {
    // 设计 §8：默认为全年龄向，切换需明确确认
    if (!confirm(`确认将本局内容分级切换为「${v}」？\n` +
                 (v === "U18" ? "U18 允许完整冲突、黑暗主题与成熟内容。"
                              : "U12 允许轻度冲突与非血腥对抗描写。"))) {
      e.target.value = prevRating;
      return;
    }
  }
  prevRating = e.target.value;
  ratingDirty = e.target.value !== $("cfg-default-rating").value;
});

/* ---------------- 进程设置：最大轮数 ↔ 停滞阈值联动 ---------------- */
function stallDefault(rounds) {
  return Math.min(10, Math.max(3, Math.round(rounds / 5)));
}
let stallDirty = false;
function updateStall() {
  const rounds = parseInt($("cfg-max-rounds").value, 10) || 50;
  if (!stallDirty) {
    const d = stallDefault(rounds);
    $("cfg-goal-pressure").value = d;
    $("stall-val").textContent = `（默认 ${d}）`;
  }
}
$("cfg-max-rounds").addEventListener("input", updateStall);
$("cfg-goal-pressure").addEventListener("input", () => {
  stallDirty = true;
  $("stall-val").textContent = "（已手动指定）";
});

/* ---------------- 角色编辑 ---------------- */
const charList = $("char-list");

function connSettings() {
  return {
    base_url: $("cfg-base-url").value.trim(),
    api_key: $("cfg-api-key").value.trim(),
    model: $("cfg-model").value.trim(),
    mock: $("cfg-mock").checked,
  };
}

function addCharRow(data = {}) {
  const row = document.createElement("div");
  row.className = "char-edit";
  row.innerHTML = `
    <div class="char-head">
      <span class="cname">新角色</span>
      <span>
        <button type="button" class="csearch">🔍 联网搜索人设</button>
        <button type="button" class="crow">移除</button>
      </span>
    </div>
    <div class="grid2">
      <label>名字<input type="text" class="f-name" value="" placeholder="角色名，如：沈青梧"></label>
      <label>出处<input type="text" class="f-source" placeholder="原创 / 作品名"></label>
      <label class="wide">人设<textarea class="f-persona" rows="2" placeholder="性格、口癖、价值观；也可以点上方「联网搜索人设」自动填写"></textarea></label>
      <label>终极目标<input type="text" class="f-goal" placeholder="活下去"></label>
      <label>当前意图<input type="text" class="f-intent" placeholder="弄清当前的处境"></label>
      <label class="wide">随身道具（逗号分隔）<input type="text" class="f-props" placeholder="木匣, 短刀, 干粮"></label>
    </div>`;
  charList.appendChild(row);
  const nameEl = row.querySelector(".f-name");
  const title = row.querySelector(".cname");
  nameEl.addEventListener("input", () => {
    title.textContent = nameEl.value.trim() || "新角色";
    refreshPlayerRoleOptions();
  });
  row.querySelector(".crow").addEventListener("click", () => {
    row.remove();
    refreshPlayerRoleOptions();
  });
  row.querySelector(".csearch").addEventListener("click", async (ev) => {
    const btn = ev.target;
    const name = row.querySelector(".f-name").value.trim();
    if (!name) { btn.textContent = "请先填名字"; setTimeout(() => btn.textContent = "🔍 联网搜索人设", 1500); return; }
    btn.disabled = true;
    btn.textContent = "搜索中……";
    try {
      const r = await fetch("/api/search_persona", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...connSettings(), name,
                               source: row.querySelector(".f-source").value.trim() }),
      });
      const obj = await r.json();
      if (!r.ok) throw new Error(obj.error || ("HTTP " + r.status));
      row.querySelector(".f-persona").value = obj.persona || "";
      row.querySelector(".f-goal").value = obj.ultimate_goal || "";
      row.querySelector(".f-intent").value = obj.current_intent || "";
      row.querySelector(".f-props").value = (obj.props || []).join(", ");
      btn.textContent = `✓ 已填入（${obj.note || "完成"}）`;
    } catch (e) {
      btn.textContent = "✗ " + e.message;
    }
    setTimeout(() => { btn.disabled = false; btn.textContent = "🔍 联网搜索人设"; }, 2500);
  });
  const set = (cls, v) => { row.querySelector(cls).value = v || ""; };
  set(".f-name", data.name); set(".f-source", data.source);
  set(".f-persona", data.persona); set(".f-goal", data.goal);
  set(".f-intent", data.intent); set(".f-props", (data.props || []).join(", "));
  if (data.name) title.textContent = data.name;
  refreshPlayerRoleOptions();
  return row;
}

function collectChars() {
  const chars = [];
  for (const row of charList.querySelectorAll(".char-edit")) {
    const v = (cls) => row.querySelector(cls).value.trim();
    if (!v(".f-name")) continue;
    chars.push({
      name: v(".f-name"), source: v(".f-source"), persona: v(".f-persona"),
      goal: v(".f-goal"), intent: v(".f-intent"), props: v(".f-props"),
    });
  }
  return chars;
}

function refreshPlayerRoleOptions() {
  const sel = $("cfg-player-role");
  const prev = sel.value;
  sel.textContent = "";
  const none = document.createElement("option");
  none.value = ""; none.textContent = "—— 仅作为环境 ——";
  sel.appendChild(none);
  for (const c of collectChars()) {
    const o = document.createElement("option");
    o.value = c.name; o.textContent = `扮演 ${c.name}`;
    sel.appendChild(o);
  }
  if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
}

$("btn-add-char").addEventListener("click", () => addCharRow());

$("cfg-temperature").addEventListener("input", (e) => {
  $("temp-val").textContent = e.target.value;
});

/* ---------------- 模组载入 / 保存 ---------------- */
function applyModule(mod) {
  $("cfg-scene").value = mod.scene || "";
  $("cfg-scene-goal").value = mod.scene_goal || "";
  $("cfg-locations").value = (mod.locations || []).join(", ");
  if (mod.rating) { $("cfg-rating").value = mod.rating; ratingDirty = true; }
  charList.textContent = "";
  for (const c of (mod.characters || [])) addCharRow(c);
}

async function loadSample() {
  const mod = await (await fetch("/static/module_sample.json")).json();
  applyModule(mod);
}

$("btn-load-sample").addEventListener("click", () => {
  loadSample().catch((e) => { $("setup-error").textContent = "示例载入失败：" + e.message; });
});

$("btn-load-file").addEventListener("click", () => $("file-module").click());
$("file-module").addEventListener("change", (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const rd = new FileReader();
  rd.onload = () => {
    try {
      const mod = JSON.parse(rd.result);
      if (!mod.scene || !mod.characters) throw new Error("缺少 scene / characters 字段");
      applyModule(mod);
      flashModuleMsg(`已载入模组：${f.name}`);
    } catch (err) {
      $("setup-error").textContent = "模组文件解析失败：" + err.message;
    }
  };
  rd.readAsText(f);
  e.target.value = "";
});

function flashModuleMsg(msg) {
  $("module-msg").textContent = msg;
  setTimeout(() => { if ($("module-msg").textContent === msg) $("module-msg").textContent = ""; }, 4000);
}

$("btn-save-module").addEventListener("click", async () => {
  const chars = collectChars();
  if (!$("cfg-scene").value.trim() || chars.length === 0) {
    flashModuleMsg("请先填写场景与至少一个角色再保存模组。");
    return;
  }
  try {
    const r = await fetch("/api/save_module", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        module_name: $("cfg-module-name").value.trim(),
        scene: $("cfg-scene").value, scene_goal: $("cfg-scene-goal").value,
        rating: $("cfg-rating").value,
        locations: $("cfg-locations").value,
        characters: chars.map((c) => ({
          name: c.name, source: c.source, persona: c.persona,
          ultimate_goal: c.goal, current_intent: c.intent,
          props: c.props ? c.props.split(/[,，]/).map((s) => s.trim()).filter(Boolean) : [],
        })),
      }),
    });
    const obj = await r.json();
    if (!r.ok) throw new Error(obj.error || ("HTTP " + r.status));
    flashModuleMsg("模组已保存：" + obj.path);
  } catch (e) {
    flashModuleMsg("保存失败：" + e.message);
  }
});

/* ---------------- 开局 ---------------- */
$("btn-start").addEventListener("click", async () => {
  const chars = collectChars();
  $("setup-error").textContent = "";
  if (chars.length < 2) { $("setup-error").textContent = "至少需要 2 个角色。"; return; }
  const body = {
    base_url: $("cfg-base-url").value.trim(),
    api_key: $("cfg-api-key").value.trim(),
    model: $("cfg-model").value.trim(),
    aux_model: $("cfg-aux-model").value.trim(),
    temperature: parseFloat($("cfg-temperature").value),
    max_rounds: parseInt($("cfg-max-rounds").value, 10),
    goal_pressure_limit: parseInt($("cfg-goal-pressure").value, 10),
    guided: $("cfg-guided").value === "true",
    context_window: parseInt($("cfg-context-window").value, 10) || 8192,
    ctx_scene_pct: parseInt($("cfg-ctx-scene").value, 10) || 60,
    ctx_profile_pct: parseInt($("cfg-ctx-profile").value, 10) || 20,
    cast_weights: {
      intent_relevance: parseFloat($("cfg-w-intent").value) || 0,
      emotion: parseFloat($("cfg-w-emotion").value) || 0,
      presence: parseFloat($("cfg-w-presence").value) || 0,
      silence_gap: parseFloat($("cfg-w-silence").value) || 0,
      recency_penalty: parseFloat($("cfg-w-recency").value) || 0,
    },
    mock: $("cfg-mock").checked,
    scene: $("cfg-scene").value,
    scene_goal: $("cfg-scene-goal").value,
    rating: $("cfg-rating").value,
    locations: $("cfg-locations").value,
    characters: chars,
    player_role: $("cfg-player-role").value,
  };
  $("btn-start").disabled = true;
  try {
    const r = await fetch("/api/new_game", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const obj = await r.json();
    if (!r.ok) { $("setup-error").textContent = obj.error || ("开局失败（HTTP " + r.status + "）"); $("btn-start").disabled = false; return; }
    $("setup-view").classList.add("hidden");
    $("game-view").classList.remove("hidden");
    startPolling();
  } catch (e) {
    $("setup-error").textContent = "开局失败：" + e.message;
    $("btn-start").disabled = false;
  }
});

/* ---------------- 对局视图 ---------------- */
let since = 0;
let lastRound = -1;
let pollTimer = null;
let endedShown = false;
let allEvents = [];   // 全量事件（导出故事用）

const stream = $("event-stream");

function nearBottom() {
  return stream.scrollHeight - stream.scrollTop - stream.clientHeight < 80;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function renderEvent(ev) {
  if (ev.round !== lastRound) {
    lastRound = ev.round;
    stream.appendChild(el("div", "round-sep", ev.round === 0 ? "—— 开幕 ——" : `—— 第 ${ev.round} 轮 ——`));
  }
  const type = ev.type || "";
  const who = ev.actor || "";
  const color = (who !== "导演" && who !== "玩家" && who !== "旁白") ? charColor(who) : "var(--dim)";

  if (type === "env" || type === "narrator" || type === "narrator_end" || type === "system") {
    const div = el("div", "ev ev-env");
    if (type === "narrator" || type === "narrator_end" || type === "system") {
      div.className = "ev ev-narrator";
      if (type === "narrator_end") div.className = "ev ev-ending_personal";
    }
    div.textContent = "◇ " + esc(ev.content);
    stream.appendChild(div);
    return;
  }
  if (type === "intent_change") {
    stream.appendChild(el("div", "ev ev-intent_change", "☆ " + esc(ev.content)));
    return;
  }
  if (type === "goal_change") {
    stream.appendChild(el("div", "ev ev-goal_change", "☆ " + esc(ev.content)));
    return;
  }
  if (type === "ending_personal") {
    const div = el("div", "ev ev-ending_personal");
    const w = el("div", "who", "★ " + who);
    w.style.color = color;
    div.appendChild(w);
    div.appendChild(el("div", "bubble", ev.content));
    stream.appendChild(div);
    return;
  }

  // speech / act / player_input
  const isPlayerInput = type === "player_input";
  const div = el("div", "ev " + (isPlayerInput ? "ev-player" : type === "act" ? "ev-act" : type === "use_item" ? "ev-item" : "ev-speech"));
  const whoDiv = el("div", "who", isPlayerInput ? "你" : who);
  whoDiv.style.color = isPlayerInput ? "#8fc98f" : color;
  const tag = el("span", "tag " + (type === "act" ? "tag-act" : type === "use_item" ? "tag-item" : "tag-say"), type === "act" ? "动" : type === "use_item" ? "用" : "说");
  whoDiv.prepend(tag);
  div.appendChild(whoDiv);
  div.appendChild(el("div", "bubble", ev.content));
  if (ev.inner) div.appendChild(el("div", "ev-inner-line", "内心：" + ev.inner));
  stream.appendChild(div);
}

/* ---------- 侧栏 ---------- */
function renderSidebar(st) {
  $("side-scene").textContent = st.scene || "";
  $("side-scene-goal").textContent = st.scene_goal ? "全局目标：" + st.scene_goal : "";
  $("side-rating").textContent = st.rating ? "内容分级：" + st.rating : "";
  $("side-round").textContent = st.round ? "当前轮数：" + st.round : "";

  const box = $("side-chars");
  box.textContent = "";
  for (const c of st.characters || []) {
    const item = el("div", "ch-item");
    const head = el("div");
    const nm = el("span", "ch-name", c.name);
    nm.style.color = charColor(c.name);
    head.appendChild(nm);
    if (c.is_player) head.appendChild(el("span", "ch-badge you", "你"));
    if (c.exited) head.appendChild(el("span", "ch-badge out", "已退场"));
    if (c.location) head.appendChild(el("span", "ch-badge loc", "📍" + c.location));
    if (c.source) head.appendChild(el("span", "dim", "　" + c.source));
    item.appendChild(head);
    if (c.mood) item.appendChild(el("div", "ch-line", "心境：" + c.mood));
    if (c.attitudes && Object.keys(c.attitudes).length) {
      item.appendChild(el("div", "ch-line",
        "态度：" + Object.entries(c.attitudes).map(([k, v]) => `${k}：${v}`).join("｜")));
    }
    if (c.intent) item.appendChild(el("div", "ch-line", "意图：" + c.intent));
    if (c.goal) {
      const g = el("div", "ch-line", "目标：" + c.goal + (c.goal_status === "achieved" ? "（已达成）" : c.goal_status === "failed" ? "（已失败）" : ""));
      if (c.goal_status === "achieved") g.classList.add("goal-achieved");
      if (c.goal_status === "failed") g.classList.add("goal-failed");
      item.appendChild(g);
    }
    if (c.props && c.props.length) {
      const chips = el("div", "ch-props");
      for (const p of c.props) chips.appendChild(el("span", "prop-chip", p));
      item.appendChild(chips);
    }
    box.appendChild(item);
  }

  const s = st.stats || {};
  const tk = st.tokens || {};
  let text = Object.keys(s).length
    ? Object.entries(s).map(([k, v]) => `${k}：${v}`).join("　")
    : "（暂无统计）";
  if (tk.total) {
    text += `｜token：${tk.total.toLocaleString()}（prompt ${tk.prompt.toLocaleString()} / completion ${tk.completion.toLocaleString()}）`;
  }
  $("side-stats").textContent = text;
}

/* ---------- 输入区 ---------- */
let menuMode = null;

function setTopStatus(st) {
  const t = $("top-status");
  if (st.status === "running") {
    t.textContent = st.waiting
      ? (st.waiting.type === "menu" ? "⏸ 等待你的决定" : `⏸ 轮到你说台词（${st.waiting.name}）`)
      : "🎭 演绎中……";
  } else if (st.status === "ended") {
    t.textContent = "🌙 已落幕";
  } else {
    t.textContent = "";
  }
}

function renderInputBar(st) {
  const bar = $("input-bar");
  setTopStatus(st);

  if (st.status === "ended") {
    bar.textContent = "";
    if (!endedShown) {
      endedShown = true;
      $("ended-panel").classList.remove("hidden");
      $("ended-reason").textContent = st.ended_reason || "";
      $("epilogue").textContent = st.epilogue || "（尾声生成失败）";
    }
    return;
  }

  const w = st.waiting;
  if (!w) {
    bar.innerHTML = '<div class="waiting-hint"><span class="spin"></span>角色们正在演绎……</div>';
    return;
  }

  bar.textContent = "";
  if (w.type === "character") {
    bar.appendChild(el("div", "waiting-hint", `🎤 轮到「${w.name}」行动 —— 输入台词与内心独白`));
    const sp = document.createElement("textarea");
    sp.rows = 2; sp.placeholder = "台词 / 行动……";
    const inner = document.createElement("textarea");
    inner.rows = 1; inner.placeholder = "内心独白（可选，仅你可见）";
    const row = el("div", "send-row");
    const btn = el("button", "primary", "说出 / 行动 ▶");
    btn.addEventListener("click", () => {
      sendInput({ speech: sp.value, inner: inner.value });
      bar.innerHTML = '<div class="waiting-hint"><span class="spin"></span>演绎中……</div>';
    });
    sp.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); btn.click(); }
    });
    row.appendChild(btn);
    bar.appendChild(sp); bar.appendChild(inner); bar.appendChild(row);
    sp.focus();
    return;
  }

  // 菜单模式
  const row1 = el("div", "menu-row");
  const modes = [
    ["continue", "▶ 继续演绎"],
    ["speech", "💬 发言·行动"],
    ["env", "🌪 环境变动"],
    ["scene", "✏ 修改场景"],
    ["save", "💾 保存本局"],
    ["module", "📦 导出模组"],
    ["end", "🏁 结束本局"],
  ];
  const textWrap = el("div");
  const textBox = document.createElement("textarea");
  textBox.rows = 2; textBox.style.display = "none";
  const sendRow = el("div", "send-row");
  const sendBtn = el("button", "primary", "提交 ▶");
  sendBtn.style.display = "none";
  textWrap.appendChild(textBox); textWrap.appendChild(sendRow);
  sendRow.appendChild(sendBtn);

  function closeText() {
    menuMode = null;
    textBox.style.display = "none"; sendBtn.style.display = "none";
    row1.querySelectorAll("button").forEach((b) => b.classList.remove("active"));
  }

  function openText(mode) {
    menuMode = mode;
    textBox.placeholder = {
      speech: "以你的身份发言 / 描述你的行动……",
      env: "描述环境的变化：天气、突发状况、新登场的人物……",
      scene: "重写场景设定：时间、地点、氛围、新出现的元素……（对全场生效）",
    }[mode] || "";
    textBox.style.display = "block"; sendBtn.style.display = "";
    textBox.focus();
  }

  for (const [act, label] of modes) {
    const b = el("button", "", label);
    b.addEventListener("click", async () => {
      if (act === "continue") { sendInput({ action: "continue", text: "" }); return; }
      if (act === "module") {
        b.disabled = true; b.textContent = "导出中……";
        sendInput({ action: "module" });
        setTimeout(() => { b.disabled = false; b.textContent = label; }, 1500);
        return;
      }
      if (act === "end") {
        if (!b.dataset.confirm) { b.dataset.confirm = "1"; b.textContent = "确认结束？"; return; }
        sendInput({ action: "end" });
        return;
      }
      if (menuMode === act) {
        if (textBox.value.trim()) { sendInput({ action: act, text: textBox.value }); }
        closeText(); textBox.value = "";
        return;
      }
      row1.querySelectorAll("button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      openText(act);
    });
    row1.appendChild(b);
  }
  sendBtn.addEventListener("click", () => {
    if (!menuMode) return;
    sendInput({ action: menuMode, text: textBox.value });
    closeText();
    textBox.value = "";
  });
  bar.appendChild(row1);
  bar.appendChild(textWrap);
}

async function sendInput(obj) {
  try {
    await fetch("/api/input", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(obj),
    });
  } catch (e) { /* 下轮轮询会重渲染 */ }
}

/* ---------- 轮询 ---------- */
async function poll() {
  try {
    const r = await fetch("/api/state?since=" + since);
    const st = await r.json();
    const stick = nearBottom();
    for (const ev of st.events || []) { allEvents.push(ev); renderEvent(ev); }
    if (st.events && st.events.length) since = st.events[st.events.length - 1].i + 1;
    renderSidebar(st);
    renderInputBar(st);
    if (stick) stream.scrollTop = stream.scrollHeight;
  } catch (e) { /* 网络抖动，下轮重试 */ }
}

function startPolling() {
  poll();
  pollTimer = setInterval(poll, 900);
}

/* ---------------- 存档载入 ---------------- */
async function refreshSaves() {
  try {
    const r = await fetch("/api/saves");
    const obj = await r.json();
    const sel = $("sel-save");
    sel.textContent = "";
    const saves = obj.saves || [];
    if (!saves.length) {
      sel.appendChild(new Option("（无存档）", ""));
      return;
    }
    for (const s of saves) {
      sel.appendChild(new Option(
        `${s.saved_at} · 第${s.round}轮 · ${s.scene}（${s.model}）`, s.file));
    }
  } catch (e) { /* 服务器未就绪 */ }
}
$("btn-refresh-saves").addEventListener("click", refreshSaves);
$("btn-load-save").addEventListener("click", async () => {
  const file = $("sel-save").value;
  if (!file) { $("save-msg").textContent = "请先选择一个存档。"; return; }
  try {
    const r = await fetch("/api/load_save", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file }),
    });
    const obj = await r.json();
    if (!r.ok) { $("save-msg").textContent = "读档失败：" + (obj.error || r.status); return; }
    $("setup-view").classList.add("hidden");
    $("game-view").classList.remove("hidden");
    startPolling();
  } catch (e) {
    $("save-msg").textContent = "读档失败：" + e.message;
  }
});
refreshSaves();

/* ---------------- 内心独白开关 & 故事导出 ---------------- */
$("toggle-inner").addEventListener("change", (e) => {
  stream.classList.toggle("hide-inner", !e.target.checked);
});

$("btn-export-story").addEventListener("click", () => {
  if (!allEvents.length) return;
  const st = { scene: $("side-scene").textContent, goal: $("side-scene-goal").textContent,
               rating: $("side-rating").textContent, reason: $("ended-reason").textContent };
  const lines = ["# TALE 桌上剧团 · 剧本文档", "",
    `- 场景：${st.scene}`, `- ${st.rating}`, st.goal ? `- ${st.goal}` : null,
    `- 落幕：${st.reason}`, ""];
  let lastR = -1;
  for (const ev of allEvents) {
    if (ev.round !== lastR) {
      lastR = ev.round;
      lines.push("", `## ${ev.round === 0 ? "开幕" : `第 ${ev.round} 轮`}`);
    }
    const inner = ev.inner ? `\n> *（内心：${ev.inner}）*` : "";
    if (ev.type === "env" || ev.type === "narrator" || ev.type === "narrator_end") {
      lines.push(`> ◇ ${ev.content}`);
    } else if (ev.type === "intent_change" || ev.type === "goal_change") {
      lines.push(`> ☆ ${ev.content}`);
    } else if (ev.type === "ending_personal") {
      lines.push(`> ★ **${ev.actor}**：${ev.content}`);
    } else if (ev.type === "player_input") {
      lines.push(`**玩家**：${ev.content}${inner}`);
    } else {
      const tag = ev.type === "act" ? "动" : ev.type === "use_item" ? "用" : ev.type === "silence" ? "默" : "说";
      lines.push(`**${ev.actor}**（${tag}）：${ev.content}${inner}`);
    }
  }
  lines.push("", "## 尾声", "", $("epilogue").textContent);
  const blob = new Blob([lines.filter((l) => l !== null).join("\n")], { type: "text/markdown;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `TALE_剧本_${new Date().toISOString().slice(0, 16).replace("T", "_").replace(":", "")}.md`;
  a.click();
  URL.revokeObjectURL(a.href);
});

/* ---------------- Token 历史 ---------------- */
async function loadTokenHistory() {
  try {
    const r = await fetch("/api/token_stats");
    const obj = await r.json();
    const recs = obj.records || [];
    const tb = $("token-tbody");
    tb.textContent = "";
    if (!recs.length) {
      $("token-summary").textContent = "暂无历史记录（真实模型对局落幕后自动记录）。";
      return;
    }
    const sum = recs.reduce((a, r) => ({ total: a.total + (r.tokens.total || 0),
                                        prompt: a.prompt + (r.tokens.prompt || 0),
                                        completion: a.completion + (r.tokens.completion || 0) }),
                            { total: 0, prompt: 0, completion: 0 });
    $("token-summary").textContent =
      `共 ${recs.length} 局｜累计 prompt ${sum.prompt.toLocaleString()}｜completion ${sum.completion.toLocaleString()}｜合计 ${sum.total.toLocaleString()} token`;
    for (const r of recs) {
      const tr = document.createElement("tr");
      const cells = [ (r.time || "").replace("T", " "),
                      r.model || "",
                      String(r.rounds ?? ""),
                      String(r.calls ?? ""),
                      (r.tokens.prompt || 0).toLocaleString(),
                      (r.tokens.completion || 0).toLocaleString(),
                      (r.tokens.total || 0).toLocaleString() ];
      for (const c of cells) {
        const td = document.createElement("td");
        td.textContent = c;
        tr.appendChild(td);
      }
      tb.appendChild(tr);
    }
  } catch (e) {
    $("token-summary").textContent = "历史载入失败：" + e.message;
  }
}
$("token-history-box").addEventListener("toggle", (e) => {
  if (e.target.open) loadTokenHistory();
});

/* ---------------- 初始化 ---------------- */
addCharRow();
addCharRow();
syncRatingFromDefault();
updateStall();
