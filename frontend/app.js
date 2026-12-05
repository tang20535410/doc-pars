"use strict";

const $ = (sel) => document.querySelector(sel);
let apiToken = localStorage.getItem("docpars_api_token") || "";
const api = {
  headers() {
    const h = {};
    if (apiToken) h["X-DocPars-Token"] = apiToken;
    return h;
  },
  async json(url, opts = {}) {
    const r = await fetch(url, {
      ...opts,
      headers: { ...this.headers(), ...(opts.headers || {}) },
    });
    if (!r.ok) throw new Error((await r.text()) || r.statusText);
    return r.json();
  },
};

const STATUS_LABEL = {
  uploaded: "待解析",
  queued: "排队中",
  parsing: "解析中",
  review_pending: "待审核",
  reviewing: "审核中",
  reviewed: "已审核",
  failed: "失败",
};

const ALLOWED_EXT = new Set([
  ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff",
  ".docx", ".doc", ".xlsx", ".xls",
]);

let activeId = null;
let pollTimer = null;
let parseWorkers = 5;
let selectedIds = new Set();
let lastDocs = [];
let listQuery = {
  search: "",
  format: "all",
  status: "all",
  severity: "all",
  sort: "time_desc",
};

const HEAVY_FLAGS = new Set([
  "seal_removed_needs_human_check",
  "ai_corrected_needs_review",
  "table_col_inconsistent",
  "table_has_image_cell",
  "garbled",
  "garbled_unfixed",
  "handwriting_recovered",
  "table_cross_page_merged_s11",
]);

function fileExt(name) {
  const i = name.lastIndexOf(".");
  return i >= 0 ? name.slice(i).toLowerCase() : "";
}

function filterAllowed(files) {
  const ok = [];
  const bad = [];
  for (const f of files) {
    if (ALLOWED_EXT.has(fileExt(f.name))) ok.push(f);
    else bad.push(f.name);
  }
  return { ok, bad };
}

function setUploadStatus(msg, isErr) {
  const el = $("#uploadStatus");
  if (!el) return;
  if (!msg) {
    el.hidden = true;
    el.textContent = "";
    el.classList.remove("err");
    return;
  }
  el.hidden = false;
  el.textContent = msg;
  el.classList.toggle("err", !!isErr);
}

function renderMarkdown(md) {
  if (!md) return '<div class="empty">无 Markdown 内容</div>';
  if (window.marked) {
    try {
      const raw = window.marked.parse(md);
      const safe = sanitizeHtml(raw);
      return `<div class="md">${safe}</div>`;
    } catch (e) {}
  }
  const esc = md.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
  return `<pre class="md">${esc}</pre>`;
}

function sanitizeHtml(html) {
  if (!html) return "";
  return window.DOMPurify ? window.DOMPurify.sanitize(html) : escapeHtml(html);
}

function storageUrl(rel) {
  if (!rel) return "";
  const p = String(rel).replace(/\\/g, "/").split("/").map(encodeURIComponent).join("/");
  let url;
  if (p.startsWith("previews/")) url = `/storage/previews/${p.slice("previews/".length)}`;
  else if (p.startsWith("processed/")) url = `/storage/processed/${p.slice("processed/".length)}`;
  else url = `/api/assets/${p}`;
  return apiUrl(url);
}

async function checkConn() {
  const el = $("#conn");
  try {
    const cfg = await fetch("/api/config").then((x) => x.json()).catch(() => ({}));
    if (cfg.auth_required && !apiToken) {
      const t = prompt("已启用 API Token，请输入 X-DocPars-Token：");
      if (t) {
        apiToken = t.trim();
        localStorage.setItem("docpars_api_token", apiToken);
      }
    }
    if (cfg.parse_workers) {
      parseWorkers = cfg.parse_workers;
      const wh = $("#workerHint");
      if (wh) wh.textContent = `${parseWorkers} 路并行解析`;
    }
    const r = await fetch("/api/connectivity", { headers: api.headers() }).then((x) => x.json());
    if (r.ok) {
      el.textContent = "MinerU 已连接";
      el.className = "conn ok";
    } else {
      el.textContent = "MinerU 连接失败";
      el.className = "conn bad";
      el.title = r.error || "";
    }
  } catch (e) {
    el.textContent = "MinerU 连接失败";
    el.className = "conn bad";
  }
}

