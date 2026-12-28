const LAYER_COLORS = {
  frontend: "#b877d9",
  api: "#5794f2",
  core: "#73bf69",
  script: "#ff9830",
  test: "#667085",
};

const state = {
  repos: [],
  curated: {},
  activeRepo: "",
  graphData: { nodes: [], edges: [] },
  doctorData: null,
  evalData: null,
  nodePos: {},
  viewBox: { x: 0, y: 0, w: 1240, h: 600 },
  pan: null,
  dragNode: null,
  diving: false, // False by default -> wheel scrolls PAGE normally! True -> zooms/pans Galaxy!
  activeLayer: "all",
  activeSev: "all",
  selectedNodeId: null,
  pulses: [],
  rafId: null,
  animOn: true,
};

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");

let toastTimer = null;
function toast(msg) {
  const el = $("toast"); el.textContent = msg; el.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { el.hidden = true; }, 2500);
}

/* Tabs */
document.querySelectorAll(".tab").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
function switchTab(target) {
  document.querySelectorAll(".tab").forEach((t) => {
    const act = t.dataset.tab === target;
    t.classList.toggle("active", act);
    t.setAttribute("aria-selected", String(act));
  });
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `tab-${target}`));
  if (target === "doctor" && state.doctorData) renderDoctor();
  if (target === "eval") loadEvalAndRepos();
}

/* Native Windows Folder Picker (accessible from header OR Eval & Load Repo tab!) */
async function triggerFolderBrowse(autoScan = false) {
  try {
    const res = await fetch("/api/repos/browse", { method: "POST" });
    const d = await res.json();
    if (!res.ok) { toast(d.error || "Could not open folder picker."); return; }
    if (d.cancelled || !d.path) return;
    $("customRepoPath").value = d.path;
    if (autoScan) {
      await scanRepoPath(d.path);
    } else {
      toast(`Selected: ${d.path}`);
    }
  } catch (err) {
    toast(`Browse failed: ${err.message}`);
  }
}

$("quickBrowseBtn").addEventListener("click", () => triggerFolderBrowse(true));
$("browseFolderBtn").addEventListener("click", () => triggerFolderBrowse(false));

async function scanRepoPath(path) {
  $("scanRepoError").hidden = true;
  $("scanRepoOk").hidden = true;
  const res = await fetch("/api/repos/scan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
  const d = await res.json();
  if (!res.ok) {
    $("scanRepoError").textContent = d.error || "Scan failed.";
    $("scanRepoError").hidden = false;
    toast(d.error || "Scan failed.");
    return;
  }
  $("scanRepoOk").textContent = `Loaded ${d.repo.label}: ${d.repo.node_count} symbols, ${d.repo.edge_count} edges, Health ${d.repo.health_score}/100!`;
  $("scanRepoOk").hidden = false;
  await loadEvalAndRepos();
  await selectRepo(d.repo.id);
  switchTab("galaxy");
  toast(`Loaded ${d.repo.label}!`);
}

/* Dive Into Galaxy vs Page Scroll Separation */
function setDiveMode(on) {
  state.diving = Boolean(on);
  $("galaxyPanel").classList.toggle("diving", state.diving);
  $("galaxyStage").classList.toggle("diving", state.diving);
  const btn = $("diveToggleBtn");
  btn.classList.toggle("active", state.diving);
  btn.textContent = state.diving ? "✕ Exit Galaxy (Esc)" : "⌖ Dive Into Galaxy";
  const badge = $("diveStatusBadge");
  badge.classList.toggle("diving", state.diving);
  badge.textContent = state.diving ? "Interactive Zoom / Pan" : "Page Scroll Mode";
  $("galaxyHint").innerHTML = state.diving
    ? "Galaxy locked: Scroll to zoom · Drag background to pan · Drag nodes · Press <strong>Esc</strong> to return to page scroll"
    : "Scroll normally to scroll page · Click <strong>Dive Into Galaxy</strong> (or Ctrl+Scroll) to zoom &amp; pan";
}

$("diveToggleBtn").addEventListener("click", () => setDiveMode(!state.diving));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && state.diving) setDiveMode(false);
});

