"""2.11.0 tâche 3 : rangement des rapports (`reports_store`).

Mutations rapportées (rapport 2.11.0, tâche 3) : « rétention globale au lieu
de par portée » -> test_retention_per_scope échoue ; « visibilité ouverte à
tous » -> test_visibility échoue ; « écriture non atomique » (fichiers écrits
directement dans ar-<id>/) -> test_reader_sees_all_or_nothing échoue.
"""

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bin" / "lib"))
import reports_store as rs  # noqa: E402

FILES = {"report.html": "<html></html>", "report.json": "{}", "vms.csv": "cluster\n", "findings.csv": "cluster\n"}


def meta(author="alice", clusters=("h1",), created="2026-11-30T10:00:00Z"):
    scope, sid = rs.scope_of(clusters)
    return {"created_at": created, "author": author, "role": "viewer", "mode": "delegated",
            "clusters": list(clusters), "scope": scope, "scope_id": sid}


_SEQ = [0]


def save(state, n=1, **kw):
    ids = []
    for _ in range(n):
        rid = rs.new_id()
        _SEQ[0] += 1
        m = meta(created=f"2026-11-30T{10 + _SEQ[0] // 60:02d}:{_SEQ[0] % 60:02d}:00Z", **kw)
        rs.save(state, rid, FILES, m)
        ids.append(rid)
    return ids


def test_id_and_scope():
    assert rs.ID_RE.match(rs.new_id())
    assert rs.scope_of(["b", "a", "a"]) == rs.scope_of(["a", "b"])
    assert rs.scope_of(["a", "b"])[0] == "a,b" and len(rs.scope_of(["a"])[1]) == 12


def test_save_layout_and_modes(tmp_path):
    rid, = save(tmp_path)
    d = tmp_path / "reports" / rid
    assert stat.S_IMODE((tmp_path / "reports").stat().st_mode) == 0o700
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert sorted(p.name for p in d.iterdir()) == sorted([*FILES, "meta.json"])
    for p in d.iterdir():
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
    m = json.loads((d / "meta.json").read_text())
    assert m["id"] == rid and m["files"] == sorted(FILES) and m["size"] == sum(len(v) for v in FILES.values())


@pytest.mark.parametrize("label,rid,files,err", [
    ("bad id", "ar-XYZ", FILES, ValueError),
    ("unexpected file", None, dict(FILES, **{"../x": "y"}), ValueError),
    ("cli html of a cluster accepted", None, dict(FILES, **{"report-h1.html": "x"}), None),
])
def test_save_refusals(tmp_path, label, rid, files, err):
    rid = rid or rs.new_id()
    if err:
        with pytest.raises(err):
            rs.save(tmp_path, rid, files, meta())
    else:
        rs.save(tmp_path, rid, files, meta())


def test_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "MAX_BYTES", 100)
    with pytest.raises(rs.ReportTooLarge):
        rs.save(tmp_path, rs.new_id(), dict(FILES, **{"report.html": "x" * 200}), meta())
    assert not list((tmp_path / "reports").glob("ar-*")) if (tmp_path / "reports").exists() else True


def test_reader_sees_all_or_nothing(tmp_path, monkeypatch):
    """Pendant l'écriture, le rapport n'existe pas pour un lecteur."""
    seen = []
    real = rs.kvm_decl.write_private

    def spy(path, data):
        seen.append(rs.get(tmp_path, rid, "alice", False))
        return real(path, data)
    monkeypatch.setattr(rs.kvm_decl, "write_private", spy)
    rid = rs.new_id()
    rs.save(tmp_path, rid, FILES, meta())
    assert seen and all(x is None for x in seen)
    assert rs.get(tmp_path, rid, "alice", False)["id"] == rid


def test_retention_per_scope(tmp_path):
    a = save(tmp_path, 21, clusters=("h1",))
    b = save(tmp_path, 2, clusters=("h1", "h2"))
    removed = rs.apply_retention(tmp_path, dict(rs.DEFAULTS))
    assert removed == [a[0]]                         # le plus ancien de la portée h1
    left = {m["id"] for m in rs.list_reports(tmp_path, None, True)}
    assert a[0] not in left and set(a[1:]) <= left and set(b) <= left


