"""2.11.1 (revue M2) : le marqueur Longhorn suit son cluster.

Supprimé, le cluster emporte son marqueur (un cluster recréé sous ce nom
hériterait sinon d'un rétablissement en attente) ; renommé, le marqueur
passe sous le nouveau nom, même valeur et même instant.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bin" / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import longhorn_maint as lm  # noqa: E402
from test_portable_state_178 import NODE, _create, env  # noqa: E402,F401


def test_deleting_a_cluster_removes_its_marker(env):
    c = env["client"]
    assert _create(c, "lab1").status_code == 201
    lm.write(env["state"], "lab1", "3")
    lm.write(env["state"], "other", "4")
    assert c.delete("/api/clusters/lab1").status_code == 200
    assert lm.read(env["state"], "lab1") is None
    assert lm.read(env["state"], "other")["previous_value"] == "4"     # les autres restent


def test_renaming_a_cluster_moves_its_marker(env):
    c = env["client"]
    assert _create(c, "lab1").status_code == 201
    before = lm.write(env["state"], "lab1", "3", now=1_800_000_000)
    r = c.put("/api/clusters/lab1", json={"name": "lab2", "description": "e", "nodes": [NODE]})
    assert r.status_code == 200, r.get_json()
    assert lm.read(env["state"], "lab1") is None
    m = lm.read(env["state"], "lab2")
    assert m["previous_value"] == "3" and m["set_at"] == before["set_at"] and m["cluster"] == "lab2"


def test_renaming_a_cluster_without_marker_writes_none(env):
    c = env["client"]
    assert _create(c, "lab1").status_code == 201
    assert c.put("/api/clusters/lab1", json={"name": "lab2", "description": "e", "nodes": [NODE]}).status_code == 200
    assert lm.read(env["state"], "lab2") is None


def test_editing_without_rename_keeps_the_marker(env):
    c = env["client"]
    assert _create(c, "lab1").status_code == 201
    lm.write(env["state"], "lab1", "3")
    assert c.put("/api/clusters/lab1", json={"name": "lab1", "description": "e", "nodes": [NODE]}).status_code == 200
    assert lm.read(env["state"], "lab1")["previous_value"] == "3"


def test_move_keeps_a_wanted_zero_and_the_origin(tmp_path):
    lm.write(tmp_path, "a", None, set_maintenance=False, origin="startup", now=1_800_000_000)
    lm.move(tmp_path, "a", "b")
    m = lm.read(tmp_path, "b")
    assert m["set_maintenance"] is False and m["origin"] == "startup" and lm.read(tmp_path, "a") is None