function zoomBy(factor, cx = null, cy = null) {
  const v = state.viewBox;
  const ax = cx !== null ? cx : v.x + v.w / 2;
  const ay = cy !== null ? cy : v.y + v.h / 2;
  const nw = Math.max(360, Math.min(2800, v.w * factor));
  const nh = Math.max(180, Math.min(1450, v.h * factor));
  v.x = ax - ((ax - v.x) * nw) / v.w;
  v.y = ay - ((ay - v.y) * nh) / v.h;
  v.w = nw; v.h = nh;
  applyViewBox();
}
$("zoomInBtn").addEventListener("click", () => zoomBy(0.8));
$("zoomOutBtn").addEventListener("click", () => zoomBy(1.25));
$("resetViewBtn").addEventListener("click", () => { state.viewBox = { x: 0, y: 0, w: 1240, h: 600 }; applyViewBox(); });

/* Init */
async function init() {
  const res = await fetch("/api/repos");
  const d = await res.json();
  state.repos = d.repos || [];
  state.curated = d.curated || {};
  renderRepoSelect();
  if (state.repos.length) await selectRepo(state.repos[0].id);
  loadEvalAndRepos();
}

function renderRepoSelect() {
  const sel = $("repoSelect");
  sel.innerHTML = state.repos.map((r) => `<option value="${esc(r.id)}">${esc(r.label)} (${r.node_count} symbols)</option>`).join("");
  if (state.activeRepo) sel.value = state.activeRepo;
}
$("repoSelect").addEventListener("change", (e) => selectRepo(e.target.value));

function renderSpark(elId, color, seedVal) {
  const pts = Array.from({ length: 12 }, (_, i) => {
    const v = 6 + ((seedVal * (i + 3) * 17) % 14) * (0.45 + 0.05 * i);
    return `${(i * 100) / 11},${Math.max(2, 20 - Math.min(18, v))}`;
  }).join(" ");
  $(elId).innerHTML = `<svg viewBox="0 0 100 22" preserveAspectRatio="none"><polyline fill="none" stroke="${esc(color)}" stroke-width="1.8" points="${esc(pts)}" opacity="0.85"/></svg>`;
}

async function selectRepo(repoId) {
  state.activeRepo = repoId;
  const sel = $("repoSelect");
  if (sel && sel.value !== repoId) sel.value = repoId;
  state.selectedNodeId = null;
  $("inspectorDrawer").hidden = true;
  renderTraceChips();

  const includeTests = $("showTestsToggle").checked ? "1" : "0";
  const [gRes, dRes] = await Promise.all([
    fetch(`/api/graph?repo=${encodeURIComponent(repoId)}&tests=${includeTests}`),
    fetch(`/api/doctor?repo=${encodeURIComponent(repoId)}`),
  ]);
  state.graphData = await gRes.json();
  state.doctorData = await dRes.json();

  const s = state.graphData.summary;
  $("stFiles").textContent = s.file_count;
  $("stLines").textContent = s.total_lines.toLocaleString("en-US");
  $("stNodes").textContent = s.node_count;
  $("stEdges").textContent = s.edge_count;
  $("stHttp").textContent = s.cross_language_edges;
  $("headerHealthText").textContent = `Health ${state.doctorData.health_score}/100 (${state.doctorData.grade})`;

  renderSpark("sparkFiles", "#5794f2", s.file_count);
  renderSpark("sparkLines", "#ff9830", s.total_lines);
  renderSpark("sparkNodes", "#73bf69", s.node_count);
  renderSpark("sparkEdges", "#b877d9", s.edge_count);
  renderSpark("sparkHttp", "#5794f2", s.cross_language_edges + 3);

  // Layer Distribution Bar Gauge
  const layers = s.layers || {};
  const totalN = Math.max(1, Object.values(layers).reduce((a, b) => a + b, 0));
  $("layerBarGauge").innerHTML = Object.entries(layers)
    .map(([k, v]) => `<div class="lb-seg" title="${k}: ${v} symbols (${((v / totalN) * 100).toFixed(1)}%)" style="width:${(v / totalN) * 100}%;background:${LAYER_COLORS[k] || "#667085"}"></div>`)
    .join("");
  $("layerSummaryMeta").textContent = Object.entries(layers).map(([k, v]) => `${k}: ${v}`).join(" · ");

  layoutGraph();
  renderGalaxy();
  if ($("tab-doctor").classList.contains("active")) renderDoctor();

  const chips = state.curated[repoId] || [];
  if (chips.length) {
    $("traceInput").value = chips[0].q;
    runTrace();
  }
}

