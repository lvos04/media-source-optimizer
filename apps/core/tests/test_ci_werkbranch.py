"""Toets CI-triggers, lokale testbouw en de publicatiegrens voor versietags."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
from textwrap import dedent

import pytest

ROOT = Path(__file__).resolve().parents[3]
CI = ROOT / ".github" / "workflows" / "ci.yaml"
RELEASE = ROOT / ".github" / "workflows" / "release.yaml"
GITIGNORE = ROOT / ".gitignore"


def on_blok(tekst: str) -> list[str]:
    """De regels onder ``on:`` tot de volgende sleutel op het hoogste niveau (zonder lege en commentaarregels)."""
    regels = tekst.splitlines()
    try:
        start = regels.index("on:")
    except ValueError:
        return []
    blok: list[str] = []
    for regel in regels[start + 1 :]:
        if regel and not regel[0].isspace() and not regel.startswith("#"):
            break
        if regel.strip() and not regel.strip().startswith("#"):
            blok.append(regel.rstrip())
    return blok


def lijst(waarde: str) -> list[str]:
    """``[main, "ccr-*"]`` -> ``["main", "ccr-*"]``."""
    m = re.fullmatch(r"\[(.*)\]", waarde.strip())
    if not m:
        return []
    return [d.strip().strip("\"'") for d in m.group(1).split(",") if d.strip()]


def ci_fouten(tekst: str) -> list[str]:
    blok = on_blok(tekst)
    fouten: list[str] = []
    if not blok:
        return ["ci.yaml heeft geen blok 'on:'"]
    sleutels = {r.strip().split(":")[0] for r in blok if re.match(r"^  [a-z_]+:", r)}
    for nodig in ("push", "pull_request", "workflow_dispatch"):
        if nodig not in sleutels:
            fouten.append(f"on.{nodig} ontbreekt")
    branches = [r for r in blok if r.startswith("    branches:")]
    tags = [r for r in blok if r.startswith("    tags:")]
    if len(branches) != 1:
        fouten.append("on.push.branches ontbreekt of staat er dubbel")
    else:
        b = lijst(branches[0].split(":", 1)[1])
        if "main" not in b:
            fouten.append("on.push.branches mist main")
        if "ccr-*" not in b:
            fouten.append("on.push.branches mist de werkbranches ccr-*")
        if set(b) - {"main", "ccr-*"}:
            fouten.append(f"on.push.branches heeft onverwachte branches: {sorted(set(b) - {'main', 'ccr-*'})}")
    if tags:
        fouten.append("on.push.tags laat de gewone CI naast de release lopen")
    if any(r.strip().startswith("inputs:") for r in blok):
        fouten.append("de gewone CI heeft publicatie-invoer")
    return fouten


def publiceer_fouten(tekst: str) -> list[str]:
    """De CI bouwt op alle gebeurtenissen lokaal, ook bij een tag."""
    fouten = []
    for verboden in ("docker/login-action", "docker push", "packages: write", "release_version"):
        if verboden in tekst:
            fouten.append(verboden)
    stappen = re.split(r"\n\s*- (?=name:|uses:|run:)", tekst)
    bouwers = [stap for stap in stappen if "uses: docker/build-push-action@" in stap]
    if not bouwers:
        fouten.append("testbouw ontbreekt")
    for stap in bouwers:
        velden = [regel.strip() for regel in stap.splitlines()]
        if "push: false" not in velden or "tags: ${{ matrix.name }}:ci" not in velden:
            fouten.append("build-push-action moet lokaal bouwen met testtag")
    return fouten


def release_trigger(tekst: str) -> bool:
    return on_blok(tekst) == ["  push:", '    tags: ["v*.*.*"]']


def gitignore_fouten(tekst: str) -> list[str]:
    regels = {r.strip() for r in tekst.splitlines()}
    return [] if "*.egg-info/" in regels else ["*.egg-info/ staat niet in .gitignore"]


# --- de echte bestanden ---------------------------------------------------------------------------------------------


def test_ci_start_ook_bij_push_op_werkbranch() -> None:
    assert ci_fouten(CI.read_text(encoding="utf-8")) == []


def test_twee_commits_op_dezelfde_branch_behouden_hun_ci_run() -> None:
    """Alleen de GitHub-spiegel; de Forgejo-CI volgt het CI-belastingontwerp (zie de tests hieronder)."""
    blok = CI.read_text().split("\nconcurrency:\n", 1)[1].split("\njobs:\n", 1)[0]
    groep = re.search(r"^  group: (.+)$", blok, re.MULTILINE)[1]
    groepen = {groep.replace("${{ github.sha }}", sha) for sha in ("a" * 40, "b" * 40)}
    assert len(groepen) == 2
    assert "  cancel-in-progress: false" in blok.splitlines()



# --- Forgejo: volledige set op PR/main/hotfix-*/tags/handmatig, snelle set op ccr- en taakbranches ---------------

FORGEJO_CI = ROOT / ".forgejo/workflows/ci.yaml"
VOLLEDIGE_SET = ("if: github.event_name != 'push' || github.ref == 'refs/heads/main' || "
                 "startsWith(github.ref, 'refs/heads/hotfix-') || startsWith(github.ref, 'refs/tags/')")
ZWAAR = {"images", "allinone", "stack", "e2e"}
# De contracttest met MediaGuard blijft bij elke push verplicht.
SNEL = {"python", "web", "mediaguard_contract"}


def forgejo_ci_fouten(tekst: str) -> list[str]:
    fouten: list[str] = []
    blok = tekst.split("\nconcurrency:\n", 1)[1].split("\njobs:\n", 1)[0].splitlines()
    group = ("  group: ${{ github.workflow }}-${{ github.event_name }}-"
             "${{ github.event.pull_request.number || github.ref }}")
    if group not in blok:
        fouten.append("concurrency.group zonder event of PR/ref")
    annuleer = next((r for r in blok if r.startswith("  cancel-in-progress: ")), "")
    for deel in ("github.event_name != 'workflow_dispatch'", "!startsWith(github.ref, 'refs/tags/')",
                 "github.ref != 'refs/heads/main'", "!startsWith(github.ref, 'refs/heads/hotfix-')"):
        if deel not in annuleer:
            fouten.append(f"cancel-in-progress mist {deel}")
    if "||" in annuleer:
        fouten.append("cancel-in-progress mag alleen met && combineren")
    jobs = tekst.split("\njobs:\n", 1)[1]
    namen = set(re.findall(r"^  ([\w-]+):$", jobs, re.MULTILINE))
    if namen != ZWAAR | SNEL:
        fouten.append(f"onverwachte jobs: {sorted(namen ^ (ZWAAR | SNEL))}")
    for naam in sorted(namen & (ZWAAR | SNEL)):
        kop = job(jobs, naam).split("    steps:", 1)[0]
        voorwaarden = [r.strip() for r in kop.splitlines() if r.startswith("    if:")]
        if naam in ZWAAR and voorwaarden != [VOLLEDIGE_SET]:
            fouten.append(f"{naam}: zware job zonder de voorwaarde van de volledige set")
        if naam in SNEL and voorwaarden:
            fouten.append(f"{naam}: snelle job moet altijd draaien")
        nodig = re.search(r"^    needs: \[(.*)\]$", kop, re.MULTILINE)
        for dep in (d.strip() for d in nodig[1].split(",")) if nodig else ():
            # Een snelle job mag niet van een zware afhangen (op ccr overgeslagen); een zware job alleen van jobs
            # die in de volledige set draaien.
            if naam in SNEL or dep not in ZWAAR | SNEL:
                fouten.append(f"{naam}: needs {dep} draait niet altijd mee")
    return fouten


def test_forgejo_ci_volledige_set_en_annuleren() -> None:
    assert forgejo_ci_fouten(FORGEJO_CI.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(("oud", "nieuw", "fout"), [
    ("    " + VOLLEDIGE_SET + "\n    runs-on: ubuntu-24.04\n    timeout-minutes: 40\n    needs: [python, images]",
     "    runs-on: ubuntu-24.04\n    timeout-minutes: 40\n    needs: [python, images]", "stack: zware job"),
    ("needs: [web, images]", "needs: [web, images, onbekend]", "needs onbekend"),
    ("  mediaguard_contract:\n", "  mediaguard_contract:\n    " + VOLLEDIGE_SET + "\n", "mediaguard_contract: snelle"),
    ("github.event_name != 'workflow_dispatch' && ", "", "workflow_dispatch"),
    ("github.ref != 'refs/heads/main' &&", "github.ref != 'refs/heads/main' ||", "alleen met &&"),
])
def test_forgejo_ci_fout_wordt_gezien(oud: str, nieuw: str, fout: str) -> None:
    tekst = FORGEJO_CI.read_text(encoding="utf-8")
    assert oud in tekst
    assert any(fout in f for f in forgejo_ci_fouten(tekst.replace(oud, nieuw, 1))), fout


@pytest.mark.parametrize("pad", [FORGEJO_CI, ROOT / ".forgejo/workflows/broncontroles.yaml"])
def test_forgejo_padfilter_sluit_geen_getoetste_bestanden_uit(pad) -> None:
    tekst = pad.read_text(encoding="utf-8")
    assert "  workflow_dispatch:\n" in tekst
    blok = "\n".join(on_blok(tekst))
    for getoetst in ("docs/platform-v2", "docs/openapi", "docs/*", "docs/**", "**/*.md", "*.md", "deploy/", "design/",
                     "apps/", ".forgejo", ".github", "release/", "tests/"):
        assert f'"{getoetst}' not in blok, getoetst


def test_ci_publiceert_bij_geen_enkele_gebeurtenis() -> None:
    assert publiceer_fouten(CI.read_text()) == []


@pytest.mark.parametrize("pad", [RELEASE, ROOT / ".forgejo/workflows/release.yaml"])
def test_release_start_alleen_op_versietags(pad) -> None:
    tekst = pad.read_text()
    assert release_trigger(tekst)
    registercontrole = "bash scripts/controleer-releasetag.sh "
    assert tekst.index(registercontrole) < tekst.index('docker push "$image"')


def test_release_hecht_digest_aan_de_bestaande_tag() -> None:
    tekst = RELEASE.read_text()
    assert tekst.index('docker push "$image"') < tekst.index('gh release create')
    bijlage = tekst.split("gh release create", 1)[1]
    assert '"$GITHUB_REF_NAME" --verify-tag' in bijlage and "release/digests.json" in bijlage
    assert "--clobber" not in tekst and "git push" not in tekst
    for workflow in (RELEASE, CI):
        acties = re.findall(r"uses: ([^\s]+)", workflow.read_text())
        assert acties and all(re.fullmatch(r"[^@]+@[0-9a-f]{40}", actie) for actie in acties)


@pytest.mark.parametrize("storing", ["geen", "ongeldige_digest", "pushfout"])
def test_releasebijlage_bevat_drie_registerdigests_of_ontbreekt(tmp_path, storing):
    tekst = RELEASE.read_text()
    stap = tekst.split("      - name: Push de drie release-images", 1)[1].split("\n      - ", 1)[0]
    script = dedent(stap.split("        run: |\n", 1)[1])
    (tmp_path / "release").mkdir()
    docker = tmp_path / "docker"
    docker.write_text("""#!/bin/bash
