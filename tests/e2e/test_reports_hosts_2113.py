"""2.11.3 (point 372) : harvester-reports 0.8.0 dans la console.

- le HTML de la 0.8.0, avec sa section Hôtes, reste complet et lisible dans
  le cadre isolé de la console, scripts bloqués (CSP réelle, sandbox exact
  de reports.js), sous Chromium et Firefox : rapport de la roue épinglée sur
  la fixture `hostlab` (rapport synthétique de quatre hôtes produit par la
  0.8.0) plus alpha (rangée avant la 0.8.0, sans hôtes) ;
- le bouton « Hôtes (CSV) » n'apparaît que si le rapport porte hosts.csv.

Mutations rapportées (rapport 2.11.3) : `allow-scripts` ajouté au cadre ->
test_hosts_section_visible_without_scripts échoue (onglets construits,
sections cachées) ; hosts.csv retiré de OPTIONAL_FILES ->
test_hosts_csv_download_only_when_stored échoue.
"""

import json
import re
import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from test_reports_2110 import META, RID, api, fulfill  # noqa: E402,F401
from test_reports_noscript_2112 import CSP, FIX, SANDBOX, ar, browser, serve  # noqa: E402,F401


@pytest.fixture(scope="module")
def hosts_html():
    for m in [m for m in sys.modules if m == "harvester_reports" or m.startswith("harvester_reports.")]:
        sys.modules.pop(m)
    lib = ar._lib()
    if lib is None or "fake_harvester_reports" in (getattr(lib, "__file__", "") or ""):
        pytest.skip("pinned harvester-reports wheel not in web/vendor (make vendor-reports)")
    assert lib.__version__ == ar.HARVESTER_REPORTS_VERSION == "0.8.0"
    docs = [json.loads((FIX / f"{n}.to_dict.json").read_text()) for n in ("hostlab", "alpha")]
    html = ar.render(ar.combine([d["clusters"][0] for d in docs]))["report.html"]
    panels = re.findall(r"<section class='panel' id='(p-[a-z]+)'", html)
    assert "p-hosts" in panels, panels
    return html, panels


def test_hosts_section_visible_without_scripts(browser, hosts_html):
    html, panels = hosts_html
    assert "allow-scripts" not in SANDBOX and "script-src" not in CSP
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    try:
        frame = serve(page, html, SANDBOX)
        assert frame.locator("html.js").count() == 0 and frame.locator("[role=tablist]").count() == 0
        for pid in panels:
            sec = frame.locator(f"section#{pid}")
            assert sec.is_visible() and sec.evaluate("e => e.getBoundingClientRect().height > 0"), pid
        hosts = frame.locator("section#p-hosts")
        assert hosts.locator("h2").first.is_visible()
        rows = hosts.locator("tr[data-host]")
        assert rows.count() == 4
        text = hosts.inner_text()
        for node in ("node-a", "node-b", "node-c", "node-d"):
            assert node in text
        assert frame.locator("nav.toc a[href='#p-hosts']").count() == 1
        # le cluster rangé avant la 0.8.0 se lit aussi
        assert "alpha" in frame.locator("body").inner_text()
    finally:
        page.close()


def test_hosts_csv_download_only_when_stored(api):
    page = api["page"]
    page.route(f"**/api/reports/{RID}", lambda route, req: fulfill(
        route, dict(META, can_delete=True, files=["findings.csv", "hosts.csv", "report.html", "report.json",
                                                  "vms.csv"])))
    page.evaluate(f"location.hash = '#reports/{RID}'")
    dl = page.locator("[data-rpt-dl='hosts.csv']")
    expect(dl).to_have_attribute("href", f"/api/reports/{RID}/download/hosts.csv", timeout=10000)
    expect(dl).to_have_text("Hosts (CSV)")
    assert "one line per host" in (dl.get_attribute("data-tip") or dl.get_attribute("title") or "")
    page.unroute(f"**/api/reports/{RID}")
    page.evaluate("location.hash = '#reports'")
    page.evaluate(f"location.hash = '#reports/{RID}'")
    expect(page.locator("[data-rpt-dl='vms.csv']")).to_be_visible(timeout=10000)
    expect(page.locator("[data-rpt-dl='hosts.csv']")).to_have_count(0)
