"""De bewaker zet de websleutelmap recht zonder symlinks te volgen (TrueNAS-dataset met overgeërfde ACL)."""

from __future__ import annotations

import errno
import importlib.util
import os
import stat
import struct
from pathlib import Path
from typing import Any

import pytest

DEPLOY = Path(__file__).resolve().parents[3] / "deploy" / "allinone"
ZFS = "system.nfs4_acl_xdr"
MODIFY, VOLLEDIG = 0x001301BF, 0x001F01FF


def acl(*regels: tuple[int, int, int, int]) -> bytes:
    """Regels als (vlaggen, speciaal, masker, wie); alle ALLOW, big-endian zoals ZFS ``nfsacl41i``."""
    return struct.pack(">II", 0, len(regels)) + b"".join(struct.pack(">5I", 0, *r) for r in regels)


# Preset Apps: owner@ Full Control, group@ Modify en gebruiker 568 Modify, overerfbaar (map) of overgeërfd (bestand).
APPS_MAP = acl((0x03, 1, VOLLEDIG, 1), (0x43, 1, MODIFY, 2), (0x03, 0, MODIFY, 568))
APPS_BESTAND = acl((0x80, 1, VOLLEDIG, 1), (0xC0, 1, MODIFY, 2), (0x80, 0, MODIFY, 568))
TRIVIAAL_MAP = acl((0, 1, 0x001E01FF, 1), (0x40, 1, 0x00120088, 2), (0, 1, 0x00120088, 3))
TRIVIAAL_BESTAND = acl((0, 1, 0x001E019F, 1), (0x40, 1, 0x00120088, 2), (0, 1, 0x00120088, 3))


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
    # ZFS met NFSv4-ACL is lokaal niet beschikbaar: ACL's als xattr per inode, alleen via een descriptor te zetten.
    acls: dict[tuple[int, int], bytes] = {}

    def getxattr(doel: int, naam: str, **_k: Any) -> bytes:
        st = os.fstat(doel)
        if naam == ZFS and (st.st_dev, st.st_ino) in acls:
            return acls[(st.st_dev, st.st_ino)]
        raise OSError(errno.ENODATA, "geen ACL")

    def setxattr(doel: int, naam: str, waarde: bytes, *_a: Any, **_k: Any) -> None:
        assert isinstance(doel, int) and naam == ZFS  # nooit via een pad
        st = os.fstat(doel)
        acls[(st.st_dev, st.st_ino)] = waarde

    monkeypatch.setattr(module.os, "getxattr", getxattr)
    monkeypatch.setattr(module.os, "setxattr", setxattr)
    setattr(module, "eigenaar", eigenaar)  # noqa: B010
    setattr(module, "acls", acls)  # noqa: B010
    return module


def inode(path: Path) -> tuple[int, int]:
    st = path.lstat()
    return st.st_dev, st.st_ino


def geen_symlink_aangeraakt(bewaker: Any, *paden: Path) -> None:
    """Geen enkele eigenaarwissel op een symlink zelf, een pad door een symlink, of het doelwit ervan."""
    for _, pad in bewaker.eigenaar:
        assert not Path(pad).is_symlink(), pad
        assert not any(pad == str(p) or pad.startswith(f"{p}/") for p in paden), pad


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
    geen_symlink_aangeraakt(bewaker, doel, bewaker.DATA / "web")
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
    geen_symlink_aangeraakt(bewaker, doel, web / "server-actions.key")
    assert "niet rechtgezet" in capsys.readouterr().out


def test_acl_te_ruim_herkent_apps_preset_en_triviaal(bewaker: Any) -> None:
    assert bewaker.acl_te_ruim(APPS_MAP) and bewaker.acl_te_ruim(APPS_BESTAND) and bewaker.acl_te_ruim(b"kapot")
    assert not bewaker.acl_te_ruim(TRIVIAAL_MAP) and not bewaker.acl_te_ruim(TRIVIAAL_BESTAND)
    assert bewaker.triviale_acl(0o700) == TRIVIAAL_MAP and bewaker.triviale_acl(0o600) == TRIVIAAL_BESTAND