async function loadList() {
  lastDocs = await api.json("/api/docs");
  renderDocList();
  updateBatchBar(lastDocs);
  const anyParsing = lastDocs.some((d) => d.status === "parsing" || d.status === "queued");
  if (anyParsing && !pollTimer) {
    pollTimer = setInterval(() => {
      loadList();
      if (activeId) selectDoc(activeId, true);
    }, 3000);
  } else if (!anyParsing && pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function docFormatCategory(d) {
  const st = (d.source_type || "").toLowerCase();
  if (st === "pdf") return "pdf";
  if (st === "image") return "image";
  if (st === "word") return "word";
  if (st === "excel") return "excel";
  const ext = fileExt(d.name || "");
  if (ext === ".pdf") return "pdf";
  if ([".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"].includes(ext)) return "image";
  if ([".docx", ".doc"].includes(ext)) return "word";
  if ([".xlsx", ".xls"].includes(ext)) return "excel";
  return "other";
}

function docSeverity(d) {
  const st = d.status || "uploaded";
  if (["uploaded", "queued", "parsing"].includes(st)) return "none";
  const n = d.suspect_blocks || 0;
  const flags = d.flags || [];
  const heavy = flags.some((f) => HEAVY_FLAGS.has(f));
  if (n === 0 && !flags.length) return "none";
  if (n > 3 || heavy) return "high";
  return "low";
}

function isDocBusy(d) {
  if (d && d.busy != null) return !!d.busy;
  const st = d?.status || "uploaded";
  return st === "parsing" || st === "queued" || st === "reviewing";
}

function isBusyStatus(st) {
  return st === "parsing" || st === "queued" || st === "reviewing";
}

function matchesListFilters(d) {
  const q = listQuery.search.trim().toLowerCase();
  if (q) {
    const hay = `${d.name || ""} ${d.doc_id || ""} ${d.source_type || ""}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  if (listQuery.format !== "all" && docFormatCategory(d) !== listQuery.format) return false;
  const st = d.status || "uploaded";
  if (listQuery.status === "busy") {
    if (!isBusyStatus(st)) return false;
  } else if (listQuery.status !== "all" && st !== listQuery.status) {
    return false;
  }
  if (listQuery.severity !== "all" && docSeverity(d) !== listQuery.severity) return false;
  return true;
}

function sortDocs(docs) {
  const arr = [...docs];
  const byTime = (a, b) => String(b.created_at || "").localeCompare(String(a.created_at || ""));
  const byName = (a, b) => (a.name || "").localeCompare(b.name || "", "zh-CN");
  const byIssues = (a, b) => (b.suspect_blocks || 0) - (a.suspect_blocks || 0);
  const byTables = (a, b) => (b.table_count || 0) - (a.table_count || 0);
  switch (listQuery.sort) {
    case "time_asc":
      arr.sort((a, b) => -byTime(a, b));
      break;
    case "issues_desc":
      arr.sort(byIssues);
      break;
    case "issues_asc":
      arr.sort((a, b) => -byIssues(a, b));
      break;
    case "name_asc":
      arr.sort(byName);
      break;
    case "name_desc":
      arr.sort((a, b) => -byName(a, b));
      break;
    case "tables_desc":
      arr.sort(byTables);
      break;
    case "tables_asc":
      arr.sort((a, b) => -byTables(a, b));
      break;
    default:
      arr.sort(byTime);
  }
  return arr;
}

function getVisibleDocs() {
  return sortDocs(lastDocs.filter(matchesListFilters));
}

function renderDocList() {
  const docs = getVisibleDocs();
  const ul = $("#doclist");
  const empty = $("#listempty");
  const hint = $("#listCountHint");
  if (hint) {
    hint.textContent = lastDocs.length
      ? `显示 ${docs.length} / ${lastDocs.length}`
      : "";
  }
  empty.style.display = docs.length ? "none" : "block";
  empty.textContent = lastDocs.length ? "无匹配文档，请调整筛选" : "暂无文档";
  const ids = new Set(lastDocs.map((d) => d.doc_id));
  for (const id of [...selectedIds]) {
    if (!ids.has(id)) selectedIds.delete(id);
  }
  ul.innerHTML = docs
    .map((d) => {
      const st = d.status || "uploaded";
      const sel = selectedIds.has(d.doc_id);
      const busy = isDocBusy(d);
      const sev = docSeverity(d);
      const sevTag =
        sev === "high"
          ? ' · <span class="sev high">重</span>'
          : sev === "low"
            ? ' · <span class="sev low">轻</span>'
            : "";
      return `<li data-id="${d.doc_id}" class="${d.doc_id === activeId ? "active" : ""}${sel ? " selected" : ""}${busy ? " busy" : ""}">
        <input type="checkbox" class="doc-cb" data-id="${d.doc_id}" ${sel ? "checked" : ""} ${busy ? "disabled title=处理中不可选" : ""} />
        <div class="doc-body">
          <div class="name">${escapeHtml(d.name)}</div>
          <div class="meta">
            <span class="badge ${st}">${STATUS_LABEL[st] || st}</span>
            ${d.page_count ? ` · ${d.page_count} 页` : ""}
            ${d.table_count ? ` · ${d.table_count} 表` : ""}
            ${d.suspect_blocks ? ` · 疑问 ${d.suspect_blocks}` : ""}${sevTag}
          </div>
        </div>
      </li>`;
    })
    .join("");
  ul.querySelectorAll("li").forEach((li) => {
    li.querySelector(".doc-body").addEventListener("click", () => selectDoc(li.dataset.id));
    const cb = li.querySelector(".doc-cb");
    cb.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (cb.disabled) return;
      toggleSelect(li.dataset.id, cb.checked);
    });
  });
  updateSelectBar();
}

function updateSelectBar() {
  const bar = $("#selectBar");
  const cnt = $("#selectedCount");
  const selectAll = $("#selectAll");
  if (!bar) return;
  const selectable = getVisibleDocs().filter((d) => !isDocBusy(d));
  bar.hidden = !lastDocs.length;
  if (cnt) cnt.textContent = String(selectedIds.size);
  if (selectAll) {
    selectAll.disabled = !selectable.length;
    selectAll.checked = selectable.length > 0 && selectable.every((d) => selectedIds.has(d.doc_id));
    selectAll.indeterminate =
      selectedIds.size > 0 && !selectable.every((d) => selectedIds.has(d.doc_id));
  }
  const hasSel = selectedIds.size > 0;
  const btnParse = $("#btnDelParse");
  const btnFull = $("#btnDelFull");
  if (btnParse) btnParse.disabled = !hasSel;
  if (btnFull) btnFull.disabled = !hasSel;
}

function toggleSelect(id, on) {
  if (on) selectedIds.add(id);
  else selectedIds.delete(id);
  const li = document.querySelector(`#doclist li[data-id="${id}"]`);
  if (li) {
    li.classList.toggle("selected", on);
    const cb = li.querySelector(".doc-cb");
    if (cb) cb.checked = on;
  }
  updateSelectBar();
}

function toggleSelectAll(on) {
  const selectable = getVisibleDocs().filter((d) => !isDocBusy(d));
  if (on) selectable.forEach((d) => selectedIds.add(d.doc_id));
  else selectable.forEach((d) => selectedIds.delete(d.doc_id));
  renderDocList();
}

function updateBatchBar(docs) {
  const bar = $("#batchBar");
  const cnt = $("#pendingCount");
  if (!bar) return;
  const pending = docs.filter((d) => (d.status || "uploaded") === "uploaded");
  if (pending.length) {
    bar.hidden = false;
    if (cnt) cnt.textContent = String(pending.length);
  } else {
    bar.hidden = true;
  }
}

async function selectDoc(id, silent) {
  activeId = id;
  if (!silent) {
    document.querySelectorAll("#doclist li").forEach((li) =>
      li.classList.toggle("active", li.dataset.id === id)
    );
  }
  const data = await api.json(`/api/docs/${id}`);
  if (activeId === id) renderDetail(data);
}

function apiUrl(path) {
  if (!apiToken) return path;
  const sep = path.includes("?") ? "&" : "?";
  return `${path}${sep}token=${encodeURIComponent(apiToken)}`;
}

function uploadStorageUrl(rec) {
  if (!rec.doc_id) return null;
  return apiUrl(`/api/docs/${rec.doc_id}/original`);
}

function previewPageImgs(rels) {
  if (!rels || !rels.length) return null;
  return rels
    .map((r) => `<img src="${storageUrl(r)}" loading="lazy" draggable="false" />`)
    .join("");
}

function previewUploadedSource(rec, previewPages, previewHtml) {
  const pagesHtml = previewPageImgs(previewPages);
  if (pagesHtml) return pagesHtml;
  if (previewHtml) {
    return `<div class="md preview-html">${sanitizeHtml(previewHtml)}</div>`;
  }
  const url = uploadStorageUrl(rec);
  if (!url) return '<div class="empty">无法定位原件路径</div>';
  const cat = docFormatCategory(rec);
  const name = escapeHtml(rec.name || "原件");
  if (cat === "pdf") {
    return `<div class="empty office-src">
      <p>PDF 预览图生成失败，请下载原件查看。</p>
      <a class="btn" href="${apiUrl(`/api/docs/${rec.doc_id}/original?download=true`)}" download="${name}">下载原件</a>
    </div>`;
  }
  if (cat === "image") {
    return `<img src="${url}" alt="${name}" draggable="false" />`;
  }
  if (cat === "word" || cat === "excel") {
    return `<div class="empty office-src">
      <p>Office 结构预览生成中或失败（.doc/.xls 旧格式请下载原件）。</p>
      <a class="btn" href="${apiUrl(`/api/docs/${rec.doc_id}/original?download=true`)}" download="${name}">下载原件</a>
    </div>`;
  }
  return `<div class="empty office-src">
    <p>该格式无法在浏览器内直接预览。</p>
    <a class="btn" href="${apiUrl(`/api/docs/${rec.doc_id}/original?download=true`)}" download="${name}">下载查看原件</a>
  </div>`;
}

function bindUploadedPreview(rec) {
  panZoomAttach($("#uploadPreviewPane"));
}

function previewImgs(udm, key) {
  const rels = (udm && udm.meta && udm.meta[key]) || [];
  if (rels.length) {
    return rels.map((r) => `<img src="${storageUrl(r)}" loading="lazy" draggable="false" />`).join("");
  }
  if (key === "preview_pages" && udm && udm.meta && udm.meta.source_html) {
    return `<div class="md preview-html">${sanitizeHtml(udm.meta.source_html)}</div>`;
  }
  return '<div class="empty">无源文件预览（Office 文档请下载原件对照）</div>';
}

let panZoomDrag = null;

function panZoomEnsureContent(viewport, contentEl) {
  if (contentEl) {
    contentEl.classList.add("pan-content");
    return contentEl;
  }
  let content = viewport.querySelector(":scope > .pan-content");
  if (!content) {
    content = document.createElement("div");
    content.className = "pan-content";
    while (viewport.firstChild) content.appendChild(viewport.firstChild);
    viewport.appendChild(content);
  }
  return content;
}

function panZoomAttach(viewport, contentEl) {
  if (!viewport) return null;
  viewport.classList.add("pan-viewport");
  const content = panZoomEnsureContent(viewport, contentEl);

  if (!viewport._panZoom) {
    const pz = {
      viewport,
      content,
      scale: 1,
      tx: 16,
      ty: 16,
      apply() {
        this.content.style.transform = `translate(${this.tx}px, ${this.ty}px) scale(${this.scale})`;
      },
      reset() {
        this.scale = 1;
        this.tx = 16;
        this.ty = 16;
        this.apply();
      },
      setHtml(html) {
        this.content.innerHTML = html;
        this.reset();
      },
      zoomAt(clientX, clientY, factor) {
        const rect = viewport.getBoundingClientRect();
        const mx = clientX - rect.left;
        const my = clientY - rect.top;
        const newScale = Math.min(6, Math.max(0.15, this.scale * factor));
        const ratio = newScale / this.scale;
        this.tx = mx - (mx - this.tx) * ratio;
        this.ty = my - (my - this.ty) * ratio;
        this.scale = newScale;
        this.apply();
      },
    };

    viewport.addEventListener(
      "wheel",
      (ev) => {
        ev.preventDefault();
        pz.zoomAt(ev.clientX, ev.clientY, ev.deltaY > 0 ? 0.92 : 1.08);
      },
      { passive: false }
    );

    viewport.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0) return;
      if (ev.target.closest("a, button, input, select, textarea, label")) return;
      ev.preventDefault();
      panZoomDrag = pz;
      pz._lastX = ev.clientX;
      pz._lastY = ev.clientY;
      viewport.classList.add("dragging");
    });

    viewport.addEventListener("dblclick", (ev) => {
      ev.preventDefault();
      pz.reset();
    });

    viewport._panZoom = pz;
  } else {
    viewport._panZoom.content = content;
  }

  viewport._panZoom.reset();
  return viewport._panZoom;
}