/* Layered Galaxy Layout */
function layoutGraph() {
  const nodes = state.graphData.nodes || [];
  const bands = ["frontend", "api", "script", "core", "test"];
  const visibleBands = bands.filter((b) => nodes.some((n) => n.layer === b));
  const width = 1240, height = 600;
  const colW = width / Math.max(visibleBands.length, 1);

  state.nodePos = {};
  visibleBands.forEach((layer, bi) => {
    const group = nodes
      .filter((n) => n.layer === layer)
      .sort((a, b) => (b.in_degree + b.out_degree) - (a.in_degree + a.out_degree));
    const cols = group.length > 26 ? 3 : (group.length > 11 ? 2 : 1);
    const padX = colW * bi + 44;
    const usableW = Math.max(80, colW - 88);
    group.forEach((n, idx) => {
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      const totalRows = Math.ceil(group.length / cols);
      const x = cols === 1 ? padX + usableW / 2 : padX + (col / (cols - 1)) * usableW;
      const y = 78 + ((row + 0.5) / Math.max(totalRows, 1)) * (height - 112);
      const jx = ((idx * 37) % 19) - 9;
      state.nodePos[n.id] = { x: x + jx, y, band: layer };
    });
  });

  $("layerBands").innerHTML = visibleBands.map((b, i) => {
    const x = i * colW + 10;
    return `<rect class="band-rect" x="${x.toFixed(1)}" y="50" width="${(colW - 20).toFixed(1)}" height="${height - 66}" rx="4"/>
            <text class="band-lbl" x="${(x + 12).toFixed(1)}" y="68">${b.toUpperCase()}</text>`;
  }).join("");
}

function renderGalaxy() {
  const edgesLayer = $("edgesLayer"), nodesLayer = $("nodesLayer"), pulsesLayer = $("pulsesLayer");
  edgesLayer.innerHTML = ""; nodesLayer.innerHTML = ""; pulsesLayer.innerHTML = "";
  state.pulses = [];
  const nodes = state.graphData.nodes || [], edges = state.graphData.edges || [];
  const inMap = {}, outMap = {};
  edges.forEach((e) => {
    (outMap[e.source] = outMap[e.source] || new Set()).add(e.target);
    (inMap[e.target] = inMap[e.target] || new Set()).add(e.source);
  });

  const NS = "http://www.w3.org/2000/svg";
  const edgeEls = [];
  edges.forEach((e) => {
    const p1 = state.nodePos[e.source], p2 = state.nodePos[e.target];
    if (!p1 || !p2) return;
    const dx = (p2.x - p1.x) * 0.45;
    const path = document.createElementNS(NS, "path");
    path.setAttribute("d", `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} C ${(p1.x + dx).toFixed(1)} ${p1.y.toFixed(1)}, ${(p2.x - dx).toFixed(1)} ${p2.y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`);
    path.setAttribute("class", `edge-path${e.kind === "http" ? " http" : ""}`);
    path.setAttribute("marker-end", e.kind === "http" ? "url(#arrHttp)" : "url(#arrCall)");
    path.dataset.source = e.source; path.dataset.target = e.target;
    edgesLayer.appendChild(path); edgeEls.push(path);

    if (e.kind === "http" || state.pulses.length < 36) {
      const orb = document.createElementNS(NS, "circle");
      orb.setAttribute("r", e.kind === "http" ? "3.2" : "2");
      orb.setAttribute("fill", e.kind === "http" ? "#5794f2" : "#73bf69");
      orb.setAttribute("class", "pulse-orb");
      pulsesLayer.appendChild(orb);
      state.pulses.push({ el: orb, path, t: Math.random(), speed: e.kind === "http" ? 0.0055 : 0.0028 + Math.random() * 0.002 });
    }
  });

  const nodeEls = {};
  nodes.forEach((n) => {
    const pos = state.nodePos[n.id]; if (!pos) return;
    const g = document.createElementNS(NS, "g");
    g.setAttribute("class", "g-node");
    g.setAttribute("transform", `translate(${pos.x.toFixed(1)}, ${pos.y.toFixed(1)})`);
    g.dataset.id = n.id; g.dataset.layer = n.layer;
    if (state.activeLayer !== "all" && n.layer !== state.activeLayer) g.classList.add("dim");

    const r = Math.min(17, 6 + Math.sqrt(n.in_degree + n.out_degree) * 2.1);
    const col = LAYER_COLORS[n.layer] || "#98a2b3";
    if (n.finding_count > 0 && n.worst_severity !== "info") {
      const ring = document.createElementNS(NS, "circle");
      ring.setAttribute("r", String(r + 2));
      ring.setAttribute("stroke", n.worst_severity === "critical" ? "#f2495c" : "#ff9830");
      ring.setAttribute("class", "radar-ring");
      g.appendChild(ring);
    }
    const c = document.createElementNS(NS, "circle");
    c.setAttribute("r", String(r));
    c.setAttribute("fill", col); c.setAttribute("fill-opacity", "0.24");
    c.setAttribute("stroke", n.finding_count > 0 && n.worst_severity === "critical" ? "#f2495c" : col);
    c.setAttribute("stroke-width", "1.8");
    g.appendChild(c);

    if (n.in_degree + n.out_degree >= 2 || n.layer === "api" || n.finding_count > 0 || nodes.length <= 65) {
      const lbl = document.createElementNS(NS, "text");
      lbl.setAttribute("y", String(r + 12));
      lbl.textContent = n.name.length > 18 ? n.name.slice(0, 17) + "…" : n.name;
      g.appendChild(lbl);
    }
    const title = document.createElementNS(NS, "title");
    title.textContent = `${n.name} (${n.file}:${n.start_line})\n↑ ${n.in_degree} callers · ↓ ${n.out_degree} callees`;
    g.appendChild(title);

    g.addEventListener("mouseenter", () => highlightNeighborhood(n.id, inMap, outMap, nodeEls, edgeEls));
    g.addEventListener("mouseleave", () => clearHighlight(nodeEls, edgeEls));
    g.addEventListener("mousedown", (ev) => {
      if (!state.diving) return;
      ev.stopPropagation();
      const pt = svgPoint(ev);
      state.dragNode = { id: n.id, ox: pos.x - pt.x, oy: pos.y - pt.y, moved: false };
    });
    g.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (state.dragNode?.moved) return;
      inspectNode(n.id);
    });
    nodesLayer.appendChild(g); nodeEls[n.id] = g;
  });

  startPulseLoop();
}

