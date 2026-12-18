"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const STATUS = { queued: "排隊中", running: "搜尋中", completed: "完成", partial: "中斷(可續跑)", failed: "失敗", cancelled: "已中止" };
let me = null, pollTimer = null, openTask = null;

async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", ...opts });
  if (r.status === 401) { showLogin(); throw new Error("請先登入"); }
  const ct = r.headers.get("content-type") || "";
  const body = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(body.detail || body || r.statusText);
  return body;
}

function showLogin() { $("#loginView").hidden = false; $("#appView").hidden = true; $("#who").hidden = true; }

async function boot() {
  try { me = await api("/api/me"); } catch { return; }
  $("#loginView").hidden = true; $("#appView").hidden = false; $("#who").hidden = false;
  $("#whoName").textContent = `${me.display_name}（${me.role === "admin" ? "管理者" : "成員"}）`;
  $("#adminTab").hidden = me.role !== "admin"; $("#allWrap").hidden = me.role !== "admin";
  const meta = await api("/api/meta");
  $("#maxN").textContent = meta.max_task_size;
  $("#cityBox").innerHTML = meta.cities.map((c) => `<label><input type="checkbox" value="${c}">${c}</label>`).join("");
  $("#metaHint").textContent = meta.registry_rows
    ? `候選資料：稅籍登記快照 ${meta.registry_snapshot}（${meta.registry_rows.toLocaleString()} 筆）；郵遞區號：六碼規則 ${meta.postal_rows.toLocaleString()} 筆、三碼區域 ${meta.zip3_rows} 個`
    : "尚未匯入稅籍登記快照，請管理者先匯入後再搜尋。";
}

$("#loginForm").addEventListener("submit", async (e) => {
  e.preventDefault(); $("#loginErr").textContent = "";
  try { await api("/api/login", { method: "POST", body: new FormData(e.target) }); boot(); }
  catch (err) { $("#loginErr").textContent = err.message; }
});
$("#pwBtn").addEventListener("click", async () => {
  const old_password = prompt("目前密碼"); if (!old_password) return;
  const new_password = prompt("新密碼（至少 8 碼）"); if (!new_password) return;
  try { await api("/api/me/password", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ old_password, new_password }) }); alert("密碼已更新"); }
  catch (err) { alert(err.message); }
});
$("#logoutBtn").addEventListener("click", async () => { await api("/api/logout", { method: "POST" }); location.reload(); });

$$(".tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
function switchTab(name) {
  $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  ["search", "history", "admin"].forEach((t) => ($("#tab-" + t).hidden = t !== name));
  clearInterval(pollTimer);
  if (name === "history") { loadTasks(); pollTimer = setInterval(loadTasks, 3000); }
  if (name === "admin") loadAdmin();
}

$$(".quick button").forEach((b) => b.addEventListener("click", () => {
  const set = new Set(b.dataset.preset.split(",").filter(Boolean));
  $$("#cityBox input").forEach((i) => (i.checked = set.has(i.value)));
}));

$("#taskForm").addEventListener("submit", async (e) => {
  e.preventDefault(); $("#taskErr").textContent = "";
  const cities = $$("#cityBox input:checked").map((i) => i.value);
  const f = new FormData(e.target);
  if (!cities.length) { $("#taskErr").textContent = "請至少選擇一個縣市"; return; }
  try {
    const r = await api("/api/tasks", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cities, industry: f.get("industry"), target: Number(f.get("target")) }) });
    openTask = r.id; switchTab("history");
  } catch (err) { $("#taskErr").textContent = err.message; }
});

async function loadTasks() {
  const all = $("#showAll").checked ? "?all=true" : "";
  const tasks = await api("/api/tasks" + all);
  $("#taskRows").innerHTML = tasks.map((t) => {
    const pct = Math.round((t.progress_done / t.target) * 100);
    return `<tr><td>${t.id}</td><td>${esc(t.created_at)}<br><span class="hint">${esc(t.owner)}</span></td>
      <td>${esc(t.cities.join("、"))}</td><td>${esc(t.industry)}</td>
      <td><div class="bar"><i style="width:${pct}%"></i></div><span class="hint">${t.progress_done}/${t.target}，已查核 ${t.progress_examined}</span></td>
      <td><span class="badge ${t.status}">${STATUS[t.status] || t.status}</span><br><span class="hint">${esc(t.message || "")}</span></td>
      <td>${actions(t)}</td></tr>`;
  }).join("") || `<tr><td colspan="7" class="hint">尚無搜尋紀錄</td></tr>`;
  if (openTask) showDetail(openTask);
}
function actions(t) {
  const a = [`<button class="link" onclick="showDetail(${t.id})">檢視</button>`];
  if (["completed", "partial", "cancelled"].includes(t.status)) a.push(`<a href="/api/tasks/${t.id}/excel">下載Excel</a>`);
  if (["queued", "running", "partial"].includes(t.status)) a.push(`<button class="link" onclick="act(${t.id},'cancel')">中止</button>`);
  if (["partial", "failed"].includes(t.status)) a.push(`<button class="link" onclick="act(${t.id},'resume')">續跑</button>`);
  return a.join(" ");
}
async function act(id, what) { await api(`/api/tasks/${id}/${what}`, { method: "POST" }); loadTasks(); }
$("#showAll").addEventListener("change", loadTasks);

