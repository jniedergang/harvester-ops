"""2.11.2 (point 366) : bandeau de l'éditeur de VM pour un fuseau posé sur
Harvester 1.9.x, avec info-bulle ; absent sans fuseau ou sur une autre
version.

Mutation rapportée (rapport 2.11.2) : bandeau montré sans tenir compte de
la version -> le cas v1.10.0 échoue.
"""

import copy
import json

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402

from test_vm_edit_162 import VM, boot  # noqa: E402


@pytest.mark.parametrize("tz,version,shown", [
    ("Romance Standard Time", "v1.9.1", True),
    (None, "v1.9.1", False),
    ("Romance Standard Time", "v1.10.0", False),
])
def test_clock_tz_banner(context, flask_server, tz, version, shown):
    page = context.new_page()
    vm = copy.deepcopy(VM)
    if tz:
        vm["spec"]["template"]["spec"]["domain"]["clock"] = {"timezone": tz, "timer": {}}
    page.route("**/api/vm/harv-fake/default/vm1", lambda r, q: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(vm)))
    page.route("**/api/vms/*", lambda r, q: r.fulfill(status=200, content_type="application/json",
                                                      body='{"vms": []}'))
    page.route("**/api/clusters/harv-fake/vm-advisories", lambda r, q: r.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"cluster": "harv-fake", "harvester_version": version,
                         "clock_timezone_ignored": version.startswith("v1.9.")})))
    boot(page, flask_server["base_url"])
    page.evaluate("() => window.VMEdit.open('harv-fake','default','vm1')")
    ed = page.locator(".floating-panel", has=page.locator(".vm-edit-nav")).last
    expect(ed.locator(".vm-edit-section")).to_be_visible(timeout=8000)
    page.wait_for_timeout(400)
    banner = ed.locator("[data-vm-clock-tz]")
    if shown:
        expect(banner).to_be_visible()
        expect(banner).to_contain_text("Romance Standard Time")
        expect(banner).to_contain_text("Harvester v1.9.1 starts VMs in UTC")
        assert "WIN-CLOCK-UTC" in (banner.get_attribute("data-tip") or "")
        ed.locator('[data-section="firmware"]').click()
        expect(ed.locator("[data-vm-clock-tz]")).to_be_visible()      # sur chaque section
    else:
        expect(banner).to_have_count(0)


# revue 2.11.2 M-10 : conseil selon l'OS déclaré, fuseau rendu tel quel
@pytest.mark.parametrize("os_label,tz,advice,never", [
    ("windows", "Romance Standard Time", "RealTimeIsUniversal=1 in the Windows guest", "timedatectl"),
    ("ubuntu", "Europe/Paris", "timedatectl set-timezone", "RealTimeIsUniversal"),
    ("SLEs", "Europe/Paris", "timedatectl set-timezone", "RealTimeIsUniversal"),
    (None, "Europe/Paris", "Windows: RealTimeIsUniversal=1; Linux:", None),
    ("windows", "a$&b$1c$$d", "RealTimeIsUniversal", None),
])
def test_clock_tz_advice_by_os(context, flask_server, os_label, tz, advice, never):
    page = context.new_page()
    vm = copy.deepcopy(VM)
    vm["spec"]["template"]["spec"]["domain"]["clock"] = {"timezone": tz, "timer": {}}
    if os_label:
        vm["metadata"]["labels"]["harvesterhci.io/os"] = os_label
    page.route("**/api/vm/harv-fake/default/vm1", lambda r, q: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(vm)))
    page.route("**/api/vms/*", lambda r, q: r.fulfill(status=200, content_type="application/json",
                                                      body='{"vms": []}'))
    page.route("**/api/clusters/harv-fake/vm-advisories", lambda r, q: r.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"cluster": "harv-fake", "harvester_version": "v1.9.1", "clock_timezone_ignored": True})))
    boot(page, flask_server["base_url"])
    page.evaluate("() => window.VMEdit.open('harv-fake','default','vm1')")
    ed = page.locator(".floating-panel", has=page.locator(".vm-edit-nav")).last
    banner = ed.locator("[data-vm-clock-tz]")
    expect(banner).to_be_visible(timeout=8000)
    text = banner.inner_text()
    assert f"Time zone {tz} is set" in text and advice in text, text
    if never:
        assert never not in text, text