function highlightNeighborhood(id, inMap, outMap, nodeEls, edgeEls) {
  const ups = inMap[id] || new Set(), downs = outMap[id] || new Set();
  Object.entries(nodeEls).forEach(([nid, el]) => el.classList.toggle("dim", !(nid === id || ups.has(nid) || downs.has(nid))));
  edgeEls.forEach((path) => {
    const s = path.dataset.source, t = path.dataset.target;
    path.classList.remove("up", "down", "dim");
    if (t === id) { path.classList.add("up"); path.setAttribute("marker-end", "url(#arrUp)"); }
    else if (s === id) { path.classList.add("down"); path.setAttribute("marker-end", "url(#arrDown)"); }
    else path.classList.add("dim");
  });
}

function clearHighlight(nodeEls, edgeEls) {
  Object.values(nodeEls).forEach((el) => el.classList.toggle("dim", state.activeLayer !== "all" && el.dataset.layer !== state.activeLayer));
  edgeEls.forEach((path) => {
    path.classList.remove("up", "down", "dim");
    path.setAttribute("marker-end", path.classList.contains("http") ? "url(#arrHttp)" : "url(#arrCall)");
  });
}

function startPulseLoop() {
  if (state.rafId) cancelAnimationFrame(state.rafId);
  function tick() {
    if (state.animOn && $("tab-galaxy").classList.contains("active")) {
      state.pulses.forEach((p) => {
        p.t = (p.t + p.speed) % 1;
        const len = p.path.getTotalLength();
        if (len > 0) {
          const pt = p.path.getPointAtLength(p.t * len);
          p.el.setAttribute("cx", pt.x.toFixed(1));
          p.el.setAttribute("cy", pt.y.toFixed(1));
          p.el.style.opacity = String(Math.sin(p.t * Math.PI) * 0.9);
        }
      });
    }
    state.rafId = requestAnimationFrame(tick);
  }
  state.rafId = requestAnimationFrame(tick);
}