async function showDetail(id) {
  openTask = id;
  const t = await api(`/api/tasks/${id}`);
  const ex = Object.entries(t.excluded || {}).map(([k, v]) => `${{ crm: "正式CRM已有", history: "歷史名單", delivered: "平台已交付", reserved: "其他任務保留中" }[k] || k} ${v}`).join("、") || "0";
  const rj = Object.entries(t.rejected || {}).map(([k, v]) => `${esc(k)} ${v}`).join("；") || "無";
  const s = t.dedup_scope || {};
  const rows = (t.results || []).map((r, i) => `<tr><td>${i + 1}</td><td>${esc(r.ubn)}</td><td>${esc(r.name)}</td><td>${esc(r.zip)}${r.zip_precision === "3碼" ? "<span class=miss>(3碼)</span>" : ""}</td>
    <td>${esc(r.address)}</td><td>${esc(r.phone) || "<span class=miss>未查得</span>"}</td><td>${esc(r.email) || "<span class=miss>未查得</span>"}</td><td>${r.tier}</td><td>${r.completeness}%</td></tr>`).join("");
  $("#detail").hidden = false;
  $("#detail").innerHTML = `<h3>任務 #${t.id}：${esc(t.cities.join("、"))}／${esc(t.industry)}</h3>
    <p class="hint">交付 ${t.results.length}/${t.target}（A Email+電話 ${t.tiers?.A ?? "-"}、B 僅Email ${t.tiers?.B ?? "-"}、C 僅電話 ${t.tiers?.C ?? "-"}）；候選池 ${t.candidate_pool ?? "-"}；已排除：${ex}<br>
    未入選：${rj}<br>去重範圍：正式CRM A欄 ${s.crm_ubns ?? 0} 筆（同步 ${esc(s.crm_synced_at || "未同步")}）、歷史 ${s.history_ubns ?? 0}、平台已交付 ${s.platform_delivered ?? 0}</p>
    <div class="results"><table class="list"><thead><tr><th>#</th><th>統編</th><th>公司名稱</th><th>郵碼</th><th>地址</th><th>電話</th><th>Email</th><th>等級</th><th>完整度</th></tr></thead><tbody>${rows || '<tr><td colspan="9" class="hint">尚無結果</td></tr>'}</tbody></table></div>`;
}

async function loadAdmin() {
  const st = await api("/api/admin/status");
  $("#adminStatus").innerHTML = `稅籍登記快照：${st.registry_snapshot || "未匯入"}（${st.registry_rows.toLocaleString()} 筆）<br>
    郵遞區號規則：${st.postal_rows.toLocaleString()} 筆；公開名錄聯絡資料：${st.directory_rows} 筆<br>
    正式CRM A欄統編（唯讀鏡像）：${st.crm.count} 筆，同步：${esc(st.crm.at || "未同步")}；寫入：${st.crm.write_enabled ? "已啟用" : "停用（唯讀）"}<br>
    平台已交付統編：${st.dedup.platform_delivered}；歷史名單：${st.dedup.history_ubns}；保留中：${st.reservations}`;
  const users = await api("/api/admin/users");
  $("#userRows").innerHTML = users.map((u) => `<tr><td>${esc(u.username)}</td><td>${esc(u.display_name)}</td><td>${u.role === "admin" ? "管理者" : "成員"}</td>
    <td>${u.active ? "啟用" : "停用"}</td><td>${u.id === me.id ? "" : `<button class="link" onclick="toggleUser(${u.id},${u.active ? "false" : "true"})">${u.active ? "停用" : "啟用"}</button>`}</td></tr>`).join("");
}
async function toggleUser(id, active) { const f = new FormData(); f.set("active", active); await api(`/api/admin/users/${id}/active`, { method: "POST", body: f }); loadAdmin(); }
$("#userForm").addEventListener("submit", async (e) => {
  e.preventDefault(); const f = Object.fromEntries(new FormData(e.target));
  try { await api("/api/admin/users", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(f) }); e.target.reset(); loadAdmin(); }
  catch (err) { alert(err.message); }
});
$$(".imports form").forEach((form) => form.addEventListener("submit", async (e) => {
  e.preventDefault(); const btn = $("button", form); btn.disabled = true; btn.textContent = "匯入中…";
  try { const r = await api(form.dataset.endpoint, { method: "POST", body: new FormData(form) }); alert("完成：" + JSON.stringify(r)); loadAdmin(); }
  catch (err) { alert(err.message); } finally { btn.disabled = false; btn.textContent = "匯入"; }
}));

boot().then(() => { if (!me) showLogin(); });