if (!window._panZoomGlobalBound) {
  window._panZoomGlobalBound = true;
  window.addEventListener("mousemove", (ev) => {
    if (!panZoomDrag) return;
    panZoomDrag.tx += ev.clientX - panZoomDrag._lastX;
    panZoomDrag.ty += ev.clientY - panZoomDrag._lastY;
    panZoomDrag._lastX = ev.clientX;
    panZoomDrag._lastY = ev.clientY;
    panZoomDrag.apply();
  });
  window.addEventListener("mouseup", () => {
    if (panZoomDrag) {
      panZoomDrag.viewport.classList.remove("dragging");
      panZoomDrag = null;
    }
  });
}

const sourceViewer = {
  open(title, html) {
    const overlay = $("#sourceOverlay");
    const content = $("#sourceContent");
    const titleEl = $("#sourceTitle");
    if (!overlay || !content) return;
    titleEl.textContent = title || "源文件预览";
    content.innerHTML = html;
    overlay.hidden = false;
    panZoomAttach($("#sourceViewport"), content);
  },

  close() {
    const overlay = $("#sourceOverlay");
    if (overlay) overlay.hidden = true;
    $("#sourceContent").innerHTML = "";
  },

  bind() {
    const overlay = $("#sourceOverlay");
    const closeBtn = $("#sourceClose");
    if (!overlay) return;

    closeBtn.addEventListener("click", () => this.close());
    overlay.querySelector(".source-window")?.addEventListener("click", (ev) => ev.stopPropagation());
    overlay.addEventListener("click", (ev) => {
      if (ev.target === overlay) this.close();
    });
    window.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !overlay.hidden) this.close();
    });
    panZoomAttach($("#sourceViewport"), $("#sourceContent"));
  },
};