/* Pan & Zoom — STRICTLY active ONLY in Dive Mode (or Ctrl+Wheel) so page scrolls cleanly! */
const svgEl = $("galaxySvg");
function svgPoint(ev) {
  const pt = svgEl.createSVGPoint();
  pt.x = ev.clientX; pt.y = ev.clientY;
  return pt.matrixTransform(svgEl.getScreenCTM().inverse());
}
function applyViewBox() {
  const v = state.viewBox;
  svgEl.setAttribute("viewBox", `${v.x.toFixed(1)} ${v.y.toFixed(1)} ${v.w.toFixed(1)} ${v.h.toFixed(1)}`);
}

svgEl.addEventListener("mousedown", (ev) => {
  if (!state.diving || state.dragNode) return;
  const pt = svgPoint(ev);
  state.pan = { x: pt.x, y: pt.y, vx: state.viewBox.x, vy: state.viewBox.y };
});
window.addEventListener("mousemove", (ev) => {
  if (!state.diving) return;
  if (state.dragNode) {
    const pt = svgPoint(ev);
    const pos = state.nodePos[state.dragNode.id];
    pos.x = pt.x + state.dragNode.ox; pos.y = pt.y + state.dragNode.oy;
    state.dragNode.moved = true;
    const g = $("nodesLayer").querySelector(`[data-id="${CSS.escape(state.dragNode.id)}"]`);
    if (g) g.setAttribute("transform", `translate(${pos.x.toFixed(1)}, ${pos.y.toFixed(1)})`);
    $("edgesLayer").querySelectorAll("path").forEach((path) => {
      if (path.dataset.source === state.dragNode.id || path.dataset.target === state.dragNode.id) {
        const p1 = state.nodePos[path.dataset.source], p2 = state.nodePos[path.dataset.target];
        const dx = (p2.x - p1.x) * 0.45;
        path.setAttribute("d", `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} C ${(p1.x + dx).toFixed(1)} ${p1.y.toFixed(1)}, ${(p2.x - dx).toFixed(1)} ${p2.y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`);
      }
    });
  } else if (state.pan) {
    const pt = svgPoint(ev);
    state.viewBox.x = state.pan.vx - (pt.x - state.pan.x);
    state.viewBox.y = state.pan.vy - (pt.y - state.pan.y);
    applyViewBox();
  }
});
window.addEventListener("mouseup", () => {
  state.pan = null;
  if (state.dragNode) {
    const wasMoved = state.dragNode.moved;
    setTimeout(() => { state.dragNode = null; }, wasMoved ? 60 : 0);
  }
});
svgEl.addEventListener("wheel", (ev) => {
  // SEPARATE PAGE SCROLL vs GALAXY ZOOM: only intercept wheel if Dived In OR Ctrl is held!
  if (!state.diving && !ev.ctrlKey) return;
  ev.preventDefault();
  const pt = svgPoint(ev);
  zoomBy(ev.deltaY > 0 ? 1.12 : 0.89, pt.x, pt.y);
}, { passive: false });

$("flowAnimToggle").addEventListener("change", (e) => {
  state.animOn = e.target.checked;
  $("pulsesLayer").style.display = state.animOn ? "" : "none";
});
$("showTestsToggle").addEventListener("change", () => selectRepo(state.activeRepo));
document.querySelectorAll("#layerFilters .l-pill").forEach((b) => {
  b.addEventListener("click", () => {
    state.activeLayer = b.dataset.layer;
    document.querySelectorAll("#layerFilters .l-pill").forEach((x) => x.classList.toggle("active", x === b));
    $("nodesLayer").querySelectorAll(".g-node").forEach((el) => el.classList.toggle("dim", state.activeLayer !== "all" && el.dataset.layer !== state.activeLayer));
  });
});
$("nodeSearchInput").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  const q = e.target.value.trim().toLowerCase(); if (!q) return;
  const hit = (state.graphData.nodes || []).find((n) => n.name.toLowerCase().includes(q) || n.id.toLowerCase().includes(q));
  if (hit) { inspectNode(hit.id); toast(`Jumped to ${hit.name}`); }
  else toast("No matching symbol found.");
});