def test_overgeerfde_acl_wordt_via_descriptor_triviaal(bewaker: Any, capsys: Any) -> None:
    web = bewaker.DATA / "web"
    web.mkdir(mode=0o770)
    sleutel = web / "server-actions.key"
    sleutel.write_text("inhoud")
    sleutel.chmod(0o660)
    bewaker.acls[inode(web)] = APPS_MAP
    bewaker.acls[inode(sleutel)] = APPS_BESTAND
    bewaker.prepare_dirs()
    assert bewaker.acls[inode(web)] == TRIVIAAL_MAP and bewaker.acls[inode(sleutel)] == TRIVIAAL_BESTAND
    assert modus(web) == 0o700 and modus(sleutel) == 0o600 and sleutel.read_text() == "inhoud"
    assert "teruggezet naar triviaal" in capsys.readouterr().out


def test_zonder_root_blijft_de_acl_ongemoeid(bewaker: Any) -> None:
    web = bewaker.DATA / "web"
    web.mkdir(mode=0o700)
    bewaker.acls[inode(web)] = APPS_MAP
    bewaker.secure_web_keys(False)
    assert bewaker.acls[inode(web)] == APPS_MAP


@pytest.mark.parametrize("code", [errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENODATA, errno.EPERM])
def test_getxattr_fout_betekent_geen_acl(bewaker: Any, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    def weiger(*_a: Any, **_k: Any) -> bytes:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(bewaker.os, "getxattr", weiger)
    web = bewaker.DATA / "web"
    web.mkdir(mode=0o777)
    web.chmod(0o777)
    bewaker.prepare_dirs()
    assert modus(web) == 0o700 and not bewaker.acls


def test_restricted_acl_en_fchmod_eperm_geven_melding_en_sleutel_gaat_door(
    bewaker: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """aclmode=restricted: setxattr en chmod op de map weigeren; de sleutel wordt toch nog behandeld."""
    web = bewaker.DATA / "web"
    web.mkdir()
    web.chmod(0o770)
    sleutel = web / "server-actions.key"
    sleutel.write_text("inhoud")
    sleutel.chmod(0o644)
    bewaker.acls[inode(web)] = APPS_MAP

    def weiger_xattr(*_a: Any, **_k: Any) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    echte_fchmod = os.fchmod

    def fchmod(fd: int, mode: int) -> None:
        if os.path.isdir(f"/proc/self/fd/{fd}"):
            raise PermissionError(errno.EPERM, "Operation not permitted")
        echte_fchmod(fd, mode)

    monkeypatch.setattr(bewaker.os, "setxattr", weiger_xattr)
    monkeypatch.setattr(bewaker.os, "fchmod", fchmod)
    bewaker.prepare_dirs()
    uit = capsys.readouterr().out
    assert f"NFSv4-ACL van {web} niet te vervangen (Operation not permitted)" in uit
    assert f"rechten van {web} niet rechtgezet (Operation not permitted)" in uit
    assert "Passthrough of gebruik Strip ACL" in uit
    assert bewaker.acls[inode(web)] == APPS_MAP and modus(web) == 0o770
    assert modus(sleutel) == 0o600 and ("fchown", str(sleutel)) in bewaker.eigenaar


def test_sleutel_als_hardlink_blijft_ongemoeid(bewaker: Any, tmp_path: Path, capsys: Any) -> None:
    extern = tmp_path / "extern.key"
    extern.write_text("niet van de app")
    extern.chmod(0o644)
    web = bewaker.DATA / "web"
    web.mkdir(mode=0o700)
    os.link(extern, web / "server-actions.key")
    bewaker.acls[inode(extern)] = APPS_BESTAND
    bewaker.prepare_dirs()
    assert "is geen eigen gewoon bestand (hardlink" in capsys.readouterr().out
    assert modus(extern) == 0o644 and bewaker.acls[inode(extern)] == APPS_BESTAND
    assert not [pad for soort, pad in bewaker.eigenaar if soort == "fchown"]


def test_sleutel_op_ander_bestandssysteem_blijft_ongemoeid(
    bewaker: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    web = bewaker.DATA / "web"
    web.mkdir(mode=0o700)
    sleutel = web / "server-actions.key"
    sleutel.write_text("inhoud")
    sleutel.chmod(0o644)
    echte_fstat = os.fstat
    sleutel_ino = sleutel.stat().st_ino

    def fstat(fd: int) -> Any:
        st = echte_fstat(fd)
        if st.st_ino != sleutel_ino:
            return st
        velden = list(st)
        velden[stat.ST_DEV] += 1  # zoals een geneste (bind)mount op het sleutelpad
        return os.stat_result(velden)

    monkeypatch.setattr(bewaker.os, "fstat", fstat)
    bewaker.prepare_dirs()
    assert "is geen eigen gewoon bestand" in capsys.readouterr().out
    assert modus(sleutel) == 0o644
