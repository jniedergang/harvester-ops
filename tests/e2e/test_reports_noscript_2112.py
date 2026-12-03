"""2.11.2 (point 362) : le HTML à onglets de harvester-reports 0.7.0 reste
complet et lisible dans le cadre isolé de la console, scripts bloqués.

La roue épinglée (web/vendor, `make vendor-reports`) rend un rapport de
quatre clusters (fixtures alpha, beta, v020 et un cluster injoignable). Il
est servi avec l'en-tête CSP réel de la console (REPORT_CSP, aucun
script-src) dans un cadre à l'attribut sandbox exact de reports.js (sans
allow-scripts), sous Chromium et Firefox. Sans script, les onglets ne sont
pas construits : chaque section doit être affichée, avec son titre, et la
table des matières (liens d'ancre) doit mener à chacune.

Mutation rapportée (rapport 2.11.2) : `allow-scripts` ajouté au cadre -> les
onglets se construisent, les sections cachées échouent le test.
"""

import json
import re
import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bin" / "lib"))
import audit_reports as ar  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "reports"
JS = (ROOT / "web" / "static" / "js" / "reports.js").read_text()
SANDBOX = re.search(r"const SANDBOX = '([^']+)'", JS).group(1)
APP = (ROOT / "web" / "app.py").read_text()
CSP = "".join(re.findall(r'"([^"]*)"', APP[APP.index("REPORT_CSP = ("):APP.index("REPORT_TYPES =")]))
BASE = "http://hops-report.test"


@pytest.fixture(scope="module")
def report_html():
    for m in [m for m in sys.modules if m == "harvester_reports" or m.startswith("harvester_reports.")]:
        sys.modules.pop(m)
    lib = ar._lib()
    if lib is None or "fake_harvester_reports" in (getattr(lib, "__file__", "") or ""):
        pytest.skip("pinned harvester-reports wheel not in web/vendor (make vendor-reports)")
    assert lib.__version__ == ar.HARVESTER_REPORTS_VERSION
    docs = [json.loads((FIX / f"{n}.to_dict.json").read_text()) for n in ("alpha", "beta", "v020")]
    clusters = [d["clusters"][0] for d in docs] + [ar.failed_cluster("gamma", "cluster_unreachable",
                                                                     "no answer in 2 s")]
    html = ar.render(ar.combine(clusters))["report.html"]
    panels = re.findall(r"<section class='panel' id='(p-[a-z]+)'", html)
    assert len(panels) >= 5, panels
    return html, panels


@pytest.fixture(scope="module", params=["chromium", "firefox"])
def browser(request):
    with sync_playwright() as p:
        try:
            b = getattr(p, request.param).launch(headless=True)
        except Exception as e:                     # noqa: BLE001 : navigateur non installé
            pytest.skip(f"{request.param} not available: {type(e).__name__}")
        yield b
        b.close()


def serve(page, html, sandbox):
    outer = (f"<!DOCTYPE html><html><body><iframe id='f' sandbox='{sandbox}' referrerpolicy='no-referrer' "
             f"src='/report.html' style='width:1200px;height:800px'></iframe></body></html>")

    def handler(route, req):
        if req.url.endswith("/report.html"):
            route.fulfill(status=200, body=html, headers={"Content-Type": "text/html; charset=utf-8",
                                                          "Content-Security-Policy": CSP})
        else:
            route.fulfill(status=200, body=outer, headers={"Content-Type": "text/html; charset=utf-8"})
    page.route(f"{BASE}/**", handler)
    page.goto(f"{BASE}/outer.html")
    page.wait_for_function("document.getElementById('f').contentDocument === null || true")
    frame = page.frame_locator("#f")
    frame.locator("h1").first.wait_for(timeout=10000)
    return frame


def test_every_section_visible_without_scripts(browser, report_html):
    html, panels = report_html
    assert "allow-scripts" not in SANDBOX and "script-src" not in CSP and "default-src 'none'" in CSP
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    try:
        frame = serve(page, html, SANDBOX)
        # aucun script n'a tourné : ni classe `js`, ni barre d'onglets
        assert frame.locator("html.js").count() == 0
        assert frame.locator("[role=tablist]").count() == 0
        for pid in panels:
            sec = frame.locator(f"section#{pid}")
            assert sec.is_visible(), pid
            assert sec.evaluate("e => !e.hidden && e.getBoundingClientRect().height > 0"), pid
            assert sec.locator("h2").first.is_visible(), pid
        # table des matières : un lien d'ancre par section
        hrefs = frame.locator("nav.toc a").evaluate_all("as => as.map(a => a.getAttribute('href'))")
        assert {f"#{p}" for p in panels} <= set(hrefs)
        # contenu des quatre clusters et erreur du cluster injoignable lisibles
        body = frame.locator("body").inner_text()
        for name in ("alpha", "beta", "legacy020", "gamma"):
            assert name in body
        assert "no answer in 2 s" in body
    finally:
        page.close()


def test_with_scripts_the_tabs_would_hide_sections(browser, report_html):
    """Témoin : le même rapport, scripts permis (jamais dans la console),
    construit ses onglets et cache les autres sections : c'est bien
    l'absence de script qui rend tout visible ci-dessus."""
    html, panels = report_html
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    try:
        page.route(f"{BASE}/**", lambda route, req: route.fulfill(
            status=200, headers={"Content-Type": "text/html; charset=utf-8"},
            body=html if req.url.endswith("/report.html") else
            "<iframe id='f' sandbox='allow-scripts' src='/report.html' style='width:1200px;height:800px'></iframe>"))
        page.goto(f"{BASE}/outer.html")
        frame = page.frame_locator("#f")
        frame.locator("[role=tablist]").wait_for(timeout=10000)
        hidden = [p for p in panels if not frame.locator(f"section#{p}").is_visible()]
        assert hidden, "with scripts, the tabs hide the other sections"
    finally:
        page.close()