/* Inspector Drawer */
$("closeInspectorBtn").addEventListener("click", () => { $("inspectorDrawer").hidden = true; });
async function inspectNode(nodeId) {
  const res = await fetch(`/api/node?repo=${encodeURIComponent(state.activeRepo)}&id=${encodeURIComponent(nodeId)}`);
  if (!res.ok) return;
  const d = await res.json(); const n = d.node;
  state.selectedNodeId = n.id;
  $("insLayer").textContent = `${n.layer} · ${n.kind}`;
  $("insName").textContent = n.name;
  $("insFile").textContent = `${n.file} : L${n.start_line}–L${n.end_line}`;
  $("insComp").textContent = n.complexity; $("insLines").textContent = n.line_count;
  $("insIn").textContent = d.blast_radius.upstream.length; $("insOut").textContent = d.blast_radius.downstream.length;
  const fw = $("insFindingsWrap");
  if (d.findings.length) {
    fw.hidden = false;
    $("insFindings").innerHTML = d.findings.map((f) => `<div class="finding-card ${f.severity}" style="padding:7px 9px;margin-bottom:5px;"><span class="fc-sev ${f.severity}">${f.severity}</span> <strong>${esc(f.title)}</strong></div>`).join("");
  } else fw.hidden = true;
  const renderChips = (el, items, cls) => {
    el.innerHTML = items.length ? "" : `<span class="hint">None</span>`;
    items.slice(0, 14).forEach((it) => {
      const btn = document.createElement("button"); btn.type = "button"; btn.className = `jump-chip ${cls}`;
      btn.textContent = `${it.name} (d=${it.depth})`;
      btn.addEventListener("click", () => inspectNode(it.id));
      el.appendChild(btn);
    });
  };
  renderChips($("insUpstream"), d.blast_radius.upstream, "up");
  renderChips($("insDownstream"), d.blast_radius.downstream, "down");
  $("insCode").textContent = n.code.split("\n").map((ln, i) => `${String(n.start_line + i).padStart(4, " ")} │ ${ln}`).join("\n");
  $("inspectorDrawer").hidden = false;
}

/* Trace & Diagnose */
function renderTraceChips() {
  const wrap = $("traceChips"); wrap.innerHTML = "";
  (state.curated[state.activeRepo] || []).forEach((c) => {
    const b = document.createElement("button"); b.type = "button"; b.className = "trace-chip"; b.textContent = c.label;
    b.addEventListener("click", () => { $("traceInput").value = c.q; runTrace(); });
    wrap.appendChild(b);
  });
}
$("traceBtn").addEventListener("click", runTrace);
$("traceCompareBtn").addEventListener("click", runTraceCompare);
$("closeTraceCmpBtn").addEventListener("click", () => { $("traceCompareCard").hidden = true; });
$("traceInput").addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); runTrace(); } });

async function runTrace() {
  const question = $("traceInput").value.trim(); if (!question) return;
  $("traceError").hidden = true; $("traceBtn").disabled = true;
  try {
    const res = await fetch("/api/query", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repo: state.activeRepo, question, mode: $("traceModeSelect").value, top_k: 6 }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || "Trace failed.");
    $("traceStatusTag").textContent = `${d.results.length} SYMBOLS TRACED`;
    $("traceModePill").textContent = d.synth_mode === "llm" ? "Live LLM" : `Graph-RAG · ${d.mode}`;
    $("traceLatency").textContent = `${d.latency_ms.toFixed(2)} ms`;
    $("traceAnswer").textContent = d.answer;
    const fc = $("flowChainWrap");
    if (d.flow_chain?.length) {
      fc.hidden = false; fc.innerHTML = "";
      d.flow_chain.forEach((step, idx) => {
        if (idx > 0) { const arr = document.createElement("span"); arr.className = "flow-arrow"; arr.textContent = "━━►"; fc.appendChild(arr); }
        const card = document.createElement("div"); card.className = "flow-node";
        card.innerHTML = `<div class="fl">${esc(step.layer)}</div><strong>${esc(step.name)}</strong><span>${esc(step.file)}:${step.start_line}</span>`;
        card.addEventListener("click", () => { switchTab("galaxy"); inspectNode(step.id); });
        fc.appendChild(card);
      });
    } else fc.hidden = true;
    const grid = $("traceResults"); grid.innerHTML = "";
    d.results.forEach((r) => {
      const card = document.createElement("div"); card.className = "res-card";
      const gb = r.graph_boost > 0 ? `<span class="gboost">+${(r.graph_boost * 100).toFixed(0)}% graph</span>` : "";
      card.innerHTML = `<div class="rc-top"><strong>${esc(r.name)}</strong><span>${gb} ${(r.score * 100).toFixed(0)}%</span></div><div class="hint">${esc(r.file)}:${r.start_line}–${r.end_line} · ${r.layer} · c=${r.complexity}</div><pre>${esc(r.code_preview)}</pre>`;
      card.addEventListener("click", () => { switchTab("galaxy"); inspectNode(r.id); });
      grid.appendChild(card);
    });
  } catch (err) { $("traceError").textContent = err.message; $("traceError").hidden = false; }
  finally { $("traceBtn").disabled = false; }
}