function openParseFullscreen(rec, udm, preferRepaired) {
  const md =
    preferRepaired && udm.meta && udm.meta.markdown_repaired
      ? udm.meta.markdown_repaired
      : udm.markdown;
  const w = window.open("", "_blank");
  if (!w) return;
  w.document.write(`<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"/>
<title>${escapeHtml(rec.name)} · 解析结果</title>
<style>
body{margin:0;padding:20px 28px;font:14px/1.65 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;color:#1f2329;}
h1{font-size:18px;margin:0 0 16px;}
table{border-collapse:collapse;width:100%;margin:8px 0;}
th,td{border:1px solid #e3e6ea;padding:4px 8px;}
pre{background:#f4f6f9;padding:10px;border-radius:6px;overflow:auto;}
</style></head><body>
<h1>${escapeHtml(rec.name)}</h1>
${renderMarkdown(md)}
</body></html>`);
  w.document.close();
}

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function collectAiBlocks(udm) {
  const out = [];
  if (!udm || !udm.pages) return out;
  for (const pg of udm.pages) {
    for (const b of pg.blocks || []) {
      if ((b.flags || []).includes("ai_corrected_needs_review")) {
        out.push({
          id: b.id,
          type: b.type,
          engine: (b.meta && b.meta.ai_engine) || "AI",
          origHtml: (b.meta && b.meta.original_html) || "",
          origText: (b.meta && b.meta.original_text) || "",
          curHtml: b.html || "",
          curText: b.text || "",
        });
      }
    }
  }
  return out;
}

