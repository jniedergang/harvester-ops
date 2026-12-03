"""2.11.2 (point 363) : l'Activité liste les journaux par date de
modification, pas par nom.

Trié par nom (ordre inverse), `update-*` et `secrets-agent-*` passaient
devant les journaux datés `AAAAMMJJ-HHMMSS-<cluster>-<action>.log` : sur
hops-upd (02/12/2026), 111 + 87 fichiers des agents ne laissaient qu'une
place sous la limite de 200, et le journal d'un arrêt lancé sur l'hôte
n'apparaissait plus.

Mutation rapportée (rapport 2.11.2) : tri remis par nom -> test_host_logs_
not_crowded_out et test_order_and_limit échouent.
"""

import importlib
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "web"))
wapp = importlib.import_module("app")


@pytest.fixture()
def logs(tmp_path, monkeypatch):
    d = tmp_path / "logs"
    d.mkdir()
    monkeypatch.setattr(wapp, "LOG_DIR", d)
    monkeypatch.setattr(wapp, "ACTIONS_DB", tmp_path / "actions.db")
    wapp._actions_init_db()
    monkeypatch.setattr(wapp, "current_role", lambda: "admin")
    monkeypatch.setattr(wapp, "current_user", lambda: "admin")
    wapp.app.config["TESTING"] = True
    with wapp.ACTIONS_LOCK:
        before = dict(wapp.ACTIONS)
        wapp.ACTIONS.clear()
    yield d
    with wapp.ACTIONS_LOCK:
        wapp.ACTIONS.clear()
        wapp.ACTIONS.update(before)


def touch(d, name, age_s):
    p = d / name
    p.write_text("x\n")
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def fill_agents(d, n_update=111, n_agent=87):
    for i in range(n_update):
        touch(d, f"update-{i:04d}.log", 3600 + i)
    for i in range(n_agent):
        touch(d, f"secrets-agent-{i:04d}.log", 7200 + i)


@pytest.mark.parametrize("label,n_update,n_agent", [
    ("hops-upd (111 + 87)", 111, 87),
    ("far over the limit", 300, 300),
])
def test_host_logs_not_crowded_out(logs, label, n_update, n_agent):
    fill_agents(logs, n_update, n_agent)
    touch(logs, "20261202-013206-harv1-shutdown.log", 60)
    touch(logs, "20261202-013510-harv1-startup.log", 30)
    r = wapp.app.test_client().get("/api/activity")
    assert r.status_code == 200
    names = [f["filename"] for f in r.get_json()["log_files"]]
    assert names[:2] == ["20261202-013510-harv1-startup.log", "20261202-013206-harv1-shutdown.log"], label
    facets = wapp._activity_facets()
    assert "harv1" in facets["clusters"] and "shutdown" in facets["actions"]


def test_order_and_limit(logs):
    touch(logs, "zzz-oldest.log", 5000)
    touch(logs, "aaa-newest.log", 1)
    touch(logs, "mmm-middle.log", 100)
    got = [p.name for p, _ in wapp._recent_log_files()]
    assert got == ["aaa-newest.log", "mmm-middle.log", "zzz-oldest.log"]
    for i in range(250):
        touch(logs, f"n-{i:03d}.log", 10 + i)
    got = wapp._recent_log_files()
    assert len(got) == wapp.ACTIVITY_LOG_FILES_MAX == 200
    assert got[0][0].name == "aaa-newest.log" and "zzz-oldest.log" not in [p.name for p, _ in got]
    assert [p.name for p, _ in wapp._recent_log_files(limit=2)] == ["aaa-newest.log", "n-000.log"]


def test_only_regular_log_files(logs, tmp_path):
    touch(logs, "a.log", 10)
    touch(logs, "notes.txt", 1)
    (logs / "dir.log").mkdir()
    secret = tmp_path / "secret"
    secret.write_text("s")
    (logs / "link.log").symlink_to(secret)
    assert [p.name for p, _ in wapp._recent_log_files()] == ["a.log"]


def test_missing_directory(logs, monkeypatch, tmp_path):
    monkeypatch.setattr(wapp, "LOG_DIR", tmp_path / "absent")
    assert wapp._recent_log_files() == []


# ---------------------------------------------------------------------------
# Revue 2.11.2 M-9 : journaux cachés écartés avant la limite
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("role,sees_agent", [("viewer", False), ("operator", False), ("admin", True)])
def test_hidden_logs_do_not_take_the_places(logs, monkeypatch, role, sees_agent):
    """250 journaux de l'agent des secrets, plus récents que le journal d'un
    arrêt : un lecteur, qui ne les voit pas, voit quand même l'arrêt."""
    monkeypatch.setattr(wapp, "current_role", lambda: role)
    for i in range(250):
        touch(logs, f"secrets-agent-{i:04d}.log", 10 + i)
    touch(logs, "20261202-013206-harv1-shutdown.log", 5000)
    r = wapp.app.test_client().get("/api/activity?fresh=1")
    assert r.status_code == 200
    names = [f["filename"] for f in r.get_json()["log_files"]]
    assert any(n.startswith("secrets-agent-") for n in names) is sees_agent, role
    if not sees_agent:
        assert names == ["20261202-013206-harv1-shutdown.log"], role
    assert len(wapp._recent_log_files(role=role)) == (200 if sees_agent else 1)
