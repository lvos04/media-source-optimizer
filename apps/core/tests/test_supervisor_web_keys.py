"""De bewaker zet de websleutelmap recht zonder symlinks te volgen (TrueNAS-dataset met overgeërfde ACL)."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any

import pytest

DEPLOY = Path(__file__).resolve().parents[3] / "deploy" / "allinone"


@pytest.fixture()
def bewaker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location("web_supervisor", DEPLOY / "supervisor.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    data = tmp_path / "appdata"
    data.mkdir()
    eigenaar: list[tuple[str, str]] = []
    monkeypatch.setattr(module, "DATA", data)
    monkeypatch.setattr(module, "PGDATA", data / "postgres")
    monkeypatch.setattr(module, "WORK", data / "work")
    monkeypatch.setattr(module, "SOCKET_DIR", tmp_path / "socket")
    monkeypatch.setattr(module, "demote", lambda: None)
    # Doe alsof de bewaker als root start; eigenaarwissels worden alleen vastgelegd.
    monkeypatch.setattr(module.os, "getuid", lambda: 0)
    monkeypatch.setattr(module.os, "chown", lambda p, *_a: eigenaar.append(("chown", str(p))))
    monkeypatch.setattr(module.os, "lchown", lambda p, *_a: eigenaar.append(("lchown", str(p))))
    fd_pad = lambda fd: os.readlink(f"/proc/self/fd/{fd}")  # noqa: E731
    monkeypatch.setattr(module.os, "fchown", lambda fd, *_a: eigenaar.append(("fchown", fd_pad(fd))))
    setattr(module, "eigenaar", eigenaar)  # noqa: B010
    return module


def modus(path: Path) -> int:
    return path.stat().st_mode & 0o7777


def test_web_is_beheerde_map_met_0700_en_sleutel_0600(bewaker: Any) -> None:
    web = bewaker.DATA / "web"
    web.mkdir()
    sleutel = web / "server-actions.key"
    sleutel.write_text("inhoud")
    web.chmod(0o777)  # zoals een overgeërfde ACL of ruime umask het achterlaat
    sleutel.chmod(0o644)
    bewaker.prepare_dirs()
    assert modus(web) == 0o700
    assert modus(sleutel) == 0o600
    assert sleutel.read_text() == "inhoud"
    assert ("lchown", str(sleutel)) in bewaker.eigenaar  # recursieve eigenaarwissel van de beheerde map
    assert ("lchown", str(web)) in bewaker.eigenaar
    assert ("fchown", str(sleutel)) in bewaker.eigenaar


def test_ontbrekende_webmap_wordt_aangemaakt(bewaker: Any) -> None:
    bewaker.prepare_dirs()
    web = bewaker.DATA / "web"
    assert web.is_dir() and modus(web) == 0o700
    assert not (web / "server-actions.key").exists()
    assert ("lchown", str(web)) in bewaker.eigenaar


def test_webmap_als_symlink_wordt_niet_gevolgd(bewaker: Any, tmp_path: Path, capsys: Any) -> None:
    doel = tmp_path / "elders"
    doel.mkdir(mode=0o755)
    (doel / "server-actions.key").write_text("x")
    (doel / "server-actions.key").chmod(0o644)
    (bewaker.DATA / "web").symlink_to(doel)
    bewaker.prepare_dirs()
    assert modus(doel) == 0o755 and modus(doel / "server-actions.key") == 0o644
    assert not any(pad.startswith(str(doel)) for _, pad in bewaker.eigenaar)
    assert "niet beveiligd" in capsys.readouterr().out


def test_sleutel_als_symlink_wordt_niet_gevolgd(bewaker: Any, tmp_path: Path, capsys: Any) -> None:
    doel = tmp_path / "geheim"
    doel.write_text("x")
    doel.chmod(0o644)
    web = bewaker.DATA / "web"
    web.mkdir(mode=0o755)
    (web / "server-actions.key").symlink_to(doel)
    bewaker.prepare_dirs()
    assert modus(web) == 0o700
    assert modus(doel) == 0o644
    assert ("fchown", str(doel)) not in bewaker.eigenaar
    assert "niet rechtgezet" in capsys.readouterr().out
