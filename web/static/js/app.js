/* harvester-ops — frontend application
   Vanilla JS, no framework. Multi-cluster, tabs, SSE-driven step indicators. */

const App = (() => {
  let currentCluster = null;
  let currentNamespace = null;
  let currentSSE = null;
  let statusRefreshTimer = null;
  let nsRefreshTimer = null;

  // -------------------------------------------------------------------------
  // DOM helpers
  // -------------------------------------------------------------------------
  const $  = (sel) => document.querySelector(sel);
  const $$ = (sel) => document.querySelectorAll(sel);
  const escapeHtml = (s) => String(s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

  // Sections qui montent une vue du module KVM (v1.96.0) ; depuis la 2.0.0
  // l'hôte KVM vient de la route (page d'un hôte), plus d'un groupe de menu.
  const KVM_VIEWS = { kvmhosts: 'hosts', kvmvms: 'vms', kvmstorage: 'storage', kvmnetworks: 'networks' };
  // 2.0.0 : hôte KVM de la route (page d'un hôte KVM) et onglet de ses
  // Paramètres ; null sur les écrans de flotte. Posés par showRoute.
  let navKvm = null;
  let navKvmTab = null;
  let navHostsKind = null;
  // 2.0.0 (tâche 15) : périmètre de la vue des VMs ({ id, kind, host }) et
  // dossier de la route (#folders/<id>, #containers/folder/<id>, #hosts/folder/<id>)
  let navVms = null;
  let navFolder = null;
  // 2.0.0 (tâche 16) : contrat DR ouvert par l'adresse (#dr/<id>) et action
  // d'Activité demandée par l'adresse (#activity/action/<id>, lien du journal)
  let navDrPlan = null;
  let navReport = null;     // 2.11.0 : { id, isNew } de #reports/...
  let navActivityAction = null;
  let pendingActionOpen = null;
  const KVM_SCREENS = ['kvmhosts', 'kvmvms', 'kvmstorage', 'kvmnetworks', 'kvmparams', 'kvmdr'];

  function setTab(name) {
    // 2.0.0 : le menu des hôtes (host-nav.js) peint son entrée active
    // d'après la route ; l'adresse, et non plus localStorage, garde l'écran.
    $$('.tab-content').forEach(c => c.classList.toggle('active', c.id === 'tab-' + name));
    if (name === 'overview')   {
      refreshStatus({ veil: true });
      // 2.0.0 : les événements sont un bloc sous les métriques ; la vue en
      // blocs des nœuds est Paramètres > Nœuds (mode « cluster »)
      const mode = overviewMode();
      mountTopology(overviewBoard(mode));
      if (mode === 'events') document.querySelector('.overview-subtab[data-subtab="events"]')?.scrollIntoView({ block: 'start' });
    }
    // 2.0.0 : Paramètres > Mise à jour, le contenu de la fenêtre Upgrade dans la page
    if (name === 'hupgrade') { if (window.Upgrade && Upgrade.mount) Upgrade.mount(currentCluster, $('#hupgrade-host')); }
    else if (window.Upgrade && Upgrade.unmount) Upgrade.unmount();
    // 2.0.0 : Paramètres > Connexion
    if (name === 'hconn' && window.HostPage) HostPage.renderConn(currentCluster);
    if (name === 'namespaces') { refreshNamespaces(true); }
    if (name === 'activity')   refreshActivity();
    if (name === 'shutdown')   loadVMOrder();
    // v1.76.0 : vue globale des migrations VMware, un module autonome comme
    // les sections de Cluster (démarré/arrêté avec l'onglet, jamais en fond)
    if (name === 'forkliftglobal') { if (window.ForkliftGlobal) ForkliftGlobal.start($('#forklift-global-host')); }
    else if (window.ForkliftGlobal) ForkliftGlobal.stop();
    // v1.85.0 : toutes les VMs, même cycle (rafraîchie seulement à l'écran)
    if (name === 'allvms') { if (window.AllVMs) AllVMs.start($('#all-vms-host'), navVms); }
    else if (window.AllVMs) AllVMs.stop();
    // 2.0.0 : la vue « Dossiers », trois groupes (VMs, conteneurs, hôtes)
    if (name === 'folders') { if (window.FoldersView) FoldersView.start($('#folders-view-host'), navFolder); }
    else if (window.FoldersView) FoldersView.stop();
    // v1.91.0 : les charges de conteneurs, même cycle que les VMs
    if (name === 'containers') { if (window.Containers) Containers.current.start($('#containers-host')); }
    else if (window.Containers) Containers.current.stop();
    if (name === 'allcontainers') { if (window.Containers) Containers.all.start($('#all-containers-host'), { folder: navFolder }); }
    else if (window.Containers) Containers.all.stop();
    // v1.93.0 : Shared resources > GPU, l'inventaire de la flotte
    if (name === 'gpus') { if (window.Gpus) Gpus.start($('#gpus-host')); }
    else if (window.Gpus) Gpus.stop();
    // v1.94.0 : Shared resources > Bookings
    if (name === 'bookings') { if (window.Bookings) Bookings.start($('#bookings-host')); }
    else if (window.Bookings) Bookings.stop();
    // v1.95.0 : Shared resources > Usage
    if (name === 'usage') { if (window.Usage) Usage.start($('#usage-host')); }
    else if (window.Usage) Usage.stop();
    // 2.11.0 : Rapports (audits harvester-reports), démarrée/arrêtée avec l'onglet
    if (name === 'reports') { if (window.Reports) Reports.start($('#reports-host'), navReport || {}); }
    else if (window.Reports) Reports.stop();
    // Disaster Recovery : contrats (tous les clusters) et sous-onglet d'un cluster
    if (name === 'drplans') {
      if (window.Replication) Replication.start($('#rp-plans-host'), 'all');
      if (navDrPlan && window.ReplicationPlan) ReplicationPlan.open(navDrPlan);
    }
    else if (name === 'clusterdr') { if (window.Replication) Replication.start($('#rp-cluster-host'), 'cluster', currentCluster); }
    else if (window.Replication) Replication.stop();
    if (name === 'drlinks') { if (window.Replication) Replication.startLinks($('#rp-links-host')); }
    else if (window.Replication) Replication.stopLinks();
    // v1.96.0 : KVM > Hôtes, Machines virtuelles, Stockage, Réseaux
    // 2.0.0 : sur la page d'un hôte KVM, l'hôte est imposé à la vue
    if (KVM_VIEWS[name]) { if (window.KVM) KVM.start(KVM_VIEWS[name], $(`#kvm-${KVM_VIEWS[name]}-host`), { host: navKvm }); }
    else if (window.KVM) KVM.stop();
    if (name === 'kvmparams' && window.HostPage) HostPage.renderKvmParams(navKvm, navKvmTab || 'system');
    // 2.0.0 : index des hôtes (#hosts, #hosts/<famille>)
    if (name === 'hosts') { if (window.HostsIndex) HostsIndex.start($('#hosts-index-host'), { kind: navHostsKind, folder: navFolder }); }
    else if (window.HostsIndex) HostsIndex.stop();
    // v1.57.0 : Storage, Network, Add-ons, Security montent leur onglet
    // (une vue de blocs ou une liste) ; les autres pages coupent les listes.
    const section = window.Sections && Sections.isSection(name);
    if (section) Sections.activate(name);
    else if (window.Sections) Sections.stopLists();
    // Quitter l'aperçu coupe le rafraîchissement de la topologie. Il
    // continuait sinon d'interroger le cluster en arrière-plan — et, après
    // une bascule, l'ANCIEN cluster : c'est ce qui repeignait les VMs de
    // harv1 sur un aperçu titré harv3.
    if (name !== 'overview' && !section) stopBoards(null);
    // Navigation 2.0 : l'adresse suit l'écran (F5 rend l'écran exact). Sans
    // effet pendant que le routeur applique lui-même une adresse.
    if (window.Router) Router.syncFromScreen();
  }

  /** Mode de l'aperçu : metrics (métriques + bloc Événements), events (le
   *  même, défilé sur les événements) ou cluster (Paramètres > Nœuds). */
  let ovMode = null;
  function overviewMode() { return ovMode || savedOverviewMode(); }
  /** Vue de blocs montée pour un mode de l'aperçu. */
  const overviewBoard = (mode) => (mode === 'cluster' ? 'cluster' : 'events');

  // v1.57.0 : un navigateur peut encore garder « storage », « network »,
  // « fabric » ou « vpc », partis dans leurs sections : on revient aux
  // métriques plutôt que de monter une vue dont la zone est ailleurs.
  function savedOverviewMode() {
    let m = 'metrics';
    try { m = localStorage.getItem('harvester_ops_overview_subtab') || 'metrics'; } catch {}
    return ['metrics', 'cluster', 'events'].includes(m) ? m : 'metrics';
  }

  function setStepStatus(panelId, stepId, status, msg) {
    const li = $(`#${panelId} li[data-step="${stepId}"]`);
    if (!li) return;
    li.classList.remove('running', 'done', 'error', 'skipped', 'progress', 'warn');
    if (status) li.classList.add(status);
    if (msg !== undefined) li.querySelector('.msg').textContent = msg;
  }

  function resetSteps(panelId) {
    $$(`#${panelId} li.step`).forEach(li => {
      li.classList.remove('running', 'done', 'error', 'skipped', 'progress', 'warn');
      li.querySelector('.msg').textContent = '';
    });
  }

  function appendLog(targetSel, message, level) {
    const el = $(targetSel);
    if (!el) return;
    const span = document.createElement('span');
    if (level) span.className = level;
    span.textContent = message + '\n';
    el.appendChild(span);
    el.scrollTop = el.scrollHeight;
  }

  // -------------------------------------------------------------------------
  // API helpers
  // -------------------------------------------------------------------------
  async function api(path, opts = {}) {
    const res = await fetch(path, { ...opts, headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) } });
    if (!res.ok) {
      // Un refus de rôle mérite sa phrase : « HTTP 403 » laisse l'opérateur
      // croire à une panne alors qu'il lui manque un droit.
      if (res.status === 403) {
        const d = await res.json().catch(() => ({}));
        if (d && d.required) {
          throw new Error(i18n.t('role.denied', { required: d.required, role: d.role })
                          || `needs role ${d.required}`);
        }
      }
      // v1.44.10 : un arrêt ou un démarrage déjà en cours sur ce cluster.
      // La réponse dit lequel ; l'appelant l'affiche dans le journal.
      if (res.status === 409) {
        const d = await res.json().catch(() => ({}));
        const err = new Error(d.error || `${path}: HTTP 409`);
        err.status = 409;
        err.body = d;
        throw err;
      }
      throw new Error(`${path}: HTTP ${res.status}`);
    }
    return res.json();
  }

  // -------------------------------------------------------------------------
  // Rôle de la session. Le serveur décide et refuse ; l'interface se contente
  // de ne pas proposer ce qui sera refusé, et de le DIRE.
  // -------------------------------------------------------------------------
  let sessionRole = 'admin';
  let roleKnown = false;

  // v1.50.0 : une session Rancher expirée ne doit pas laisser l'écran
  // tourner sur des 401 : on retourne à la page de connexion.
  (function watchExpiredSession() {
    if (window.__hopsFetchWrapped) return;
    window.__hopsFetchWrapped = true;
    const orig = window.fetch.bind(window);
    window.fetch = async (...args) => {
      const r = await orig(...args);
      if (r.status === 401 && document.body.classList.contains('auth-rancher')) {
        window.location.href = '/login';
      }
      // v1.56.0 : lectures refusées par la RBAC du cluster (ou par Rancher)
      // pendant cette requête ; le bandeau les dit au lieu d'une vue vide.
      const denied = r.headers && r.headers.get('X-Cluster-Denied');
      if (denied && window.AccessNotice) {
        try { AccessNotice.report(JSON.parse(denied)); } catch { /* en-tête illisible : rien */ }
      }
      return r;
    };
  })();

  async function loadRole() {
    try {
      const d = await fetch('/api/whoami').then(r => r.json());
      sessionRole = d.role || 'admin';
      roleKnown = true;
      // 2.0.0 : les vues qui grisent leurs boutons d'après le rôle le suivent
      document.dispatchEvent(new CustomEvent('hops:role', { detail: { role: sessionRole } }));
      document.body.classList.toggle('auth-rancher', d.auth === 'rancher');
      // v1.56.0 : le compte et la déconnexion vivent dans le menu du compte
      // (en haut à droite), pour tous les modes de connexion
      if (window.UserMenu) UserMenu.update(d);
      if (window.AccessNotice) AccessNotice.setIdentity(d);
      if (d.auth === 'rancher' && window.AccessNotice) {
        // les clusters que Rancher ne laisse pas ouvrir, et pourquoi
        fetch('/api/clusters').then(r => r.json())
          .then(c => AccessNotice.clusters(c.hidden || []))
          .catch(() => {});
      }
      document.body.classList.remove('role-viewer', 'role-operator', 'role-admin');
      document.body.classList.add(`role-${sessionRole}`);
      document.body.classList.toggle('roles-active', !!d.roles_active);
      const badge = $('#session-role');
      if (badge) {
        badge.hidden = !d.roles_active;
        badge.textContent = d.user ? `${d.user} · ${sessionRole}` : sessionRole;
        badge.classList.toggle('via-rancher', d.auth === 'rancher');
        // Clés en toutes lettres : `i18n.t(\`role.desc.${x}\`)` est
        // invisible au contrôle de parité, qui ne lit que des littéraux.
        const desc = sessionRole === 'admin' ? i18n.t('role.desc.admin')
                   : sessionRole === 'operator' ? i18n.t('role.desc.operator')
                   : i18n.t('role.desc.viewer');
        // v1.32.0 : le rôle console et ce que le CLUSTER voit sont deux
        // choses différentes. Sans délégation, tout part avec un kubeconfig
        // administrateur et aucune règle du cluster ne s'applique ; le dire
        // vaut mieux que de le laisser croire.
        let cluster;
        if (d.auth === 'rancher') cluster = i18n.t('role.cluster.rancher');
        else if (!d.delegation_active) cluster = i18n.t('role.cluster.shared');
        else if (d.cluster_user) cluster = i18n.t('role.cluster.as', { user: d.cluster_user });
        else cluster = i18n.t('role.cluster.none');
        badge.title = `${desc}\n${cluster}`;
        badge.classList.toggle('delegated', !!d.delegation_active);
        badge.classList.toggle('no-identity',
                               !!d.delegation_active && !d.cluster_user);
      }
    } catch { /* pas de whoami : on ne bride rien côté écran */ }
  }

  // -------------------------------------------------------------------------
  // Cluster selection
  // -------------------------------------------------------------------------
  /** Pose le cluster courant sans rien recharger (en-tête, mémoire du
   *  dernier hôte Harvester) ; les refus de l'ancien cluster sont effacés. */
  function commitCluster(name) {
    const previous = currentCluster;
    currentCluster = name;
    // v1.56.0 : les refus de l'ancien cluster ne valent pas pour celui-ci
    if (previous && previous !== name && window.AccessNotice) AccessNotice.reset();
    $$('.cluster-name').forEach(el => el.textContent = name);
    // v1.4.32: persist the selection so F5 restores the same cluster
    // (was always defaulting to the first <select> option).
    try { localStorage.setItem('harvester_ops_current_cluster', name); } catch {}
    return previous;
  }

  async function setCluster(name, opts = {}) {
    if (!name) return;
    const previous = commitCluster(name);

    // Premier choix de la session : il n'y a rien à l'écran à remplacer,
    // le voile n'aurait rien à masquer.
    if (!previous || opts.silent) { await refreshStatus(); return; }

    if (window.Veil) {
      // La chaîne traduite garde son `{name}` : c'est le voile qui le
      // remplace, pour pouvoir le mettre en valeur sans injecter de HTML.
      await window.Veil.during(null, {
        message: i18n.t('cluster.switching'),
        name,
        hint: i18n.t('cluster.switchingHint'),
      }, reloadForCluster);
    } else {
      await reloadForCluster();
    }
  }

  /**
   * Recharge la vue affichée pour le cluster courant.
   *
   * Les onglets masqués se reconstruisent à leur activation (setTab et les
   * sélecteurs de sous-onglets appellent déjà leur rafraîchissement) ; le
   * seul qui restait figé était CELUI QUI EST À L'ÉCRAN. On y voyait donc
   * les données du cluster précédent — sur l'onglet Cluster API par
   * exemple, le diagnostic n'était jamais réinterrogé.
   */
  async function reloadForCluster() {
    const active = document.querySelector('.tab-content.active')?.id
      ?.replace(/^tab-/, '') || 'overview';
    const jobs = [refreshStatus({ veil: true })];   // alimente aussi l'en-tête

    if (active === 'namespaces') jobs.push(refreshNamespaces(true));
    if (active === 'activity')   jobs.push(refreshActivity());
    if (active === 'shutdown')   jobs.push(loadVMOrder());
    // v1.76.0 : la vue globale des migrations ne dépend pas du cluster
    // sélectionné, mais un rafraîchissement ne coûte rien et garde le
    // même réflexe que les autres onglets de tête (Activity).
    if (active === 'forkliftglobal' && window.ForkliftGlobal) {
      jobs.push(ForkliftGlobal.start($('#forklift-global-host')));
    }
    if (active === 'allvms' && window.AllVMs) jobs.push(AllVMs.load());
    // 2.0.0 : la vue « Dossiers » (flotte entière) relit ses trois groupes
    if (active === 'folders' && window.FoldersView) FoldersView.start(document.querySelector('#folders-view-host'), FoldersView.current());
    if (active === 'containers' && window.Containers) jobs.push(Containers.current.load());
    if (active === 'allcontainers' && window.Containers) jobs.push(Containers.all.load());
    if (active === 'gpus' && window.Gpus) jobs.push(Gpus.load());
    if (active === 'bookings' && window.Bookings) jobs.push(Bookings.load());
    if (active === 'usage' && window.Usage) jobs.push(Usage.load());
    if (active === 'clusterdr' && window.Replication) jobs.push(Replication.start($('#rp-cluster-host'), 'cluster', currentCluster));
    // les contrats et les liens ne dépendent pas du cluster choisi ; relus comme Activity
    if (active === 'drplans' && window.Replication) jobs.push(Replication.load());
    // 2.11.0 : les rapports ne dépendent pas du cluster choisi ; relus comme les contrats
    if (active === 'reports' && window.Reports) jobs.push(Reports.load());
    if (active === 'drlinks' && window.Replication) jobs.push(Replication.loadLinks());
    if (window.Replication) Replication.paintBadges();
    // KVM ne dépend pas du cluster choisi ; relu comme Activity
    if (['kvmhosts', 'kvmvms', 'kvmstorage', 'kvmnetworks'].includes(active) && window.KVM) jobs.push(KVM.load());
    if (active === 'hosts' && window.HostsIndex) jobs.push(HostsIndex.reload());
    // 2.0.0 : Paramètres d'un hôte KVM relus de même ; kvmdr est un état vide fixe
    if (active === 'kvmparams' && window.HostPage) jobs.push(HostPage.renderKvmParams(navKvm, navKvmTab || 'system'));
    if (active === 'overview') {
      // coupe aussi les vues de l'ancien cluster (bloc Événements compris)
      mountTopology(overviewBoard(overviewMode()));
    }
    if (active === 'hupgrade' && window.Upgrade && Upgrade.mount) Upgrade.mount(currentCluster, $('#hupgrade-host'));
    if (active === 'hconn' && window.HostPage) jobs.push(HostPage.renderConn(currentCluster));
    if (active === 'automation' && window.CAPI && window.CAPI.reactivate) {
      jobs.push(window.CAPI.reactivate());
    }
    // v1.57.0 : les sections de Harvester relisent le nouveau cluster
    if (['storage', 'network', 'addons', 'security', 'monlog', 'vmimport', 'forklift', 'advanced'].includes(active) && window.Sections) {
      jobs.push(Sections.activate(active));
    }
    // allSettled : un onglet en erreur ne doit pas laisser le voile en place.
    await Promise.allSettled(jobs);
  }

  // -------------------------------------------------------------------------
  // Overview tab
  // -------------------------------------------------------------------------
  /**
   * Aperçu. Le voile n'est posé que si la zone est visible ET que la
   * réponse tarde : un cluster qui répond en 80 ms ne doit pas produire un
   * clignotement, un cluster distant qui prend cinq secondes ne doit pas
   * laisser croire que les chiffres affichés sont les siens.
   */
  async function refreshStatus(opts = {}) {
    if (!currentCluster) return;
    // Un rafraîchissement DE FOND ne floute rien : le voile est réservé aux
    // chargements demandés par l'opérateur (arrivée sur l'onglet, bascule
    // de cluster). Sinon la zone clignoterait à chaque cycle du minuteur.
    if (!opts.veil) return refreshStatusInner();
    const zone = document.querySelector('.overview-subtab[data-subtab="metrics"]');
    const visible = zone && !zone.hidden
      && document.querySelector('#tab-overview.tab-content.active');
    if (!visible || !window.Veil) return refreshStatusInner();
    return window.Veil.during(zone, {
      message: i18n.t('overview.loading'),
      name: currentCluster,
      delay: 250,
    }, refreshStatusInner);
  }

  /** 2.11.1 : reconstruction des répliques Longhorn coupée. `maintenance-
   *  left` : laissée par un arrêt (la console la rétablit d'elle-même dès
   *  que Longhorn est prêt, sauf interrupteur) ; `disabled` : 0 posé par
   *  quelqu'un d'autre, jamais changé d'office. Le bouton lance l'action
   *  suivie `rebuild-restore` (administrateur, le serveur décide). */
  function renderRebuildFinding(cluster, f) {
    const box = $('#lh-rebuild-finding');
    if (!box) return;
    if (!f) { box.hidden = true; box.innerHTML = ''; return; }
    const since = f.since ? new Date(f.since) : null;
    const when = since && !isNaN(since) ? since.toLocaleString() : '';
    let text;
    if (f.code === 'maintenance-left') {
      text = when ? i18n.t('lhr.left', { since: when }) : i18n.t('lhr.leftNoTime');
      if (f.auto) text += ' ' + i18n.t('lhr.auto');
    } else {
      text = i18n.t('lhr.disabled');
    }
    if (f.busy) text += ' ' + i18n.t('lhr.busy');
    const admin = (role() || 'admin') === 'admin';
    const tip = f.busy ? i18n.t('lhr.restoreBusyTip')
      : !admin ? i18n.t('lhr.restoreViewer')
      : i18n.t('lhr.restoreTip', { setting: f.setting || '', value: f.target || '5' });
    box.innerHTML = `${Icons.svg('warn')} <span class="lh-rebuild-text">${escapeHtml(text)}</span>
      <button type="button" class="btn btn-sm btn-secondary tip" id="btn-lh-rebuild-restore"
              title="${escapeHtml(tip)}" data-tip="${escapeHtml(tip)}"${f.busy || !admin ? ' disabled' : ''}>
        ${escapeHtml(i18n.t('lhr.restore'))}</button>`;
    box.dataset.code = f.code;
    box.hidden = false;
    const btn = box.querySelector('#btn-lh-rebuild-restore');
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      try {
        const run = await api(`/api/clusters/${encodeURIComponent(cluster)}/longhorn-rebuild/restore`,
                              { method: 'POST', body: '{}' });
        box.querySelector('.lh-rebuild-text').textContent = i18n.t('lhr.started', { id: run.id || '' });
      } catch (e) {
        btn.disabled = false;
        box.querySelector('.lh-rebuild-text').textContent = String(e.message || e);
      }
    });
  }

  /** Cluster déclaré mais hors tension. On vide les compteurs au lieu de
   *  laisser ceux du cluster précédent, qui se liraient comme les siens. */
  function showUnreachable(data) {
    ['#m-nodes', '#m-vms', '#m-volumes', '#m-rebuild'].forEach(sel => {
      const el = $(sel);
      if (el) el.textContent = '–';
    });
    renderRebuildFinding(data.cluster, null);
    const tbody = $('#nodes-table tbody');
    if (tbody) tbody.innerHTML = '';
    const banner = $('#status-error-banner') || (() => {
      const b = document.createElement('div');
      b.id = 'status-error-banner';
      b.className = 'status-error-banner';
      const overview = $('#tab-overview');
      if (overview) overview.insertBefore(b, overview.firstChild);
      return b;
    })();
    banner.innerHTML = `${Icons.svg('warn')} ${
      escapeHtml(i18n.t('overview.clusterUnreachable', { name: data.cluster || '' }))
    } <code>${escapeHtml(data.endpoint || '')}</code>`;
  }

  async function refreshStatusInner() {
    if (!currentCluster) return;
    // Le cluster interrogé est figé ICI. Une réponse qui arrive après une
    // bascule doit être jetée : sans cette garde, l'échec tardif d'un
    // cluster éteint repeignait l'écran d'un cluster bien vivant, qui
    // s'affichait alors « not ready » sans raison.
    const asked = currentCluster;
    try {
      const data = await api(`/api/status/${encodeURIComponent(asked)}`);
      if (asked !== currentCluster) return;

      // Cluster déclaré mais injoignable : ce n'est pas une panne de
      // l'outil, et le dire franchement vaut mieux qu'un écran vide.
      if (data.unreachable) { showUnreachable(data); return; }

      // Clear any previous error banner on a successful refresh
      const old = $('#status-error-banner');
      if (old) old.remove();
      // v1.62.0 : les jauges d'usage réel, à côté des compteurs
      if (window.ClusterUsage) window.ClusterUsage.render(asked);
      const s = data.summary || {};
      $('#m-nodes').textContent = `${s.nodes_ready || 0} / ${s.nodes_total || 0}`;
      $('#m-vms').textContent = `${s.vms_running || 0} / ${s.vms_total || 0}`;
      const vol = data.longhorn?.volumes_by_state || {};
      $('#m-volumes').textContent = Object.entries(vol).map(([k, v]) => `${v} ${k}`).join(', ') || '–';
      $('#m-rebuild').textContent = data.longhorn?.concurrent_rebuild_limit ?? '–';
      renderRebuildFinding(asked, data.longhorn?.rebuild_finding || null);

      const tbody = $('#nodes-table tbody');
      tbody.innerHTML = '';
      (data.nodes || []).forEach(n => {
        const tr = document.createElement('tr');
        tr.innerHTML = `
          <td>${n.name}</td>
          <td>${n.ready === 'True' ? '<span class="phase Running">Ready</span>' : '<span class="phase Failed">NotReady</span>'}</td>
          <td>${n.schedulable ? Icons.svg('ok', { cls: 'icon-ok' }) : '<span class="phase Stopped">Cordoned</span>'}</td>
          <td>${(n.roles || []).join(', ')}</td>
          <td><button class="btn-node-notes tip" data-tip-i18n="overview.nodeNotesTip" data-node="${n.name}" title="${i18n.t('overview.nodeNotesTip')}">${Icons.svg('notes')}</button></td>`;
        tr.querySelector('.btn-node-notes').addEventListener('click', () => {
          window.Notes && Notes.open('node', currentCluster, n.name);
        });
        tbody.appendChild(tr);
      });
    } catch (e) {
      console.warn('status refresh failed', e);
      // Surface a banner on the Overview tab so the user sees WHY the
      // metrics are blank, instead of staring at "–" placeholders.
      const banner = $('#status-error-banner') || (() => {
        const b = document.createElement('div');
        b.id = 'status-error-banner';
        b.className = 'status-error-banner';
        const overview = $('#tab-overview');
        if (overview) overview.insertBefore(b, overview.firstChild);
        return b;
      })();
      let detail = e.message || String(e);
      try {
        const parsed = JSON.parse(detail.split('\n').slice(-1)[0] || '{}');
        if (parsed.hint) detail = parsed.hint;
        else if (parsed.stderr) detail = parsed.stderr;
      } catch {}
      banner.innerHTML = `${Icons.svg('warn')} ${escapeHtml(i18n.t('overview.statusError'))}: ${escapeHtml(detail)}`;
    }
  }

  // -------------------------------------------------------------------------
  // Namespaces tab
  // -------------------------------------------------------------------------
  // -------------------------------------------------------------------------
  // Namespaces tab — with bulk actions, per-row runStrategy, auto-select first
  // -------------------------------------------------------------------------
  const nsSelection = new Set();   // "ns/name" strings
  let nsSortKey = 'name';
  let nsSortDir = 'asc';            // 'asc' | 'desc'

  // v1.61.0 : « 4Gi » -> octets, pour trier la mémoire
  function memBytes(m) {
    const x = /^([0-9.]+)\s*([KMGT]i?)?$/.exec(String(m || ''));
    if (!x) return 0;
    const u = { K: 1e3, M: 1e6, G: 1e9, T: 1e12, Ki: 2 ** 10, Mi: 2 ** 20, Gi: 2 ** 30, Ti: 2 ** 40 }[x[2]] || 1;
    return parseFloat(x[1]) * u;
  }

  function sortVMs(vms) {
    const cmp = (a, b) => {
      let av, bv;
      switch (nsSortKey) {
        case 'phase':
          av = (a.phase || ''); bv = (b.phase || ''); break;
        case 'runStrategy':
          av = (a.runStrategy || ''); bv = (b.runStrategy || ''); break;
        case 'cpu':
          return (nsSortDir === 'asc' ? 1 : -1) * ((a.cpu || 0) - (b.cpu || 0));
        case 'memory':
          return (nsSortDir === 'asc' ? 1 : -1) * (memBytes(a.memory) - memBytes(b.memory));
        case 'ip':
          av = (a.ips || [])[0] || ''; bv = (b.ips || [])[0] || ''; break;
        case 'node':
          av = a.node || ''; bv = b.node || ''; break;
        default:
          av = a.name; bv = b.name;
      }
      const r = av.localeCompare(bv, undefined, { numeric: true });
      return nsSortDir === 'asc' ? r : -r;
    };
    return [...vms].sort(cmp);
  }

  // v1.61.0 : filtre de la liste des VMs : chaque mot doit correspondre au
  // nom, à une IP, au nœud, ou à un label (clé, ou clé=valeur)
  let nsVmFilter = '';
  let lastNsVMs = [];
  function vmMatches(vm, words) {
    const labels = vm.labels || {};
    return words.every((w) => {
      if (w.includes('=')) {
        const [k, v] = w.split('=', 2);
        return Object.entries(labels).some(([lk, lv]) => lk.toLowerCase() === k && String(lv).toLowerCase() === v);
      }
      return vm.name.toLowerCase().includes(w) || (vm.node || '').toLowerCase().includes(w)
        || (vm.ips || []).some(ip => ip.includes(w))
        || Object.keys(labels).some(lk => lk.toLowerCase().includes(w));
    });
  }

  async function refreshNamespaces(autoSelectFirst = false) {
    if (!currentCluster) return;
    // Même garde que pour l'aperçu : une réponse arrivée après une bascule
    // ne doit pas repeindre l'écran du cluster suivant.
    const asked = currentCluster;
    try {
      const data = await api(`/api/vms/${encodeURIComponent(asked)}`);
      if (asked !== currentCluster) return;
      if (data.unreachable) {
        const sel = $('#ns-dropdown');
        if (sel) sel.innerHTML = '';
        // Le message va dans le CORPS du tableau : remplacer l'onglet
        // entier emporterait la liste déroulante et la barre d'outils, que
        // rien ne reconstruirait.
        const tbody = $('#ns-vms-table tbody');
        if (tbody) {
          tbody.innerHTML = `<tr><td colspan="8" class="empty-state">${
            Icons.svg('warn', { size: 14 })} ${
            escapeHtml(i18n.t('overview.clusterUnreachable', { name: data.cluster || '' }))
          } <code>${escapeHtml(data.endpoint || '')}</code></td></tr>`;
        }
        const count = $('#ns-vm-count');
        if (count) count.textContent = '–';
        return;
      }
      const groups = {};
      (data.vms || []).forEach(vm => {
        (groups[vm.namespace] = groups[vm.namespace] || []).push(vm);
      });
      // Navigation 2.0 : « Aller à la VM » de la recherche du menu
      if (pendingVm && pendingVm.cluster === asked) {
        if (groups[pendingVm.ns]) currentNamespace = pendingVm.ns;
        const f = $('#ns-vm-filter');
        if (f) f.value = pendingVm.name;
        nsVmFilter = pendingVm.name;        // le filtre de la liste, comme une saisie
        pendingVm = null;
      }

      // Populate the namespace dropdown
      const sortedNs = Object.keys(groups).sort();
      const sel = $('#ns-dropdown');
      if (sel) {
        const prev = sel.value;
        sel.innerHTML = sortedNs.map(ns =>
          `<option value="${ns}">${ns} (${groups[ns].length})</option>`).join('');
        // Restore selection or auto-pick first
        if (currentNamespace && groups[currentNamespace]) {
          sel.value = currentNamespace;
        } else if (autoSelectFirst && sortedNs.length > 0) {
          sel.value = sortedNs[0];
          currentNamespace = sortedNs[0];
        } else if (prev && groups[prev]) {
          sel.value = prev;
          currentNamespace = prev;
        }
      }

      // Update count badge
      if (currentNamespace) {
        const list = groups[currentNamespace] || [];
        const badge = $('#ns-vm-count');
        if (badge) badge.textContent = i18n.t('vms.count').replace('{n}', list.length);
        renderNamespaceDetail(list);
      }
    } catch (e) {
      console.warn('vms refresh failed', e);
    }
  }

  async function selectNamespace(ns, preloaded) {
    currentNamespace = ns;
    nsSelection.clear();
    const sel = $('#ns-dropdown');
    if (sel && sel.value !== ns) sel.value = ns;

    let vms;
    if (preloaded && preloaded[ns]) {
      vms = preloaded[ns];
    } else {
      const data = await api(`/api/vms/${encodeURIComponent(currentCluster)}`);
      vms = (data.vms || []).filter(v => v.namespace === ns);
    }
    const badge = $('#ns-vm-count');
    if (badge) badge.textContent = i18n.t('vms.count').replace('{n}', vms.length);
    renderNamespaceDetail(vms);
  }

  function renderNamespaceDetail(vms) {
    const tbody = $('#ns-vms-table tbody');
    tbody.innerHTML = '';
    if (window.TableScroll) TableScroll.watch($('#ns-vms-scroll'));
    lastNsVMs = vms;
    const words = nsVmFilter.toLowerCase().split(/\s+/).filter(Boolean);
    if (words.length) vms = vms.filter(vm => vmMatches(vm, words));
    // Apply current sort
    vms = sortVMs(vms);
    // Update header sort indicators
    $$('#ns-vms-table th.sortable').forEach(th => {
      const arrow = th.querySelector('.sort-arrow');
      const isActive = th.dataset.sortBy === nsSortKey;
      arrow.innerHTML = isActive ? Icons.svg(nsSortDir === 'asc' ? 'arrowUp' : 'arrowDown', { size: 12 }) : '';
      th.classList.toggle('active-sort', isActive);
    });
    vms.forEach(vm => {
      const key = `${vm.namespace}/${vm.name}`;
      const tr = document.createElement('tr');
      tr.dataset.key = key;
      if (nsSelection.has(key)) tr.classList.add('selected');

      const phase = vm.phase || 'Stopped';
      const phaseTip = i18n.t(`vm.tooltip.${phase}`);
      const rsTip    = i18n.t(`vm.tooltip.${vm.runStrategy}`);

      tr.innerHTML = `
        <td class="check-col"><input type="checkbox" data-key="${key}" ${nsSelection.has(key) ? 'checked' : ''}></td>
        <td><span class="cell-trunc avm-name" title="${escapeHtml(vm.name)}">${escapeHtml(vm.name)}</span>
          ${vm.agent_connected === 'True' ? `<span class="agent-dot ok tip" data-tip="${i18n.t('vm.tooltip.agentOk')}">${Icons.svg('dotOn', { size: 10 })}</span>` : ''}
        </td>
        <td><span class="phase ${phase} tip" data-tip="${phaseTip}">${i18n.t('vm.state.' + phase)}</span></td>
        <td>
          <select class="strategy-select tip" data-tip="${rsTip}" data-ns="${vm.namespace}" data-name="${vm.name}">
            <option value="Always"          ${vm.runStrategy === 'Always' ? 'selected' : ''}>Always</option>
            <option value="RerunOnFailure"  ${vm.runStrategy === 'RerunOnFailure' ? 'selected' : ''}>RerunOnFailure</option>
            <option value="Manual"          ${vm.runStrategy === 'Manual' ? 'selected' : ''}>Manual</option>
            <option value="Halted"          ${vm.runStrategy === 'Halted' ? 'selected' : ''}>Halted</option>
          </select>
        </td>
        <td class="num">${vm.cpu ? escapeHtml(String(vm.cpu)) : '–'}</td>
        <td class="num">${escapeHtml(vm.memory || '–')}</td>
        <td>${(vm.ips || []).length ? `<code>${escapeHtml(vm.ips[0])}</code>${vm.ips.length > 1 ? ` <span class="res-dim tip" data-tip="${escapeHtml(vm.ips.slice(1).join(', '))}">+${vm.ips.length - 1}</span>` : ''}` : '<span class="res-dim">–</span>'}</td>
        <td>${vm.node ? `<span class="cell-trunc avm-node" title="${escapeHtml(vm.node)}">${escapeHtml(vm.node)}</span>` : '<span class="res-dim">–</span>'}</td>
        <td class="vm-actions-cell"><button type="button" class="btn-icon-action row-menu tip" data-tip="${escapeHtml(i18n.t('avm.menuTip'))}"
            aria-haspopup="menu" aria-expanded="false" aria-label="${escapeHtml(i18n.t('vma.label', { name: vm.name }))}"
            data-vm-more data-ns="${escapeHtml(vm.namespace)}" data-name="${escapeHtml(vm.name)}">&#8942;</button></td>`;

      tr.querySelector('input[type="checkbox"]').addEventListener('change', (e) => {
        if (e.target.checked) nsSelection.add(key); else nsSelection.delete(key);
        tr.classList.toggle('selected', e.target.checked);
        updateBulkToolbar();
      });
      tr.querySelector('select').addEventListener('change', (e) => {
        changeRunStrategy(vm.namespace, vm.name, e.target.value);
      });
      // 2.0.3 : un seul bouton « ⋮ » ; les anciens boutons de ligne sont en
      // tête du menu d'actions (VMActions, opts.lead). Les instantanés y sont
      // déjà (« Prendre un instantané » ouvre la même fenêtre).
      tr.querySelector('[data-vm-more]')?.addEventListener('click', (e) => {
        if (!window.VMActions) return;
        const c = currentCluster, ns = vm.namespace, name = vm.name;
        const lead = [
          vm.runStrategy === 'Halted'
            ? { act: 'start', label: i18n.t('namespaces.bulkStart'), tip: i18n.t('vm.tooltip.start'),
                icoHtml: `<span class="icon-green">${Icons.svg('play')}</span>`, run: () => changeRunStrategy(ns, name, 'Always') }
            : { act: 'stop', label: i18n.t('namespaces.bulkStop'), tip: i18n.t('vm.tooltip.stop'),
                icoHtml: `<span class="icon-red">${Icons.svg('stop')}</span>`, run: () => changeRunStrategy(ns, name, 'Halted') },
          { act: 'console', label: i18n.t('kvm.console'), tip: i18n.t('vm.tooltip.console'), ico: 'console',
            run: () => { if (window.VMConsole) window.VMConsole.open(c, ns, name); } },
          { act: 'edit', label: i18n.t('avm.lead.edit'), tip: i18n.t('vm.tooltip.edit'), ico: 'settings',
            run: () => { if (window.VMEdit) window.VMEdit.open(c, ns, name); } },
          { act: 'notes', label: i18n.t('avm.lead.notes'), tip: i18n.t('vm.tooltip.notes'), ico: 'notes',
            run: () => { if (window.Notes) window.Notes.open('vm', c, ns, name); } },
          { act: 'migrate-any', label: i18n.t('avm.lead.migrateAny'), tip: i18n.t('vm.tooltip.migrate'), ico: 'migrate',
            run: () => { if (window.VMMigrate) window.VMMigrate.open(c, ns, name); } },
        ];
        VMActions.open(e.currentTarget, c, ns, name,
          { onDone: () => setTimeout(() => selectNamespace(currentNamespace), 800), lead });
      });
      tbody.appendChild(tr);
    });
    updateBulkToolbar();
  }

  function updateBulkToolbar() {
    const bar = $('#bulk-toolbar');
    if (!bar) return;
    if (nsSelection.size > 0) {
      bar.style.display = 'flex';
      $('#bulk-count-num').textContent = nsSelection.size;
    } else {
      bar.style.display = 'none';
    }
  }

  async function changeRunStrategy(ns, name, target) {
    try {
      // v1.60.0 : un refus du serveur n'est plus passé sous silence
      const r = await fetch(`/api/vm/${encodeURIComponent(currentCluster)}/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/runStrategy`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ runStrategy: target }),
      });
      if (!r.ok) {
        let d = {};
        try { d = await r.json(); } catch { /* sans corps */ }
        throw new Error(d.hint || d.error || `HTTP ${r.status}`);
      }
      // Brief refresh
      setTimeout(() => selectNamespace(currentNamespace), 600);
    } catch (e) {
      alert('PATCH failed: ' + e.message);
    }
  }

  async function bulkAction(target) {
    if (nsSelection.size === 0) return;
    if (!confirm(`Apply runStrategy=${target} to ${nsSelection.size} VMs?`)) return;
    const log = $('#ns-action-log');
    log.innerHTML = '';
    for (const key of nsSelection) {
      const [ns, name] = key.split('/');
      const line = document.createElement('div');
      line.textContent = `→ ${ns}/${name}: ${target}...`;
      log.appendChild(line);
      try {
        const r = await fetch(`/api/vm/${encodeURIComponent(currentCluster)}/${encodeURIComponent(ns)}/${encodeURIComponent(name)}/runStrategy`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ runStrategy: target }),
        });
        // v1.60.0 : un refus (rôle, cluster) était affiché comme un succès
        if (!r.ok) {
          let d = {};
          try { d = await r.json(); } catch { /* sans corps */ }
          throw new Error(d.hint || d.error || `HTTP ${r.status}`);
        }
        line.append(' ', Icons.el('ok', { cls: 'icon-ok' }));
      } catch (e) {
        line.append(' ', Icons.el('fail', { cls: 'icon-err' }), ' ' + e.message);
      }
    }
    setTimeout(() => selectNamespace(currentNamespace), 800);
  }

  // -------------------------------------------------------------------------
  // VM order — drag-and-drop sortable list + save + filter/sort
  // -------------------------------------------------------------------------
  let currentVMs = [];   // [{namespace, name, priority, snapshot, runStrategy, phase}, ...]
  let dragSrc = null;
  let nsFilter = '';
  let sortBy   = 'priority';
  // Empty groups created by the user that don't have VMs yet — survives
  // re-renders so the section doesn't disappear while user is configuring.
  let pendingEmptyGroups = [];
  // Collapse state per group name, persisted in memory across re-renders.
  let groupCollapsed = {};
  // Set when the user has unsaved local edits (drag, rename, snapshot
  // toggle). While dirty, the 8s periodic refresh skips loadVMOrder() so
  // we don't clobber the user's intent with server state. Cleared on save
  // and on explicit Reload.
  let vmOrderDirty = false;
  const markVmOrderDirty = () => {
    vmOrderDirty = true;
    const sv = $('#btn-vms-save');
    if (sv) sv.classList.add('has-changes');
  };
  const clearVmOrderDirty = () => {
    vmOrderDirty = false;
    const sv = $('#btn-vms-save');
    if (sv) sv.classList.remove('has-changes');
  };

  async function loadVMOrder() {
    if (!currentCluster) return;
    try {
      const data = await api(`/api/vms/${encodeURIComponent(currentCluster)}`);
      currentVMs = data.vms || [];
      pendingEmptyGroups = [];   // server is the source of truth on a fresh load
      clearVmOrderDirty();
      // Build namespace filter dropdown
      const nsSet = new Set(currentVMs.map(v => v.namespace));
      const sel = $('#vm-order-filter-ns');
      if (sel) {
        const prev = sel.value;
        sel.innerHTML = `<option value="">— ${i18n.t('shutdown.allNamespaces')} —</option>` +
          [...nsSet].sort().map(ns => `<option value="${ns}" ${ns === prev ? 'selected' : ''}>${ns}</option>`).join('');
        nsFilter = sel.value;
      }
      renderVMOrder();
    } catch (e) { console.warn('vms load failed', e); }
  }

  function getDisplayedVMs() {
    let list = nsFilter ? currentVMs.filter(v => v.namespace === nsFilter) : [...currentVMs];
    switch (sortBy) {
      case 'namespace':
        list.sort((a, b) => (a.namespace + '/' + a.name).localeCompare(b.namespace + '/' + b.name));
        break;
      case 'name':
        list.sort((a, b) => a.name.localeCompare(b.name));
        break;
      case 'phase':
        list.sort((a, b) => (a.phase || '').localeCompare(b.phase || ''));
        break;
      default: // priority
        list.sort((a, b) => (a.priority - b.priority) || a.name.localeCompare(b.name));
    }
    return list;
  }

  // -------------------------------------------------------------------------
  // Groups model (v1.4.14)
  //   - Each group has its own `group_priority`. Groups sharing the same
  //     group_priority execute IN PARALLEL. Default 100 for all groups
  //     ⇒ everything parallel between groups unless explicitly changed.
  //   - Within a NORMAL group: VMs ordered by `priority` (intra-group).
  //     The first VM in the list stops first, then the next, sequentially.
  //   - Within "default": all VMs in parallel. intra-priority ignored.
  //   - "default" group is special: locked name, no delete, always shown
  //     even if empty.
  // -------------------------------------------------------------------------
  const DEFAULT_GROUP_PRIO = 100;
  function buildGroupsFromVMs() {
    const byGroup = new Map();   // gName → {name, group_priority, vms[]}
    getDisplayedVMs().forEach(vm => {
      const g = vm.group || 'default';
      let entry = byGroup.get(g);
      if (!entry) {
        entry = {
          name: g,
          group_priority: (vm.group_priority ?? DEFAULT_GROUP_PRIO),
          vms: [],
        };
        byGroup.set(g, entry);
      }
      // If a group's VMs disagree on group_priority (shouldn't happen
      // after a clean save, but defensive), take the min — pessimistic
      // assumption that the group runs earlier than expected.
      if ((vm.group_priority ?? DEFAULT_GROUP_PRIO) < entry.group_priority) {
        entry.group_priority = vm.group_priority;
      }
      entry.vms.push(vm);
    });
    // Always show the default group, even if empty.
    if (!byGroup.has('default')) {
      byGroup.set('default', { name: 'default', group_priority: DEFAULT_GROUP_PRIO, vms: [] });
    }
    // User-created empty groups
    pendingEmptyGroups.forEach(g => {
      if (!byGroup.has(g.name)) {
        byGroup.set(g.name, {
          name: g.name,
          group_priority: g.group_priority ?? DEFAULT_GROUP_PRIO,
          vms: [],
        });
      }
    });
    // For each NORMAL group, sort VMs by intra-priority then name.
    // Default: keep alphabetical (parallel — order irrelevant for execution).
    for (const g of byGroup.values()) {
      if (g.name === 'default') {
        g.vms.sort((a, b) => a.name.localeCompare(b.name));
      } else {
        g.vms.sort((a, b) => (a.priority - b.priority) || a.name.localeCompare(b.name));
      }
    }
    return [...byGroup.values()].sort((a, b) =>
      (a.group_priority - b.group_priority) || a.name.localeCompare(b.name)
    );
  }

  // Hash a priority value to a stable hue so same-priority groups share
  // the same color chip. 0-360 range, skip yellow-greens that clash with
  // the "ok" status badges (≈80-140).
  function priorityHue(p) {
    let h = 0;
    const s = String(p);
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    h = h % 280;             // 0..279
    if (h >= 80) h += 60;    // shift past the green zone → 0..79 + 140..339
    return h;
  }

  function _vmRow(vm, parentIsDefault) {
    const li = document.createElement('li');
    li.draggable = true;
    li.dataset.ns = vm.namespace;
    li.dataset.name = vm.name;
    if (parentIsDefault) li.classList.add('in-default');
    const snapId = `snap-${vm.namespace}-${vm.name}`.replace(/[^a-z0-9-]/gi, '_');
    const rsLabel  = i18n.t(`vm.state.${vm.runStrategy}`);
    const rsTip    = i18n.t(`vm.tooltip.${vm.runStrategy}`);
    const phaseRaw = vm.phase || 'Stopped';
    const phaseLabel = i18n.t(`vm.state.${phaseRaw}`);
    const phaseTip   = i18n.t(`vm.tooltip.${phaseRaw}`);
    const agentBadge = (vm.agent_connected === 'True')
      ? `<span class="agent-dot ok tip" data-tip="${i18n.t('vm.tooltip.agentOk')}">${Icons.svg('dotOn', { size: 10 })}</span>`
      : (phaseRaw === 'Running'
          ? `<span class="agent-dot warn tip" data-tip="${i18n.t('vm.tooltip.agentDown')}">${Icons.svg('dotOn', { size: 10 })}</span>`
          : '');
    // Intra-priority badge: only meaningful in non-default groups.
    // Placed in the SECOND grid column (right after the drag handle) so
    // the row reads "⠿ #N name ... state snap" left-to-right.
    const intraBadge = parentIsDefault
      ? ''
      : `<span class="vm-intra tip" data-tip-i18n="shutdown.intraPriorityTip" title="${i18n.t('shutdown.intraPriorityTip')}">#${vm.priority ?? 10}</span>`;
    const handleTipKey = parentIsDefault ? 'shutdown.dragVmDefaultTip' : 'shutdown.dragVmTip';
    li.innerHTML = `
      <span class="drag-handle tip" data-tip-i18n="${handleTipKey}" title="${i18n.t(handleTipKey)}">${Icons.svg('grip')}</span>
      ${intraBadge}
      <span class="vm-name">${agentBadge}<small>${vm.namespace}/</small>${vm.name}</span>
      <span class="vm-state-cell">
        <span class="phase ${phaseRaw} tip" data-tip="${phaseTip}">${phaseLabel}</span>
        <span class="running-state ${vm.runStrategy} tip" data-tip="${rsTip}">${rsLabel}</span>
      </span>
      <span class="vm-snap">
        <label><input type="checkbox" id="${snapId}" ${vm.snapshot ? 'checked' : ''}> <span data-i18n="vm.snap">snap</span></label>
      </span>`;
    li.addEventListener('dragstart', onVmDragStart);
    li.addEventListener('dragend',   onVmDragEnd);
    // Row-level drop only matters for intra-group reorder (non-default).
    // For default rows we still allow dropping to receive cross-group
    // drops, handled at the section level via onGroupDrop.
    if (!parentIsDefault) {
      li.addEventListener('dragover',  onVmRowDragOver);
      li.addEventListener('dragleave', onVmRowDragLeave);
      li.addEventListener('drop',      onVmRowDrop);
    }
    li.querySelector(`#${snapId}`).addEventListener('change', (e) => {
      const v = currentVMs.find(x => x.namespace === vm.namespace && x.name === vm.name);
      if (v) { v.snapshot = e.target.checked; markVmOrderDirty(); }
    });
    return li;
  }

  // Escape user-controlled values for an HTML attribute context. Group
  // names ultimately become annotation values + DOM attribute values, so
  // we keep them safe even though the backend regex narrows the surface.
  function escapeAttr(s) {
    return String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;')
      .replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function renderVMOrder() {
    const host = $('#vm-order-list');
    if (!host) return;
    host.innerHTML = '';
    const help = $('.priority-help');
    if (help) help.setAttribute('data-tip', i18n.t('shutdown.priorityTip'));

    const groups = buildGroupsFromVMs();
    // Group `default` is always present (buildGroupsFromVMs guarantees it),
    // so an empty-after-default-only state only happens with zero VMs.
    const hasAnyVm = groups.some(g => g.vms.length > 0);

    // Tier index: how many distinct group_priority levels are shared?
    const tierMap = new Map();          // gprio → tier index (1..N)
    [...new Set(groups.map(g => g.group_priority))]
      .sort((a, b) => a - b)
      .forEach((p, i) => tierMap.set(p, i + 1));

    groups.forEach((g, gIdx) => {
      const section = document.createElement('section');
      const isDefault = g.name === 'default';
      const collapsed = !!groupCollapsed[g.name];
      const tier = tierMap.get(g.group_priority);
      const hue = priorityHue(g.group_priority);
      section.className = 'vm-group'
        + (isDefault ? ' is-default' : '')
        + (collapsed ? ' collapsed' : '');
      section.dataset.group = g.name;
      section.dataset.groupPriority = g.group_priority;
      section.style.setProperty('--prio-hue', String(hue));
      const tipKey = isDefault ? 'shutdown.defaultGroupTip' : 'shutdown.groupTip';
      const badge = isDefault
        ? `<span class="group-mode-badge default tip" data-tip-i18n="shutdown.defaultGroupTip">${Icons.svg('running', { size: 12 })} ${i18n.t('shutdown.parallelLabel')}</span>`
        : `<span class="group-mode-badge ordered tip" data-tip-i18n="shutdown.orderedLabelTip">${Icons.svg('play', { size: 12 })} ${i18n.t('shutdown.orderedLabel')}</span>`;
      const sizeText = g.vms.length === 0
        ? i18n.t('shutdown.groupEmpty')
        : (g.vms.length + ' VM' + (g.vms.length > 1 ? 's' : ''));
      section.innerHTML = `
        <header class="vm-group-head">
          <button type="button" class="group-collapse tip" data-tip-i18n="shutdown.collapseTip"
                  title="${i18n.t('shutdown.collapseTip')}">${Icons.svg(collapsed ? 'chevronRight' : 'chevronDown', { size: 14 })}</button>
          <input class="group-name" value="${escapeAttr(g.name)}"
                 placeholder="${i18n.t('shutdown.groupNamePlaceholder')}"
                 ${isDefault ? 'disabled aria-readonly="true"' : ''}
                 title="${isDefault ? i18n.t('shutdown.defaultLockedTip') : i18n.t('shutdown.groupNameTip')}" />
          ${badge}
          <span class="group-size">${sizeText}</span>
          <label class="group-prio-input tip" data-tip-i18n="shutdown.groupPriorityTip"
                 title="${i18n.t('shutdown.groupPriorityTip')}">
            <span class="prio-label" data-i18n="shutdown.groupPriorityLabel">priority</span>
            <input type="number" class="group-prio-value" min="0" step="10"
                   value="${g.group_priority}" />
            <span class="tier-chip" data-tier="${tier}"
                  title="${i18n.t('shutdown.tierTip').replace('{n}', String(tier))}">T${tier}</span>
          </label>
          <span class="group-info tip" data-tip-i18n="${tipKey}">${Icons.svg('info', { size: 14 })}</span>
          ${isDefault ? '' : `<button type="button" class="btn-delete-group" title="${i18n.t('shutdown.deleteGroup')}">${Icons.svg('close', { size: 14 })}</button>`}
        </header>
        <ul class="vm-group-list"></ul>`;
      const ul = section.querySelector('.vm-group-list');
      g.vms.forEach(vm => ul.appendChild(_vmRow(vm, isDefault)));
      // Drop zone (only for receiving VMs from other groups)
      section.addEventListener('dragover', onGroupDragOver);
      section.addEventListener('dragleave', onGroupDragLeave);
      section.addEventListener('drop', onGroupDrop);
      // Collapse toggle
      const chevron = section.querySelector('.group-collapse');
      chevron.addEventListener('click', (e) => {
        e.stopPropagation();
        groupCollapsed[g.name] = !groupCollapsed[g.name];
        section.classList.toggle('collapsed');
        chevron.innerHTML = Icons.svg(groupCollapsed[g.name] ? 'chevronRight' : 'chevronDown', { size: 14 });
      });
      // Group name edit — disabled for default (which is locked)
      const input = section.querySelector('.group-name');
      if (!isDefault) {
        let prevName = g.name;
        const applyRename = (newName) => {
          section.dataset.group = newName;
          const emptyIdx = pendingEmptyGroups.findIndex(x => x.name === prevName);
          if (emptyIdx >= 0) pendingEmptyGroups[emptyIdx].name = newName;
          if (groupCollapsed[prevName] !== undefined) {
            groupCollapsed[newName] = groupCollapsed[prevName];
            if (newName !== prevName) delete groupCollapsed[prevName];
          }
          g.vms.forEach(v => {
            const ref = currentVMs.find(x => x.namespace === v.namespace && x.name === v.name);
            if (ref) ref.group = newName;
          });
          g.name = newName;
          prevName = newName;
          markVmOrderDirty();
        };
        input.addEventListener('input', (e) => {
          const v = (e.target.value || '').trim();
          if (v && v !== 'default') applyRename(v);   // can't rename TO "default"
        });
        // On blur: an empty name on a non-default group is invalid; the
        // save-button validator catches it. We leave the input visible so
        // the user can fix it. Do NOT auto-coerce to "default" — that
        // would silently merge the group into the catch-all.
      }
      // Group-priority editor
      const prioInput = section.querySelector('.group-prio-value');
      prioInput.addEventListener('change', (e) => {
        const newP = parseInt(e.target.value, 10);
        if (Number.isNaN(newP) || newP < 0) {
          e.target.value = g.group_priority;
          return;
        }
        g.group_priority = newP;
        // Propagate to every VM in this group AND to the pending entry
        g.vms.forEach(v => {
          const ref = currentVMs.find(x => x.namespace === v.namespace && x.name === v.name);
          if (ref) ref.group_priority = newP;
        });
        const empty = pendingEmptyGroups.find(x => x.name === g.name);
        if (empty) empty.group_priority = newP;
        markVmOrderDirty();
        renderVMOrder();   // re-sort + re-color the tier chip
      });
      const delBtn = section.querySelector('.btn-delete-group');
      if (delBtn) delBtn.addEventListener('click', () => {
        // Reassign VMs to default (the catch-all). The default group's
        // group_priority stays at its own value (it doesn't inherit
        // from the deleted group).
        g.vms.forEach(v => {
          const ref = currentVMs.find(x => x.namespace === v.namespace && x.name === v.name);
          if (ref) { ref.group = 'default'; ref.group_priority = DEFAULT_GROUP_PRIO; }
        });
        pendingEmptyGroups = pendingEmptyGroups.filter(x => x.name !== g.name);
        markVmOrderDirty();
        renderVMOrder();
      });
      host.appendChild(section);
    });

    // "+ New group" button
    const adder = document.createElement('button');
    adder.type = 'button';
    adder.className = 'btn btn-secondary vm-group-add';
    adder.innerHTML = Icons.svg('add', { size: 14 }) + ' <span data-i18n="shutdown.newGroup">New group</span>';
    adder.addEventListener('click', addEmptyGroup);
    host.appendChild(adder);

    // Validation banner: any non-default group with empty name blocks save
    const blank = groups.some(g => g.name !== 'default' && !g.name.trim());
    const saveBtn = $('#btn-vms-save');
    if (saveBtn) saveBtn.disabled = blank;
    let nameWarn = $('#vm-order-name-warning');
    if (blank) {
      if (!nameWarn) {
        nameWarn = document.createElement('div');
        nameWarn.id = 'vm-order-name-warning';
        nameWarn.className = 'vm-order-warning';
        host.parentElement.insertBefore(nameWarn, host);
      }
      nameWarn.innerHTML = Icons.svg('warn', { cls: 'icon-warn' }) + ' ' + escapeHtml(i18n.t('shutdown.groupNameRequired'));
    } else if (nameWarn) {
      nameWarn.remove();
    }

    if (typeof i18n !== 'undefined') i18n.applyTranslations();
  }

  function addEmptyGroup() {
    let i = 1;
    const existingNames = new Set([
      ...currentVMs.map(v => v.group || 'default'),
      ...pendingEmptyGroups.map(g => g.name),
    ]);
    while (existingNames.has(`group-${i}`)) i++;
    pendingEmptyGroups.push({ name: `group-${i}`, group_priority: DEFAULT_GROUP_PRIO });
    markVmOrderDirty();
    renderVMOrder();
    // Auto-focus + select the new group's name input
    setTimeout(() => {
      const inputs = document.querySelectorAll('#vm-order-list .vm-group:not(.is-default) .group-name');
      const newInput = inputs[inputs.length - 1];
      if (newInput) { newInput.focus(); newInput.select(); }
    }, 0);
  }

  // ---- Drag and drop ------------------------------------------------------
  // Two kinds of drag:
  //  1) Intra-group VM reordering (only in NON-default groups, since
  //     default is parallel and order is meaningless).
  //  2) Cross-group VM move: drag a VM from one group, drop on another
  //     group's section.
  // Group sections themselves are NOT draggable in v1.4.14 — the user
  // changes group order by editing the group_priority numeric input.
  // Same group_priority ⇒ groups visually share the same tier chip color.
  // ------------------------------------------------------------------------
  let dragVm = null;
  function onVmDragStart(e) {
    dragVm = {
      ns: e.currentTarget.dataset.ns,
      name: e.currentTarget.dataset.name,
      sourceGroup: e.currentTarget.closest('.vm-group')?.dataset.group,
    };
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', 'vm');
    e.currentTarget.classList.add('dragging');
    e.stopPropagation();
  }
  function onVmDragEnd(e) {
    e.currentTarget.classList.remove('dragging');
    dragVm = null;
  }

  function onGroupDragOver(e) {
    if (!dragVm) return;
    e.preventDefault();
    e.currentTarget.classList.add('drop-target');
  }
  function onGroupDragLeave(e) {
    if (e.currentTarget === e.target) e.currentTarget.classList.remove('drop-target');
  }
  function onGroupDrop(e) {
    if (!dragVm) return;
    e.preventDefault();
    const section = e.currentTarget;
    section.classList.remove('drop-target');
    const targetGroup = section.dataset.group;
    const targetGprio = parseInt(section.dataset.groupPriority, 10) || DEFAULT_GROUP_PRIO;
    const vm = currentVMs.find(v => v.namespace === dragVm.ns && v.name === dragVm.name);
    if (!vm) return;
    if (targetGroup !== vm.group) {
      vm.group = targetGroup;
      vm.group_priority = targetGprio;
      // For a brand-new VM in a target group, append at end → assign
      // intra-priority = (max existing) + 10
      const peers = currentVMs.filter(x =>
        (x.group || 'default') === targetGroup &&
        !(x.namespace === vm.namespace && x.name === vm.name)
      );
      vm.priority = peers.length
        ? Math.max(...peers.map(x => x.priority || 0)) + 10
        : 10;
      pendingEmptyGroups = pendingEmptyGroups.filter(g => g.name !== targetGroup);
      markVmOrderDirty();
      renderVMOrder();
    }
  }

  // Intra-group VM reorder: drop one VM onto another row in the same
  // non-default group → swap intra-priorities so the dropped one lands
  // before the target. Bound on each <li> in _vmRow.
  function onVmRowDragOver(e) {
    if (!dragVm) return;
    const targetRow = e.currentTarget;
    const targetGroup = targetRow.closest('.vm-group')?.dataset.group;
    if (!targetGroup || targetGroup !== dragVm.sourceGroup) return;
    if (targetGroup === 'default') return;  // ordering meaningless
    e.preventDefault();
    e.stopPropagation();
    targetRow.classList.add('row-drop-target');
  }
  function onVmRowDragLeave(e) {
    e.currentTarget.classList.remove('row-drop-target');
  }
  function onVmRowDrop(e) {
    if (!dragVm) return;
    const targetRow = e.currentTarget;
    targetRow.classList.remove('row-drop-target');
    const targetGroup = targetRow.closest('.vm-group')?.dataset.group;
    if (!targetGroup || targetGroup !== dragVm.sourceGroup) return;
    if (targetGroup === 'default') return;
    e.preventDefault();
    e.stopPropagation();
    const movedVm = currentVMs.find(v => v.namespace === dragVm.ns && v.name === dragVm.name);
    if (!movedVm) return;
    // Renumber all VMs in this group based on the new DOM order. The
    // dropped VM is inserted BEFORE the target row.
    const list = targetRow.parentElement;
    if (list && targetRow !== document.querySelector('li.dragging')) {
      const dragged = document.querySelector('li.dragging');
      if (dragged) list.insertBefore(dragged, targetRow);
    }
    // Re-read DOM order and assign priorities 10, 20, 30, ...
    [...list.querySelectorAll('li')].forEach((li, idx) => {
      const v = currentVMs.find(x =>
        x.namespace === li.dataset.ns && x.name === li.dataset.name
      );
      if (v) v.priority = (idx + 1) * 10;
    });
    markVmOrderDirty();
    renderVMOrder();
  }

  async function saveVMOrder() {
    if (!currentCluster) return;
    const groups = buildGroupsFromVMs();
    // Block save if any non-default group has an empty name
    const blank = groups.find(g => g.name !== 'default' && !g.name.trim());
    if (blank) {
      alert(i18n.t('shutdown.groupNameRequired'));
      return;
    }
    const payload = {
      groups: groups.map(g => ({
        name: g.name,
        group_priority: g.group_priority,
        vms: g.vms.map(v => ({
          namespace: v.namespace,
          name: v.name,
          snapshot: v.snapshot,
          priority: v.priority,
        })),
      })),
    };
    try {
      const res = await api(`/api/vms/${encodeURIComponent(currentCluster)}/order`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      pendingEmptyGroups = [];
      alert(`${i18n.t('shutdown.orderSaved')} ${res.updated}/${res.total}`);
      loadVMOrder();
    } catch (e) {
      alert(`${i18n.t('shutdown.orderSaveFailed')}: ${e.message}`);
    }
  }

  // -------------------------------------------------------------------------
  // Action launching
  // -------------------------------------------------------------------------
  async function launchAction(action, options = {}) {
    // Each action panel has its own .dry-run-sync inline checkbox — pick any
    // (they're kept in sync). Default to false if none is present.
    const dryNode = document.querySelector('.dry-run-sync');
    const body = {
      action,
      cluster: currentCluster,
      dry_run: dryNode ? !!dryNode.checked : false,
      ...options,
    };
    if (action === 'shutdown') {
      body.snapshot = $('#opt-snapshot') && $('#opt-snapshot').checked;
      body.force = $('#opt-force') && $('#opt-force').checked;
    }
    const msg = body.snapshot
      ? i18n.t('shutdown.confirmWithSnap', { action, cluster: currentCluster })
      : i18n.t('shutdown.confirm', { action, cluster: currentCluster });
    if (!confirm(msg)) return null;
    const run = await api('/api/action', { method: 'POST', body: JSON.stringify(body) });
    attachSSE(run.id, action);
    return run;
  }

  // Un lancement refusé doit se VOIR : sans cela, la promesse rejetée
  // disparaissait en silence et le bouton semblait ne rien faire.
  function reportLaunchError(action, e) {
    const logSel = action === 'shutdown' ? '#shutdown-log' : '#startup-log';
    if (e && e.status === 409 && e.body) {
      const id = e.body.running || '?';
      // Clés littérales : le contrôle de parité des traductions ne voit
      // pas une clé passée par variable.
      appendLog(logSel, e.body.running_action === 'startup'
        ? i18n.t('action.busy.startup', { id })
        : i18n.t('action.busy.shutdown', { id }), 'error');
    } else {
      appendLog(logSel, (e && e.message) || String(e), 'error');
    }
  }

  function attachSSE(runId, action) {
    if (currentSSE) currentSSE.close();

    const logSel = action === 'shutdown' ? '#shutdown-log'
                  : action === 'startup' ? '#startup-log'
                  : '#ns-action-log';
    const stepPanel = action === 'shutdown' ? 'shutdown-steps'
                    : action === 'startup' ? 'startup-steps'
                    : null;

    if (stepPanel) resetSteps(stepPanel);
    $(logSel).innerHTML = '';

    appendLog(logSel, `[run ${runId}] started — ${new Date().toISOString()}`, 'info');

    currentSSE = SSEReconnect.connect(`/api/stream/${runId}`, {
      on: {
        step: (e) => {
          const ev = JSON.parse(e.data);
          if (stepPanel) setStepStatus(stepPanel, ev.step_id, ev.status, ev.message);
          appendLog(logSel, `[step] ${ev.step_id} → ${ev.status} ${ev.message ? '— ' + ev.message : ''}`,
                    ev.status === 'error' ? 'err' :
                    ev.status === 'done'  ? 'ok'  :
                    ev.status === 'warn'  ? 'warn' : 'info');
        },
        log: (e) => {
          const ev = JSON.parse(e.data);
          const lvl = ev.message.includes('[ERROR]') ? 'err'
                    : ev.message.includes('[WARN')   ? 'warn'
                    : ev.message.includes('[OK')     ? 'ok'
                    : ev.message.includes('[INFO')   ? 'info'
                    : 'dim';
          appendLog(logSel, ev.message, lvl);
        },
        status: (e) => {
          const ev = JSON.parse(e.data);
          appendLog(logSel, `[status] ${ev.status}${ev.exit_code !== undefined ? ' (exit ' + ev.exit_code + ')' : ''}`,
                    ev.status === 'done' ? 'ok' : ev.status === 'error' ? 'err' : 'warn');
        },
        end: (e) => {
          const ev = JSON.parse(e.data);
          appendLog(logSel, `[end] action ${ev.action} completed in ${(ev.ended_at - ev.started_at).toFixed(1)}s`,
                    ev.status === 'done' ? 'ok' : 'err');
          currentSSE = null;
          setTimeout(refreshStatus, 1000);
        },
      },
      onStatus: (s) => {
        if (s.state === 'retry') {
          appendLog(logSel, `[stream] connection lost — retrying in ${Math.round(s.delay/1000)}s (${s.attempt}/5)`, 'warn');
        } else if (s.state === 'dead') {
          appendLog(logSel, `[stream] reconnect failed — see Activity tab for the recorded run`, 'err');
        }
      },
    });
  }

  // -------------------------------------------------------------------------
  // Activity tab (merged Actions + Logs)
  // -------------------------------------------------------------------------
  async function refreshActivity() {
    try {
      const qs = activityQuery();
      const data = await api('/api/activity' + (qs ? '?' + qs : ''));
      activityFacets = data.facets || activityFacets;
      renderActivityFilterOptions();
      const active = !!(data.filters && data.filters.active);
      const reset = $('#btn-act-filter-reset');
      if (reset) reset.hidden = !active;
      const count = $('#act-filter-count');
      if (count) {
        // « N sur M » dès que la table ne montre pas tout, filtre ou pas :
        // l'historique est plus profond que la page, et le dire évite de
        // conclure trop vite qu'il ne s'est rien passé de plus.
        count.textContent = (data.matched < data.total)
          ? i18n.t('activity.filter.countFiltered',
                   { matched: data.matched, total: data.total })
          : i18n.t('activity.filter.count', { total: data.total });
      }

      // In-progress section
      const runBody = $('#activity-running tbody');
      runBody.innerHTML = '';
      const running = data.in_progress || [];
      if (running.length === 0) {
        // Les deux clés sont écrites en toutes lettres : un `i18n.t()`
        // dont l'argument est une expression échappe au scanner de clés
        // orphelines, et à quiconque grepperait le dépôt.
        runBody.innerHTML = `<tr><td colspan="6" class="empty-state">${
          active ? escapeHtml(i18n.t('activity.filter.noneRunningMatch'))
                 : escapeHtml(i18n.t('activity.noneRunning'))}</td></tr>`;
      } else {
        running.forEach(a => runBody.appendChild(activityRunningRow(a, 0, active)));
      }

      // History — merge actions_done + log_files
      const histBody = $('#activity-history tbody');
      histBody.innerHTML = '';

      // Build unified list
      const items = [];
      (data.actions_done || []).forEach(a => items.push(activityItem(a)));
      (data.log_files || []).forEach(f => {
        // Cluster et action sont extraits du nom de fichier PAR LE SERVEUR :
        // c'est lui qui filtre dessus, les deux doivent lire le nom de la
        // même façon.
        items.push({
          kind: 'log',
          filename: f.filename,
          cluster: f.cluster || '?',
          action: f.action || f.filename,
          status: 'done',
          ts: f.mtime,
          duration: null,
          size: f.size,
        });
      });
      // Apply the active column sort (default: ts desc — most recent first).
      const cmp = (a, b) => {
        const va = a[activitySort.col];
        const vb = b[activitySort.col];
        if (va == null && vb == null) return 0;
        if (va == null) return 1;
        if (vb == null) return -1;
        if (typeof va === 'number' && typeof vb === 'number') return va - vb;
        return String(va).localeCompare(String(vb));
      };
      items.sort((a, b) => (activitySort.dir === 'asc' ? cmp(a, b) : -cmp(a, b)));

      // Reflect current sort in the header indicators
      $$('#activity-history th[data-sort]').forEach(th => {
        th.classList.remove('sort-asc', 'sort-desc');
        if (th.dataset.sort === activitySort.col) {
          th.classList.add(activitySort.dir === 'asc' ? 'sort-asc' : 'sort-desc');
        }
      });

      // Snapshot the action items in display order for prev/next navigation.
      const visible = items.slice(0, 80);
      activityActionList = visible.filter(it => it.kind === 'action');

      if (items.length === 0) {
        histBody.innerHTML = `<tr><td colspan="7" class="empty-state">${
          active ? escapeHtml(i18n.t('activity.filter.noMatch')) : '—'}</td></tr>`;
      } else {
        visible.forEach(it => histBody.appendChild(activityHistoryRow(it, 0, active)));
      }
      // 2.5.0 : les actions dépliées le restent d'une relecture à l'autre
      reopenActivityChildren();
      // #activity/action/<id> : le détail de l'action s'ouvre une fois
      if (pendingActionOpen) {
        const idx = activityActionList.findIndex(a => a.id === pendingActionOpen);
        pendingActionOpen = null;
        if (idx >= 0) showActionDetails(idx);
      }
    } catch (e) { console.warn('activity refresh failed', e); }
  }

  // -------------------------------------------------------------------------
  // 2.5.0 (décision 174) : actions filles. L'Activité montre le premier
  // niveau ; une action à filles se déplie (filles lues à la demande par
  // `?parent=`, même gabarit de ligne, en retrait, trois niveaux possibles).
  // Une recherche filtrée liste à plat, chaque fille disant de quelle action
  // elle fait partie.
  // -------------------------------------------------------------------------
  const activityExpanded = new Set();

  function activityItem(a) {
    return {
      kind: 'action',
      id: a.id,
      cluster: a.cluster,
      action: a.action,
      status: a.status,
      ts: a.ended_at || a.started_at,
      started_at: a.started_at,
      ended_at: a.ended_at,
      duration: (a.ended_at && a.started_at) ? (a.ended_at - a.started_at) : null,
      dry_run: a.dry_run,
      error_summary: a.error_summary || null,
      undo: a.undo || null,
      resume: a.resume || null,
      parent: a.parent || null,
      children_count: a.children_count || 0,
      secret_identity: a.secret_identity || null,
    };
  }

  /** 2.10.0 : identité qui a lu les secrets de l'action (jeton personnel,
   *  service, service tardif) ; rien quand l'action n'a lu aucun secret. */
  // clés en toutes lettres : le contrôle des clés orphelines ne lit que des littéraux
  const SECRET_IDENTITY_KEYS = {
    person: () => [i18n.t('activity.sid.person'), i18n.t('activity.sid.personTip')],
    service: () => [i18n.t('activity.sid.service'), i18n.t('activity.sid.serviceTip')],
    'late-service': () => [i18n.t('activity.sid.late'), i18n.t('activity.sid.lateTip')],
  };
  function secretIdentityBadge(it) {
    const k = Object.prototype.hasOwnProperty.call(SECRET_IDENTITY_KEYS, it.secret_identity) ? SECRET_IDENTITY_KEYS[it.secret_identity] : null;
    if (!k) return '';
    const [label, tip] = k();
    return ` <span class="activity-type-badge sid-${escapeHtml(it.secret_identity)}" data-secret-identity="${escapeHtml(it.secret_identity)}"
      title="${escapeHtml(tip)}">${escapeHtml(label)}</span>`;
  }

  /** Bouton de dépliage (filles) et lien « fait partie de » (recherche). */
  function activityNestHtml(it, filtered) {
    let out = '';
    if (it.children_count > 0 && !filtered) {
      const open = activityExpanded.has(it.id);
      out += ` <button type="button" class="btn-mini act-expand" data-act-expand="${escapeHtml(it.id)}"
                 aria-expanded="${open}" title="${escapeHtml(i18n.t(open ? 'activity.collapseTip' : 'activity.expandTip', { n: it.children_count }))}"
                 >${Icons.svg(open ? 'chevronDown' : 'chevronRight', { size: 12 })} ${escapeHtml(String(it.children_count))}</button>`;
    }
    if (it.parent && filtered) {
      out += ` <a class="activity-part-of form-hint" href="#activity/action/${encodeURIComponent(it.parent)}"
                 title="${escapeHtml(i18n.t('activity.partOfTip'))}">${escapeHtml(i18n.t('activity.partOf', { id: it.parent }))}</a>`;
    }
    return out;
  }

  function activityIndent(tr, depth) {
    if (!depth) return;
    tr.classList.add('activity-child');
    tr.dataset.depth = String(depth);
    tr.style.setProperty('--act-depth', depth);
  }

  function activityRunningRow(a, depth, filtered) {
    const it = activityItem(a);
    const tr = document.createElement('tr');
    tr.dataset.actId = it.id;
    activityIndent(tr, depth);
    const live = it.status === 'starting' || it.status === 'running';
    tr.innerHTML = `
      <td><code>${escapeHtml(it.id)}</code></td>
      <td>${escapeHtml(it.cluster)}</td>
      <td class="act-name">${escapeHtml(it.action)}${it.dry_run ? ' <span class="activity-type-badge">dry</span>' : ''}${activityNestHtml(it, filtered)}</td>
      <td><span class="phase ${live ? 'Pending' : (it.status === 'done' ? 'Running' : 'Failed')}">${escapeHtml(it.status)}</span></td>
      <td>${new Date(it.started_at * 1000).toLocaleString()}</td>
      <td>${live ? `<button class="btn btn-sm btn-danger" data-cancel="${escapeHtml(it.id)}" title="${escapeHtml(i18n.t('dock.cancelTip'))}">Cancel</button>` : ''}</td>`;
    tr.querySelector('[data-cancel]')?.addEventListener('click', () => cancelAction(it.id));
    bindActivityExpand(tr, it, depth, activityRunningRow);
    return tr;
  }

  function activityHistoryRow(it, depth, filtered) {
    if (!it.kind) it = activityItem(it);
    const tr = document.createElement('tr');
    tr.classList.add('clickable');
    tr.dataset.actId = it.id || '';
    activityIndent(tr, depth);
    const statusBadge = it.status === 'done' ? '<span class="phase Running">done</span>'
                      : it.status === 'error' ? '<span class="phase Failed">error</span>'
                      : `<span class="phase Stopped">${escapeHtml(it.status)}</span>`;
    const typeBadge = `<span class="activity-type-badge ${it.kind === 'action' ? 'web' : 'file'}">${it.kind === 'action' ? 'web' : 'cli'}</span>`;
    const dur = it.duration ? `${it.duration.toFixed(1)}s` : '—';
    const tsStr = new Date(it.ts * 1000).toLocaleString();
    tr.innerHTML = `
      <td>${Icons.svg('activity', { cls: 'icon-dim' })}</td>
      <td>${typeBadge}</td>
      <td>${escapeHtml(it.cluster)}</td>
      <td class="act-name">${escapeHtml(it.action)}${it.dry_run ? ' <span class="activity-type-badge">dry</span>' : ''}${
        it.kind === 'action' ? secretIdentityBadge(it) : ''}${
        it.kind === 'action' ? activityNestHtml(it, filtered) : ''}${
        it.kind === 'action' && typeof Dock !== 'undefined' && Dock.undoButton ? ' ' + Dock.undoButton(it, 'data-act-undo') + Dock.resumeButton(it, 'data-act-resume') : ''}</td>
      <td>${statusBadge}</td>
      <td>${tsStr}</td>
      <td>${dur}</td>`;
    if (it.error_summary) tr.title = it.error_summary;
    // revue I-4 : Annuler un geste de dossiers fini, bien après le dock
    const resumeBtn = tr.querySelector('[data-act-resume]');
    if (resumeBtn) resumeBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (await Dock.resume(it, resumeBtn)) refreshActivity();
    });
    const undoBtn = tr.querySelector('[data-act-undo]');
    if (undoBtn) undoBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (await Dock.undo(it, undoBtn)) refreshActivity();
    });
    tr.querySelector('.activity-part-of')?.addEventListener('click', (e) => e.stopPropagation());
    if (it.kind === 'log') {
      tr.addEventListener('click', () => showLogFile(it.filename));
    } else {
      tr.addEventListener('click', () => {
        const idx = activityActionList.findIndex(a => a.id === it.id);
        if (idx >= 0) showActionDetails(idx);
      });
    }
    bindActivityExpand(tr, it, depth, activityHistoryRow);
    return tr;
  }

  function bindActivityExpand(tr, it, depth, makeRow) {
    const btn = tr.querySelector('[data-act-expand]');
    if (!btn) return;
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (activityExpanded.has(it.id)) {
        activityExpanded.delete(it.id);
        collapseActivityRow(tr, depth);
        btn.setAttribute('aria-expanded', 'false');
        btn.title = i18n.t('activity.expandTip', { n: it.children_count });
        btn.innerHTML = `${Icons.svg('chevronRight', { size: 12 })} ${escapeHtml(String(it.children_count))}`;
        return;
      }
      activityExpanded.add(it.id);
      await expandActivityRow(tr, it, depth, makeRow);
    });
  }

  function collapseActivityRow(tr, depth) {
    let next = tr.nextElementSibling;
    while (next && Number(next.dataset.depth || 0) > depth) {
      const gone = next;
      next = next.nextElementSibling;
      gone.remove();
    }
  }

  async function expandActivityRow(tr, it, depth, makeRow) {
    const btn = tr.querySelector('[data-act-expand]');
    collapseActivityRow(tr, depth);
    let data;
    try {
      data = await api(`/api/activity?parent=${encodeURIComponent(it.id)}&limit=500`);
    } catch (e) { console.warn('activity children failed', e); return; }
    if (!document.body.contains(tr)) return;
    const kids = (data.in_progress || []).concat(data.actions_done || [])
      .sort((a, b) => (a.started_at || 0) - (b.started_at || 0));
    let after = tr;
    kids.forEach(k => {
      const item = activityItem(k);
      if (makeRow === activityHistoryRow && !activityActionList.some(a => a.id === item.id)) {
        activityActionList.push(item);
      }
      const row = makeRow(item, depth + 1, false);
      after.after(row);
      after = row;
      if (activityExpanded.has(item.id)) expandActivityRow(row, item, depth + 1, makeRow);
    });
    if (btn) {
      btn.setAttribute('aria-expanded', 'true');
      btn.title = i18n.t('activity.collapseTip', { n: it.children_count });
      btn.innerHTML = `${Icons.svg('chevronDown', { size: 12 })} ${escapeHtml(String(it.children_count))}`;
    }
  }

  function reopenActivityChildren() {
    ['#activity-running', '#activity-history'].forEach(sel => {
      const makeRow = sel === '#activity-running' ? activityRunningRow : activityHistoryRow;
      $$(`${sel} tbody tr[data-act-id]`).forEach(tr => {
        if (Number(tr.dataset.depth || 0) !== 0 || !activityExpanded.has(tr.dataset.actId)) return;
        const btn = tr.querySelector('[data-act-expand]');
        if (!btn) return;
        const n = Number(btn.textContent.trim()) || 0;
        expandActivityRow(tr, { id: tr.dataset.actId, children_count: n }, 0, makeRow);
      });
    });
  }

  async function showLogFile(filename) {
    try {
      const data = await api(`/api/logs/${encodeURIComponent(filename)}`);
      $('#activity-log-card').style.display = 'block';
      $('#activity-log-title').textContent = filename;
      $('#activity-log-content').textContent = data.content || '(empty)';
      $('#activity-log-content').scrollTop = $('#activity-log-content').scrollHeight;
    } catch (e) {
      alert(e.message);
    }
  }

  // Activity history list snapshotted from the latest refresh — used so
  // showActionDetails() can navigate prev/next via arrow keys & buttons.
  let activityActionList = [];
  let activityCurrentIdx = -1;
  let activitySSE = null;
  const activitySort = { col: 'ts', dir: 'desc' };

  // -------------------------------------------------------------------------
  // Filtres d'activité (v1.23.0)
  //
  // Ils sont envoyés au SERVEUR, pas appliqués sur la liste déjà reçue :
  // filtrer les 50 derniers runs affichés répondrait « aucun échec sur
  // harv3 » alors qu'il y en a, simplement plus loin dans l'historique.
  // -------------------------------------------------------------------------
  const ACT_FILTER_KEY = 'harvester_ops_activity_filters';
  const activityFilters = { cluster: '', status: '', action: '', q: '' };
  let activityFacets = { clusters: [], statuses: [], actions: [] };
  let activityQTimer = null;

  function activityQuery() {
    const p = new URLSearchParams();
    Object.entries(activityFilters).forEach(([k, v]) => { if (v) p.set(k, v); });
    return p.toString();
  }

  // #activity/action/<id> pose un filtre passager : il n'est jamais
  // enregistré, et les filtres gardés de la personne reviennent quand elle
  // quitte cette adresse ou touche à un filtre (revue finale A-1)
  let activityLens = null;

  function saveActivityFilters() {
    try { localStorage.setItem(ACT_FILTER_KEY, JSON.stringify(activityFilters)); } catch {}
  }

  /** Quitte le filtre passager d'une action : les filtres gardés reviennent. */
  function leaveActivityLens() {
    if (!activityLens) return false;
    activityLens = null;
    Object.keys(activityFilters).forEach(k => { activityFilters[k] = ''; });
    restoreActivityFilters();
    return true;
  }

  function restoreActivityFilters() {
    try {
      const saved = JSON.parse(localStorage.getItem(ACT_FILTER_KEY) || '{}');
      Object.keys(activityFilters).forEach(k => {
        if (typeof saved[k] === 'string') activityFilters[k] = saved[k];
      });
    } catch {}
  }

  /** Remplit les menus avec les valeurs réellement présentes. */
  function renderActivityFilterOptions() {
    const fill = (sel, values, allLabel, current) => {
      const el = $(sel);
      if (!el) return;
      const opts = [`<option value="">${escapeHtml(allLabel)}</option>`]
        .concat(values.map(v =>
          `<option value="${escapeHtml(v)}">${escapeHtml(v)}</option>`));
      el.innerHTML = opts.join('');
      // Une valeur filtrée absente des facettes (cluster retiré de la
      // config, par exemple) doit rester sélectionnable, sinon le filtre
      // se réinitialiserait tout seul sans rien dire.
      if (current && !values.includes(current)) {
        el.insertAdjacentHTML('beforeend',
          `<option value="${escapeHtml(current)}">${escapeHtml(current)}</option>`);
      }
      el.value = current || '';
    };
    fill('#act-f-cluster', activityFacets.clusters || [],
         i18n.t('activity.filter.allClusters'), activityFilters.cluster);
    fill('#act-f-status', activityFacets.statuses || [],
         i18n.t('activity.filter.allStatuses'), activityFilters.status);
    fill('#act-f-action', activityFacets.actions || [],
         i18n.t('activity.filter.allActions'), activityFilters.action);
    const q = $('#act-f-q');
    if (q && document.activeElement !== q) q.value = activityFilters.q;
  }

  function bindActivityFilters() {
    const onChange = (key) => (e) => {
      leaveActivityLens();
      activityFilters[key] = e.target.value;
      saveActivityFilters();
      refreshActivity();
      // 2.0.0 : le filtre d'hôte est dans l'adresse (#activity/host/...) ;
      // tout autre filtre fait quitter l'adresse d'une action (#activity/action/<id>)
      if (window.Router) Router.syncFromScreen();
    };
    $('#act-f-cluster')?.addEventListener('change', onChange('cluster'));
    $('#act-f-status')?.addEventListener('change', onChange('status'));
    $('#act-f-action')?.addEventListener('change', onChange('action'));
    // La recherche part au repos de la frappe : un aller-retour serveur
    // par caractère ferait clignoter la table.
    $('#act-f-q')?.addEventListener('input', (e) => {
      clearTimeout(activityQTimer);
      const v = e.target.value;
      activityQTimer = setTimeout(() => {
        leaveActivityLens();
        activityFilters.q = v;
        saveActivityFilters();
        refreshActivity();
        if (window.Router) Router.syncFromScreen();
      }, 250);
    });
    $('#btn-act-filter-reset')?.addEventListener('click', () => {
      activityLens = null;
      Object.keys(activityFilters).forEach(k => { activityFilters[k] = ''; });
      saveActivityFilters();
      refreshActivity();
      if (window.Router) Router.syncFromScreen();
    });
  }

  // Header click → toggle sort column / direction. Wired once at init.
  document.addEventListener('click', (e) => {
    const th = e.target.closest('#activity-history th[data-sort]');
    if (!th) return;
    const col = th.dataset.sort;
    if (activitySort.col === col) {
      activitySort.dir = activitySort.dir === 'asc' ? 'desc' : 'asc';
    } else {
      activitySort.col = col;
      activitySort.dir = col === 'ts' || col === 'duration' ? 'desc' : 'asc';
    }
    refreshActivity();
  });

  function showActionDetails(idx) {
    const it = activityActionList[idx];
    if (!it) return;
    activityCurrentIdx = idx;
    if (activitySSE) { try { activitySSE.close(); } catch {} activitySSE = null; }

    const panelId = 'activity-detail';
    const total = activityActionList.length;
    const navBar = `
      <div class="activity-detail-nav">
        <button class="btn btn-sm btn-secondary" id="act-detail-prev"
                ${idx >= total - 1 ? 'disabled' : ''}
                title="${i18n.t('activity.olderTip')}">${Icons.svg('arrowLeft', { size: 14 })} ${i18n.t('activity.older')}</button>
        <span class="form-hint">${idx + 1} / ${total}</span>
        <button class="btn btn-sm btn-secondary" id="act-detail-next"
                ${idx <= 0 ? 'disabled' : ''}
                title="${i18n.t('activity.newerTip')}">${i18n.t('activity.newer')} ${Icons.svg('arrowRight', { size: 14 })}</button>
      </div>
      <div class="activity-detail-meta">
        <div><strong>Action</strong> <code>${escapeHtml(it.action)}</code></div>
        <div><strong>Cluster</strong> <code>${escapeHtml(it.cluster)}</code></div>
        <div><strong>Run ID</strong> <code>${escapeHtml(it.id)}</code></div>
        <div><strong>Status</strong> <span class="phase ${
          it.status === 'done' ? 'Running' :
          it.status === 'error' ? 'Failed' :
          it.status === 'cancelled' ? 'Stopped' :
          it.status === 'running' ? 'Pending' : 'Stopped'}">${escapeHtml(it.status)}</span></div>
        <div><strong>When</strong> ${new Date(it.ts * 1000).toLocaleString()}</div>
        ${it.duration ? `<div><strong>Duration</strong> ${it.duration.toFixed(1)}s</div>` : ''}
        ${secretIdentityBadge(it) ? `<div><strong>${escapeHtml(i18n.t('activity.sid.label'))}</strong>${secretIdentityBadge(it)}</div>` : ''}
        ${it.error_summary ? `<div class="activity-detail-error"><strong data-i18n="activity.errorLabel">Error</strong> <code title="${escapeHtml(it.error_summary)}">${escapeHtml(it.error_summary)}</code></div>` : ''}
      </div>
      <pre id="activity-detail-log" class="live-log"></pre>`;

    const title = `${it.action} · ${it.cluster}`;
    const api = window.FloatingPanels
      ? window.FloatingPanels.open({
          id: panelId,
          title,
          bodyHtml: navBar,
          width: 800,
          height: 540,
        })
      : null;
    if (api) {
      api.setTitle(title);
      api.setBody(navBar);
    }

    const logEl = document.querySelector('#activity-detail-log');
    const prevBtn = document.querySelector('#act-detail-prev');
    const nextBtn = document.querySelector('#act-detail-next');
    if (prevBtn) prevBtn.addEventListener('click', () => showActionDetails(idx + 1));
    if (nextBtn) nextBtn.addEventListener('click', () => showActionDetails(idx - 1));

    if (!logEl) return;
    logEl.textContent = 'loading…';
    const lines = [];
    const fmt = (e) => {
      const ts = new Date((e.ts || 0) * 1000).toLocaleTimeString();
      if (e.type === 'step')
        return `[${ts}] step  ${e.step_id} → ${e.status}${e.message ? ' — ' + e.message : ''}`;
      if (e.type === 'log')
        return `[${ts}] log   ${e.message || ''}`;
      if (e.type === 'status')
        return `[${ts}] status ${e.status}${e.exit_code !== undefined ? ' (exit '+e.exit_code+')' : ''}`;
      return `[${ts}] ${e.type} ${JSON.stringify(e).slice(0, 200)}`;
    };
    const onEvent = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        lines.push(fmt(data));
        logEl.textContent = lines.join('\n');
        logEl.scrollTop = logEl.scrollHeight;
      } catch {}
    };
    activitySSE = SSEReconnect.connect(`/api/stream/${it.id}`, {
      on: {
        step: onEvent,
        log: onEvent,
        status: onEvent,
        end: () => {
          if (lines.length === 0) {
            logEl.textContent = '(no events recorded — this action has no replay)';
          }
        },
      },
      // No onStatus banner here: the activity-detail panel is a passive
      // viewer of completed (or near-complete) runs, so we silently retry.
    });
  }

  // Arrow-key navigation while the activity-detail panel is open.
  document.addEventListener('keydown', (e) => {
    const open = document.querySelector('#fp-activity-detail');
    if (!open || open.classList.contains('floating-panel-minimized')) return;
    if (e.target && /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
    if (e.key === 'ArrowLeft' && activityCurrentIdx < activityActionList.length - 1) {
      e.preventDefault();
      showActionDetails(activityCurrentIdx + 1);
    } else if (e.key === 'ArrowRight' && activityCurrentIdx > 0) {
      e.preventDefault();
      showActionDetails(activityCurrentIdx - 1);
    }
  });

  async function cancelAction(id) {
    if (!confirm(i18n.t('action.cancelConfirm'))) return;
    // v1.4.17 UX: surface a 'Cancelling…' state on the source button(s)
    // so the user knows the DELETE is in flight. Without this the click
    // looked like a no-op until the next 8s activity refresh.
    const cancelBtns = document.querySelectorAll(
      `#btn-cancel-shutdown, #btn-cancel-startup, [data-cancel="${id}"]`
    );
    cancelBtns.forEach(b => {
      b.dataset.prevText = b.textContent;
      b.textContent = i18n.t('action.cancelling');
      b.disabled = true;
      b.classList.add('cancelling');
    });
    let ok = true;
    try {
      await api(`/api/action/${id}`, { method: 'DELETE' });
    } catch (e) {
      ok = false;
      alert(i18n.t('action.cancelFailed') + ': ' + (e.message || e));
    }
    cancelBtns.forEach(b => {
      b.textContent = ok ? i18n.t('action.cancelled') : (b.dataset.prevText || '');
      b.classList.remove('cancelling');
      // Reset to original text after a short feedback window so the
      // button is reusable for the next action.
      setTimeout(() => {
        b.textContent = b.dataset.prevText || b.textContent;
        delete b.dataset.prevText;
        b.disabled = false;
      }, 1500);
    });
    refreshActivity();
  }

  // -------------------------------------------------------------------------
  // Event bindings
  // -------------------------------------------------------------------------
  function bind() {
    // 2.0.0 : les entrées du menu des hôtes sont de vrais liens appliqués
    // par le routeur (host-nav.js) ; l'ancien menu à groupes est retiré.
    loadRole();
    // Disaster Recovery : pastilles d'alerte du menu, relues toutes les minutes
    if (window.Replication) Replication.startBadges();


    // Création de VM : le namespace courant sert de proposition, le panneau
    // laisse en changer.
    // v1.58.0 : la fenêtre Backups, sur l'espace de noms choisi
    $('#btn-vm-backups')?.addEventListener('click', () => {
      if (window.Backups) Backups.open(currentCluster, currentNamespace || $('#ns-dropdown')?.value || '');
    });
    // v1.64.0 : modèles de VM et modèles cloud-init, en fenêtres
    $('#btn-vm-templates')?.addEventListener('click', () => { if (window.Templates) Templates.open(currentCluster); });
    $('#btn-vm-cloudtpl')?.addEventListener('click', () => { if (window.Templates) Templates.openCloud(currentCluster); });
    // v1.62.0 : le menu Namespaces, en fenêtre
    $('#btn-vm-namespaces')?.addEventListener('click', () => {
      if (window.Namespaces) Namespaces.open(currentCluster);
    });
    $('#btn-vm-exports')?.addEventListener('click', () => {
      if (window.VMTransfer) window.VMTransfer.openStore(currentCluster);
    });
    $('#btn-vm-create')?.addEventListener('click', () => {
      if (!currentCluster) return;
      window.VMCreate && VMCreate.open(currentCluster,
        currentNamespace || $('#ns-dropdown')?.value || 'default');
    });

    // -------------------------------------------------------------------
    // Menu latéral : rail par défaut, dépliage au survol, épinglage
    // optionnel.
    //
    // Le menu est un CALQUE (cf. style.css) : le déplier ne redimensionne
    // plus la zone de travail. Avant, chaque ouverture poussait le contenu
    // et déplaçait le panneau de détail de la topologie. Seul l'épinglage,
    // geste explicite, lui rend une colonne dans le flux.
    // -------------------------------------------------------------------
    const SIDEBAR_PINNED = 'harvester_ops_sidebar_pinned';
    const SIDEBAR_LEGACY = 'harvester_ops_sidebar_collapsed';
    const sidebarEl = $('#sidebar');
    const isPinned = () => document.body.classList.contains('sidebar-pinned');
    const setCollapsed = (v) =>
      document.body.classList.toggle('sidebar-collapsed', v);

    const applyPinned = (pinned) => {
      document.body.classList.toggle('sidebar-pinned', pinned);
      // Dépingler sous le curseur ne doit pas escamoter le menu : le survol
      // reprend la main tout de suite, sans exiger de ressortir puis
      // revenir.
      setCollapsed(!pinned && !sidebarEl?.matches(':hover'));
      try { localStorage.setItem(SIDEBAR_PINNED, pinned ? '1' : '0'); } catch {}
    };

    let pinnedInitial = false;
    try {
      const stored = localStorage.getItem(SIDEBAR_PINNED);
      // Reprise de l'ancien réglage : qui avait laissé le menu déplié le
      // retrouve épinglé, au lieu de le voir se replier tout seul au
      // premier chargement après mise à jour.
      pinnedInitial = stored !== null
        ? stored === '1'
        : localStorage.getItem(SIDEBAR_LEGACY) === '0';
    } catch {}
    applyPinned(pinnedInitial);

    // Temporisations : sans elles, une souris qui traverse le rail pour
    // atteindre le contenu déclenche un dépliage parasite à chaque passage.
    const HOVER_OPEN_MS = 120, HOVER_CLOSE_MS = 260;
    let hoverTimer = null;
    const scheduleHover = (collapsed, delay) => {
      clearTimeout(hoverTimer);
      hoverTimer = setTimeout(() => {
        if (!isPinned()) setCollapsed(collapsed);
      }, delay);
    };
    sidebarEl?.addEventListener('mouseenter',
      () => scheduleHover(false, HOVER_OPEN_MS));
    sidebarEl?.addEventListener('mouseleave', () => {
      // La souris sortie, le menu se referme même si un de ses éléments
      // garde le focus : sinon un clic sur le sélecteur de cluster laissait
      // un calque ouvert par-dessus la page. Sauf navigation au clavier en
      // cours, qu'on ne doit pas interrompre.
      if (keyboardInside()) return;
      scheduleHover(true, HOVER_CLOSE_MS);
    });
    // Navigation au CLAVIER : sans ça, tabuler dans le menu parcourt des
    // libellés invisibles.
    //
    // `:focus-visible` et pas `:focus` : un simple clic sur le sélecteur de
    // cluster donne le focus à un élément du menu, et le menu restait alors
    // ouvert indéfiniment — un calque de 240 px par-dessus la page, qui
    // avalait les clics du contenu en dessous jusqu'à ce qu'on aille
    // cliquer ailleurs. Le navigateur ne pose `:focus-visible` que sur un
    // focus venu du clavier, ce qui est exactement la distinction voulue.
    // `:focus-visible` ne suffit PAS : Chromium le pose aussi sur un
    // `<select>` focalisé à la SOURIS, parce qu'un select se pilote ensuite
    // au clavier. Cliquer le sélecteur de cluster gardait donc le menu
    // ouvert, c'est-à-dire précisément le défaut qu'on voulait corriger.
    // On suit donc la modalité d'entrée explicitement : seule une
    // navigation au clavier (Tab) retient le menu.
    let lastInputWasKeyboard = false;
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Tab') lastInputWasKeyboard = true;
    }, true);
    document.addEventListener('pointerdown', () => {
      lastInputWasKeyboard = false;
    }, true);
    const keyboardInside = () => {
      if (!lastInputWasKeyboard || !sidebarEl) return false;
      const el = document.activeElement;
      return !!el && el !== document.body && sidebarEl.contains(el);
    };
    sidebarEl?.addEventListener('focusin', () => {
      if (!isPinned() && keyboardInside()) {
        clearTimeout(hoverTimer);
        setCollapsed(false);
      }
    });
    sidebarEl?.addEventListener('focusout', (e) => {
      if (!isPinned() && !sidebarEl.contains(e.relatedTarget)
          && !sidebarEl.matches(':hover')) {
        setCollapsed(true);
      }
    });

    $('#btn-sidebar-pin')?.addEventListener('click',
      () => applyPinned(!isPinned()));

    // Keep every inline .dry-run-sync checkbox (shutdown + startup tabs) in
    // sync with each other. The sidebar toggle was removed in 1.3.4 because
    // it duplicated these per-panel controls.
    const synced = $$('.dry-run-sync');
    if (synced.length) {
      const apply = (val) => synced.forEach(cb => cb.checked = val);
      synced.forEach(cb => cb.addEventListener('change', (e) => apply(e.target.checked)));
    }

    $('#btn-shutdown')?.addEventListener('click', async () => {
      $('#btn-shutdown').disabled = true;
      const cancelBtn = $('#btn-cancel-shutdown');
      if (cancelBtn) cancelBtn.disabled = false;
      try { await launchAction('shutdown'); }
      catch (e) { reportLaunchError('shutdown', e); }
      finally {
        $('#btn-shutdown').disabled = false;
        if (cancelBtn) cancelBtn.disabled = true;
      }
    });

    $('#btn-startup')?.addEventListener('click', async () => {
      $('#btn-startup').disabled = true;
      try { await launchAction('startup'); }
      catch (e) { reportLaunchError('startup', e); }
      finally { $('#btn-startup').disabled = false; }
    });

    // Namespace dropdown (replaces the old left sidebar)
    $('#ns-dropdown')?.addEventListener('change', (e) => selectNamespace(e.target.value));
    $('#btn-ns-refresh')?.addEventListener('click', () => refreshNamespaces(false));
    // Sortable column headers in VM table
    $$('#ns-vms-table th.sortable').forEach(th => {
      th.addEventListener('click', () => {
        const key = th.dataset.sortBy;
        if (nsSortKey === key) {
          nsSortDir = nsSortDir === 'asc' ? 'desc' : 'asc';
        } else {
          nsSortKey = key;
          nsSortDir = 'asc';
        }
        if (currentNamespace) selectNamespace(currentNamespace);
      });
    });
    $('#btn-ns-notes')?.addEventListener('click', () => {
      if (window.Notes && currentNamespace) {
        window.Notes.open('ns', currentCluster, currentNamespace);
      }
    });

    if ($('#btn-vms-refresh')) $('#btn-vms-refresh').addEventListener('click', loadVMOrder);
    if ($('#btn-vms-save'))    $('#btn-vms-save').addEventListener('click', saveVMOrder);
    if ($('#vm-order-filter-ns')) $('#vm-order-filter-ns').addEventListener('change', (e) => { nsFilter = e.target.value; renderVMOrder(); });
    if ($('#vm-order-sort'))      $('#vm-order-sort').addEventListener('change',     (e) => { sortBy   = e.target.value; renderVMOrder(); });
    // Shutdown sub-tabs: "Arrêt du cluster" vs "Ordre d'arrêt des VMs"
    // (Le sous-onglet retenu est rouvert par showRoute au premier écran,
    // APRÈS le choix du cluster : voir le correctif de la v1.4.31.)
    $$('[data-shutdown-tab]').forEach(btn => {
      btn.addEventListener('click', () => {
        const target = btn.dataset.shutdownTab;
        $$('[data-shutdown-tab]').forEach(b => b.classList.toggle('active', b === btn));
        $$('.shutdown-subtab').forEach(p => p.hidden = (p.dataset.subtab !== target));
        try { localStorage.setItem('harvester_ops_shutdown_subtab', target); } catch {}
      });
    });

    // 2.0.0 : plus de sous-onglets d'aperçu ; le mode vient de l'adresse
    // (#harvester/<c>, .../overview/events, .../params/nodes).

    // Namespace bulk toolbar
    if ($('#ns-vms-check-all')) {
      $('#ns-vms-check-all').addEventListener('change', (e) => {
        const checked = e.target.checked;
        $$('#ns-vms-table tbody input[type="checkbox"]').forEach(cb => {
          cb.checked = checked;
          const key = cb.dataset.key;
          if (checked) nsSelection.add(key); else nsSelection.delete(key);
          cb.closest('tr').classList.toggle('selected', checked);
        });
        updateBulkToolbar();
      });
    }
    // v1.61.0 : filtre de la liste des VMs
    $('#ns-vm-filter')?.addEventListener('input', (e) => { nsVmFilter = e.target.value; renderNamespaceDetail(lastNsVMs); });
    $('#btn-bulk-stop')?.addEventListener('click',  () => bulkAction('Halted'));
    // v1.60.0 : les actions groupées de Harvester (redémarrer, arrêt forcé, migrer)
    document.querySelectorAll('[data-bulk-do]').forEach(b => b.addEventListener('click', () => {
      if (window.VMActions && nsSelection.size) {
        VMActions.bulk(currentCluster, [...nsSelection], b.dataset.bulkDo, $('#ns-action-log'))
          .then(() => setTimeout(() => selectNamespace(currentNamespace), 1500));
      }
    }));
    $('#btn-bulk-start')?.addEventListener('click', () => bulkAction('Always'));
    $('#btn-bulk-strategy')?.addEventListener('click', () => {
      const target = $('#bulk-strategy-select').value;
      bulkAction(target);
    });
    $('#btn-bulk-clear')?.addEventListener('click', () => {
      nsSelection.clear();
      $$('#ns-vms-table tbody input[type="checkbox"]').forEach(cb => cb.checked = false);
      $$('#ns-vms-table tbody tr').forEach(tr => tr.classList.remove('selected'));
      $('#ns-vms-check-all').checked = false;
      updateBulkToolbar();
    });

    // Activity log close button
    $('#btn-activity-log-close')?.addEventListener('click', () => {
      $('#activity-log-card').style.display = 'none';
    });
  }

  // -------------------------------------------------------------------------
  // Init
  // -------------------------------------------------------------------------
  /** Cluster retenu au chargement : le dernier choisi s'il est encore
   *  déclaré (il peut avoir quitté config.yaml), sinon le premier. */
  function defaultCluster() {
    const list = listClusters();
    let saved = null;
    try { saved = localStorage.getItem('harvester_ops_current_cluster'); } catch {}
    return saved && list.includes(saved) ? saved : (list[0] || null);
  }

  /** Peint le mode de l'aperçu sans monter sa vue (setTab s'en charge). */
  function paintOverviewMode(mode) {
    const m = ['metrics', 'cluster', 'events'].includes(mode) ? mode : 'metrics';
    ovMode = m;
    $$('.overview-subtab').forEach(p => {
      p.hidden = m === 'cluster' ? p.dataset.subtab !== 'cluster' : p.dataset.subtab === 'cluster';
    });
    // Paramètres > Nœuds : le bandeau de l'hôte suffit, pas de titre d'aperçu
    const head = $('#tab-overview > .shutdown-header');
    if (head) head.style.display = m === 'cluster' ? 'none' : '';     // .shutdown-header l'emporte sur [hidden]
    try { localStorage.setItem('harvester_ops_overview_subtab', m); } catch {}
  }

  const activeTab = () => document.querySelector('.tab-content.active')?.id?.replace(/^tab-/, '') || null;

  /**
   * Point d'entrée du routeur : pose le cluster, PUIS l'onglet (le pane est
   * déjà retenu par Sections.remember). Défaut de 1.4.31 : un onglet montré
   * avant son cluster restait une toile vide. Changement de cluster = voile
   * et refus de l'ancien effacés, comme la bascule par le sélecteur.
   * t = { cluster, tab, overview, tabFirst } ; tabFirst n'existe que pour
   * le test de mutation qui prouve que l'ordre est vérifié.
   */
  async function showRoute(t) {
    navKvm = t.kvm || null;
    navKvmTab = t.kvmTab || null;
    navHostsKind = t.hostsKind || null;
    navVms = t.vms || null;
    navFolder = t.folderId || null;
    navDrPlan = t.drPlan || null;
    navReport = t.tab === 'reports' ? { id: t.reportId || null, isNew: !!t.reportNew } : null;
    navActivityAction = t.activityAction || null;
    // #activity/action/<id> : l'Activité filtrée sur cette action, son détail ouvert
    // (filtre passager : jamais enregistré, les filtres gardés reviennent après)
    if (t.tab === 'activity' && t.activityAction) {
      Object.keys(activityFilters).forEach(k => { activityFilters[k] = ''; });
      activityFilters.q = t.activityAction;
      activityLens = t.activityAction;
      pendingActionOpen = t.activityAction;
    } else {
      leaveActivityLens();
    }
    // 2.0.0 : #activity/host/<famille>/<nom> pose le filtre « cluster » de l'Activité
    if (t.tab === 'activity' && t.activityHost) {
      activityFilters.cluster = t.activityHost;
      saveActivityFilters();
    }
    // L'onglet d'Automatisation de l'adresse (2.1.0 Bare-metal, 2.2.0 Cluster
    // API et Terraform), posé avant le rendu
    const autoMod = t.tab === 'automation' ? automationModule(t.automation) : null;
    if (autoMod && t.autoTab && autoMod.setTab) autoMod.setTab(t.autoTab, { render: false });
    const show = () => {
      if (t.overview) paintOverviewMode(t.overview);
      setTab(t.tab);
      if (t.tab === 'automation' && window.CAPI && CAPI.reactivate) CAPI.reactivate();
    };
    const cluster = t.cluster || currentCluster || defaultCluster();
    const previous = currentCluster;
    if (!cluster || cluster === previous) { show(); return; }
    if (t.tabFirst) show();
    commitCluster(cluster);
    if (!previous) {
      // premier écran de la session : sous-onglets retenus, sans voile
      if (!t.overview) paintOverviewMode(savedOverviewMode());
      let shut = null;
      try { shut = localStorage.getItem('harvester_ops_shutdown_subtab'); } catch {}
      if (shut) document.querySelector(`[data-shutdown-tab="${CSS.escape(shut)}"]`)?.click();
      if (!t.tabFirst) show();
      // 2.0.0 : l'état du cluster ne nourrit que la Vue d'ensemble, que
      // setTab('overview') lit déjà ; un autre premier écran ne le lit pas
      return;
    }
    const work = async () => {
      if (t.tabFirst) { await refreshStatus({ veil: true }); return; }
      if (activeTab() === t.tab) {
        // reloadForCluster remonte la vue du mode (bloc Événements ou vue en
        // blocs des nœuds) pour le nouveau cluster, et coupe celle de l'ancien
        if (t.overview) paintOverviewMode(t.overview);
        await reloadForCluster();
      } else {
        show();
        await refreshStatus({ veil: true });
      }
    };
    if (window.Veil) {
      await window.Veil.during(null, {
        message: i18n.t('cluster.switching'), name: cluster, hint: i18n.t('cluster.switchingHint'),
      }, work);
    } else {
      await work();
    }
  }

  /** Module qui tient les onglets d'un sous-onglet d'Automatisation. */
  function automationModule(sub) {
    return { capi: window.CAPI, terraform: window.TF, pxe: window.BMC }[sub] || null;
  }

  /** L'écran affiché, pour que le routeur en écrive l'adresse. */
  function screen() {
    const tab = activeTab();
    let automation = 'capi';
    try { automation = localStorage.getItem('harvester_ops_automation_subtab') || 'capi'; } catch {}
    const kvm = KVM_SCREENS.includes(tab) ? navKvm : null;
    return {
      tab, cluster: currentCluster, overview: overviewMode(), automation,
      autoTab: tab === 'automation' && automationModule(automation) && automationModule(automation).tab
        ? automationModule(automation).tab() : null,
      pane: tab && window.Sections && Sections.isSection(tab) ? Sections.current(tab) : null,
      kvm, kvmTab: kvm ? navKvmTab : null,
      hostsKind: tab === 'hosts' && window.HostsIndex ? (HostsIndex.kind() || null) : null,
      vms: tab === 'allvms' && window.AllVMs ? AllVMs.scope() : null,
      folderId: tab === 'hosts' && window.HostsIndex && HostsIndex.folder ? (HostsIndex.folder() || null)
        : (['folders', 'allcontainers'].includes(tab) ? navFolder : null),
      activityHost: tab === 'activity' ? (activityFilters.cluster || null) : null,
      // l'adresse garde l'action tant que le filtre est le sien, seul
      activityAction: tab === 'activity' && navActivityAction && activityFilters.q === navActivityAction
        && !activityFilters.cluster && !activityFilters.status && !activityFilters.action ? navActivityAction : null,
      // et le contrat tant que sa fenêtre est ouverte
      drPlan: tab === 'drplans' && navDrPlan && window.ReplicationPlan && ReplicationPlan.isOpen(navDrPlan) ? navDrPlan : null,
      reportId: tab === 'reports' && window.Reports ? Reports.current() : null,
      reportNew: tab === 'reports' && window.Reports ? Reports.isNewOpen() : false,
      activityIsCluster: tab === 'activity' && listClusters().includes(activityFilters.cluster),
    };
  }

  function init() {
    bind();
    if (window.Versions) Versions.init();
    if (window.ConsoleUpdate) ConsoleUpdate.init();
    if (window.UserMenu) UserMenu.init();
    restoreActivityFilters();
    bindActivityFilters();
    // Hydrate the static <span data-icon="…"> placeholders of the template.
    // Icons live in sibling spans of translated nodes, so order vs. i18n
    // does not matter; doing it first avoids a flash of empty slots.
    if (window.Icons) Icons.mount();
    // Apply translations before first render
    if (typeof i18n !== 'undefined') i18n.applyTranslations();
    // Navigation 2.0 : la liste des clusters, relue une fois du serveur
    refreshClusters();
    // L'adresse décide de l'écran (cluster PUIS onglet PUIS pane) ; une
    // adresse vide ouvre #vms (2.0.0, le dernier écran d'avant une seule fois).
    if (window.Router) Router.start();

    // Restore previously open floating panels
    if (window.FloatingPanels && FloatingPanels.restoreAll) {
      setTimeout(() => FloatingPanels.restoreAll(), 200);
    }

    statusRefreshTimer = setInterval(() => {
      // Un onglet de navigateur caché n'a personne devant lui. Sans ce
      // garde, l'aperçu continuait d'interroger le cluster toutes les 8 s
      // pour une page que nul ne regarde : mesuré à deux `kubectl get`
      // groupés par tour, soit le poste de dépense principal de l'outil au
      // repos. Le dock (dock.js) fait déjà ce test ; l'aperçu l'avait oublié.
      if (document.hidden) return;
      if ($('#tab-overview').classList.contains('active')) refreshStatus();
      if ($('#tab-activity').classList.contains('active')) refreshActivity();
      if ($('#tab-namespaces').classList.contains('active')) refreshNamespaces(false);
      if ($('#tab-shutdown').classList.contains('active')) {
        // Skip the periodic refresh while the user is editing a group
        // name OR has unsaved local changes (drag, rename, snapshot
        // toggle). Otherwise the re-render replaces local intent with
        // server state and the user loses their work.
        if (vmOrderDirty) return;
        const active = document.activeElement;
        if (active && active.closest && active.closest('#vm-order-list')) return;
        loadVMOrder();
      }
    }, 8000);
    // v1.5.7: stop the long-running interval on page unload so the
    // browser doesn't keep firing it after navigation. Also stop the
    // SSE subscription if any.
    // Au retour sur l'onglet, rafraîchir tout de suite : attendre le tour
    // suivant laisserait jusqu'à huit secondes d'écran périmé, ce qui est
    // exactement ce qu'on ne veut pas payer en échange de l'économie.
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) return;
      if ($('#tab-overview').classList.contains('active')) refreshStatus();
      if ($('#tab-activity').classList.contains('active')) refreshActivity();
      if ($('#tab-namespaces').classList.contains('active')) refreshNamespaces(false);
    });
    window.addEventListener('beforeunload', () => {
      if (statusRefreshTimer) clearInterval(statusRefreshTimer);
      if (currentSSE) { try { currentSSE.close(); } catch {} }
    });
  }

  // -------------------------------------------------------------------------
  // Vues de l'aperçu. Depuis la v1.43.0, les quatre (Cluster, Réseau,
  // Fabrique, Stockage) sont des pages de blocs HTML, chacune son module ;
  // plus aucun graphe Cytoscape.
  // -------------------------------------------------------------------------
  const BOARDS = () => ({ cluster: window.ClusterMap, fabric: window.Fabric,
                          network: window.NetMap, storage: window.StorageMap,
                          vpc: window.VpcBoard, events: window.EventsBoard });

  function stopBoards(except) {
    Object.entries(BOARDS()).forEach(([m, b]) => { if (b && m !== except) b.stop(); });
  }

  function mountTopology(mode) {
    if (!currentCluster) return;
    stopBoards(mode);
    // « Métriques » n'a pas de vue de blocs : il suffit d'avoir coupé les
    // rafraîchissements des autres.
    const board = BOARDS()[mode];
    if (!board) return;
    const boardHost = document.querySelector(`[data-board="${mode}"] .topology-host`);
    const boardLoading = board.start(currentCluster);
    // Sur un gros cluster, la vue met plusieurs secondes à revenir. Le voile
    // ne couvre que cette zone : le reste de la page demeure lisible.
    if (window.Veil && boardHost && boardLoading && typeof boardLoading.then === 'function') {
      window.Veil.during(boardHost, {
        message: i18n.t('topology.loading'), name: currentCluster, delay: 250,
      }, () => boardLoading);
    }
    return boardLoading;
  }

  // Expose getCurrentCluster for the other modules
  function getCurrentCluster() { return currentCluster; }
  /** Rôle de la session (whoami), null tant qu'il n'est pas lu. */
  function role() { return roleKnown ? sessionRole : null; }

  // -------------------------------------------------------------------------
  // Navigation 2.0, étape 1 : source unique des clusters. Les modules ne
  // lisent plus le sélecteur de l'en-tête (il disparaît à l'étape 2).
  // -------------------------------------------------------------------------
  let clusterList = null;        // noms visibles, du sélecteur puis de /api/clusters
  let hiddenClusters = [];       // session Rancher : clusters cachés et pourquoi
  let clustersFetch = null;

  /** Clusters visibles. Disponible tout de suite (liste rendue par le
   *  serveur dans la page), puis relue une fois de /api/clusters. */
  function listClusters() {
    if (!clusterList) {
      // liste rendue par le serveur dans la page (premier écran), sans attendre /api/clusters
      let seed = [];
      try { seed = JSON.parse($('#clusters-seed')?.textContent || '[]'); } catch {}
      clusterList = Array.isArray(seed) ? seed.filter(c => typeof c === 'string' && c) : [];
    }
    return clusterList.slice();
  }

  /** Relit /api/clusters (au démarrage, après un ajout ou un retrait). */
  function refreshClusters() {
    clustersFetch = fetch('/api/clusters')
      .then(r => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then(d => {
        clusterList = (d.clusters || []).map(c => c.name).filter(Boolean);
        hiddenClusters = Array.isArray(d.hidden) ? d.hidden : [];
        return { clusters: clusterList.slice(), hidden: hiddenClusters.slice() };
      })
      .catch(() => ({ clusters: listClusters(), hidden: hiddenClusters.slice() }));
    return clustersFetch;
  }

  /** Promesse de la dernière lecture de /api/clusters (lancée au besoin). */
  function clustersInfo() { return clustersFetch || refreshClusters(); }

  const MGMT_STORAGE = 'harvester_ops_mgmt_cluster';

  /** Cluster de gestion des pages Cluster API, Terraform, déclarations
   *  Terraform et services CAPI : celui que la personne a choisi, sinon le
   *  dernier hôte Harvester visité. Vide avant le premier choix de cluster. */
  function managementCluster() {
    let m = null;
    try { m = localStorage.getItem(MGMT_STORAGE); } catch {}
    if (m && listClusters().includes(m)) return m;
    return currentCluster || '';
  }

  function setManagementCluster(name) {
    try {
      if (name) localStorage.setItem(MGMT_STORAGE, name);
      else localStorage.removeItem(MGMT_STORAGE);
    } catch {}
    if ($('#tab-automation')?.classList.contains('active') && window.CAPI && CAPI.reactivate) CAPI.reactivate();
  }

  /** 2.0.0 (tâche 16) : ouvre la fenêtre d'un contrat DR. Sur la liste des
   *  contrats, l'adresse devient #dr/<id> (F5 la rouvre) ; ailleurs (DR
   *  d'un hôte) la fenêtre flotte sur l'écran, adresse inchangée. */
  function openDrPlan(id) {
    if (!window.ReplicationPlan) return;
    if (activeTab() === 'drplans') navDrPlan = id;
    ReplicationPlan.open(id);
    if (window.Router) Router.syncFromScreen();
  }

  // Navigation 2.0 : la recherche du menu ouvre les VMs d'un cluster sur une VM
  let pendingVm = null;
  /** Ouvre les VMs du cluster, espace de noms de la VM choisi et liste
   *  filtrée sur son nom (la navigation elle-même suit le lien cliqué). */
  function focusVm(cluster, ns, name) {
    pendingVm = { cluster, ns, name };
    if ($('#tab-namespaces')?.classList.contains('active') && currentCluster === cluster) refreshNamespaces(false);
  }

  /** Ouvre un écran d'un hôte (remplace « valeur du sélecteur + change »). */
  function openHost(kind, name, sub, tab, pane) {
    const route = { name: 'host', kind, host: name, sub: sub || null, tab: tab || null, pane: pane || null, id: null };
    if (window.Router) return Router.go(route);
    // sans routeur (ne devrait pas arriver) : bascule puis section
    return setCluster(name).then(() => {
      if (window.Sections && Sections.isSection(tab)) Sections.open(tab, pane);
    });
  }

  return { init, refreshStatus, refreshNamespaces, refreshActivity, cancelAction, loadVMOrder, getCurrentCluster,
           mountTopology, stopBoards, setTab,
           role, listClusters, refreshClusters, clustersInfo, managementCluster, setManagementCluster, openHost, focusVm, openDrPlan,
           // réservé au routeur (router.js)
           _nav: { showRoute, screen, setCluster } };
})();

window.App = App;
document.addEventListener('DOMContentLoaded', App.init);