set -eu
[[ "$1" == push ]]
digest=$(printf '%s' "$2" | sha256sum | cut -d' ' -f1)
if [[ "$2" == *-core:* ]]; then
    case "$STORING" in
        ongeldige_digest) digest=onvolledig ;;
        pushfout) exit 1 ;;
    esac
fi
echo "${2##*:}: digest: sha256:$digest size: 123"
""")
    docker.chmod(0o700)
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"], "RUNNER_TEMP": str(tmp_path),
           "STORING": storing, "MSO_BUILD_VERSION": "1.2.3"}
    run = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=tmp_path, env=env, capture_output=True)
    bijlage = tmp_path / "release/digests.json"
    if storing != "geen":
        assert run.returncode != 0 and not bijlage.exists()
        return
    assert run.returncode == 0
    images = [f"ghcr.io/lvos04/media-source-optimizer{suffix}:1.2.3" for suffix in ("", "-core", "-web")]
    verwacht = {image: "sha256:" + sha256(image.encode()).hexdigest() for image in images}
    assert json.loads(bijlage.read_text()) == verwacht


def test_egg_info_genegeerd() -> None:
    assert gitignore_fouten(GITIGNORE.read_text(encoding="utf-8")) == []


def test_git_volgt_geen_egg_info() -> None:
    git = shutil.which("git")
    assert git, "git is nodig voor deze controle"
    uit = subprocess.run(
        [git, "-C", str(ROOT), "ls-files"], check=True, capture_output=True, text=True
    ).stdout.splitlines()
    assert uit, "git ls-files gaf niets: geen checkout?"
    assert [p for p in uit if "egg-info" in p] == []


# --- negatieve gevallen: de controles falen echt -------------------------------------------------------------------

GOED = """name: ci