function renderAiPanel(blocks) {
  const items = blocks.map((b) => {
    const isTable = b.type === "table";
    const orig = isTable ? sanitizeHtml(b.origHtml || "") : escapeHtml(b.origText);
    const cur = isTable ? sanitizeHtml(b.curHtml || "") : escapeHtml(b.curText);
    return `<div class="aiitem">
      <div class="aihead">
        <span class="flag warn">AI 建议 · ${b.engine}</span>
        <span class="hint">${b.id} · ${b.type}</span>
        <span class="spacer"></span>
        <button class="btn green ai-accept" data-bid="${b.id}">采纳</button>
        <button class="btn ai-reject" data-bid="${b.id}">还原原文</button>
      </div>
      <div class="aidiff">
        <div class="aiside aiorig"><div class="lbl">原文 (OCR)</div><div class="box">${orig || '<span class="hint">（空）</span>'}</div></div>
        <div class="aiside ainew"><div class="lbl">AI 修复</div><div class="box">${cur || '<span class="hint">（空）</span>'}</div></div>
      </div>
    </div>`;
  }).join("");
  return `<details class="aipanel" open>
    <summary>AI 修复建议 (${blocks.length}) — 请逐条核对后「采纳」或「还原原文」</summary>
    ${items}
  </details>`;
}

