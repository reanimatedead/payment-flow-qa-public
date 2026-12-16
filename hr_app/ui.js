// Served as /ui/app.js: a separate file so the CSP can stay default-src 'self' (no inline scripts).
// All text is inserted with textContent (never innerHTML): names and comments are user data.
let token = "";
// The list arrives one page at a time (50 rows). `list` is the state of the list on screen; a new
// login or search replaces it with a fresh object, so a page that arrives for an older list is dropped
// (two quick logins can no longer mix their results). `loading` stops a double click on
// "もっと見る" from asking for the same page twice.
let list = { q: "", nextOffset: null, loading: false };
const $ = (id) => document.querySelector(`[data-testid="${id}"]`);
const api = (path) => fetch(path, { headers: { Authorization: `Bearer ${token}` } });

async function login() {
  token = $("token").value.trim();
  $("search").value = "";
  const ok = await startList("");
  $("me").textContent = ok ? "ログイン済み" : "ログインできません";
}

function startList(q) {
  list = { q, nextOffset: 0, loading: false };
  $("employees").replaceChildren();
  $("more").hidden = true;
  $("list-status").textContent = "";
  return loadPage();
}

async function loadPage() {
  const mine = list;
  if (mine.loading || mine.nextOffset === null) return true;
  mine.loading = true;
  $("more").disabled = true;
  const params = new URLSearchParams({ offset: String(mine.nextOffset) });
  if (mine.q) params.set("q", mine.q);
  let page = null;
  try {
    const res = await api(`/api/employees?${params}`);
    if (res.ok) page = await res.json();
  } catch { page = null; }
  if (mine !== list) return true;  // a newer login or search replaced this list meanwhile
  mine.loading = false;
  $("more").disabled = false;
  if (page === null) {
    // Keep the button so the user can retry this same page.
    $("list-status").textContent = "読み込みに失敗しました。もう一度お試しください。";
    $("more").hidden = mine.nextOffset === 0;
    return false;
  }
  mine.nextOffset = page.next_offset;
  $("more").hidden = mine.nextOffset === null;
  $("list-status").textContent = page.narrow_with_search ? "表示できる上限です。名前で検索して絞り込んでください。" : "";
  const body = $("employees");
  for (const e of page.employees) {
    const tr = document.createElement("tr");
    tr.dataset.employeeId = e.id;
    for (const v of [e.name, e.department, e.role]) {
      const td = document.createElement("td"); td.textContent = v; tr.append(td);
    }
    const td = document.createElement("td");
    const btn = document.createElement("button");
    btn.textContent = "見る";
    btn.addEventListener("click", () => openEvaluations(e.id));
    td.append(btn); tr.append(td); body.append(tr);
  }
  return true;
}

async function openEvaluations(employeeId) {
  const items = $("evaluations"), status = $("evaluation-status");
  items.replaceChildren(); status.className = ""; status.textContent = "";
  const res = await api(`/api/employees/${encodeURIComponent(employeeId)}/evaluations`);
  if (res.status === 403) { status.className = "error"; status.textContent = "閲覧権限がありません"; return; }
  if (res.status === 404) { status.className = "error"; status.textContent = "見つかりません"; return; }
  if (!res.ok) { status.className = "error"; status.textContent = "エラー"; return; }
  for (const ev of (await res.json()).evaluations) {
    const li = document.createElement("li");
    li.textContent = `${ev.period} 評点 ${ev.score}：${ev.comment}`;
    items.append(li);
  }
  status.textContent = "表示中";
}

$("login").addEventListener("click", login);
$("more").addEventListener("click", loadPage);
$("search-button").addEventListener("click", () => startList($("search").value.trim()));
$("open-evaluations").addEventListener("click", () => openEvaluations($("employee-id").value.trim()));
