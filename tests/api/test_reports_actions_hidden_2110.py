"""Revue 2.11.0 I-2 : l'audit d'une autre personne (`report-run:*`) n'existe
pas pour un lecteur ou un opérateur, ni dans la liste des actions, ni dans
le détail, ni dans le flux, ni dans l'Activité (facettes comprises), en
mémoire comme en base. Son auteur et l'administrateur le voient.

M-5 : l'auteur d'un audit lancé par une session Rancher porte l'identité du
serveur Rancher (deux Rancher, même nom d'utilisateur : deux personnes).

Mutations rapportées (revue 2.11.0) : « auteur ignoré » (_action_hidden sans
la règle report-run) -> test_other_audit_hidden échoue ; « serveur Rancher
absent de l'auteur » -> test_sso_author_carries_the_rancher_server échoue.
"""
import base64
import json
import sys
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "web"))

CLUSTERS_OF_ALICE = "h1-secret-scope"


@pytest.fixture
def world(tmp_path, monkeypatch):
    import app as wapp
    htpasswd = tmp_path / "htpasswd"
    htpasswd.write_text("")
    roles = tmp_path / "roles.yaml"
    roles.write_text("default_role: viewer\nusers:\n  patronne: admin\n  operatrice: operator\n"
                     "  alice: viewer\n  bob: viewer\n")
    monkeypatch.setattr(wapp, "auth_configured", lambda: True)
    monkeypatch.setattr(wapp, "HTPASSWD_PATH", htpasswd)
    monkeypatch.setattr(wapp, "ROLES_PATH", roles)
    monkeypatch.setattr(wapp, "_roles_cache", {"mtime": None, "data": None})
    monkeypatch.setattr(wapp, "check_auth", lambda u, p: True)
    monkeypatch.setattr(wapp, "_RATELIMIT_DISABLED", True, raising=False)
    monkeypatch.setattr(wapp, "ACTIONS", {})
    monkeypatch.setattr(wapp, "ACTIONS_DB", tmp_path / "actions.db")
    wapp._actions_init_db()
    runs = {}
    for label, author in (("report-run:ar-0123456789ab", "alice"), ("report-run:ar-ba9876543210", "bob"),
                          ("vm-start:demo", None)):
        r = wapp.ActionRun(wapp.uuid.uuid4().hex[:12], label, CLUSTERS_OF_ALICE if author == "alice" else "", [])
        r.result = {"author": author, "report_id": label.split(":")[1]} if author else {}
        r.emit({"type": "step", "step_id": "audit:h1", "status": "done", "message": "2 VMs", "ts": time.time()})
        r.status, r.exit_code = "done", 0
        wapp.ACTIONS[r.id] = r
        r.close()
        runs[label] = r
    return wapp, runs


def get(wapp, user, path):
    token = base64.b64encode(f"{user}:x".encode()).decode()
    with wapp.app.test_client() as c:
        r = c.get(path + ("&" if "?" in path else "?") + "fresh=1", headers={"Authorization": f"Basic {token}"})
        return r.status_code, r.get_data(as_text=True)


ALICE = "report-run:ar-0123456789ab"
BOB = "report-run:ar-ba9876543210"


@pytest.mark.parametrize("user", ["bob", "operatrice"])
@pytest.mark.parametrize("restart", [False, True])
def test_other_audit_hidden(world, user, restart):
    wapp, runs = world
    if restart:
        wapp.ACTIONS.clear()                    # rangées en base seulement
    rid = runs[ALICE].id
    st, body = get(wapp, user, "/api/actions")
    assert st == 200 and rid not in body and "ar-0123456789ab" not in body
    if not restart:
        assert runs["vm-start:demo"].id in body
    st, body = get(wapp, user, "/api/activity")
    assert st == 200 and "ar-0123456789ab" not in body and CLUSTERS_OF_ALICE not in body
    assert runs["vm-start:demo"].id in body
    assert get(wapp, user, f"/api/action/{rid}")[0] == 404
    assert get(wapp, user, f"/api/stream/{rid}")[0] == 404


@pytest.mark.parametrize("restart", [False, True])
def test_author_and_admin_see_the_audit(world, restart):
    wapp, runs = world
    if restart:
        wapp.ACTIONS.clear()
    rid = runs[ALICE].id
    for user in ("alice", "patronne"):
        st, body = get(wapp, user, f"/api/action/{rid}")
        assert st == 200 and json.loads(body)["action"] == ALICE, user
        assert get(wapp, user, f"/api/stream/{rid}")[0] == 200
        st, body = get(wapp, user, "/api/activity")
        assert "ar-0123456789ab" in body, user
    st, body = get(wapp, "alice", "/api/activity")
    assert "ar-ba9876543210" not in body                       # celui de bob, non
    st, body = get(wapp, "patronne", "/api/actions")
    assert (rid in body) is (not restart) and ("ar-ba9876543210" in body) is (not restart)


def test_alice_lists_her_audit_only(world):
    wapp, runs = world
    st, body = get(wapp, "alice", "/api/actions")
    assert runs[ALICE].id in body and runs[BOB].id not in body


def test_sso_author_carries_the_rancher_server(monkeypatch):
    import app as wapp
    sess = types.SimpleNamespace(login="ana@rancher", ident={"username": "ana", "id": "u-1"},
                                 server_id="rancher-a")
    monkeypatch.setattr(wapp, "_sso_session", lambda: sess)
    a = wapp._reports_author()
    sess.server_id = "rancher-b"
    b = wapp._reports_author()
    assert a != b and "ana" in a and "rancher-a" in a and "rancher-b" in b
    monkeypatch.setattr(wapp, "_sso_session", lambda: None)
    monkeypatch.setattr(wapp, "current_user", lambda: "alice")
    assert wapp._reports_author() == "alice"
