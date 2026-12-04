/**
 * harvester-ops : section Rapports (2.11.0), audits en lecture seule des VMs
 * d'un ou de plusieurs clusters par harvester-reports.
 *
 * #reports : la liste des rapports visibles (les siens ; tous pour un
 * administrateur), filtre par ensemble de clusters, audits en cours.
 * #reports/new : la fenêtre de lancement par-dessus la liste (clusters
 * visibles, vérification préalable, informations invitées, libellé).
 * #reports/<ar-...> : un rapport (résumé par cluster et total, erreurs en
 * clair, téléchargements, relance, suppression pour un administrateur) et le
 * rapport HTML de la bibliothèque dans un cadre isolé sans script.
 *
 * L'interface ne parle jamais à la bibliothèque : tout passe par
 * /api/reports (l'outil bin/harvester-audit.py en action suivie). Toute
 * valeur venue du serveur passe par esc() avant innerHTML.
 */
const Reports = (() => {
  const tr = (k, p) => (window.i18n ? i18n.t(k, p) : k);
  const esc = (v) => String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const enc = encodeURIComponent;
  const icon = (n, size = 13) => (window.Icons ? Icons.svg(n, { size }) : '');
  const REFRESH_MS = 15000;
  const CHECK_DEBOUNCE_MS = 500;
  const ID_RE = /^ar-[0-9a-f]{12}$/;
  // Attribut exact du cadre (décision 341) : aucun script, origine opaque
  const SANDBOX = 'allow-popups allow-popups-to-escape-sandbox';
  const FILES = ['report.html', 'report.json', 'vms.csv', 'findings.csv'];
  // 2.11.2 : drivers.csv, 2.11.3 : hosts.csv, montrés seulement quand le rapport les porte
  const OPTIONAL_FILES = ['drivers.csv', 'hosts.csv'];

  // Tables littérales : le contrôle de parité i18n ne lit que des littéraux.
  const ERR = {
    kubectl_missing: () => tr('reports.err.kubectl_missing'),
    read_failed: () => tr('reports.err.read_failed'),
    read_timeout: () => tr('reports.err.read_timeout'),
    guest_info_failed: () => tr('reports.err.guest_info_failed'),
    bundle_no_yamls: () => tr('reports.err.bundle_no_yamls'),
    bundle_file_unreadable: () => tr('reports.err.bundle_file_unreadable'),
    vm_parse_failed: () => tr('reports.err.vm_parse_failed'),
    metrics_failed: () => tr('reports.err.metrics_failed'),
    metrics_timeout: () => tr('reports.err.metrics_timeout'),
    guest_drivers_failed: () => tr('reports.err.guest_drivers_failed'),
    exec_forbidden: () => tr('reports.err.exec_forbidden'),
    host_files_unreadable: () => tr('reports.err.host_files_unreadable'),
    host_files_unsafe: () => tr('reports.err.host_files_unsafe'),
    host_files_too_large: () => tr('reports.err.host_files_too_large'),
    host_files_no_match: () => tr('reports.err.host_files_no_match'),
    exec_partial: () => tr('reports.err.exec_partial'),
    exec_unknown: () => tr('reports.err.exec_unknown'),
    cluster_unreachable: () => tr('reports.err.cluster_unreachable'),
    cluster_not_visible: () => tr('reports.err.cluster_not_visible'),
    kubeconfig_unavailable: () => tr('reports.err.kubeconfig_unavailable'),
    identity_unavailable: () => tr('reports.err.identity_unavailable'),
    audit_crashed: () => tr('reports.err.audit_crashed'),
    run_timeout: () => tr('reports.err.run_timeout'),
    config_invalid: () => tr('reports.err.config_invalid'),
    report_too_large: () => tr('reports.err.report_too_large'),
    partial_rights: () => tr('reports.err.partial_rights'),
    check_timeout: () => tr('reports.err.check_timeout'),
  };
  const STEP = {
    read: () => tr('reports.step.read'), drivers: () => tr('reports.step.drivers'), model: () => tr('reports.step.model'),
    metrics: () => tr('reports.step.metrics'), rules: () => tr('reports.step.rules'),
    done: () => tr('reports.step.done'),
  };
  const STATE = {
    ok: ['ok', () => tr('reports.state.ok')],
    partial: ['warn', () => tr('reports.state.partial')],
    error: ['fail', () => tr('reports.state.error')],
  };
  const MODE = {
    sso: () => tr('reports.mode.sso'), delegated: () => tr('reports.mode.delegated'),
    console: () => tr('reports.mode.console'), cli: () => tr('reports.mode.cli'),
  };
  const DL = {
    'report.html': [() => tr('reports.dl.html'), () => tr('reports.t.dl.html')],
    'report.json': [() => tr('reports.dl.json'), () => tr('reports.t.dl.json')],
    'vms.csv': [() => tr('reports.dl.vms'), () => tr('reports.t.dl.vms')],
    'findings.csv': [() => tr('reports.dl.findings'), () => tr('reports.t.dl.findings')],
    'drivers.csv': [() => tr('reports.dl.drivers'), () => tr('reports.t.dl.drivers')],
    'hosts.csv': [() => tr('reports.dl.hosts'), () => tr('reports.t.dl.hosts')],
  };
  const EXEC = {
    yes: ['ok', () => tr('reports.exec.yes')],
    partial: ['warn', (e) => tr('reports.exec.partial', { n: (e.namespaces || 0) - (e.missing || []).length - (e.unchecked || 0), total: e.namespaces || 0 })],
    no: ['fail', () => tr('reports.exec.no')],
    unknown: ['dim', () => tr('reports.exec.unknown')],
  };

  let cur = null;      // { host, timer, data, scope, id, report }
  let modal = null;    // fenêtre de lancement ou de suppression ouverte

  const errText = (code) => (ERR[code] ? ERR[code]() : code);
  const tip = (text) => `class="tip" data-tip="${esc(text)}" title="${esc(text)}"`;
  const badge = (cls, text, t) =>
    `<span class="badge ${cls}${t ? ' tip' : ''}"${t ? ` data-tip="${esc(t)}" title="${esc(t)}"` : ''}>${esc(text)}</span>`;
  const when = (iso) => {
    const d = iso ? new Date(iso) : null;
    return d && !isNaN(d) ? d.toLocaleString() : (iso || '');
  };
  const chips = (names) => (names || []).map((n) => `<span class="badge dim rpt-chip">${esc(n)}</span>`).join(' ');

  async function getJSON(url) {
    const r = await fetch(url, { credentials: 'same-origin' });
    const d = await r.json().catch(() => ({}));
    return { ok: r.ok, status: r.status, d };
  }

  function syncAddress() {
    if (window.Router && Router.syncFromScreen) Router.syncFromScreen();
  }

  // -- cycle de vie -------------------------------------------------------------

  function start(host, nav) {
    if (!host) return;
    const n = nav || {};
    if (!cur || cur.host !== host) cur = { host, timer: null, data: null, scope: '', id: null, report: null };
    cur.id = n.id && ID_RE.test(n.id) ? n.id : null;
    clearInterval(cur.timer);
    cur.timer = setInterval(() => { if (!cur.id) load(); }, REFRESH_MS);
    if (cur.id) showReport(cur.id);
    else load();
    if (n.isNew) openNew();
    else if (modal && modal.dataset.kind === 'new') closeModal(false);
  }

  function stop() {
    if (cur) clearInterval(cur.timer);
    closeModal(false);
  }

  function current() { return cur ? cur.id : null; }
  function isNewOpen() { return !!(modal && modal.dataset.kind === 'new'); }

  // -- liste --------------------------------------------------------------------

  async function load() {
    if (!cur) return;
    const { ok, status, d } = await getJSON('/api/reports' + (cur.scope ? `?scope=${enc(cur.scope)}` : ''));
    if (!cur || cur.id) return;
    if (!ok) {
      cur.host.innerHTML = `<div class="card rpt-list"><p class="form-hint">${esc(d.error || `HTTP ${status}`)}</p></div>`;
      return;
    }
    cur.data = d;
    renderList();
  }

  function scopes(reports) {
    const seen = new Map();
    reports.forEach((m) => { if (!seen.has(m.scope_id)) seen.set(m.scope_id, m.clusters || []); });
    return [...seen.entries()];
  }

  function stateOf(m) {
    const cl = ((m.summary || {}).clusters) || [];
    const bad = cl.filter((c) => c.state && c.state !== 'ok');
    if (!bad.length) return badge('ok', tr('reports.state.ok'), tr('reports.t.stateOk'));
    if (bad.length === cl.length && bad.every((c) => c.state === 'error')) {
      return badge('fail', tr('reports.state.error'), tr('reports.t.stateError'));
    }
    return badge('warn', tr('reports.state.partial'),
      tr('reports.t.partial', { list: bad.map((c) => c.name).join(', ') }));
  }

  function renderList() {
    const d = cur.data || {};
    const reports = d.reports || [];
    const running = d.running || [];
    const sc = scopes(reports);
    const head = `<div class="rpt-bar">
        <button type="button" class="btn btn-primary btn-sm tip" data-rpt-new data-tip="${esc(tr('reports.t.new'))}"
          title="${esc(tr('reports.t.new'))}">${icon('add')} ${esc(tr('reports.new'))}</button>
        ${sc.length > 1 || cur.scope ? `<span class="rpt-scopes">
          <button type="button" class="btn btn-sm ${cur.scope ? 'btn-secondary' : 'btn-primary'} tip" data-rpt-scope=""
            data-tip="${esc(tr('reports.t.scopeAll'))}" title="${esc(tr('reports.t.scopeAll'))}">${esc(tr('reports.scope.all'))}</button>
          ${sc.map(([id, names]) => `<button type="button" class="btn btn-sm ${cur.scope === id ? 'btn-primary' : 'btn-secondary'} tip"
            data-rpt-scope="${esc(id)}" data-tip="${esc(tr('reports.t.scope'))}" title="${esc(tr('reports.t.scope'))}">${esc(names.join(', '))}</button>`).join('')}
        </span>` : ''}
      </div>`;
    const runRows = running.map((r) => `<tr class="rpt-running">
        <td>${badge('info', tr('reports.running'), tr('reports.t.running'))}</td><td>${chips(r.clusters)}</td>
        <td colspan="6"></td>
        <td><a href="#activity/action/${enc(r.action_id)}" ${tip(tr('reports.t.action'))}>${icon('activity')}</a></td></tr>`).join('');
    const rows = reports.map((m) => {
      const t = ((m.summary || {}).total) || {};
      return `<tr data-rpt-row="${esc(m.id)}">
        <td><a href="#reports/${enc(m.id)}" ${tip(tr('reports.t.open'))}>${esc(when(m.created_at))}</a>${m.label ? ` <span class="form-hint">${esc(m.label)}</span>` : ''}</td>
        <td>${chips(m.clusters)}</td><td>${esc(m.author || '')}</td>
        <td class="num">${esc(t.vms || 0)}</td><td class="num">${esc(t.critical || 0)}</td>
        <td class="num">${esc(t.warning || 0)}</td><td class="num">${esc(t.info || 0)}</td>
        <td>${stateOf(m)}</td>
        <td>${m.action_id ? `<a href="#activity/action/${enc(m.action_id)}" ${tip(tr('reports.t.action'))}>${icon('activity')}</a>` : ''}</td></tr>`;
    }).join('');
    const empty = !reports.length && !running.length;
    cur.host.innerHTML = `${head}<div class="card rpt-list">${empty
      ? `<p class="rpt-empty">${esc(tr('reports.empty'))}</p>`
      : `<div class="table-scroll"><table class="data-table rpt-table"><thead><tr>
          <th>${esc(tr('reports.col.date'))}</th><th>${esc(tr('reports.col.clusters'))}</th>
          <th>${esc(tr('reports.col.author'))}</th><th class="num">${esc(tr('reports.col.vms'))}</th>
          <th class="num">${esc(tr('reports.col.critical'))}</th><th class="num">${esc(tr('reports.col.warning'))}</th>
          <th class="num">${esc(tr('reports.col.info'))}</th><th>${esc(tr('reports.col.state'))}</th>
          <th>${esc(tr('reports.col.action'))}</th></tr></thead><tbody>${runRows}${rows}</tbody></table></div>`}</div>`;
    cur.host.querySelector('[data-rpt-new]').addEventListener('click', () => { location.hash = '#reports/new'; });
    cur.host.querySelectorAll('[data-rpt-scope]').forEach((b) => b.addEventListener('click', () => {
      cur.scope = b.dataset.rptScope;
      load();
    }));
  }

  // -- un rapport -----------------------------------------------------------------

  function clusterRow(c) {
    const st = STATE[c.state] || STATE.ok;
    return `<tr data-rpt-cluster="${esc(c.name)}"><td>${esc(c.name)}</td><td>${badge(st[0], st[1]())}</td>
      <td>${esc(c.harvester_version || '-')}</td><td class="num">${esc(c.vms)}</td>
      <td class="num">${esc(c.critical)}</td><td class="num">${esc(c.warning)}</td><td class="num">${esc(c.info)}</td>
      <td class="num">${esc(c.not_evaluable)}</td></tr>`;
  }

  function errorsBlock(clusters) {
    const withErr = clusters.filter((c) => (c.errors || []).length);
    if (!withErr.length) return '';
    // jamais repliées : un échec partiel se voit sans clic
    return `<div class="rpt-errors">${withErr.map((c) => `<div class="sto-finding sev-watch" data-rpt-errors="${esc(c.name)}">
        <div class="sto-finding-title">${esc(tr('reports.errorsOf', { cluster: c.name }))}</div>
        <ul>${c.errors.map((e) => `<li data-code="${esc(e.code)}"><b>${esc(errText(e.code))}</b>${e.target || e.kind
          ? ` <code>${esc(e.target || e.kind)}</code>` : ''}<div class="form-hint">${esc(e.message || '')}</div></li>`).join('')}</ul>
      </div>`).join('')}</div>`;
  }

  async function showReport(id) {
    const { ok, status, d } = await getJSON(`/api/reports/${enc(id)}`);
    if (!cur || cur.id !== id) return;
    if (!ok) {
      cur.host.innerHTML = `<div class="card rpt-view"><p class="form-hint">${esc(status === 404 ? tr('reports.notFound') : (d.error || `HTTP ${status}`))}</p>
        <a href="#reports" class="btn btn-secondary btn-sm" ${tip(tr('reports.t.back'))}>${icon('arrowLeft')} ${esc(tr('reports.back'))}</a></div>`;
      return;
    }
    cur.report = d;
    const s = d.summary || {};
    const cl = s.clusters || [];
    const t = s.total || {};
    const cli = d.library_mode === 'cli';
    const tabs = cli ? `<div class="sub-tabs-inline rpt-cluster-tabs">${cl.map((c, i) => `<button type="button"
        class="sub-tab-inline${i ? '' : ' active'} tip" data-rpt-frame-cluster="${esc(c.name)}" data-tip="${esc(tr('reports.t.clusterTab'))}"
        title="${esc(tr('reports.t.clusterTab'))}">${esc(c.name)}</button>`).join('')}</div>` : '';
    const shown = FILES.concat(OPTIONAL_FILES.filter((f) => (d.files || []).includes(f)));
    const frameSrc = `/api/reports/${enc(id)}/view` + (cli && cl.length ? `?cluster=${enc(cl[0].name)}` : '');
    cur.host.innerHTML = `<div class="card rpt-view">
        <div class="rpt-bar">
          <a href="#reports" class="btn btn-secondary btn-sm" ${tip(tr('reports.t.back'))}>${icon('arrowLeft')} ${esc(tr('reports.back'))}</a>
          <h2 class="rpt-title">${esc(when(d.created_at))}${d.label ? ` · ${esc(d.label)}` : ''}</h2>
          <span class="rpt-actions">
            ${shown.map((f) => `<a class="btn btn-secondary btn-sm tip" data-rpt-dl="${esc(f)}" href="/api/reports/${enc(id)}/download/${enc(f)}"
              download data-tip="${esc(DL[f][1]())}" title="${esc(DL[f][1]())}">${icon('download')} ${esc(DL[f][0]())}</a>`).join('')}
            <button type="button" class="btn btn-secondary btn-sm tip" data-rpt-rerun data-tip="${esc(tr('reports.t.rerun'))}"
              title="${esc(tr('reports.t.rerun'))}">${icon('restart')} ${esc(tr('reports.rerun'))}</button>
            ${d.can_delete ? `<button type="button" class="btn btn-danger btn-sm tip" data-rpt-delete data-tip="${esc(tr('reports.t.delete'))}"
              title="${esc(tr('reports.t.delete'))}">${icon('trash')} ${esc(tr('reports.delete'))}</button>` : ''}
          </span>
        </div>
        <p class="form-hint rpt-meta">${esc(tr('reports.byLine', { author: d.author || '', tool: d.tool_version || '' }))} ·
          <span ${tip(tr('reports.t.mode'))}>${esc(MODE[d.mode] ? MODE[d.mode]() : (d.mode || ''))}</span></p>
        <div class="table-scroll"><table class="data-table rpt-summary"><thead><tr>
          <th>${esc(tr('reports.col.cluster'))}</th><th>${esc(tr('reports.col.state'))}</th><th>${esc(tr('reports.col.version'))}</th>
          <th class="num">${esc(tr('reports.col.vms'))}</th><th class="num">${esc(tr('reports.col.critical'))}</th>
          <th class="num">${esc(tr('reports.col.warning'))}</th><th class="num">${esc(tr('reports.col.info'))}</th>
          <th class="num tip" data-tip="${esc(tr('reports.t.notEvaluableCol'))}" title="${esc(tr('reports.t.notEvaluableCol'))}">${esc(tr('reports.col.notEvaluable'))}</th>
          </tr></thead><tbody>${cl.map(clusterRow).join('')}
          <tr class="rpt-total"><td>${esc(tr('reports.total'))}</td><td></td><td></td><td class="num">${esc(t.vms || 0)}</td>
          <td class="num">${esc(t.critical || 0)}</td><td class="num">${esc(t.warning || 0)}</td><td class="num">${esc(t.info || 0)}</td><td></td></tr>
          </tbody></table></div>
        ${errorsBlock(cl)}
      </div>
      ${tabs}
      <iframe class="rpt-frame" sandbox="${SANDBOX}" referrerpolicy="no-referrer" src="${esc(frameSrc)}"
        title="${esc(tr('reports.frame'))}"></iframe>`;
    const h = cur.host;
    h.querySelector('[data-rpt-rerun]').addEventListener('click', () => openNew(d.clusters || []));
    const del = h.querySelector('[data-rpt-delete]');
    if (del) del.addEventListener('click', () => openDelete(d));
    h.querySelectorAll('[data-rpt-frame-cluster]').forEach((b) => b.addEventListener('click', () => {
      h.querySelectorAll('[data-rpt-frame-cluster]').forEach((x) => x.classList.toggle('active', x === b));
      h.querySelector('.rpt-frame').src = `/api/reports/${enc(id)}/view?cluster=${enc(b.dataset.rptFrameCluster)}`;
    }));
  }

  // -- fenêtres -----------------------------------------------------------------

  function closeModal(sync = true) {
    if (!modal) return;
    const wasNew = modal.dataset.kind === 'new';
    if (modal._timer) clearTimeout(modal._timer);
    if (modal._es) modal._es.close();
    modal.remove();
    modal = null;
    if (sync && wasNew) syncAddress();
  }

  function shell(kind, title, sub, body, foot) {
    closeModal(false);
    const m = document.createElement('div');
    m.className = 'modal-overlay active rpt-modal';
    m.dataset.kind = kind;
    m.setAttribute('role', 'dialog');
    m.setAttribute('aria-modal', 'true');
    m.innerHTML = `<div class="modal" style="max-width:720px;">
        <div class="modal-header"><div><h3>${title}</h3>${sub ? `<div class="modal-subtitle">${sub}</div>` : ''}</div>
          <button type="button" class="btn-close tip" data-rpt-close data-tip="${esc(tr('common.cancel'))}" title="${esc(tr('common.cancel'))}">×</button></div>
        <div class="modal-body">${body}</div>
        <div class="modal-footer apply-bar" style="margin:0;">${foot}</div></div>`;
    document.body.appendChild(m);
    m.addEventListener('click', (e) => { if (e.target === m || e.target.closest('[data-rpt-close]')) closeModal(); });
    m.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });
    modal = m;
    return m;
  }

  function visibleClusters() {
    return (window.App && App.listClusters) ? App.listClusters() : [];
  }

  function checkBadge(row) {
    if (!row) return '';
    if (!row.reachable) {
      const code = (row.warnings || [])[0] || 'cluster_unreachable';
      return badge('fail', tr('reports.badge.unreachable'), errText(code));
    }
    const can = row.can_list || {};
    const full = Object.keys(can).length && Object.values(can).every(Boolean);
    return full ? badge('ok', tr('reports.badge.full'), tr('reports.t.badge.full'))
      : badge('warn', tr('reports.badge.partial'), tr('reports.t.badge.partial'));
  }

  function openNew(preset) {
    const all = visibleClusters();
    const chosen = new Set((preset && preset.length ? preset : []).filter((c) => all.includes(c)));
    const guest = !(cur && cur.data && cur.data.settings && cur.data.settings.guest_default === false);
    // 2.11.2 (point 369) : pilotes invités, administrateur seulement (le
    // serveur le refuse aussi), décoché par défaut
    const admin = !!(cur && cur.data && cur.data.admin);
    const body = `
      <div class="form-row"><label>${esc(tr('reports.modal.clusters'))}</label>
        <div class="rpt-clusters">
          <label class="bm-check tip" data-tip="${esc(tr('reports.t.selectAll'))}" title="${esc(tr('reports.t.selectAll'))}">
            <input type="checkbox" data-rpt-all> <b>${esc(tr('reports.selectAll'))}</b></label>
          ${all.map((c) => `<div class="rpt-cl-line" data-rpt-line="${esc(c)}">
            <label class="bm-check tip" data-tip="${esc(tr('reports.t.cluster'))}" title="${esc(tr('reports.t.cluster'))}">
              <input type="checkbox" data-rpt-cl="${esc(c)}" ${chosen.has(c) ? 'checked' : ''}> ${esc(c)}</label>
            <span class="rpt-check" data-rpt-check="${esc(c)}"></span></div>`).join('')
          || `<p class="form-hint">${esc(tr('reports.noCluster'))}</p>`}
        </div></div>
      <label class="bm-check tip" data-tip="${esc(tr('reports.t.guest'))}" title="${esc(tr('reports.t.guest'))}">
        <input type="checkbox" data-rpt-guest ${guest ? 'checked' : ''}> ${esc(tr('reports.guest'))}</label>
      ${admin ? `<label class="bm-check tip" data-tip="${esc(tr('reports.t.drivers'))}" title="${esc(tr('reports.t.drivers'))}">
        <input type="checkbox" data-rpt-drivers> ${esc(tr('reports.drivers'))}</label>` : ''}
      <div class="form-row"><label for="rpt-label">${esc(tr('reports.label'))}</label>
        <input id="rpt-label" type="text" maxlength="80" data-rpt-label class="tip" data-tip="${esc(tr('reports.t.label'))}"
          title="${esc(tr('reports.t.label'))}"></div>
      <div class="rpt-warn form-hint" data-rpt-warn hidden></div>
      <div class="xfer-live-line" data-rpt-progress hidden></div>`;
    const foot = `
      <button type="button" class="btn btn-secondary btn-sm tip" data-rpt-close data-tip="${esc(tr('reports.t.close'))}"
        title="${esc(tr('reports.t.close'))}">${esc(tr('common.cancel'))}</button>
      <span class="tip" data-rpt-go-wrap><button type="button" class="btn btn-primary btn-sm" data-rpt-go disabled>${icon('play')} ${esc(tr('reports.launch'))}</button></span>
      <span class="apply-result" data-rpt-feedback></span>`;
    const m = shell('new', `${icon('general')} ${esc(tr('reports.modal.title'))}`, esc(tr('reports.modal.sub')), body, foot);
    const q = (s) => m.querySelector(s);
    const go = q('[data-rpt-go]');
    const wrap = q('[data-rpt-go-wrap]');
    let seq = 0;
    let checked = {};
    const selected = () => [...m.querySelectorAll('[data-rpt-cl]')].filter((c) => c.checked).map((c) => c.dataset.rptCl);
    const drivers = () => { const x = q('[data-rpt-drivers]'); return !!(x && x.checked); };
    const flags = () => Object.assign({ guest: q('[data-rpt-guest]').checked }, drivers() ? { guest_drivers: true } : {});
    function setGo(on, why) {
      go.disabled = !on;
      wrap.dataset.tip = why;
      wrap.title = why;
    }
    function paint() {
      const sel = selected();
      q('[data-rpt-all]').checked = sel.length && sel.length === all.length;
      if (!sel.length) { setGo(false, tr('reports.t.launchNone')); q('[data-rpt-warn]').hidden = true; return; }
      const rows = sel.map((c) => checked[c]).filter(Boolean);
      const done = rows.length === sel.length;
      const reach = rows.filter((r) => r.reachable).length;
      if (done && !reach) setGo(false, tr('reports.t.launchUnreachable'));
      else setGo(true, tr('reports.t.launch'));
      const partial = rows.some((r) => !r.reachable || (r.warnings || []).length);
      q('[data-rpt-warn]').hidden = !partial;
      q('[data-rpt-warn]').textContent = partial ? tr('reports.warnPartial') : '';
    }
    async function check() {
      const sel = selected();
      const n = ++seq;
      m.querySelectorAll('[data-rpt-check]').forEach((s) => {
        if (!sel.includes(s.dataset.rptCheck)) s.innerHTML = '';
        else if (!checked[s.dataset.rptCheck]) s.innerHTML = `<span class="form-hint">${esc(tr('reports.checking'))}</span>`;
      });
      paint();
      if (!sel.length) return;
      const r = await fetch('/api/reports/check', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin', body: JSON.stringify(Object.assign({ clusters: sel }, flags())) });
      const d = await r.json().catch(() => ({}));
      if (n !== seq || modal !== m) return;
      if (!r.ok) { q('[data-rpt-feedback]').textContent = d.error || `HTTP ${r.status}`; return; }
      q('[data-rpt-feedback]').textContent = '';
      (d.clusters || []).forEach((row) => {
        checked[row.cluster] = row;
        const box = m.querySelector(`[data-rpt-check="${CSS.escape(row.cluster)}"]`);
        if (!box) return;
        const ne = row.not_evaluable || [];
        const ex = row.exec && EXEC[row.exec.state] ? EXEC[row.exec.state] : null;
        box.innerHTML = `${checkBadge(row)} ${ex ? badge(ex[0], ex[1](row.exec), tr('reports.t.exec')) : ''} ${ne.length ? `<details class="rpt-ne"><summary class="tip" data-tip="${esc(tr('reports.t.notEvaluable'))}"
          title="${esc(tr('reports.t.notEvaluable'))}">${esc(tr('reports.notEvaluable', { n: ne.length }))}</summary>
          <code>${ne.map(esc).join(', ')}</code></details>` : ''}`;
      });
      paint();
    }
    function schedule() {
      if (m._timer) clearTimeout(m._timer);
      m._timer = setTimeout(check, CHECK_DEBOUNCE_MS);
      paint();
    }
    m.addEventListener('change', (e) => {
      if (e.target.matches('[data-rpt-all]')) {
        m.querySelectorAll('[data-rpt-cl]').forEach((c) => { c.checked = e.target.checked; });
      }
      if (e.target.matches('[data-rpt-guest], [data-rpt-drivers]')) checked = {};
      if (e.target.matches('[data-rpt-all], [data-rpt-cl], [data-rpt-guest], [data-rpt-drivers]')) schedule();
    });
    go.addEventListener('click', async () => {
      if (go.disabled) return;
      go.disabled = true;
      const label = q('[data-rpt-label]').value.trim();
      const r = await fetch('/api/reports', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify(Object.assign({ clusters: selected() }, flags(), label ? { label } : {})) });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        q('[data-rpt-feedback]').textContent = d.code === 'report-running' ? tr('reports.busyMine')
          : d.code === 'reports-busy' ? tr('reports.busyAll') : (d.error || `HTTP ${r.status}`);
        go.disabled = false;
        return;
      }
      if (window.Dock && Dock.poll) Dock.poll();
      follow(m, d);
    });
    if (chosen.size) schedule(); else paint();
    syncAddress();
  }

  function follow(m, d) {
    const line = m.querySelector('[data-rpt-progress]');
    line.hidden = false;
    line.textContent = tr('reports.started', { id: d.action_id });
    if (!window.SSEReconnect) return;
    m._es = SSEReconnect.connect(`/api/stream/${enc(d.action_id)}`, {
      on: {
        step: (ev) => {
          let st = {};
          try { st = JSON.parse(ev.data); } catch { return; }
          const cl = String(st.step_id || '').startsWith('audit:') ? st.step_id.slice(6) : '';
          const stage = String(st.message || '').split(':', 1)[0];
          if (cl) line.textContent = `${cl} · ${STEP[stage] ? STEP[stage]() : (st.message || '')}`;
        },
        end: (ev) => {
          let x = {};
          try { x = JSON.parse(ev.data); } catch { /* fin sans détail */ }
          if (m._es) m._es.close();
          m._es = null;
          if (modal !== m) return;
          if (x.status === 'done' || x.status === 'error') {
            line.innerHTML = `${esc(x.status === 'done' ? tr('reports.done') : tr('reports.failed'))}
              <a href="#reports/${enc(d.report_id)}" class="btn btn-primary btn-sm tip" data-rpt-open
                data-tip="${esc(tr('reports.t.open'))}" title="${esc(tr('reports.t.open'))}">${esc(tr('reports.open'))}</a>`;
            line.querySelector('[data-rpt-open]').addEventListener('click', () => closeModal(false));
          } else {
            line.textContent = tr('reports.cancelled');
          }
          if (cur && !cur.id) load();
        },
      },
    });
  }

  function openDelete(meta) {
    const body = `<p>${esc(tr('reports.deleteConfirm', { date: when(meta.created_at), clusters: (meta.clusters || []).join(', ') }))}</p>
      <div class="xfer-live-line" data-rpt-progress hidden></div>`;
    const foot = `
      <button type="button" class="btn btn-secondary btn-sm tip" data-rpt-close data-tip="${esc(tr('reports.t.close'))}"
        title="${esc(tr('reports.t.close'))}">${esc(tr('common.cancel'))}</button>
      <button type="button" class="btn btn-danger btn-sm tip" data-rpt-delete-go data-tip="${esc(tr('reports.t.deleteGo'))}"
        title="${esc(tr('reports.t.deleteGo'))}">${icon('trash')} ${esc(tr('reports.deleteGo'))}</button>
      <span class="apply-result" data-rpt-feedback></span>`;
    const m = shell('delete', `${icon('trash')} ${esc(tr('reports.deleteTitle'))}`, '', body, foot);
    m.querySelector('[data-rpt-delete-go]').addEventListener('click', async (e) => {
      e.currentTarget.disabled = true;
      const r = await fetch(`/api/reports/${enc(meta.id)}`, { method: 'DELETE', credentials: 'same-origin' });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) { m.querySelector('[data-rpt-feedback]').textContent = d.error || `HTTP ${r.status}`; return; }
      if (window.Dock && Dock.poll) Dock.poll();
      const line = m.querySelector('[data-rpt-progress]');
      line.hidden = false;
      line.textContent = tr('reports.deleting');
      m._es = SSEReconnect.connect(`/api/stream/${enc(d.action_id)}`, {
        on: { end: () => { if (m._es) m._es.close(); m._es = null; closeModal(false); location.hash = '#reports'; } },
      });
    });
  }

  return { start, stop, load, current, isNewOpen, openNew, SANDBOX };
})();

window.Reports = Reports;