def test_retention_global_cap(tmp_path):
    conf = dict(rs.DEFAULTS, max_reports=3)
    save(tmp_path, 2, clusters=("h1",))
    newest = save(tmp_path, 2, clusters=("h2",))
    assert len(rs.apply_retention(tmp_path, conf)) == 1
    assert {m["id"] for m in rs.list_reports(tmp_path, None, True)} >= set(newest)


def test_old_part_removed_recent_kept(tmp_path):
    d = tmp_path / "reports"
    d.mkdir(mode=0o700)
    old, new = d / ".ar-000000000000.part", d / ".ar-111111111111.part"
    old.mkdir()
    new.mkdir()
    past = time.time() - 2 * rs.PART_MAX_AGE_S
    os.utime(old, (past, past))
    save(tmp_path)
    assert not old.exists() and new.exists()


@pytest.mark.parametrize("viewer,admin,visible", [
    ("alice", False, True), ("bob", False, False), ("bob", True, True), ("", False, False), (None, False, False),
])
def test_visibility(tmp_path, viewer, admin, visible):
    rid, = save(tmp_path, author="alice")
    assert (rs.get(tmp_path, rid, viewer, admin) is not None) is visible
    assert (len(rs.list_reports(tmp_path, viewer, admin)) == 1) is visible
    assert (rs.path(tmp_path, rid, "report.html", viewer, admin) is not None) is visible


@pytest.mark.parametrize("name,ok", [
    ("report.html", True), ("vms.csv", True), ("meta.json", False), ("../meta.json", False),
    ("report-h1.html", False), ("", False),
])
def test_closed_file_list(tmp_path, name, ok):
    rid, = save(tmp_path)
    assert (rs.path(tmp_path, rid, name, "alice", False) is not None) is ok


def test_symlink_refused(tmp_path):
    rid, = save(tmp_path)
    target = tmp_path / "secret"
    target.write_text("token")
    p = tmp_path / "reports" / rid / "vms.csv"
    p.unlink()
    p.symlink_to(target)
    assert rs.path(tmp_path, rid, "vms.csv", "alice", False) is None
    assert rs.read_bytes(tmp_path, rid, "vms.csv", "alice", False) is None
    # répertoire de rapport remplacé par un lien : invisible
    link = tmp_path / "reports" / "ar-aaaaaaaaaaaa"
    link.symlink_to(tmp_path / "reports" / rid)
    assert rs.get(tmp_path, "ar-aaaaaaaaaaaa", "alice", True) is None


def test_scope_filter_and_order(tmp_path):
    a = save(tmp_path, 2, clusters=("h1",))
    save(tmp_path, 1, clusters=("h2",))
    sid = rs.scope_of(["h1"])[1]
    assert [m["id"] for m in rs.list_reports(tmp_path, None, True, sid)] == [a[1], a[0]]


def test_delete(tmp_path):
    rid, = save(tmp_path)
    assert rs.delete(tmp_path, rid) is True
    assert rs.delete(tmp_path, rid) is False
    assert rs.delete(tmp_path, "../x") is False


@pytest.mark.parametrize("raw,want", [
    (None, rs.DEFAULTS),
    ({"retention_per_scope": 5, "guest_default": False}, dict(rs.DEFAULTS, retention_per_scope=5, guest_default=False)),
    ({"retention_per_scope": 0}, rs.DEFAULTS),
    ({"max_reports": 5000}, rs.DEFAULTS),
    ({"max_running": True}, rs.DEFAULTS),
    ({"run_timeout_min": "30"}, rs.DEFAULTS),
    ({"guest_default": "yes"}, rs.DEFAULTS),
    ({"unknown": 1}, rs.DEFAULTS),
    ("not json", rs.DEFAULTS),
])
def test_settings(tmp_path, raw, want):
    if raw is not None:
        (tmp_path / rs.SETTINGS).write_text(raw if isinstance(raw, str) else json.dumps(raw))
    assert rs.settings(tmp_path) == want


def test_meta_never_holds_known_strings(tmp_path):
    rid = rs.new_id()
    rs.save(tmp_path, rid, FILES, dict(meta(), identities={"h1": "alice@cluster"}))
    blob = (tmp_path / "reports" / rid / "meta.json").read_text()
    for s in ("/kubeconfig", "token", "BEGIN"):
        assert s not in blob
