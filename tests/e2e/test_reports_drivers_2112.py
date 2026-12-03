"""2.11.2 (point 369) : case « Relever les pilotes invités » de la fenêtre
d'audit (API simulée, fixture de test_reports_2110).

Mutations rapportées (rapport 2.11.2) : case cochée par défaut ->
test_drivers_option_for_admin échoue ; case montrée à un lecteur ->
test_drivers_option_hidden_for_reader échoue.
"""

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from test_reports_2110 import META, RID, api, fulfill  # noqa: E402,F401


def test_drivers_option_for_admin(api):
    page = api["page"]
    checks = []

    def check(route, req):
        body = json.loads(req.post_data or "{}")
        checks.append(body)
        exec_ = {"state": "partial", "namespaces": 3, "missing": ["lab"]} if body.get("guest_drivers") else None
        row = {"reachable": True, "can_list": {"VirtualMachine": True}, "warnings": [],
               "not_evaluable": ["MET-CPU-THROTTLE"]}
        if exec_:
            row["exec"] = exec_
        return fulfill(route, {"mode": "console", "clusters": [dict(row, cluster=c) for c in body["clusters"]]})
    page.route("**/api/reports/check", check)
    page.locator("[data-rpt-new]").click()
    m = page.locator(".rpt-modal")
    box = m.locator("[data-rpt-drivers]")
    expect(box).to_be_visible()
    expect(box).not_to_be_checked()                                   # décochée par défaut
    tip = m.locator("label:has([data-rpt-drivers])")
    assert "pods/exec" in (tip.get_attribute("data-tip") or "")
    m.locator("[data-rpt-cl='harv-fake']").check()
    expect(m.locator("[data-rpt-check='harv-fake'] .badge.ok")).to_be_visible(timeout=5000)
    assert "guest_drivers" not in checks[-1]
    box.check()
    badge = m.locator("[data-rpt-check='harv-fake'] .badge.warn")
    expect(badge).to_have_text("exec in 2 of 3 namespaces", timeout=5000)
    assert checks[-1]["guest_drivers"] is True
    m.locator("[data-rpt-go]").click()
    expect(m.locator("[data-rpt-progress]")).to_be_visible(timeout=5000)
    assert api["posted"][-1] == {"clusters": ["harv-fake"], "guest": True, "guest_drivers": True}


def test_drivers_option_hidden_for_reader(api):
    page = api["page"]
    api["admin"] = False
    page.evaluate("location.hash = '#reports'")
    page.evaluate("Reports.stop(); Reports.start(document.getElementById('reports-host'), {})")
    page.wait_for_timeout(300)
    page.locator("[data-rpt-new]").click()
    m = page.locator(".rpt-modal")
    expect(m.locator("[data-rpt-guest]")).to_be_visible()
    expect(m.locator("[data-rpt-drivers]")).to_have_count(0)


def test_drivers_csv_download_only_when_stored(api):
    page = api["page"]
    page.route(f"**/api/reports/{RID}", lambda route, req: fulfill(
        route, dict(META, can_delete=True, files=["drivers.csv", "findings.csv", "report.html", "report.json",
                                                  "vms.csv"])))
    page.evaluate(f"location.hash = '#reports/{RID}'")
    dl = page.locator("[data-rpt-dl='drivers.csv']")
    expect(dl).to_have_attribute("href", f"/api/reports/{RID}/download/drivers.csv", timeout=10000)
    expect(dl).to_have_text("Drivers (CSV)")
    page.unroute(f"**/api/reports/{RID}")
    page.evaluate("location.hash = '#reports'")
    page.evaluate(f"location.hash = '#reports/{RID}'")
    expect(page.locator("[data-rpt-dl='vms.csv']")).to_be_visible(timeout=10000)
    expect(page.locator("[data-rpt-dl='drivers.csv']")).to_have_count(0)
