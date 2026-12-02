"""2.11.1 : reconstruction des répliques Longhorn laissée coupée par un arrêt.

Vue d'ensemble du cluster : bandeau du constat (texte, info-bulle du
bouton, bouton « Réactiver la reconstruction des répliques » qui lance
l'action suivie), et un 0 posé sans marqueur dit sans action automatique.
Menu des hôtes : pastille d'alerte avec info-bulle, vers la vue d'ensemble.
Les réponses du serveur sont simulées (/api/status, /api/hosts, la route
de l'action).
"""

import json
import re

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402

from nav import goto  # noqa: E402

A = "harv-fake"


def status(finding):
    return {"cluster": A, "summary": {"nodes_ready": 1, "nodes_total": 1, "vms_running": 0, "vms_total": 0},
            "nodes": [], "longhorn": {"volumes_by_state": {}, "concurrent_rebuild_limit": "0",
                                      "rebuild_finding": finding}}


LEFT = {"code": "maintenance-left", "setting": "concurrent-replica-rebuild-per-node-limit", "value": "0",
        "since": "2026-12-01T19:46:00Z", "target": "3", "origin": "shutdown", "busy": False, "auto": True}


def open_overview(context, flask_server, finding, lang="en"):
    context.add_init_script(f"localStorage.setItem('harvester_ops_language','{lang}');"
                            "localStorage.setItem('harvester_ops_nav2_seen','1');")
    page = context.new_page()
    errors, posts = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(f"**/api/status/{A}", lambda r, q: r.fulfill(status=200, content_type="application/json",
                                                           body=json.dumps(status(finding))))

    def restore(route, request):
        posts.append(request.method)
        route.fulfill(status=201, content_type="application/json",
                      body=json.dumps({"id": "lhr000000001", "action": "rebuild-restore", "target": "3"}))
    page.route(f"**/api/clusters/{A}/longhorn-rebuild/restore", restore)
    goto(page, flask_server["base_url"], f"#harvester/{A}")
    return page, errors, posts


def test_overview_shows_the_pending_restore_and_launches_it(context, flask_server):
    page, errors, posts = open_overview(context, flask_server, LEFT)
    box = page.locator("#lh-rebuild-finding")
    expect(box).to_be_visible()
    expect(box).to_contain_text("Longhorn replica rebuild is disabled (0) since")
    expect(box).to_contain_text("maintenance left by a shutdown")
    expect(box).to_contain_text("re-enables it by itself")
    btn = box.locator("#btn-lh-rebuild-restore")
    expect(btn).to_have_text(re.compile("Re-enable replica rebuild"))
    tip = btn.get_attribute("data-tip")
    assert "concurrent-replica-rebuild-per-node-limit" in tip and " 3 " in tip, tip
    btn.click()
    expect(box).to_contain_text("lhr000000001")
    assert posts == ["POST"] and errors == []


def test_a_zero_set_by_someone_else_is_said_without_auto(context, flask_server):
    f = dict(LEFT, code="disabled", since=None, target="5", origin=None, auto=False)
    page, errors, _ = open_overview(context, flask_server, f)
    box = page.locator("#lh-rebuild-finding")
    expect(box).to_contain_text("not by a shutdown of this console")
    expect(box).not_to_contain_text("by itself")
    assert errors == []


def test_busy_cluster_greys_the_button(context, flask_server):
    page, _, _ = open_overview(context, flask_server, dict(LEFT, busy=True))
    btn = page.locator("#btn-lh-rebuild-restore")
    expect(btn).to_be_disabled()
    assert "Unavailable" in btn.get_attribute("data-tip")


def test_no_finding_no_banner(context, flask_server):
    page, _, _ = open_overview(context, flask_server, None)
    page.wait_for_function("() => document.querySelector('#m-rebuild').textContent === '0'")
    expect(page.locator("#lh-rebuild-finding")).to_be_hidden()


def test_french_text(context, flask_server):
    page, _, _ = open_overview(context, flask_server, LEFT, lang="fr")
    expect(page.locator("#lh-rebuild-finding")).to_contain_text("maintenance laissée par un arrêt")
    expect(page.locator("#btn-lh-rebuild-restore")).to_have_text(
        re.compile("Réactiver la reconstruction des répliques"))


def test_host_menu_badge(context, flask_server):
    hosts = [{"kind": "harvester", "name": A, "state": "ok", "error": None, "vm_count": 0, "labels": {},
              "version": "v1.9.1", "favorite": False, "folder": None, "origin": "config",
              "rebuild": {"code": "maintenance-left", "since": "2026-12-01T19:46:00Z"}},
             {"kind": "harvester", "name": "other", "state": "ok", "error": None, "vm_count": 0, "labels": {},
              "version": "v1.9.1", "favorite": False, "folder": None, "origin": "config", "rebuild": None}]
    context.add_init_script("localStorage.setItem('harvester_ops_language','en');"
                            "localStorage.setItem('harvester_ops_sidebar_pinned','1');")
    page = context.new_page()
    page.route("**/api/hosts", lambda r, q: r.fulfill(status=200, content_type="application/json", body=json.dumps(
        {"families": {"harvester": {"ok": 2, "alert": 0, "unknown": 0}, "kvm": {"ok": 0, "alert": 0, "unknown": 0}},
         "hosts": hosts})))
    goto(page, flask_server["base_url"], f"#harvester/{A}")
    badge = page.locator(f'#hnav-families [data-lh-badge="{A}"]')
    expect(badge).to_have_count(1)
    assert "maintenance left by a shutdown" in badge.get_attribute("data-tip")
    assert badge.get_attribute("href") == f"#harvester/{A}"
    expect(page.locator('#hnav-families [data-lh-badge="other"]')).to_have_count(0)