async function runTraceCompare() {
  const question = $("traceInput").value.trim(); if (!question) return;
  const [nRes, gRes] = await Promise.all([
    fetch("/api/query", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ repo: state.activeRepo, question, mode: "naive_bm25", top_k: 5 }) }),
    fetch("/api/query", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ repo: state.activeRepo, question, mode: "graph_rag", top_k: 5 }) }),
  ]);
  const n = await nRes.json(); const g = await gRes.json();
  $("cmpNaiveList").innerHTML = `<h3>Naive Raw-Code BM25 (${n.latency_ms.toFixed(1)} ms)</h3><ul>${n.results.map((r, i) => `<li>#${i + 1} ${esc(r.name)} <span class="hint">(${esc(r.file)})</span></li>`).join("")}</ul>`;
  $("cmpGraphList").innerHTML = `<h3>Graph-Augmented RAG (${g.latency_ms.toFixed(1)} ms)</h3><ul>${g.results.map((r, i) => `<li>#${i + 1} ${esc(r.name)} <span class="hint">(${esc(r.file)})</span></li>`).join("")}</ul>`;
  $("traceCompareCard").hidden = false;
}

/* Health Doctor */
document.querySelectorAll("#sevFilters .s-pill").forEach((b) => {
  b.addEventListener("click", () => {
    state.activeSev = b.dataset.sev;
    document.querySelectorAll("#sevFilters .s-pill").forEach((x) => x.classList.toggle("active", x === b));
    renderFindings();
  });
});

function renderDoctor() {
  const d = state.doctorData; if (!d) return;
  $("doctorRepoName").textContent = `${d.repo.label} — Grade ${d.grade}`;
  $("doctorCountsText").textContent = `${d.counts.critical} critical · ${d.counts.warning} warnings · ${d.counts.info} info findings`;
  const score = d.health_score;
  const color = score >= 80 ? "#73bf69" : (score >= 60 ? "#ff9830" : "#f2495c");
  const circ = 2 * Math.PI * 56, off = circ * (1 - score / 100);
  $("healthGauge").innerHTML = `<svg viewBox="0 0 140 140"><circle cx="70" cy="70" r="56" fill="none" stroke="#262b35" stroke-width="12"/><circle cx="70" cy="70" r="56" fill="none" stroke="${esc(color)}" stroke-width="12" stroke-dasharray="${circ.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}" transform="rotate(-90 70 70)"/><text x="70" y="68" text-anchor="middle" fill="${esc(color)}" font-family="monospace" font-size="30" font-weight="700">${esc(score)}</text><text x="70" y="88" text-anchor="middle" fill="#98a2b3" font-family="monospace" font-size="11">GRADE ${esc(d.grade)}</text></svg>`;
  const maxHs = Math.max(...d.hotspots.map((h) => h.findings * 10 + h.complexity + h.degree), 1);
  $("hotspotBars").innerHTML = d.hotspots.map((h) => {
    const val = h.findings * 10 + h.complexity + h.degree;
    return `<div class="hs-row"><span title="${esc(h.file)}">${esc(h.file)}</span><span class="hs-track"><span class="hs-fill" style="width:${Math.min(100, Math.round((val / maxHs) * 100))}%"></span></span><span class="muted">c=${h.complexity} f=${h.findings}</span></div>`;
  }).join("");
  renderFindings();
}

