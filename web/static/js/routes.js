/**
 * harvester-ops : grammaire des adresses (navigation 2.0, étape 1)
 *
 * Module pur : aucun accès au DOM ni au réseau. Il lit une adresse `#...`
 * en objet route, l'écrit à l'inverse, et traduit les anciens jetons
 * (`#storage`, `#allvms`, `#kvmhosts`...) qui restent compris pour toujours.
 * Chargé par le navigateur (window.Routes) et par node pour les tests
 * (module.exports).
 *
 * Route : { name, kind, host, sub, tab, pane, id }, les champs absents à
 * null ; { name: 'unknown', raw } pour une adresse illisible.
 */
(function (root) {
  // Même règle que le serveur pour les deux familles : cluster_decl.NAME_RE
  // (déclaration d'un cluster, web/app.py _validate_cluster_payload) et
  // kvm_decl.NAME_RE (hôte KVM, comme kvm.js). Pas RFC 1123 : un cluster peut
  // s'appeler `Lab_1` (un test vérifie l'égalité avec les règles Python).
  const HOST_NAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,60}$/;
  // Identifiant de dossier ou de contrat (rp-<12 hex>, entier, `unfiled`)
  const ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;

  const KINDS = ['harvester', 'kvm'];
  // Onglets de Paramètres (identifiants de la maquette, HPARAMS et KPARAMS)
  const HARVESTER_PARAMS = ['nodes', 'storage', 'network', 'addons', 'security', 'monlog',
                            'advanced', 'upgrade', 'power', 'conn'];
  const KVM_PARAMS = ['system', 'pools', 'networks', 'labels', 'conn'];
  // Sous-onglets admis par onglet : clés de pane de Sections.DEF (un test
  // vérifie qu'elles n'ont pas divergé), plus power/startup|shutdown.
  const HARVESTER_PANES = {
    nodes: [],
    storage: ['volumes', 'images', 'classes'],
    network: ['vmnets', 'clusternets', 'lbs', 'pools', 'hostnets', 'overlay', 'underlay'],
    addons: ['list'],
    security: ['secrets', 'sshkeys', 'accounts'],
    monlog: ['metrics', 'alerts', 'flows', 'outputs'],
    advanced: ['settings', 'pci', 'usb', 'sriov', 'support'],
    upgrade: [],
    power: ['startup', 'shutdown'],
    conn: [],
  };
  // Imports et migrations : panes de Sections.DEF.vmimport et .forklift
  const IMPORT_PANES = {
    vmimport: ['imports', 'vmware', 'openstack', 'ova'],
    forklift: ['prep', 'sources', 'inventory', 'waves'],
  };
  const AUTOMATION = ['capi', 'terraform', 'pxe'];
  // Onglets d'Automatisation (#automation/<x>/<onglet>), dans leur ordre ;
  // sans onglet, l'adresse ouvre le premier. 2.1.0 : Bare-metal ; 2.2.0 :
  // Cluster API et Terraform ; 2.4.0 : Plans de Bare-metal
  const AUTOMATION_PANES = {
    capi: ['clusters', 'services', 'gitops', 'secrets', 'registries', 'artefacts', 'history', 'installation'],
    terraform: ['declarations', 'resources', 'history', 'installation'],
    pxe: ['machines', 'profiles', 'plans', 'images', 'history'],
  };
  // 2.0.0 : vues de tous les hôtes KVM (1.96-1.100), onglets de l'index de
  // la famille KVM (#hosts/kvm) à côté du tableau des hôtes
  const KVM_FLEET_TABS = ['capacity', 'pools', 'networks'];
  const ROOTS = ['migrations', 'gpus', 'bookings', 'usage', 'reports'];
  // 2.11.0 : identifiant d'un rapport d'audit (`ar-` + 12 hexadécimaux, règle du serveur)
  const REPORT_ID_RE = /^ar-[0-9a-f]{12}$/;

  // Anciens jetons -> nouvelle adresse. {L} = dernier hôte Harvester visité
  // (sinon le premier visible), {LK} = même chose pour KVM. Les jetons qui
  // sont aussi des adresses valides (#gpus, #activity...) y figurent pour
  // que la table soit complète. `containers` : racine de flotte (décision 3
  // du 25/10/2026), comme l'adresse neuve. clusterdr, drplans, drlinks et
  // vmio viennent de la 1.101.0 (après la rédaction de la grammaire).
  const LEGACY = {
    overview: '#harvester/{L}',
    cluster: '#harvester/{L}',
    storage: '#harvester/{L}/params/storage',
    network: '#harvester/{L}/params/network',
    addons: '#harvester/{L}/params/addons',
    security: '#harvester/{L}/params/security',
    monlog: '#harvester/{L}/params/monlog',
    advanced: '#harvester/{L}/params/advanced',
    startup: '#harvester/{L}/params/power/startup',
    shutdown: '#harvester/{L}/params/power/shutdown',
    namespaces: '#harvester/{L}/vms',
    allvms: '#vms',
    containers: '#containers',
    allcontainers: '#containers',
    kvmhosts: '#hosts/kvm',
    'kvm-hosts': '#hosts/kvm',
    kvmvms: '#vms/host/kvm',
    kvmstorage: '#hosts/kvm/pools',
    kvmnetworks: '#hosts/kvm/networks',
    vmimport: '#harvester/{L}/imports/vmimport',
    forklift: '#harvester/{L}/imports/forklift',
    vmio: '#harvester/{L}/imports/vmimport',
    forkliftglobal: '#migrations',
    automation: '#automation/capi',
    'automation/capi': '#automation/capi',
    'automation/terraform': '#automation/terraform',
    'automation/pxe': '#automation/pxe',
    clusterdr: '#harvester/{L}/dr',
    drplans: '#dr',
    drlinks: '#dr/links',
    gpus: '#gpus',
    bookings: '#bookings',
    usage: '#usage',
    activity: '#activity',
  };

  function route(name, f) {
    return Object.assign({ name, kind: null, host: null, sub: null, tab: null, pane: null, id: null }, f || {});
  }

  function unknown(raw) { return { name: 'unknown', raw: raw }; }

  function validHost(kind, name) {
    if (typeof name !== 'string') return false;
    return KINDS.indexOf(kind) >= 0 && HOST_NAME_RE.test(name);
  }

  function validId(id) { return typeof id === 'string' && ID_RE.test(id); }

  /** Lit le reste d'une adresse d'hôte (`#harvester/<c>/...`, `#kvm/<h>/...`). */
  function hostRoute(kind, host, rest) {
    const base = { kind, host };
    if (!rest.length) return route('host', base);
    const [a, b, c, ...more] = rest;
    if (more.length) return null;
    if (rest.length === 1 && (a === 'vms' || a === 'dr' || (kind === 'harvester' && a === 'containers'))) {
      return route('host', Object.assign(base, { sub: a }));
    }
    if (kind === 'harvester') {
      if (a === 'overview' && b === 'events' && c === undefined) {
        return route('host', Object.assign(base, { sub: 'overview', tab: 'events' }));
      }
      if (a === 'imports' && IMPORT_PANES[b] && (c === undefined || IMPORT_PANES[b].includes(c))) {
        return route('host', Object.assign(base, { sub: 'imports', tab: b, pane: c === undefined ? null : c }));
      }
      if (a === 'params' && HARVESTER_PARAMS.includes(b)
          && (c === undefined || HARVESTER_PANES[b].includes(c))) {
        return route('host', Object.assign(base, { sub: 'params', tab: b, pane: c === undefined ? null : c }));
      }
      return null;
    }
    if (a === 'params' && KVM_PARAMS.includes(b) && c === undefined) {
      return route('host', Object.assign(base, { sub: 'params', tab: b }));
    }
    return null;
  }

  /** Une adresse de la grammaire, ou null. */
  function grammar(segs) {
    const [head, ...rest] = segs;
    const n = rest.length;
    switch (head) {
      case 'vms':
        if (!n) return route('vms');
        if (rest[0] === 'folder' && n === 2 && validId(rest[1])) return route('vms', { id: rest[1] });
        if (rest[0] === 'host' && KINDS.includes(rest[1])) {
          if (n === 2) return route('vms', { kind: rest[1] });
          if (n === 3 && validHost(rest[1], rest[2])) return route('vms', { kind: rest[1], host: rest[2] });
        }
        return null;
      case 'folders':
        if (!n) return route('folders');
        return n === 1 && validId(rest[0]) ? route('folders', { id: rest[0] }) : null;
      case 'containers':
        if (!n) return route('containers');
        return n === 2 && rest[0] === 'folder' && validId(rest[1]) ? route('containers', { id: rest[1] }) : null;
      case 'hosts':
        if (!n) return route('hosts');
        if (n === 1 && KINDS.includes(rest[0])) return route('hosts', { kind: rest[0] });
        if (n === 2 && rest[0] === 'kvm' && KVM_FLEET_TABS.includes(rest[1])) return route('hosts', { kind: 'kvm', tab: rest[1] });
        return n === 2 && rest[0] === 'folder' && validId(rest[1]) ? route('hosts', { id: rest[1] }) : null;
      case 'harvester':
      case 'kvm':
        if (!n || !validHost(head, rest[0])) return null;
        return hostRoute(head, rest[0], rest.slice(1));
      // 2.11.0 : #reports, #reports/new (fenêtre de lancement), #reports/<ar-...>
      case 'reports':
        if (!n) return route('reports');
        if (n !== 1) return null;
        if (rest[0] === 'new') return route('reports', { tab: 'new' });
        return REPORT_ID_RE.test(rest[0]) ? route('reports', { id: rest[0] }) : null;
      case 'dr':
        if (!n) return route('dr');
        if (n !== 1) return null;
        // `links` ne peut pas être un contrat : leurs identifiants sont rp-<hex>
        if (rest[0] === 'links') return route('dr', { tab: 'links' });
        return validId(rest[0]) ? route('dr', { id: rest[0] }) : null;
      case 'automation':
        if (n === 1 && AUTOMATION.includes(rest[0])) return route('automation', { tab: rest[0] });
        if (n === 2 && (AUTOMATION_PANES[rest[0]] || []).includes(rest[1])) {
          return route('automation', { tab: rest[0], pane: rest[1] });
        }
        return null;
      case 'activity':
        if (!n) return route('activity');
        if (n === 3 && rest[0] === 'host' && validHost(rest[1], rest[2])) {
          return route('activity', { kind: rest[1], host: rest[2] });
        }
        // 2.0.0 : une action précise (lien du journal d'un contrat DR)
        if (n === 2 && rest[0] === 'action' && validId(rest[1])) return route('activity', { id: rest[1] });
        return null;
      default:
        if (ROOTS.includes(head) && !n) return route(head);
        return null;
    }
  }

  /** `#...` -> route ; { name: 'unknown', raw } si illisible. */
  function parse(hash) {
    const raw = String(hash == null ? '' : hash).replace(/^#/, '');
    if (!raw) return unknown(raw);
    let segs;
    try { segs = raw.split('/').map(decodeURIComponent); } catch (e) { return unknown(raw); }
    if (segs.some((s) => s === '')) return unknown(raw);
    return grammar(segs) || unknown(raw);
  }

  /** route -> `#...`, chaque segment passé par encodeURIComponent. */
  function format(r) {
    if (!r || !r.name) return '#';
    // adresse brute, NON validée : à afficher (échappée), jamais à écrire
    // dans l'historique (pushState) ni à interpoler dans du HTML
    if (r.name === 'unknown') return '#' + (r.raw || '');
    const e = encodeURIComponent;
    const parts = [];
    switch (r.name) {
      case 'host':
        parts.push(r.kind, e(r.host));
        if (r.sub) parts.push(r.sub);
        if (r.tab) parts.push(r.tab);
        if (r.pane) parts.push(r.pane);
        break;
      case 'vms':
        parts.push('vms');
        if (r.id) parts.push('folder', e(r.id));
        else if (r.kind) { parts.push('host', r.kind); if (r.host) parts.push(e(r.host)); }
        break;
      case 'folders':
        parts.push('folders');
        if (r.id) parts.push(e(r.id));
        break;
      case 'containers':
      case 'hosts':
        parts.push(r.name);
        if (r.id) parts.push('folder', e(r.id));
        else if (r.kind && r.name === 'hosts') {
          parts.push(r.kind);
          if (r.kind === 'kvm' && KVM_FLEET_TABS.includes(r.tab)) parts.push(r.tab);
        }
        break;
      case 'reports':
        parts.push('reports');
        if (r.tab === 'new') parts.push('new');
        else if (r.id && REPORT_ID_RE.test(r.id)) parts.push(r.id);
        break;
      case 'dr':
        parts.push('dr');
        if (r.tab) parts.push(r.tab);
        else if (r.id) parts.push(e(r.id));
        break;
      case 'automation':
        parts.push('automation', r.tab || 'capi');
        if (r.pane && (AUTOMATION_PANES[r.tab] || []).includes(r.pane)) parts.push(r.pane);
        break;
      case 'activity':
        parts.push('activity');
        if (r.kind && r.host) parts.push('host', r.kind, e(r.host));
        else if (r.id) parts.push('action', e(r.id));
        break;
      default:
        parts.push(r.name);
    }
    return '#' + parts.join('/');
  }

  function pick(last, list) {
    const l = Array.isArray(list) ? list : [];
    return l.includes(last) ? last : (l[0] || null);
  }

  /**
   * Ancien jeton -> route ; null si le jeton est vide ou inconnu (le
   * routeur choisit alors l'écran par défaut). Sans hôte visible de la
   * famille demandée : { name: 'hosts', notice: 'no-host' }.
   * ctx = { lastHarvester, lastKvm, harvester: [...], kvm: [...] }.
   * La table est relue à chaque appel (api.LEGACY), jamais copiée.
   */
  function fromLegacy(token, ctx) {
    const t = String(token == null ? '' : token).replace(/^#/, '');
    if (!t) return null;
    const table = api.LEGACY || {};
    if (!Object.prototype.hasOwnProperty.call(table, t)) return null;
    let target = table[t];
    const c = ctx || {};
    if (target.includes('{L}')) {
      const l = pick(c.lastHarvester, c.harvester);
      if (!l) return { name: 'hosts', notice: 'no-host' };
      target = target.replace('{L}', encodeURIComponent(l));
    }
    if (target.includes('{LK}')) {
      const lk = pick(c.lastKvm, c.kvm);
      if (!lk) return { name: 'hosts', notice: 'no-host' };
      target = target.replace('{LK}', encodeURIComponent(lk));
    }
    const r = parse(target);
    return r.name === 'unknown' ? null : r;
  }

  /**
   * Adresse gardée le temps d'une connexion (page de connexion, puis
   * router.js) : forme courte et sûre, et comprise par la grammaire ou
   * ancien jeton connu. Jamais une adresse arbitraire.
   */
  function acceptable(hash) {
    const h = String(hash || '');
    if (!/^#[A-Za-z0-9._~%/-]{1,512}$/.test(h)) return false;
    const raw = h.slice(1);
    return parse(h).name !== 'unknown' || Object.prototype.hasOwnProperty.call(LEGACY, raw);
  }

  const api = {
    parse, format, fromLegacy, validHost, acceptable,
    LEGACY, HARVESTER_PARAMS, KVM_PARAMS, HARVESTER_PANES, IMPORT_PANES, AUTOMATION, AUTOMATION_PANES, KVM_FLEET_TABS,
  };
  root.Routes = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
