"""2.11.0 tâche 6 : section Rapports dans le navigateur (API simulée).

Liste, fenêtre de lancement (vérification préalable, bouton Lancer, suivi),
un rapport (résumé, erreurs d'un cluster en échec visibles sans clic, cadre
isolé à l'attribut exact, téléchargements), suppression réservée à
l'administrateur. Nom de cluster hostile rendu en texte.

Mutations rapportées (rapport 2.11.0, tâche 6) : « erreurs de cluster
repliées » (bloc d'erreurs dans un <details> fermé) -> test_report_view
échoue ; « bouton Supprimer visible pour un lecteur » -> test_delete_only_for_admin
échoue.
"""

import json

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402

from nav import goto  # noqa: E402

EVIL = "<img src=x onerror=window.__xss=1>"
RID, RID2 = "ar-0123456789ab", "ar-ba9876543210"
SANDBOX = "allow-popups allow-popups-to-escape-sandbox"


def fulfill(route, body, status=200, ctype="application/json"):
    route.fulfill(status=status, content_type=ctype, body=body if isinstance(body, str) else json.dumps(body))


def summary(clusters):
    tot = {"vms": sum(c["vms"] for c in clusters), "critical": sum(c["critical"] for c in clusters),
           "warning": sum(c["warning"] for c in clusters), "info": sum(c["info"] for c in clusters),
           "errors": sum(len(c["errors"]) for c in clusters)}
    return {"tool_version": "0.2.0", "generated_at": "2026-11-30T10:00:00Z", "clusters": clusters, "total": tot}


OK_CL = {"name": "harv-fake", "source": "live", "harvester_version": "v1.9.1", "vms": 12, "critical": 2,
         "warning": 3, "info": 4, "not_evaluable": 3, "state": "ok", "errors": []}
BAD_CL = {"name": EVIL, "source": "live", "harvester_version": None, "vms": 0, "critical": 0, "warning": 0,
          "info": 0, "not_evaluable": 18, "state": "error",
          "errors": [{"code": "cluster_unreachable", "message": "the API server did not answer within 2 s"}]}
META = {"id": RID, "created_at": "2026-11-30T10:00:00Z", "author": "alice", "role": "viewer", "mode": "delegated",
        "clusters": ["harv-fake", EVIL], "scope": "x", "scope_id": "0123456789ab", "label": "monthly",
        "summary": summary([OK_CL, BAD_CL]), "action_id": "a1b2c3d4e5f6", "tool_version": "0.2.0",
        "library_mode": "api"}
META2 = dict(META, id=RID2, clusters=["harv-fake"], scope_id="aaaaaaaaaaaa", label="",
             summary=summary([OK_CL]), created_at="2026-11-29T10:00:00Z")


@pytest.fixture
def api(context, flask_server):
    state = {"admin": True, "check": "full", "posted": [], "deleted": []}
    context.add_init_script("localStorage.setItem('harvester_ops_language','en');"
                            "localStorage.setItem('harvester_ops_sidebar_pinned','1');")
    page = context.new_page()

    def reports(route, req):
        url = req.url.split("?")[0]
        if req.method == "POST" and url.endswith("/api/reports/check"):
            body = json.loads(req.post_data or "{}")
            row = {"full": {"reachable": True, "can_list": {"VirtualMachine": True, "Node": True}, "warnings": [],
                            "not_evaluable": ["MET-CPU-THROTTLE"]},
                   "partial": {"reachable": True, "can_list": {"VirtualMachine": True, "Node": False},
                               "warnings": ["partial_rights"], "not_evaluable": ["MET-CPU-THROTTLE", "NODE-OVERCOMMIT"]},
                   "down": {"reachable": False, "can_list": {}, "warnings": ["cluster_unreachable"],
                            "not_evaluable": []}}[state["check"]]
            return fulfill(route, {"mode": "delegated", "clusters": [dict(row, cluster=c) for c in body["clusters"]]})
        if req.method == "POST" and url.endswith("/api/reports"):
            state["posted"].append(json.loads(req.post_data or "{}"))
            return fulfill(route, {"action_id": "f00dfeedbeef", "report_id": RID}, 202)
        if req.method == "DELETE":
            state["deleted"].append(url.rsplit("/", 1)[1])
            return fulfill(route, {"action_id": "deadbeef0001", "report_id": RID}, 202)
        if url.endswith("/view"):
            return fulfill(route, "<!DOCTYPE html><html><head></head><body><h1>Harvester VM audit</h1>"
                                  "<script>document.body.dataset.ran='1'</script></body></html>", ctype="text/html")
        if url.endswith("/api/reports"):
            return fulfill(route, {"reports": [META, META2], "running": [], "settings": {"guest_default": True},
                                   "admin": state["admin"], "mode": "delegated"})
        rid = url.rsplit("/", 1)[1]
        meta = {RID: META, RID2: META2}.get(rid)
        if meta is None:
            return fulfill(route, {"error": "no such report", "code": "report-not-found"}, 404)
        return fulfill(route, dict(meta, can_delete=state["admin"]))

    page.route("**/api/reports**", reports)
    page.route("**/api/stream/*", lambda r, q: fulfill(
        r, 'event: end\ndata: {"status": "done"}\n\n', ctype="text/event-stream"))
    goto(page, flask_server["base_url"], "#reports")
    page.wait_for_function("window.App && window.i18n && window.Reports")
    state["page"] = page
    return state