function renderFindings() {
  const d = state.doctorData; if (!d) return;
  const items = d.findings.filter((f) => state.activeSev === "all" || f.severity === state.activeSev);
  $("findingsShownLabel").textContent = `Showing ${items.length} of ${d.total_findings} findings`;
  const wrap = $("findingsList");
  wrap.innerHTML = items.length ? "" : `<p class="muted">No findings for this severity filter.</p>`;
  items.forEach((f) => {
    const card = document.createElement("div"); card.className = `finding-card ${f.severity}`;
    const diffHtml = f.fix_diff.split("\n").map((ln) => ln.startsWith("-") ? `<span class="diff-del">${esc(ln)}</span>` : (ln.startsWith("+") ? `<span class="diff-add">${esc(ln)}</span>` : esc(ln))).join("");
    card.innerHTML = `<div class="fc-top"><div class="row-gap"><span class="fc-sev ${f.severity}">${f.severity}</span><strong>${esc(f.title)}</strong><span class="mono muted">${esc(f.file)}:${f.line}</span></div>${f.node_id ? `<button type="button" class="ghost-btn jump-f-btn">Jump to Graph →</button>` : ""}</div><p class="sub">${esc(f.explanation)}</p><div class="diff-box">${diffHtml}</div>`;
    const jb = card.querySelector(".jump-f-btn");
    if (jb) jb.addEventListener("click", () => { switchTab("galaxy"); inspectNode(f.node_id); });
    wrap.appendChild(card);
  });
}

/* Eval & Load Repo */
async function loadEvalAndRepos() {
  const [evRes, rpRes] = await Promise.all([fetch("/api/eval"), fetch("/api/repos")]);
  state.evalData = await evRes.json();
  state.repos = (await rpRes.json()).repos || [];
  renderRepoSelect();
  renderEvalChart(state.evalData.summary);
  const tb = $("reposTableBody"); tb.innerHTML = "";
  state.repos.forEach((r) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${esc(r.label)}</td><td>${r.file_count}</td><td>${r.total_lines}</td><td>${r.node_count}</td><td>${r.edge_count}</td><td>${r.cross_language_edges}</td><td>${r.health_score} (${r.grade})</td><td><button type="button" class="ghost-btn open-r">Open</button></td>`;
    tr.querySelector(".open-r").addEventListener("click", () => { selectRepo(r.id); switchTab("galaxy"); });
    tb.appendChild(tr);
  });
}

function renderEvalChart(summary) {
  const modes = [{ key: "naive_bm25", label: "Naive BM25" }, { key: "symbol_hybrid", label: "Symbol Hybrid" }, { key: "graph_rag", label: "Graph-RAG" }];
  const metrics = [{ key: "hit_at_1", name: "Hit@1", col: "#b877d9" }, { key: "multi_hop_recall_at_5", name: "Multi-Hop R@5", col: "#73bf69" }, { key: "mrr", name: "MRR", col: "#5794f2" }];
  const W = 500, H = 220, pL = 38, pR = 14, pT = 26, pB = 34, plotW = W - pL - pR, plotH = H - pT - pB;
  const gw = plotW / modes.length, bw = (gw - 26) / metrics.length, sy = (v) => pT + (1 - v) * plotH;
  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const v = i / 4;
    grid += `<line x1="${pL}" y1="${sy(v)}" x2="${W - pR}" y2="${sy(v)}" stroke="#262b35"/><text x="${pL - 6}" y="${sy(v) + 4}" text-anchor="end" fill="#667085" font-size="10" font-family="monospace">${Math.round(v * 100)}%</text>`;
  }
  let bars = "";
  modes.forEach((md, gi) => {
    const sm = summary[md.key]; if (!sm) return;
    const gx = pL + gi * gw + 13;
    metrics.forEach((mt, bi) => {
      const val = sm[mt.key], h = Math.max(2, val * plotH), x = gx + bi * bw;
      bars += `<rect x="${x.toFixed(1)}" y="${(pT + plotH - h).toFixed(1)}" width="${(bw - 3).toFixed(1)}" height="${h.toFixed(1)}" rx="2" fill="${mt.col}"><title>${md.label} ${mt.name}: ${(val * 100).toFixed(1)}%</title></rect>`;
    });
    bars += `<text x="${(gx + (bw * metrics.length) / 2).toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="#98a2b3" font-size="10" font-family="monospace">${md.label}</text>`;
  });
  const leg = metrics.map((m, i) => `<rect x="${pL + i * 115}" y="5" width="9" height="9" rx="2" fill="${m.col}"/><text x="${pL + 14 + i * 115}" y="13" fill="#98a2b3" font-size="10" font-family="monospace">${m.name}</text>`).join("");
  $("evalChartBox").innerHTML = `<svg viewBox="0 0 ${esc(W)} ${esc(H)}">${leg}${grid}${bars}</svg>`;
}

$("scanRepoBtn").addEventListener("click", () => {
  const path = $("customRepoPath").value.trim();
  if (path) scanRepoPath(path);
});

init().catch((err) => toast(`Init error: ${err.message}`));
