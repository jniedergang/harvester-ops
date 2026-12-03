"""2.11.0 tâche 6 : section Rapports, contrôles de source (structure, cadre
isolé, traductions, échappement).

Mutations rapportées (rapport 2.11.0, tâche 6) : « sandbox avec
allow-scripts » -> test_frame_is_sandboxed_without_scripts échoue ;
« innerHTML sans esc » sur le nom d'un cluster -> test_server_values_escaped
échoue ; « code d'erreur sans traduction » -> test_every_error_code_translated
échoue.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bin" / "lib"))
import audit_reports as ar  # noqa: E402

JS = (ROOT / "web" / "static" / "js" / "reports.js").read_text()
HTML = (ROOT / "web" / "templates" / "index.html").read_text()
I18N = (ROOT / "web" / "static" / "js" / "i18n.js").read_text()


def test_nav_entry_between_migrations_and_shared_resources():
    mig = HTML.index('data-hnav-root="migrations"')
    rep = HTML.index('data-hnav-root="reports"')
    shared = HTML.index('data-i18n="tab.shared"')
    assert mig < rep < shared
    entry = HTML[HTML.rfind("<a", 0, rep):HTML.index("</a>", rep)]
    assert 'class="tab hnav-entry"' in entry and 'data-i18n-title="hnav.reportsTip"' in entry
    assert '<section id="tab-reports" class="tab-content">' in HTML and 'id="reports-host"' in HTML
    assert '<script src="/static/js/reports.js"></script>' in HTML


def test_frame_is_sandboxed_without_scripts():
    assert "const SANDBOX = 'allow-popups allow-popups-to-escape-sandbox';" in JS
    frame = JS[JS.index("<iframe"):JS.index("</iframe>")]
    assert 'sandbox="${SANDBOX}"' in frame and 'referrerpolicy="no-referrer"' in frame and "title=" in frame
    assert "allow-scripts" not in JS and "allow-same-origin" not in JS


def test_every_error_code_translated():
    for code in ar.ERROR_CODES + ("partial_rights",):
        assert f"{code}: () => tr('reports.err.{code}')" in JS, code
        assert I18N.count(f'"reports.err.{code}"') == 5, code
    for step in ar.STEPS:
        assert f"tr('reports.step.{step}')" in JS and I18N.count(f'"reports.step.{step}"') == 5, step


def test_sse_through_reconnect_only():
    assert "SSEReconnect.connect(" in JS and "new EventSource(" not in JS


def test_every_button_has_a_tooltip():
    for m in re.finditer(r"<button[^>]*>", JS):
        tag = m.group(0)
        if "data-rpt-go" in tag and "data-rpt-go-wrap" not in tag:
            continue                     # info-bulle portée par son enveloppe (bouton désactivé)
        assert "data-tip=" in tag or "data-tip-i18n" in tag, tag


def test_server_values_escaped():
    """Toute interpolation dans un gabarit HTML passe par esc() ou un
    assembleur qui échappe lui-même (badge, tip, chips, icon, when...)."""
    exact = {"cls", "cl", "head", "runRows", "rows", "tabs", "title", "body", "foot", "SANDBOX", "r.status",
             "cl.map(clusterRow).join('')", "errorsBlock(cl)", "ne.map(esc).join(', ')"}
    prefix = ("esc(", "icon(", "badge(", "tip(", "chips(", "enc(", "stateOf(", "checkBadge(", "CSS.escape(",
              # conditions dont les branches sont des gabarits contrôlés eux aussi
              "FILES.map(", "sc.map(", "all.map(", "withErr.map(", "c.errors.map(", "cl.map((c, i)",
              "chosen.has(", "guest ?", "d.can_delete ?", "empty\n", "ne.length ?", "m.label ?", "m.action_id ?",
              "e.target || e.kind", "d.label ?", "sc.length > 1", "sub ?", "t ?", "i ?", "STEP[stage] ?",
              # 2.11.2 : fichiers montrés, case des pilotes, badge exec
              "shown.map(", "admin ?", "ex ?")
    bad = []
    for m in re.finditer(r"\$\{([^}]*)\}", JS):
        expr = m.group(1).strip()
        if expr not in exact and not expr.startswith(prefix):
            bad.append(expr)
    assert bad == [], bad


def test_delete_button_only_when_allowed():
    assert "${d.can_delete ? `<button type=\"button\" class=\"btn btn-danger btn-sm tip\" data-rpt-delete" in JS


def test_list_shows_an_error_badge_when_no_cluster_was_read():
    """Revue 2.11.0 M-10 : un rapport dont aucun cluster n'a été lu porte le
    badge `error`, pas `partial`."""
    fn = JS[JS.index("function stateOf(m)"):JS.index("function renderList()")]
    assert "bad.length === cl.length && bad.every((c) => c.state === 'error')" in fn
    assert "badge('fail', tr('reports.state.error'), tr('reports.t.stateError'))" in fn
    assert fn.index("'fail'") < fn.index("'warn'")
    assert I18N.count('"reports.t.stateError"') == 5 and I18N.count('"reports.err.check_timeout"') == 5