function renderDetail(data) {
  const rec = data.record;
  const udm = data.udm;
  const st = rec.status || "uploaded";
  const detail = $("#detail");

  if (st === "uploaded") {
    const previewPages = data.preview_pages;
    const previewHtml = data.preview_html;
    const pageCount = previewPages && previewPages.length ? previewPages.length : 0;
    const srcHtml = previewUploadedSource(rec, previewPages, previewHtml);
    detail.innerHTML = `
      <div class="toolbar">
        <b>${escapeHtml(rec.name)}</b>
        <span class="badge ${st}">${STATUS_LABEL[st]}</span>
        <span class="spacer"></span>
        <label class="hint"><input type="checkbox" id="deseal" checked /> 解析前去印章</label>
        <button class="btn primary" id="btnParse">开始解析</button>
      </div>
      <div class="upload-preview-wrap">
        <div class="col upload-preview">
          <div class="head">
            <span>原件预览 <span class="hint">（滚轮缩放 · 拖拽 · 双击重置${pageCount ? ` · 共 ${pageCount} 页` : ""}）</span></span>
          </div>
          <div class="pan-viewport" id="uploadPreviewPane">${srcHtml}</div>
        </div>
        <div class="col upload-side">
          <div class="head"><span>解析</span></div>
          <div class="upload-side-body">
            <p class="hint">尚未解析。确认原件无误后，点击「开始解析」入队（最多 ${parseWorkers} 路并行）。</p>
            ${rec.size ? `<p class="hint">文件大小：${(rec.size / 1024).toFixed(1)} KB</p>` : ""}
          </div>
        </div>
      </div>`;
    $("#btnParse").addEventListener("click", () => doParse(rec.doc_id));
    bindUploadedPreview(rec);
    return;
  }

  if (st === "parsing" || st === "queued" || (st === "reviewing" && rec.busy)) {
    const msg =
      st === "queued"
        ? "已排队，等待 worker 处理…"
        : st === "reviewing"
          ? "正在运行修复脚本…"
          : `正在解析（最多 ${parseWorkers} 路并行）…`;
    detail.innerHTML = `<div class="toolbar"><b>${escapeHtml(rec.name)}</b>
      <span class="badge ${st}">${STATUS_LABEL[st] || st}</span></div>
      <div class="empty">${msg}页面会自动刷新。</div>`;
    return;
  }

  if (st === "failed") {
    detail.innerHTML = `<div class="toolbar"><b>${escapeHtml(rec.name)}</b>
      <span class="badge failed">失败</span>
      <span class="spacer"></span>
      <button class="btn" id="btnReParse">重试</button></div>
      <pre class="md">${escapeHtml(rec.error || "未知错误")}</pre>`;
    $("#btnReParse").addEventListener("click", () => doParse(rec.doc_id));
    return;
  }

  // review_pending / reviewed
  const flags = (udm && udm.flags) || [];
  const sealNote = flags.includes("seal_removed_needs_human_check")
    ? '<div class="note">⚠ 已执行去印章，被遮挡笔画为推测填充，请务必人工核对。</div>'
    : "";
  const flagHtml = flags.length
    ? `<div class="flags">${flags.map((f) => `<span class="flag ${f.includes("seal") ? "warn" : ""}">${escapeHtml(f)}</span>`).join("")}</div>`
    : '<span class="hint">无质检告警</span>';

  const hasDeseal = udm && udm.meta && (udm.meta.deseal_pages || []).length;
  const hasRepaired = udm && udm.meta && udm.meta.markdown_repaired;
  const repairedWith = (udm && udm.meta && udm.meta.repaired_with) || [];
  const leftKey = "preview_pages";
  const aiBlocks = collectAiBlocks(udm);
  const aiPanel = aiBlocks.length ? renderAiPanel(aiBlocks) : "";

  const canReject = !rec.busy && st !== "uploaded";
  const rejectBtnHtml = canReject
    ? '<button class="btn danger" id="btnReject" title="清除解析/修复结果，重置为待解析">驳回（重置待解析）</button>'
    : "";

  detail.innerHTML = `
    <div class="toolbar">
      <b>${rec.name}</b>
      <span class="badge ${st}">${STATUS_LABEL[st] || st}</span>
      ${flagHtml}
      <span class="spacer"></span>
      ${rejectBtnHtml}
      <button class="btn" id="btnRepair">运行修复 (S11/S2–S7)</button>
      <button class="btn" id="btnAIRepair" title="qwen3-vl-plus 视觉重读表格 + deepseek 修乱码，按量计费">AI 修复 (S9/S10)</button>
      <button class="btn" id="btnFull">新标签页全屏</button>
      <button class="btn" id="btnExport">导出 MD/JSON</button>
      ${st === "reviewed" ? "" : '<button class="btn green" id="btnReview">确认已审核</button>'}
    </div>
    ${sealNote}
    ${repairedWith.length ? `<div class="hint">已运行修复脚本：${repairedWith.join(", ")}</div>` : ""}
    ${aiPanel}
    <div class="compare">
      <div class="col">
        <div class="head">
          <span>左：源文件预览 <span class="hint">（滚轮缩放 · 拖拽 · 双击重置）</span></span>
          ${hasDeseal ? '<span class="spacer"></span><label class="hint"><input type="checkbox" id="toggleDeseal" /> 显示去章后</label>' : ""}
        </div>
        <div class="pan-viewport" id="leftPane">${previewImgs(udm, leftKey)}</div>
      </div>
      <div class="col">
        <div class="head">
          <span>右：解析结果 <span class="hint">（滚轮缩放 · 拖拽 · 双击重置）</span></span>
          <span class="spacer"></span>
          <select id="rightSel" class="btn" style="padding:2px 6px;">
            <option value="parsed">解析结果</option>
            ${hasRepaired ? '<option value="repaired" selected>处理后 (修复)</option>' : ""}
          </select>
        </div>
        <div class="pan-viewport" id="rightPane">${renderMarkdown(hasRepaired ? udm.meta.markdown_repaired : (udm && udm.markdown))}</div>
      </div>
    </div>`;

  $("#btnExport").addEventListener("click", async () => {
    const r = await api.json(`/api/docs/${rec.doc_id}/export`, { method: "POST" });
    alert("已导出:\n" + r.markdown + "\n" + r.udm);
  });
  $("#btnFull").addEventListener("click", () => {
    const preferRepaired = $("#rightSel") && $("#rightSel").value === "repaired";
    openParseFullscreen(rec, udm, preferRepaired);
  });
  panZoomAttach($("#leftPane"));
  panZoomAttach($("#rightPane"));
  const reviewBtn = $("#btnReview");
  if (reviewBtn)
    reviewBtn.addEventListener("click", async () => {
      try {
        await api.json(`/api/docs/${rec.doc_id}/review`, { method: "POST" });
      } catch (e) {
        const msg = String(e.message || e);
        if (msg.includes("422") || msg.includes("校验")) {
          if (!confirm("校验未通过，仍要强制确认已审核？（等同 export 的 force）")) return;
          await api.json(`/api/docs/${rec.doc_id}/review?force=true`, { method: "POST" });
        } else {
          alert(msg);
          return;
        }
      }
      await loadList();
      await selectDoc(rec.doc_id);
    });
  const rejectBtn = $("#btnReject");
  if (rejectBtn)
    rejectBtn.addEventListener("click", () => doReject(rec.doc_id));
  const toggle = $("#toggleDeseal");
  if (toggle)
    toggle.addEventListener("change", () => {
      const key = toggle.checked ? "deseal_pages" : "preview_pages";
      const pz = $("#leftPane")._panZoom;
      if (pz) pz.setHtml(previewImgs(udm, key));
      else {
        $("#leftPane").innerHTML = previewImgs(udm, key);
        panZoomAttach($("#leftPane"));
      }
    });
  const rightSel = $("#rightSel");
  if (rightSel)
    rightSel.addEventListener("change", () => {
      const md = rightSel.value === "repaired" ? udm.meta.markdown_repaired : udm.markdown;
      const pz = $("#rightPane")._panZoom;
      if (pz) pz.setHtml(renderMarkdown(md));
      else {
        $("#rightPane").innerHTML = renderMarkdown(md);
        panZoomAttach($("#rightPane"));
      }
    });
  async function runRepair(btn, label, body) {
    btn.disabled = true;
    const prev = btn.textContent;
    btn.textContent = label;
    let jobId = null;
    try {
      const res = await api.json(`/api/docs/${rec.doc_id}/repair`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      jobId = res.job_id;
    } catch (e) {
      btn.disabled = false;
      btn.textContent = prev;
      alert(String(e.message || e));
      return;
    }
    const poll = setInterval(async () => {
      try {
        const j = await api.json(`/api/jobs/${jobId}`);
        if (j.status === "done" || j.status === "failed") {
          clearInterval(poll);
          btn.disabled = false;
          btn.textContent = prev;
          await loadList();
          await selectDoc(rec.doc_id);
        }
      } catch (_) {
        clearInterval(poll);
        btn.disabled = false;
        btn.textContent = prev;
      }
    }, 1500);
  }

  const repairBtn = $("#btnRepair");
  if (repairBtn)
    repairBtn.addEventListener("click", () => runRepair(repairBtn, "修复中…", {}));

  const aiBtn = $("#btnAIRepair");
  if (aiBtn)
    aiBtn.addEventListener("click", () => {
      if (!confirm("AI 修复将调用 qwen3-vl-plus / deepseek-v4-pro（按 token 计费），仅处理质检标记的可疑块。继续？"))
        return;
      runRepair(aiBtn, "AI 修复中…", { scripts: ["s10", "s9"], confirm_ai: true });
    });

  detail.querySelectorAll(".ai-accept").forEach((btn) =>
    btn.addEventListener("click", () => resolveBlock(rec.doc_id, btn.dataset.bid, "accept")));
  detail.querySelectorAll(".ai-reject").forEach((btn) =>
    btn.addEventListener("click", () => resolveBlock(rec.doc_id, btn.dataset.bid, "reject")));
}

async function resolveBlock(docId, blockId, action) {
  await api.json(`/api/docs/${docId}/blocks/${blockId}/resolve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action }),
  });
  await loadList();
  await selectDoc(docId);
}

async function doReject(docId) {
  if (!confirm("确定驳回？将清除解析/修复结果并重置为「待解析」（保留原件）。")) return;
  try {
    await api.json(`/api/docs/${docId}/reject`, { method: "POST" });
    selectedIds.delete(docId);
    await loadList();
    await selectDoc(docId);
  } catch (e) {
    alert(String(e.message || e));
  }
}

async function doDelete(mode) {
  const ids = [...selectedIds];
  if (!ids.length) return;
  const label = mode === "full" ? "删除文件（含原件与记录）" : "删除解析数据（保留原件）";
  if (!confirm(`确定对 ${ids.length} 个文档执行「${label}」？此操作不可撤销。`)) return;

  const btnParse = $("#btnDelParse");
  const btnFull = $("#btnDelFull");
  if (btnParse) btnParse.disabled = true;
  if (btnFull) btnFull.disabled = true;
  try {
    const r = await api.json("/api/docs/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ doc_ids: ids, mode }),
    });
    const failed = (r.results || []).filter((x) => !x.ok);
    const busy = failed.filter((x) => x.reason === "busy");
    let msg = `已处理 ${r.deleted}/${r.requested}`;
    if (busy.length) msg += `，${busy.length} 个处理中已跳过`;
    setUploadStatus(msg, failed.length > busy.length);
    selectedIds.clear();
    if (mode === "full" && activeId && ids.includes(activeId)) {
      activeId = null;
      $("#detail").innerHTML = '<div class="empty">从左侧选择一个文档查看解析结果并审核</div>';
    } else if (mode === "parse_data" && activeId && ids.includes(activeId)) {
      await selectDoc(activeId);
    }
    await loadList();
  } catch (e) {
    setUploadStatus(String(e.message || e), true);
  } finally {
    updateSelectBar();
  }
}

async function doParseBatch(docIds) {
  const deseal = $("#batchDeseal") ? $("#batchDeseal").checked : true;
  const body = { deseal };
  if (docIds && docIds.length) body.doc_ids = docIds;
  const btn = $("#btnParseAll");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "入队中…";
  }
  try {
    const r = await api.json("/api/parse/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    setUploadStatus(`已入队 ${r.queued} 个解析任务`, false);
    await loadList();
    if (activeId) await selectDoc(activeId, true);
    return r;
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "全部入队解析";
    }
  }
}

async function doParse(id) {
  const deseal = $("#deseal") ? $("#deseal").checked : true;
  await api.json(`/api/docs/${id}/parse?deseal=${deseal}`, { method: "POST" });
  await loadList();
  await selectDoc(id, true);
}

async function uploadFiles(fileList) {
  const { ok, bad } = filterAllowed(Array.from(fileList || []));
  if (!ok.length) {
    setUploadStatus(
      bad.length ? `不支持的格式: ${bad.slice(0, 3).join(", ")}${bad.length > 3 ? "…" : ""}` : "未选择有效文件",
      true
    );
    return;
  }
  if (bad.length) {
    setUploadStatus(`已跳过 ${bad.length} 个不支持格式`, true);
  } else {
    setUploadStatus(`正在上传 ${ok.length} 个文件…`, false);
  }
  const fd = new FormData();
  for (const f of ok) fd.append("files", f);
  try {
    const r = await api.json("/api/upload/batch", { method: "POST", body: fd });
    const msg = `已上传 ${r.uploaded} 个` + (r.errors && r.errors.length ? `，跳过 ${r.errors.length} 个` : "");
    setUploadStatus(msg + " · 可点「全部入队解析」", false);
    await loadList();
    if (r.records && r.records.length) await selectDoc(r.records[r.records.length - 1].doc_id);
  } catch (e) {
    setUploadStatus(String(e.message || e), true);
  }
}

async function uploadFile(file) {
  await uploadFiles([file]);
}

// 事件绑定
function bindUpload() {
  const drop = $("#drop");
  const input = $("#file");
  drop.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    if (input.files && input.files.length) uploadFiles(input.files);
    input.value = "";
  });
  ["dragover", "dragenter"].forEach((e) =>
    drop.addEventListener(e, (ev) => {
      ev.preventDefault();
      drop.classList.add("drag");
    })
  );
  ["dragleave", "drop"].forEach((e) =>
    drop.addEventListener(e, (ev) => {
      ev.preventDefault();
      drop.classList.remove("drag");
    })
  );
  drop.addEventListener("drop", (ev) => {
    if (ev.dataTransfer.files && ev.dataTransfer.files.length) {
      uploadFiles(ev.dataTransfer.files);
    }
  });
}

const parseAllBtn = $("#btnParseAll");
if (parseAllBtn) parseAllBtn.addEventListener("click", () => doParseBatch());

const selectAllCb = $("#selectAll");
if (selectAllCb) {
  selectAllCb.addEventListener("change", () => toggleSelectAll(selectAllCb.checked));
}
const delParseBtn = $("#btnDelParse");
if (delParseBtn) delParseBtn.addEventListener("click", () => doDelete("parse_data"));
const delFullBtn = $("#btnDelFull");
if (delFullBtn) delFullBtn.addEventListener("click", () => doDelete("full"));

function bindListToolbar() {
  const search = $("#listSearch");
  if (search) {
    search.addEventListener("input", () => {
      listQuery.search = search.value;
      renderDocList();
    });
  }
  const sort = $("#listSort");
  if (sort) {
    sort.addEventListener("change", () => {
      listQuery.sort = sort.value;
      renderDocList();
    });
  }
  function bindChipGroup(id, key) {
    const g = document.getElementById(id);
    if (!g) return;
    g.querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        g.querySelectorAll(".chip").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        listQuery[key] = btn.dataset.v;
        renderDocList();
      });
    });
  }
  bindChipGroup("filterFormat", "format");
  bindChipGroup("filterStatus", "status");
  bindChipGroup("filterSeverity", "severity");
}

$("#refresh").addEventListener("click", loadList);
bindUpload();
bindListToolbar();
sourceViewer.bind();
checkConn();
loadList();
