/* NetHeal dashboard. No innerHTML with data anywhere: everything goes through textContent. */
(() => {
  "use strict";
  const CSRF = document.querySelector('meta[name="csrf-token"]').content;
  const FORMS = JSON.parse(document.getElementById("action-forms").textContent);
  const SVGNS = "http://www.w3.org/2000/svg";
  let S = null, selected = null, dragging = null, activeTab = "failures";
  const pos = {};               // local drag overrides: id -> {x,y}

  // ---------- helpers ----------
  const $ = (s, el = document) => el.querySelector(s);
  function el(tag, attrs = {}, ...kids) {
    const n = attrs.svg ? document.createElementNS(SVGNS, tag) : document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "svg" || v === null || v === undefined || v === false) continue;
      if (k === "class") n.setAttribute("class", v);
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false)
      n.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    return n;
  }
  const svg = (tag, attrs = {}, ...kids) => el(tag, { ...attrs, svg: true }, ...kids);
  const chip = (text, cls) => el("span", { class: "chip " + (cls || text), text: String(text).replaceAll("_", " ") });
  const short = n => (n || "").replace(/^GigabitEthernet/, "Gi").replace(/^FastEthernet/, "Fa").replace(/^TenGigabitEthernet/, "Te");
  const when = s => s ? new Date(s.replace(" ", "T") + "Z").toLocaleString() : "—";

  async function api(path, body) {
    const r = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF },
      body: body === undefined ? undefined : JSON.stringify(body), credentials: "same-origin",
    });
    if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || ("HTTP " + r.status));
    return data;
  }
  const act = (path, body) => api(path, body).then(poll).catch(e => alert(e.message));

  function table(cols, rows, empty = "Nothing to show yet.") {
    if (!rows.length) return el("div", { class: "empty", text: empty });
    return el("div", { class: "tablewrap" }, el("table", {},
      el("thead", {}, el("tr", {}, cols.map(c => el("th", { text: c[0] })))),
      el("tbody", {}, rows.map(r => el("tr", {}, cols.map(c => {
        const v = c[1](r);
        return el("td", { class: c[2] || "" }, v);
      }))))));
  }

  // ---------- summary ----------
  function renderTiles() {
    const s = S.summary;
    const tile = (label, value, sub, cls) => el("div", { class: "tile " + (cls || "") },
      el("div", { class: "label", text: label }), el("div", { class: "value" }, value, sub ? el("small", { text: " " + sub }) : null));
    $("#tiles").replaceChildren(
      tile("Devices online", s.devices_up, "/ " + s.devices_total, s.devices_down ? "bad" : "good"),
      tile("Interfaces up", s.interfaces_up, "/ " + s.interfaces_total, s.interfaces_up < s.interfaces_total ? "bad" : "good"),
      tile("Open failures", s.open_failures, "", s.open_failures ? "bad" : "good"),
      tile("Auto-healed (24 h)", s.healed_24h, "", ""),
      tile("Last cycle", S.engine.last_duration != null ? S.engine.last_duration + " s" : "—", "every " + S.engine.interval + " s", ""));
    const eng = $("#engine");
    const age = S.engine.last_start ? (Date.parse(S.server_time.replace(" ", "T") + "Z") - Date.parse(S.engine.last_start.replace(" ", "T") + "Z")) / 1000 : 1e9;
    const live = age < S.engine.interval * 3 + 30;
    eng.className = "engine " + (live ? "live" : "stale");
    $("#engine-text").textContent = live ? `monitoring live · cycle #${S.engine.cycles}` : "engine not running";
  }

  // ---------- topology ----------
  const GLYPH = {
    router: () => [svg("circle", { class: "glyph", cx: 0, cy: 0, r: 9 }), svg("path", { class: "glyph", d: "M-6 0H6M0 -6V6M-3 -3L-6 0L-3 3M3 -3L6 0L3 3" })],
    switch: () => [svg("path", { class: "glyph", d: "M-14 -4H10M6 -8L12 -4L6 0M14 5H-10M-6 1L-12 5L-6 9" })],
    host: () => [svg("rect", { class: "glyph", x: -9, y: -8, width: 18, height: 12, rx: 2 }), svg("path", { class: "glyph", d: "M-5 9H5M0 4V9" })],
    server: () => [svg("rect", { class: "glyph", x: -9, y: -9, width: 18, height: 7, rx: 2 }), svg("rect", { class: "glyph", x: -9, y: 2, width: 18, height: 7, rx: 2 })],
  };

  function nodePos(n) { return pos[n.id] || { x: n.x, y: n.y }; }

  function renderTopology() {
    const T = S.topology, svgEl = $("#topo"), byId = Object.fromEntries(T.nodes.map(n => [n.id, n]));
    const links = svg("g"), nodes = svg("g");
    for (const l of T.links) {
      const a = nodePos(byId[l.a]), b = nodePos(byId[l.b]);
      links.append(svg("line", { class: `link ${l.kind} ${l.status}`, x1: a.x, y1: a.y, x2: b.x, y2: b.y }));
      if (l.kind === "data" && l.status === "up")
        links.append(svg("line", { class: "flow", x1: a.x, y1: a.y, x2: b.x, y2: b.y }));
      const lab = (p, q, name, t) => {
        if (!name) return;
        const dx = q.x - p.x, dy = q.y - p.y, len = Math.hypot(dx, dy) || 1;
        links.append(svg("text", { class: "iflabel", x: p.x + dx / len * 42 + dy / len * 11, y: p.y + dy / len * 42 - dx / len * 11 + 3 }, short(name)));
      };
      lab(a, b, l.a_if); lab(b, a, l.b_if);
    }
    for (const n of T.nodes) {
      const p = nodePos(n), st = n.monitored ? n.status : (n.type === "server" ? "up" : "unknown");
      const g = svg("g", { class: `node ${st} ${selected === n.id ? "sel" : ""}`, transform: `translate(${p.x},${p.y})`, "data-id": n.id, tabindex: 0, role: "button", "aria-label": `${n.hostname} ${st}` });
      g.append(n.type === "router" ? svg("circle", { class: "shape", r: 27 }) : svg("rect", { class: "shape", x: -32, y: -22, width: 64, height: 44, rx: 10 }));
      g.append(...(GLYPH[n.type] || GLYPH.host)());
      const left = p.x < 450, ax = left ? -40 : 40, anchor = left ? "end" : "start", dy = p.x === 450 ? -12 : 0;
      g.append(svg("text", { class: "name", x: ax, y: -1 + dy, "text-anchor": anchor }, n.hostname));
      if (n.ip) g.append(svg("text", { class: "ip", x: ax, y: 13 + dy, "text-anchor": anchor }, n.ip));
      if (n.open_failures) g.append(svg("circle", { class: "badge", cx: 26, cy: -22, r: 9 }), svg("text", { class: "badge-t", x: 26, y: -18.5 }, n.open_failures));
      g.addEventListener("pointerdown", e => startDrag(e, n, g));
      g.addEventListener("keydown", e => { if (e.key === "Enter") { selected = n.id; renderTopology(); renderDetail(); } });
      nodes.append(g);
    }
    svgEl.replaceChildren(links, nodes);
  }

  function startDrag(e, n, g) {
    const svgEl = $("#topo"), m = svgEl.getScreenCTM().inverse();
    const pt = ev => { const p = new DOMPoint(ev.clientX, ev.clientY).matrixTransform(m); return { x: p.x, y: p.y }; };
    const p0 = pt(e), o = nodePos(n);
    let moved = false;
    dragging = n.id;
    const move = ev => {
      const p = pt(ev);
      if (!moved && Math.hypot(p.x - p0.x, p.y - p0.y) < 4) return;
      moved = true;
      pos[n.id] = { x: Math.max(40, Math.min(860, o.x + p.x - p0.x)), y: Math.max(40, Math.min(570, o.y + p.y - p0.y)) };
      renderTopology();
    };
    const up = () => {
      window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up);
      dragging = null;
      if (moved) api(`/api/devices/${n.id}/position`, pos[n.id]).catch(() => {});
      else { selected = n.id; renderTopology(); renderDetail(); }
    };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
    e.preventDefault();
  }

  // ---------- detail panel ----------
  function renderDetail() {
    const box = $("#detail"), n = S.topology.nodes.find(x => x.id === selected);
    if (!n) { box.replaceChildren(el("h2", { text: "Details" }), el("div", { class: "empty", text: "Select a device in the topology." })); return; }
    const sim = S.simulate;
    const simBtn = (label, kind, iface) => el("button", { class: "btn small", text: label, onclick: () => act("/api/sim/inject", { device: n.hostname, kind, interface: iface }) });
    box.replaceChildren(
      el("div", { class: "row" }, el("h2", { text: n.hostname }), chip(n.monitored ? n.status : "unmanaged", n.monitored ? n.status : "unknown")),
      el("dl", { class: "kv" }, el("dt", { text: "Type" }), el("dd", { text: n.type }), el("dt", { text: "Address" }), el("dd", { class: "mono", text: n.ip || "—" }),
        el("dt", { text: "Open failures" }), el("dd", { text: n.open_failures })),
      n.interfaces.length ? el("div", { class: "iflist" }, n.interfaces.map(i => el("div", { class: "ifrow" },
        el("div", { class: "top" }, el("span", { class: "name", text: i.name }), chip(i.status, i.status)),
        el("div", { class: "tools" },
          i.role === "mgmt" ? el("span", { text: "management · protected" }) : [
            el("span", { text: i.auto_recovery ? "auto-heal on" : "auto-heal off" }),
            el("label", { class: "row small" }, el("input", { type: "checkbox", checked: i.maintenance, onchange: e => act(`/api/interfaces/${i.id}/maintenance`, { enabled: e.target.checked }) }), "maintenance")],
          sim && i.role !== "mgmt" ? [simBtn("admin-down", "admin_down", i.name), simBtn("link-down", "link_down", i.name)] : null)))) : null,
      sim && n.monitored ? el("div", { class: "row", style: null }, el("span", { class: "muted small", text: "Simulate:" }),
        simBtn("device down", "device_down"), simBtn("SSH fail", "ssh_fail"), simBtn("slow", "slow"), simBtn("block recovery", "block_recovery")) : null);
  }

  // ---------- tabs ----------
  function renderTabs() {
    const host = n => n.hostname;
    $("#tab-failures").replaceChildren(table([
      ["#", f => f.failure_id], ["Device", f => f.hostname], ["Interface", f => f.interface_name || "—"], ["Type", f => f.failure_type],
      ["Status", f => chip(f.status)], ["Detected", f => when(f.detected_at), "num"], ["Resolved", f => when(f.resolved_at), "num"], ["Details", f => f.description]], S.failures));
    $("#tab-recovery").replaceChildren(table([
      ["Time", r => when(r.executed_at), "num"], ["Device", r => r.hostname], ["Interface", r => r.interface_name || "—"], ["Failure", r => r.failure_type],
      ["Attempt", r => r.attempt_no], ["Action", r => el("span", { class: "mono", text: r.recovery_action })], ["Result", r => r.result]], S.recoveries, "No recovery attempts yet."));
    $("#tab-email").replaceChildren(table([
      ["Time", e => when(e.sent_at), "num"], ["Device", e => e.hostname], ["Failure", e => e.failure_type], ["Type", e => e.email_type.replaceAll("_", " ")],
      ["To", e => e.recipient], ["Delivery", e => e.delivery_status]], S.emails, "No emails yet."));
    const rows = S.topology.nodes.filter(n => n.monitored).flatMap(n => n.interfaces.length ? n.interfaces.map(i => ({ n, i })) : [{ n, i: null }]);
    $("#tab-interfaces").replaceChildren(table([
      ["Device", r => r.n.hostname], ["Type", r => r.n.type], ["Address", r => el("span", { class: "mono", text: r.n.ip || "—" })], ["Device status", r => chip(r.n.status)],
      ["Interface", r => r.i ? r.i.name : "—"], ["Status", r => r.i ? chip(r.i.status) : "—"], ["Auto-heal", r => r.i ? (r.i.role === "mgmt" ? "protected" : r.i.auto_recovery ? "yes" : "no") : "—"],
      ["Maintenance", r => r.i && r.i.maintenance ? "yes" : ""]], rows));
    $("#tab-rules").replaceChildren(
      el("p", { class: "muted", text: "Predefined error rules. Recovery commands are fixed templates; only registered, allowed interfaces are touched, never the management interface." }),
      table([["ID", r => r.id], ["Failure type", r => r.failure_type], ["Rule", r => r.title], ["Severity", r => chip(r.severity)], ["Applies to", r => r.applies_to.join(", ")],
        ["Action", r => r.action === "recover" ? chip("auto-recover", "up") : chip("alert only", "warn")],
        ["Recovery commands", r => r.commands.length ? el("span", { class: "mono", text: r.commands.join("; ") + `  (max ${r.max_attempts}×)` }) : "—"], ["Note", r => r.explanation]], S.rules));
    $("#tab-audit").replaceChildren(table([
      ["Time", a => when(a.created_at), "num"], ["User", a => a.username], ["Action", a => a.action], ["Target", a => a.target], ["Source IP", a => a.source_ip], ["Detail", a => el("span", { class: "mono", text: (a.detail || "").slice(0, 160) })]], S.audit));
  }

  // ---------- automation (built once) ----------
  function buildAutomation() {
    const pane = $("#tab-automation");
    const devSel = el("select", { id: "au-dev" }), actSel = el("select", { id: "au-act" });
    const fields = el("div", { class: "formgrid" }), results = el("div");
    const save = el("input", { type: "checkbox", id: "au-save" });
    let devs = [];
    const devType = () => (devs.find(d => d.hostname === devSel.value) || {}).type;

    function fillActions() {
      const t = devType();
      actSel.replaceChildren(...Object.entries(FORMS).filter(([, f]) => f.types.includes(t)).map(([k, f]) => el("option", { value: k, text: f.label })));
      fillFields();
    }
    function fillFields() {
      const f = FORMS[actSel.value];
      fields.replaceChildren(...(f ? f.fields : []).map(([k, label, ph]) => el("label", {}, label, el("input", { "data-k": k, placeholder: ph, autocomplete: "off" }))));
    }
    const params = () => Object.fromEntries([...fields.querySelectorAll("input")].map(i => [i.dataset.k, i.value.trim()]));
    function show(res, applied) {
      results.replaceChildren(...res.results.map(r => el("div", { class: "result" },
        el("div", { class: "hd" }, r.device, chip(r.status, r.status === "preview" ? "warn" : r.status === "success" ? "up" : (r.status === "nothing to do" ? "unknown" : "down")), el("span", { class: "muted small", text: r.action })),
        r.commands.length ? el("pre", { class: "out", text: r.commands.join("\n") }) : null,
        r.output ? el("pre", { class: "out", text: r.output }) : null)));
      if (applied) poll();
    }
    async function run(apply) {
      if (apply && !confirm("Apply to the device now?")) return;
      try { show(await api("/api/automation/run", { device: devSel.value, action: actSel.value, params: params(), apply, save: save.checked }), apply); }
      catch (e) { results.replaceChildren(el("div", { class: "form-error", text: e.message })); }
    }
    async function desired(all, apply) {
      if (apply && !confirm(all ? "Apply intended configuration to ALL devices?" : `Apply intended configuration to ${devSel.value}?`)) return;
      try { show(await api("/api/automation/desired", { all, device: devSel.value, apply, save: save.checked }), apply); }
      catch (e) { results.replaceChildren(el("div", { class: "form-error", text: e.message })); }
    }
    devSel.addEventListener("change", fillActions); actSel.addEventListener("change", fillFields);
    pane.replaceChildren(
      el("div", { class: "panel" }, el("h3", { text: "Configure a device" }),
        el("p", { class: "muted small", text: "Routers: interface IPs, static routes, OSPF. Switches: VLANs, access/trunk ports, SVI. End hosts: IP + gateway. Every value is validated; preview first, then apply." }),
        el("div", { class: "formgrid" }, el("label", {}, "Device", devSel), el("label", {}, "Action", actSel)),
        fields,
        el("div", { class: "row" },
          el("button", { class: "btn", text: "Preview commands", onclick: () => run(false) }),
          el("button", { class: "btn primary", text: "Apply", onclick: () => run(true) }),
          el("label", { class: "row small" }, save, "also save config (write memory)"))),
      el("div", { class: "panel" }, el("h3", { text: "Intended configuration (from inventory)" }),
        el("p", { class: "muted small", text: "Push the lab's intended interfaces, OSPF, VLANs and end-host IPs. Management interfaces are skipped." }),
        el("div", { class: "row" },
          el("button", { class: "btn", text: "Preview – selected device", onclick: () => desired(false, false) }),
          el("button", { class: "btn", text: "Preview – all devices", onclick: () => desired(true, false) }),
          el("button", { class: "btn primary", text: "Apply – selected", onclick: () => desired(false, true) }),
          el("button", { class: "btn danger", text: "Apply – all devices", onclick: () => desired(true, true) }))),
      results);
    return d => { devs = d; const cur = devSel.value; devSel.replaceChildren(...d.map(x => el("option", { value: x.hostname, text: `${x.hostname} (${x.type})` }))); if (cur) devSel.value = cur; if (!actSel.options.length) fillActions(); };
  }

  // ---------- SSH console (built once) ----------
  function buildConsole() {
    const pane = $("#tab-console");
    const dev = el("select", { id: "co-dev" }), cmd = el("input", { id: "co-cmd", placeholder: "show ip interface brief", autocomplete: "off", spellcheck: "false", maxlength: 160 });
    const out = el("pre", { class: "out", text: "Connected sessions are opened over SSH (Netmiko) with the credentials stored on the server.\nRead-only: show …, ping A.B.C.D, traceroute A.B.C.D\n" });
    const hist = []; let hi = 0;
    async function run() {
      const c = cmd.value.trim(); if (!c) return;
      hist.push(c); hi = hist.length;
      out.textContent += `\n${dev.value}# ${c}\n`; cmd.value = "";
      try { const r = await api("/api/console", { device: dev.value, command: c }); out.textContent += r.output + "\n"; }
      catch (e) { out.textContent += "ERROR: " + e.message + "\n"; }
      out.scrollTop = out.scrollHeight;
    }
    cmd.addEventListener("keydown", e => {
      if (e.key === "Enter") run();
      if (e.key === "ArrowUp" && hi > 0) { cmd.value = hist[--hi]; e.preventDefault(); }
      if (e.key === "ArrowDown") { hi = Math.min(hi + 1, hist.length); cmd.value = hist[hi] || ""; }
    });
    pane.replaceChildren(el("div", { class: "panel" }, el("h3", { text: "Device SSH console (administrator)" }),
      el("div", { class: "row" }, dev, cmd, el("button", { class: "btn primary", text: "Run", onclick: run })), out));
    cmd.style.flex = "1";
    return d => { const cur = dev.value; dev.replaceChildren(...d.map(x => el("option", { value: x.hostname, text: x.hostname }))); if (cur) dev.value = cur; };
  }

  // ---------- main loop ----------
  let setAutoDevs, setConsoleDevs;
  async function poll() {
    try {
      S = await api("/api/state");
    } catch (e) { $("#engine").className = "engine stale"; $("#engine-text").textContent = "connection lost"; return; }
    renderTiles();
    if (!dragging) { renderTopology(); }
    if (!selected && S.topology.nodes.length) selected = (S.topology.nodes.find(n => n.hostname === "R1") || S.topology.nodes[0]).id;
    renderDetail(); renderTabs();
    const mgd = S.topology.nodes.filter(n => n.monitored);
    setAutoDevs(mgd); setConsoleDevs(mgd.filter(n => n.type === "router" || n.type === "switch"));
  }

  document.getElementById("tabs").addEventListener("click", e => {
    const t = e.target.dataset.tab; if (!t) return;
    activeTab = t;
    document.querySelectorAll("#tabs button").forEach(b => b.classList.toggle("on", b.dataset.tab === t));
    document.querySelectorAll(".tabpane").forEach(p => p.hidden = p.id !== "tab-" + t);
  });
  $("#btn-check").addEventListener("click", () => act("/api/check-now", {}));
  $("#btn-logout").addEventListener("click", async () => { await api("/logout", {}).catch(() => {}); location.href = "/login"; });
  const cf = $("#btn-clear-faults"); if (cf) cf.addEventListener("click", () => act("/api/sim/clear", {}));

  setAutoDevs = buildAutomation(); setConsoleDevs = buildConsole();
  poll(); setInterval(poll, 3000);
})();