on:
  push:
    branches: [main, "ccr-*"]
  pull_request:
  workflow_dispatch:

permissions:
  contents: read
"""


def test_goed_voorbeeld_heeft_geen_fouten() -> None:
    assert ci_fouten(GOED) == []


@pytest.mark.parametrize(
    ("oud", "nieuw", "fout"),
    [
        ('branches: [main, "ccr-*"]', "branches: [main]", "mist de werkbranches"),
        ('branches: [main, "ccr-*"]', 'branches: ["ccr-*"]', "mist main"),
        ('branches: [main, "ccr-*"]', 'branches: [main, "ccr-*", "*"]', "onverwachte branches"),
        ('  pull_request:', '    tags: ["v*"]\n  pull_request:', "tags"),
        ("  workflow_dispatch:\n", "  workflow_dispatch:\n    inputs:\n", "publicatie-invoer"),
        ("  pull_request:\n", "", "pull_request ontbreekt"),
    ],
)
def test_ci_fout_wordt_gezien(oud: str, nieuw: str, fout: str) -> None:
    assert oud in GOED
    fouten = ci_fouten(GOED.replace(oud, nieuw))
    assert any(fout in f for f in fouten), fouten


@pytest.mark.parametrize("verboden", ["docker/login-action", "docker push", "packages: write", "release_version"])
def test_publicatiemogelijkheid_in_ci_wordt_gezien(verboden) -> None:
    assert verboden in publiceer_fouten(CI.read_text() + "\n" + verboden)


@pytest.mark.parametrize("vervanging", ["push: true", "", "push: ${{ inputs.publiceren }}"])
def test_bouw_met_gewijzigde_push_wordt_gezien(vervanging) -> None:
    assert publiceer_fouten(CI.read_text().replace("push: false", vervanging))


def test_ci_weigert_registertag_in_testbouw() -> None:
    assert publiceer_fouten(CI.read_text().replace("tags: ${{ matrix.name }}:ci", "tags: ghcr.io/test/image:ci"))


@pytest.mark.parametrize("extra", ["  workflow_dispatch:", "  pull_request:", '    branches: ["ccr-*"]',
                                   '    paths: ["release/VERSION"]'])
def test_extra_releasetrigger_wordt_gezien(extra) -> None:
    assert not release_trigger(RELEASE.read_text().replace("  push:", extra + "\n  push:"))


def test_gitignore_fout_wordt_gezien() -> None:
    assert gitignore_fouten(".venv/\n*.egg-info/\n") == []
    assert gitignore_fouten(".venv/\n") == ["*.egg-info/ staat niet in .gitignore"]


def controleer_tag(tmp_path, ref, *args):
    env = {**os.environ, "GITHUB_REF": ref, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]}
    return subprocess.run(["bash", str(ROOT / "scripts/controleer-releasetag.sh"), *args], cwd=tmp_path,
                          env=env, capture_output=True, text=True)


@pytest.mark.parametrize(("versie", "ref", "geldig"), [
    ("1.2.3", "refs/tags/v1.2.3", True), ("1.2.3", "refs/tags/v1.2.2", False),
    ("1.2.3", "refs/heads/v1.2.3", False), ("1.2.3", "refs/heads/ccr-x", False),
    ("latest", "refs/tags/vlatest", False), ("1.2.3-test", "refs/tags/v1.2.3-test", False),
    ("01.2.3", "refs/tags/v01.2.3", False),
])
def test_gitref_en_versiebestand_moeten_exact_overeenkomen(tmp_path, versie, ref, geldig) -> None:
    (tmp_path / "release").mkdir()
    (tmp_path / "release/VERSION").write_text(versie + "\n")
    resultaat = controleer_tag(tmp_path, ref)
    assert (resultaat.returncode == 0) == geldig
    if geldig:
        assert resultaat.stdout.strip() == versie


@pytest.mark.parametrize("bestaand", ["media-source-optimizer", "media-source-optimizer-core",
                                     "media-source-optimizer-web"])
@pytest.mark.parametrize(("antwoord", "toestaan"), [
    ("manifest unknown", True), ("bestaat", False), ("unauthorized", False), ("timeout", False),
])
def test_register_moet_elke_tag_uitdrukkelijk_vrij_melden(tmp_path, bestaand, antwoord, toestaan):
    (tmp_path / "release").mkdir()
    (tmp_path / "release/VERSION").write_text("1.2.3\n")
    # De andere twee manifesten ontbreken. Een fout bij één naam blokkeert de volledige publicatiestap.
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/bash\n[[ "$1 $2" == "manifest inspect" ]] || exit 2\n'
        f'if [[ "$3" == "register/{bestaand}:1.2.3" ]]; then\n'
        + ('  exit 0\n' if antwoord == "bestaat" else f'  echo "{antwoord}" >&2; exit 1\n')
        + 'fi\necho "manifest unknown" >&2; exit 1\n'
    )
    docker.chmod(0o700)
    resultaat = controleer_tag(tmp_path, "refs/tags/v1.2.3", "register")
    assert (resultaat.returncode == 0) == toestaan


def job(tekst: str, naam: str) -> str:
    match = re.search(rf"^  {naam}:\n(.*?)(?=^  [\w-]+:\n|\Z)", tekst, re.MULTILINE | re.DOTALL)
    assert match, f"Job {naam} ontbreekt"
    return match[1]


@pytest.mark.parametrize("pad", [RELEASE, ROOT / ".forgejo/workflows/release.yaml"])
def test_release_weigert_ongepinde_checkout_voor_publicatie(pad, tmp_path):
    tekst = pad.read_text()
    test = job(tekst, "test")
    command = re.search(r"^      - run: (python3? scripts/check_dockerfile_digests.py)$", test, re.MULTILINE)
    assert command, "De release controleert de basisimages uit de checkout niet"
    for source in (ROOT / "scripts/check_dockerfile_digests.py", *ROOT.glob("apps/*/Dockerfile"),
                   ROOT / "deploy/allinone/Dockerfile"):
        dest = tmp_path / source.relative_to(ROOT)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    (tmp_path / "apps/core/Dockerfile").write_text("FROM voorbeeld:1\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "--", "apps", "deploy"], cwd=tmp_path, check=True)
    result = subprocess.run(command[1].split(), cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 1 and "FROM voorbeeld:1" in result.stderr + result.stdout
    assert "needs: test" in job(tekst, "verify" if pad == RELEASE else "publish")


def test_audit_en_imagebouw_hebben_alleen_leesrechten():
    tekst = RELEASE.read_text()
    verify, publish = job(tekst, "verify"), job(tekst, "publish")
    assert "  contents: read" in tekst.split("jobs:", 1)[0]
    assert "write" not in verify.split("    steps:", 1)[0]
    assert "pip-audit" in verify and "exit \"$audit_status\"" in verify and "SYFT" in verify
    assert "needs: verify" in publish and "if: always()" not in publish
    assert "packages: write" in publish and "contents: write" not in publish
    assert "docker image save" in verify and "docker image load" in publish
    assert "docker push" not in verify and "pip-audit==" not in publish


def test_releasebijlagen_kunnen_na_groene_push_afzonderlijk_worden_hervat():
    tekst = RELEASE.read_text()
    publish, afronden = job(tekst, "publish"), job(tekst, "release")
    assert "needs: publish" in afronden and "contents: write" in afronden and "packages: write" not in afronden
    assert "docker push" not in afronden and "gh release create" in afronden
    assert "release-bewijs-" in publish and "download-artifact@" in afronden
    assert "artifact-ids: ${{ needs.publish.outputs.evidence }}" in afronden
    assert "actions/upload-artifact@" in publish and "steps.sbom" not in publish
    assert "check_dockerfile_digests" not in afronden and "docker/login-action" not in afronden


def test_verwijderde_forgejo_tag_start_geen_publicatie():
    tekst = (ROOT / ".forgejo/workflows/release.yaml").read_text()
    guard = job(tekst, "test").split("    runs-on:", 1)[0]
    nul = "0" * 40
    assert f"github.event.before == '{nul}'" in guard
    assert f"github.event.after != '{nul}'" in guard and "github.event.after != ''" in guard
    assert "needs: test" in job(tekst, "publish")
    assert "if: always()" not in job(tekst, "publish").split("    steps:", 1)[0]


def test_een_github_tag_start_uitsluitend_de_release():
    assert not any(r.strip().startswith("tags:") for r in on_blok(CI.read_text()))
    assert release_trigger(RELEASE.read_text())


@pytest.mark.parametrize("pad", [RELEASE, ROOT / ".forgejo/workflows/release.yaml"])
def test_rode_audit_breekt_de_echte_releasestap_af(pad, tmp_path):
    workflow = pad.read_text()
    # Draai de auditstap uit de workflow. Alleen de pakketinstallatie en de twee lokale images zijn nagebootst.
    step = next(part for part in workflow.split("\n      - ") if "audit_status=0" in part)
    script = dedent(step.split("        run: |\n", 1)[1])
    audit_bin = tmp_path / "release-audit/bin"
    audit_bin.mkdir(parents=True)
    (tmp_path / "release").mkdir()
    (tmp_path / "test-results/release").mkdir(parents=True)
    for file, command in [(tmp_path / "python", 'test "$1" = "-m" && test "$2" = "venv"'),
                          (audit_bin / "pip", 'test "$1" = "install"'),
                          (audit_bin / "pip-audit", 'echo audit >> "$RUNNER_TEMP/meting"; exit 9'),
                          (tmp_path / "docker", 'test "$1" = "run" && echo proefpakket==1.0')]:
        file.write_text("#!/bin/sh\n" + command + "\n")
        file.chmod(0o700)
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), MSO_BUILD_VERSION="1.2.3", MSO_IMAGE_TAG="proef",
               PATH=str(tmp_path) + os.pathsep + os.environ["PATH"])
    result = subprocess.run(["bash", "-euo", "pipefail", "-c", script], cwd=tmp_path, env=env, capture_output=True)
    assert result.returncode == 9
    assert (tmp_path / "meting").read_text().splitlines() == ["audit", "audit"]


def test_hervat_dezelfde_conceptrelease_na_een_onderbroken_upload(tmp_path):
    workflow = job(RELEASE.read_text(), "release")
    script = dedent(workflow.rsplit("        run: |\n", 1)[1])
    bestanden = ["digests.json", *(f"media-source-optimizer{deel}.spdx.json" for deel in ("", "-core", "-web")),
                 *(f"media-source-optimizer{deel}.pip-audit.json" for deel in ("", "-core"))]
    mapje = tmp_path / "release"
    mapje.mkdir()
    for naam in bestanden:
        (mapje / naam).write_text("{}")
    remote = tmp_path / "opslag"
    remote.mkdir()
    # De simulator onderbreekt de tweede upload één keer na het aanmaken van de lege bijlage.
    gh = tmp_path / "gh"
    gh.write_text(dedent("""\
        #!/usr/bin/env python3
        import hashlib, json, sys
        from pathlib import Path
        args = sys.argv[1:]
        staat = Path("opslag/staat.json")
        data = json.loads(staat.read_text()) if staat.exists() else None
        if args[:2] == ["release", "view"]:
            if data is None:
                sys.exit(1)
            print(json.dumps(data))
        elif args[:2] == ["release", "create"]:
            assert data is None and "--verify-tag" in args and "--draft" in args
            data = {"tagName": args[2], "body": args[args.index("--notes")+1], "isDraft": True,
                    "databaseId": 20, "assets": []}
        elif args[:2] == ["release", "upload"]:
            assert data["isDraft"]
            f = Path(args[3])
            assert f.name not in [a["name"] for a in data["assets"]]
            half = len(data["assets"]) == 1 and not Path("onderbroken").exists()
            data["assets"].append({"name": f.name, "id": len(data["assets"])+1,
                                   "state": "starter" if half else "uploaded", "size": 0 if half else f.stat().st_size,
                                   "digest": None if half else "sha256:"+hashlib.sha256(f.read_bytes()).hexdigest()})
            if half:
                Path("onderbroken").touch()
                staat.write_text(json.dumps(data))
                sys.exit(9)
        elif args[0] == "api" and args[-1].endswith("/assets?per_page=100"):
            print(json.dumps(data["assets"]))
        elif args[:3] == ["api", "--method", "DELETE"]:
            asset_id = int(args[-1].rsplit("/",1)[1])
            (asset,) = [a for a in data["assets"] if a["id"] == asset_id]
            assert asset["state"] == "starter" and data["isDraft"]
            data["assets"].remove(asset)
        elif args[:2] == ["release", "edit"]:
            assert len(data["assets"]) == 6 and all(a["state"] == "uploaded" for a in data["assets"])
            assert "--draft=false" in args
            data["isDraft"] = False
        else:
            raise AssertionError(args)
        staat.write_text(json.dumps(data))
    """))
    gh.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"], GH_REPO="proef/app",
               GITHUB_SHA="a" * 40, GITHUB_REF_NAME="v1.2.3", GITHUB_RUN_ID="80", EVIDENCE_ID="90")

    def uitvoeren(**overrides):
        return subprocess.run(["bash", "-euo", "pipefail", "-c", script], cwd=tmp_path, env=env | overrides,
                              capture_output=True, text=True).returncode

    assert uitvoeren() == 9
    half = (remote / "staat.json").read_bytes()
    assert uitvoeren(GITHUB_RUN_ID="81") != 0
    assert (remote / "staat.json").read_bytes() == half
    assert uitvoeren() == 0
    voltooid = (remote / "staat.json").read_bytes()
    assert not json.loads(voltooid)["isDraft"]
    assert uitvoeren() == 0 and (remote / "staat.json").read_bytes() == voltooid
    (mapje / "digests.json").write_text("afwijkende inhoud")
    assert uitvoeren() != 0 and (remote / "staat.json").read_bytes() == voltooid