def test_list(api):
    page = api["page"]
    host = page.locator("#reports-host")
    expect(host.locator(f"tr[data-rpt-row='{RID}']")).to_be_visible(timeout=10000)
    row = host.locator(f"tr[data-rpt-row='{RID}']")
    expect(row).to_contain_text(EVIL)                         # nom hostile en texte
    expect(row.locator(".badge.warn")).to_have_text("Partial")
    expect(host.locator(f"tr[data-rpt-row='{RID2}'] .badge.ok")).to_have_text("Complete")
    expect(page.locator('#host-nav [data-hnav-root="reports"]')).to_have_class("tab hnav-entry active")
    assert page.evaluate("window.__xss") is None
    # filtre par ensemble de clusters
    expect(host.locator("[data-rpt-scope]")).to_have_count(3)


def test_new_report_window(api):
    page = api["page"]
    page.locator("[data-rpt-new]").click()
    m = page.locator(".rpt-modal")
    expect(m).to_be_visible()
    assert page.evaluate("location.hash") == "#reports/new"
    go = m.locator("[data-rpt-go]")
    expect(go).to_be_disabled()                               # rien de coché
    api["check"] = "down"
    m.locator("[data-rpt-cl='harv-fake']").check()
    expect(m.locator("[data-rpt-check='harv-fake'] .badge.fail")).to_have_text("unreachable", timeout=5000)
    expect(go).to_be_disabled()                               # aucun cluster joignable
    api["check"] = "partial"
    m.locator("[data-rpt-cl='harv-fake']").uncheck()
    m.locator("[data-rpt-all]").check()
    expect(m.locator("[data-rpt-check='harv-fake'] .badge.warn")).to_have_text("partial rights", timeout=5000)
    expect(m.locator("[data-rpt-warn]")).to_be_visible()
    expect(m.locator(".rpt-ne summary")).to_have_text("2 rules will not be evaluable")
    expect(go).to_be_enabled()                                # un échec partiel est un résultat
    m.locator("[data-rpt-guest]").uncheck()
    m.locator("[data-rpt-label]").fill("monthly")
    go.click()
    expect(m.locator("[data-rpt-open]")).to_be_visible(timeout=5000)
    assert api["posted"] == [{"clusters": ["harv-fake"], "guest": False, "label": "monthly"}]
    m.locator("[data-rpt-open]").click()
    page.wait_for_function(f"() => location.hash === '#reports/{RID}'")
    expect(page.locator(".rpt-modal")).to_have_count(0)


def test_report_view(api):
    page = api["page"]
    page.evaluate(f"location.hash = '#reports/{RID}'")
    view = page.locator("#reports-host .rpt-view")
    expect(view).to_be_visible(timeout=10000)
    expect(view.locator(".rpt-summary tbody tr")).to_have_count(3)          # deux clusters et le total
    expect(view.locator(".rpt-total")).to_contain_text("12")
    err = view.locator(".rpt-errors [data-code='cluster_unreachable']")
    expect(err).to_be_visible()                                            # jamais replié
    expect(err).to_contain_text("The API server did not answer")
    frame = page.locator("#reports-host iframe.rpt-frame")
    expect(frame).to_have_attribute("sandbox", SANDBOX)
    expect(frame).to_have_attribute("referrerpolicy", "no-referrer")
    expect(frame).to_have_attribute("src", f"/api/reports/{RID}/view")
    for f in ("report.html", "report.json", "vms.csv", "findings.csv"):
        expect(view.locator(f"[data-rpt-dl='{f}']")).to_have_attribute("href", f"/api/reports/{RID}/download/{f}")
    assert page.evaluate("window.__xss") is None
    # relancer : la fenêtre s'ouvre avec les mêmes clusters cochés (ceux encore visibles)
    view.locator("[data-rpt-rerun]").click()
    expect(page.locator(".rpt-modal [data-rpt-cl='harv-fake']")).to_be_checked()


def test_delete_only_for_admin(api):
    page = api["page"]
    api["admin"] = False
    page.evaluate(f"location.hash = '#reports/{RID2}'")
    expect(page.locator("#reports-host .rpt-view")).to_be_visible(timeout=10000)
    expect(page.locator("[data-rpt-delete]")).to_have_count(0)
    api["admin"] = True
    page.evaluate(f"location.hash = '#reports/{RID}'")
    btn = page.locator("[data-rpt-delete]")
    expect(btn).to_be_visible(timeout=10000)
    btn.click()
    m = page.locator(".rpt-modal")
    expect(m).to_contain_text("harv-fake")
    m.locator("[data-rpt-delete-go]").click()
    page.wait_for_function("() => location.hash === '#reports'")
    assert api["deleted"] == [RID]


def test_unknown_report(api):
    page = api["page"]
    page.evaluate("location.hash = '#reports/ar-ffffffffffff'")
    expect(page.locator("#reports-host")).to_contain_text("This report does not exist or is not yours.", timeout=10000)
