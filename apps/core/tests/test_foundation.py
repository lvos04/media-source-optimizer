"""Phase B: auth, RBAC, CSRF, settings, mode, jobs (restart-safe), change sets (apply/rollback/drift),
vault, redaction, SSRF, migrations up/down, backups (incl. corrupt restore)."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mso import changes, config, jobs, state
from mso.changes import Applier


# ------------------------------------------------------------------ setup + auth
def test_first_run_setup_creates_admin_once(client: TestClient) -> None:
    st = client.get("/api/v1/setup/status").json()
    assert st["setup_required"] is True and st["admin_exists"] is False
    r = client.post("/api/v1/setup/admin", json={"username": "admin", "password": "Sterk-Wachtwoord1"})
    assert r.status_code == 200, r.text
    csrf = r.json()["csrf_token"]
    assert client.get("/api/v1/auth/me").json()["user"]["role"] == "admin"
    # second admin via setup is refused
    r2 = TestClient(client.app).post(
        "/api/v1/setup/admin", json={"username": "tweede", "password": "Sterk-Wachtwoord1"}
    )
    assert r2.status_code == 409
    r3 = client.post("/api/v1/setup/complete", headers={"X-CSRF-Token": csrf})
    assert r3.status_code == 200 and r3.json()["setup_required"] is False


def test_weak_password_rejected(client: TestClient) -> None:
    r = client.post("/api/v1/setup/admin", json={"username": "admin", "password": "kort"})
    assert r.status_code == 422


def test_login_logout_and_cookie_flags(app: Any, admin: Any) -> None:
    assert admin.get("/api/v1/auth/me").status_code == 200
    r = admin.post("/api/v1/auth/logout")
    assert r.status_code == 200
    assert admin.get("/api/v1/auth/me").status_code == 401


def test_login_cookie_is_httponly_strict(app: Any, admin: Any) -> None:
    from mso.auth import hash_password
    from mso.db import get_db

    get_db().execute(
        "INSERT INTO users(username,password_hash,role) VALUES ('cookie',%s,'viewer')",
        (hash_password("Wachtwoord123"),),
    )
    r = TestClient(app).post("/api/v1/auth/login", json={"username": "cookie", "password": "Wachtwoord123"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_wrong_password_and_rate_limit(app: Any, admin: Any) -> None:
    c = TestClient(app)
    codes = [
        c.post("/api/v1/auth/login", json={"username": "beheerder", "password": "fout-fout-fout"}).status_code
        for _ in range(12)
    ]
    assert codes[0] == 401
    assert 429 in codes


def test_csrf_required_for_mutations(app: Any, admin: Any) -> None:
    r = admin.post("/api/v1/system/pause", headers={"X-CSRF-Token": "verkeerd"})
    assert r.status_code == 403
    assert admin.post("/api/v1/system/pause").status_code == 200


def test_role_enforcement(viewer: Any, operator: Any, admin: Any) -> None:
    assert viewer.get("/api/v1/settings").status_code == 200
    assert viewer.put("/api/v1/settings", json={"values": {"backup.keep": 3}}).status_code == 403
    assert operator.put("/api/v1/settings", json={"values": {"backup.keep": 3}}).status_code == 403
    assert admin.put("/api/v1/settings", json={"values": {"backup.keep": 3}}).status_code == 200
    assert viewer.post("/api/v1/system/pause").status_code == 403
    assert operator.post("/api/v1/system/pause").status_code == 200
    assert operator.put("/api/v1/system/mode", json={"mode": "manage"}).status_code == 403
    assert viewer.get("/api/v1/users").status_code == 403


def test_unauthenticated_is_401(client: TestClient) -> None:
    for path in ("/api/v1/settings", "/api/v1/audit", "/api/v1/jobs", "/api/v1/connectors", "/api/v1/changes"):
        r = client.get(path)
        assert r.status_code == 401
        assert set(r.json()) == {"detail", "code", "correlation_id"}


def test_last_admin_cannot_be_demoted(admin: Any) -> None:
    uid = admin.get("/api/v1/auth/me").json()["user"]["id"]
    assert admin.patch(f"/api/v1/users/{uid}", json={"role": "viewer"}).status_code == 409


# ------------------------------------------------------------------ settings + integrity locks
def test_locked_integrity_settings_cannot_change(admin: Any) -> None:
    defs = {d["key"]: d for d in admin.get("/api/v1/settings").json()["definitions"]}
    assert defs["integrity.never_delete_files"]["locked"] is True
    r = admin.put("/api/v1/settings", json={"values": {"integrity.never_delete_files": False}})
    assert r.status_code == 409


def test_setting_validation(admin: Any) -> None:
    assert admin.put("/api/v1/settings", json={"values": {"backup.keep": 0}}).status_code == 422
    assert admin.put("/api/v1/settings", json={"values": {"ui.theme": "paars"}}).status_code == 422
    assert admin.put("/api/v1/settings", json={"values": {"bestaat.niet": 1}}).status_code == 422


# ------------------------------------------------------------------ jobs
def test_job_idempotency_and_restart_recovery(app: Any, db: Any) -> None:
    calls: list[int] = []

    @jobs.handler("test.count")
    def _count(ctx: jobs.JobContext) -> dict:
        calls.append(ctx.id)
        return {"n": len(calls)}

    a = jobs.enqueue("test.count", {"x": 1}, idempotency_key="k1")
    b = jobs.enqueue("test.count", {"x": 1}, idempotency_key="k1")
    assert a["id"] == b["id"]
    # simulate a crash: claimed, then the worker dies without finishing
    job = jobs.claim("w-crashed", kinds=["test.count"])
    assert job and job["status"] == "running"
    db.execute("UPDATE jobs SET heartbeat_at = now() - interval '1 hour' WHERE id=%s", (job["id"],))
    assert jobs.recover_stale(db) == 1
    w = jobs.Worker("w-new", db, 0.01)
    assert w.drain() >= 1
    row = db.fetchone("SELECT * FROM jobs WHERE id=%s", (a["id"],))
    assert row["status"] == "done" and calls == [a["id"]]


def test_job_retry_backoff_then_failed(app: Any, db: Any) -> None:
    @jobs.handler("test.boom")
    def _boom(ctx: jobs.JobContext) -> None:
        raise RuntimeError("apikey=GEHEIM123 kapot")

    j = jobs.enqueue("test.boom", max_attempts=2)
    w = jobs.Worker("w", db, 0.01)
    w.drain()
    row = db.fetchone("SELECT * FROM jobs WHERE id=%s", (j["id"],))
    assert row["status"] == "queued" and "GEHEIM123" not in row["error"]
    db.execute("UPDATE jobs SET run_after=now() WHERE id=%s", (j["id"],))
    w.drain()
    assert db.scalar("SELECT status FROM jobs WHERE id=%s", (j["id"],)) == "failed"


def test_scheduled_jobs_are_idempotent_per_slot(app: Any, db: Any) -> None:
    jobs.SCHEDULES.append(jobs.Schedule("test.sched", 3600))
    try:
        jobs.enqueue_due_schedules(db)
        jobs.enqueue_due_schedules(db)
        assert db.scalar("SELECT count(*) FROM jobs WHERE kind='test.sched'") == 1
    finally:
        jobs.SCHEDULES.pop()


# ------------------------------------------------------------------ change sets
class FakeSystem:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {"speed": 100, "conns": 50}
        self.fail_on: str | None = None

    def applier(self) -> Applier:
        def write(path: str, value: Any) -> None:
            if path == self.fail_on:
                raise RuntimeError("schrijven mislukt")
            self.values[path] = value

        def validate(path: str, value: Any) -> None:
            if path == "conns" and value > 500:
                raise ValueError("te veel verbindingen")

        return Applier(read=lambda p: self.values.get(p), write=write, validate=validate)


@pytest.fixture()
def fake() -> Any:
    sysm = FakeSystem()
    changes.register_applier("fake", sysm.applier)
    yield sysm
    changes.APPLIERS.pop("fake", None)


def test_change_requires_manage_mode(admin: Any, fake: FakeSystem) -> None:
    ch = changes.create("fake", "Snelheid", [{"path": "speed", "before": 100, "after": 80}], risk="automatisch_veilig")
    r = admin.post(f"/api/v1/changes/{ch['id']}/apply")
    assert r.status_code == 409 and "alleen-lezen" in r.json()["detail"]
    assert fake.values["speed"] == 100


def test_change_apply_and_rollback(admin: Any, fake: FakeSystem, manage_mode: None) -> None:
    ch = changes.create("fake", "Snelheid", [{"path": "speed", "before": 100, "after": 80}], risk="automatisch_veilig")
    r = admin.post(f"/api/v1/changes/{ch['id']}/apply")
    assert r.status_code == 200 and r.json()["status"] == "applied"
    assert fake.values["speed"] == 80
    r = admin.post(f"/api/v1/changes/{ch['id']}/rollback", json={"reason": "test"})
    assert r.status_code == 200 and r.json()["status"] == "rolled_back"
    assert fake.values["speed"] == 100


def test_change_drift_detection(admin: Any, fake: FakeSystem, manage_mode: None) -> None:
    ch = changes.create("fake", "Snelheid", [{"path": "speed", "before": 100, "after": 80}], risk="automatisch_veilig")
    fake.values["speed"] = 120  # someone else changed it
    r = admin.post(f"/api/v1/changes/{ch['id']}/apply")
    assert r.status_code == 409 and "Afwijking" in r.json()["detail"]
    assert fake.values["speed"] == 120


def test_change_partial_failure_auto_rolls_back(admin: Any, fake: FakeSystem, manage_mode: None) -> None:
    fake.fail_on = "conns"
    ch = changes.create(
        "fake",
        "Twee",
        [{"path": "speed", "before": 100, "after": 90}, {"path": "conns", "before": 50, "after": 60}],
        risk="automatisch_veilig",
    )
    r = admin.post(f"/api/v1/changes/{ch['id']}/apply")
    assert r.status_code == 502
    assert fake.values == {"speed": 100, "conns": 50}
    assert changes.get(ch["id"])["status"] == "failed"
    actions = [i["action"] for i in admin.get("/api/v1/audit?action=change.").json()["items"]]
    assert "change.auto_restored" in actions


def test_permission_required_changes_need_admin_approval(
    operator: Any, admin: Any, fake: FakeSystem, manage_mode: None
) -> None:
    ch = changes.create("fake", "Risico", [{"path": "conns", "before": 50, "after": 200}], risk="toestemming_nodig")
    assert operator.post(f"/api/v1/changes/{ch['id']}/apply").status_code == 403
    assert operator.post(f"/api/v1/changes/{ch['id']}/approve").status_code == 403
    assert admin.post(f"/api/v1/changes/{ch['id']}/approve").status_code == 200
    assert operator.post(f"/api/v1/changes/{ch['id']}/apply").status_code == 200
    assert fake.values["conns"] == 200


def test_policy_validation_blocks_change(admin: Any, fake: FakeSystem) -> None:
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        changes.create("fake", "Te veel", [{"path": "conns", "before": 50, "after": 900}], risk="advies")


def test_automatic_apply_only_for_safe_and_not_paused(app: Any, fake: FakeSystem, manage_mode: None) -> None:
    from fastapi import HTTPException

    advice = changes.create("fake", "Advies", [{"path": "speed", "after": 70}], risk="advies")
    with pytest.raises(HTTPException):
        changes.apply(advice["id"], "auto", automatic=True)
    safe = changes.create("fake", "Veilig", [{"path": "speed", "after": 70}], risk="automatisch_veilig")
    state.set_state("paused", True)
    with pytest.raises(HTTPException):
        changes.apply(safe["id"], "auto", automatic=True)
    state.set_state("paused", False)
    assert changes.apply(safe["id"], "auto", automatic=True)["status"] == "applied"


def test_change_dedupe_key(app: Any, fake: FakeSystem) -> None:
    a = changes.create("fake", "A", [{"path": "speed", "after": 1}], risk="advies", dedupe_key="x")
    b = changes.create("fake", "A", [{"path": "speed", "after": 1}], risk="advies", dedupe_key="x")
    assert a["id"] == b["id"]


# ------------------------------------------------------------------ vault, redaction, SSRF
@pytest.fixture()
def testconn(app: Any) -> Any:
    from mso.connectors import base

    spec = base.ConnectorSpec(
        id="testconn",
        kind="test",
        label="Testdienst",
        secret_fields=[base.SecretField("api_key", "API-sleutel")],
        test=lambda cfg: base.TestResult(cfg.secrets.get("api_key") == "SUPERGEHEIM", "healthy", "ok", version="1.0"),
    )
    base.register(spec)
    base.ensure_rows()
    yield spec
    base.SPECS.pop("testconn", None)


def test_vault_encrypts_and_never_exposes(app: Any, db: Any, admin: Any, testconn: Any) -> None:
    from mso.vault import get_vault

    r = admin.put(
        "/api/v1/connectors/testconn", json={"url": "http://192.168.1.20:9696", "secrets": {"api_key": "SUPERGEHEIM"}}
    )
    assert r.status_code == 200 and "SUPERGEHEIM" not in r.text
    raw = db.fetchone("SELECT ciphertext FROM secrets WHERE name='connector.testconn.api_key'")
    assert b"SUPERGEHEIM" not in bytes(raw["ciphertext"])
    assert get_vault().get("connector.testconn.api_key") == "SUPERGEHEIM"
    audit_text = admin.get("/api/v1/audit").text
    assert "SUPERGEHEIM" not in audit_text
    body = admin.get("/api/v1/connectors").text
    assert "SUPERGEHEIM" not in body and "ingesteld" in body


def test_redaction_in_logs(caplog: pytest.LogCaptureFixture) -> None:
    from mso.security import RedactingFilter, redact

    assert "abc123" not in redact("GET /api?apikey=abc123&t=search")
    assert "pw" not in redact("http://user:pw@host/x").split("@")[0].split("//")[1].replace("***", "")
    logger = logging.getLogger("redact-test")
    caplog.handler.addFilter(RedactingFilter())
    logger.warning("token=%s", "XYZSECRET")
    assert "XYZSECRET" not in caplog.text


def test_ssrf_guard() -> None:
    from mso.security import UnsafeTarget, check_url

    for bad in (
        "file:///etc/passwd",
        "http://169.254.169.254/latest/meta-data",
        "gopher://x",
        "http://user:pass@192.168.1.5:8080",
        "http://[fe80::1]/",
    ):
        with pytest.raises(UnsafeTarget):
            check_url(bad)
    assert check_url("http://192.168.1.10:9696/") == "http://192.168.1.10:9696"


def test_ssrf_on_connector_save(admin: Any, testconn: Any) -> None:
    r = admin.put("/api/v1/connectors/testconn", json={"url": "http://169.254.169.254/"})
    assert r.status_code == 422


def test_loopback_blocked_unless_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    from mso.config import get_settings
    from mso.security import UnsafeTarget, check_url

    monkeypatch.setattr(get_settings(), "allow_loopback_targets", False)
    with pytest.raises(UnsafeTarget):
        check_url("http://127.0.0.1:8080")


# ------------------------------------------------------------------ audit
def test_audit_trail_records_actions(admin: Any) -> None:
    admin.post("/api/v1/system/pause")
    items = admin.get("/api/v1/audit?action=system.").json()["items"]
    assert any(i["action"] == "system.paused" and i["actor"] == "beheerder" for i in items)


# ------------------------------------------------------------------ migrations
def test_migrations_down_and_up(database_url: str) -> None:
    import psycopg

    from mso.db import Database, load_migrations, migrate_down, migrate_up, schema_version

    name = database_url.rsplit("/", 1)[1] + "_mig"
    base = database_url.rsplit("/", 1)[0]
    with psycopg.connect(base + "/postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    db = Database(base + "/" + name, max_size=2)
    try:
        latest = max(m.version for m in load_migrations())
        migrate_up(db)
        assert schema_version(db) == latest
        assert migrate_up(db) == []  # idempotent
        migrate_down(db, 0)
        assert schema_version(db) == 0
        assert db.scalar("SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename='users'") == 0
        migrate_up(db)
        assert schema_version(db) == latest
    finally:
        db.close()
        with psycopg.connect(base + "/postgres", autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


# ------------------------------------------------------------------ backups
@pytest.fixture()
def schema_db(app: Any, database_url: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Eén gevulde proefdatabase voor instellingen, globale runtime en echte CLI-processen."""
    import psycopg

    from mso.config import get_settings
    from mso.db import Database, get_db, migrate_up, set_db
    from mso.vault import get_vault, set_vault

    original, vault = get_db(), get_vault()
    base, name = database_url.rsplit("/", 1)
    name += "_schema"
    with psycopg.connect(base + "/postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    probe = Database(base + "/" + name, max_size=3)
    settings = get_settings()
    monkeypatch.setattr(settings, "database_url", probe.url)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(settings, "work_dir", tmp_path / "work")
    set_db(probe)
    try:
        migrate_up(probe)
        probe.execute("INSERT INTO users(username,password_hash,role) VALUES ('proefgebruiker','testhash','admin')")
        probe.execute("INSERT INTO settings(key,value) VALUES ('backup.keep','14')")
        probe.execute("INSERT INTO audit_log(actor,action,summary) VALUES ('test','schema.proef','bewaren')")
        probe.execute("INSERT INTO jobs(kind,payload) VALUES ('schema.proef','{}')")
        settings.backup_dir.mkdir(parents=True)
        for i in range(5):
            name_file = f"bewaren-{i}.dump"
            (settings.backup_dir / name_file).write_bytes(f"proefbestand {i}".encode())
            probe.execute("INSERT INTO backups(file,kind,schema_version,created_at) VALUES (%s,'pre-upgrade',1,"
                          "now() - interval '2 days')", (name_file,))
        yield probe
    finally:
        set_db(original)
        set_vault(vault)
        probe.close()
        with psycopg.connect(base + "/postgres", autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def test_oude_verzendingen_krijgen_geen_veronderstelde_instantie(schema_db):
    from mso.db import migrate_down, migrate_up
    from mso.features.usenet import nzbs

    db = schema_db
    migrate_down(db, 611)
    db.execute("INSERT INTO recovery_sends(idempotency_key,media_ref,release_key,protocol,client,client_category,"
               "client_ref,title,status,actor) VALUES ('oud','manual:1','nzb:oud','usenet','sabnzbd','tv',"
               "'oud-doel','proef','sent','test')")
    db.execute("INSERT INTO search_sends(release_key,client,category,title,status,client_ref,actor) "
               "VALUES ('nzb:oud','sabnzbd','tv','proef','sent','oud-doel','test')")
    db.execute("INSERT INTO usenet_retries(nzo_id,title,status,new_nzo_id) "
               "VALUES ('oud-doel','proef','verified','oud-vervolg')")
    db.execute("INSERT INTO usenet_nzbs(nzo_id,origin,title,category,sha256) "
               "VALUES ('oud-doel','send_nzb','proef','tv','testinhoud')")
    for _ in range(2):
        assert migrate_up(db, 612) == [612]
        assert db.fetchone("SELECT client_ref,command FROM recovery_sends") == {
            "client_ref": "oud-doel", "command": None}
        assert db.fetchone("SELECT client_ref,client_instance FROM search_sends") == {
            "client_ref": "oud-doel", "client_instance": None}
        assert db.fetchone("SELECT new_nzo_id,client_instance FROM usenet_retries") == {
            "new_nzo_id": "oud-vervolg", "client_instance": None}
        assert db.scalar("SELECT count(*) FROM sab_send_receipts") == 0
        with pytest.raises(ValueError, match="niet bevestigd"):
            nzbs.recent_send(sha256="testinhoud", instance="huidige-instantie", category="tv")
        assert migrate_down(db, 611) == [612]


def _newer_schema(db: Any, offset: int = 1, gap: bool = False) -> int:
    from mso.db import load_migrations

    latest = max(m.version for m in load_migrations())
    db.execute("INSERT INTO schema_migrations(version,name,checksum) VALUES (%s,'toekomst','proef')",
               (latest + offset,))
    if gap:
        db.execute("DELETE FROM schema_migrations WHERE version=%s", (latest,))
    return latest + offset


def _file_bytes(root: Any) -> dict:
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_mode)
            for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("offset", [1, 10000])
@pytest.mark.parametrize("target", [None, 600])
@pytest.mark.parametrize("gap", [False, True])
def test_newer_schema_refuses_without_writes(schema_db: Any, database_bytes: Any,
                                           offset: int, target: int | None, gap: bool) -> None:
    from mso.db import NewerDatabaseError, migrate_up

    _newer_schema(schema_db, offset, gap)
    before = database_bytes(schema_db)
    assert before["users"] != b"[]" and before["jobs"] != b"[]" and before["audit_log"] != b"[]"
    for _ in range(2):
        with pytest.raises(NewerDatabaseError, match="database is van een nieuwere MSO-versie; "
                           "zet de bijpassende snapshot/back-up terug"):
            migrate_up(schema_db, target)
        assert database_bytes(schema_db) == before


@pytest.mark.parametrize("command", [
    ["migrate"], ["migrate", "--no-backup"], ["migrate", "--to", "600"],
    ["backup", "--pre-upgrade"], ["backup"], ["api"], ["worker"],
])
def test_newer_schema_cli_refuses_before_backup_or_runtime(schema_db: Any, database_bytes: Any,
                                                         command: list[str]) -> None:
    import os
    import subprocess
    import sys

    from mso.config import get_settings
    from mso.db import NEWER_DATABASE_EXIT_CODE

    _newer_schema(schema_db, gap=True)
    settings = get_settings()
    before, files = database_bytes(schema_db), _file_bytes(settings.data_dir)
    env = dict(os.environ, MSO_DATABASE_URL=schema_db.url, MSO_DATA_DIR=str(settings.data_dir),
               MSO_WORK_DIR=str(settings.work_dir))
    for _ in range(2):
        result = subprocess.run([sys.executable, "-m", "mso", *command], env=env,
                                capture_output=True, text=True, timeout=20, check=False)
        assert result.returncode == NEWER_DATABASE_EXIT_CODE, result.stderr
        assert "database is van een nieuwere MSO-versie; zet de bijpassende snapshot/back-up terug" in result.stderr
        assert "Traceback" not in result.stderr
        assert database_bytes(schema_db) == before
        assert _file_bytes(settings.data_dir) == files


@pytest.mark.parametrize("migrate", [True, False])
def test_newer_schema_runtime_refuses_even_without_migration(schema_db: Any, database_bytes: Any,
                                                            migrate: bool) -> None:
    from mso.app import create_app
    from mso.config import get_settings
    from mso.db import NewerDatabaseError

    _newer_schema(schema_db, gap=True)
    before, files = database_bytes(schema_db), _file_bytes(get_settings().data_dir)
    with pytest.raises(NewerDatabaseError):
        create_app(schema_db, migrate=migrate)
    assert database_bytes(schema_db) == before
    assert _file_bytes(get_settings().data_dir) == files


def test_schema_preflight_is_read_only_and_does_not_create_table(database_url: str) -> None:
    import psycopg

    from mso.db import Database, check_schema_compatibility

    base, name = database_url.rsplit("/", 1)
    name += "_readonly"
    with psycopg.connect(base + "/postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    probe = Database(base + "/" + name + "?options=-cdefault_transaction_read_only%3Don", max_size=2)
    try:
        check_schema_compatibility(probe)
        assert probe.scalar("SELECT to_regclass('schema_migrations')") is None
    finally:
        probe.close()
        with psycopg.connect(base + "/postgres", autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def test_schema_is_rechecked_under_migration_lock(schema_db: Any, database_bytes: Any,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    import mso.db as module

    module.check_schema_compatibility(schema_db)
    original = module._check_schema_compatibility
    before = None

    def changed_after_preflight(conn: Any, migrations: Any) -> None:
        nonlocal before
        assert conn.execute("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() "
                            "AND locktype='advisory' AND objid=727001 AND granted) AS held").fetchone()["held"]
        _newer_schema(schema_db, gap=True)
        before = database_bytes(schema_db)
        original(conn, migrations)

    monkeypatch.setattr(module, "_check_schema_compatibility", changed_after_preflight)
    with pytest.raises(module.NewerDatabaseError):
        module.migrate_up(schema_db)
    assert before is not None and database_bytes(schema_db) == before
    # Ook de foutweg geeft de sessielock vrij.
    assert schema_db.scalar("SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND objid=727001 "
                            "AND database=(SELECT oid FROM pg_database WHERE datname=current_database())") == 0


def test_current_schema_starts_and_target_is_not_compatibility_limit(schema_db: Any, database_bytes: Any) -> None:
    from mso.app import create_app
    from mso.db import check_schema_compatibility, migrate_up

    before = database_bytes(schema_db)
    check_schema_compatibility(schema_db)
    assert migrate_up(schema_db, 600) == []
    assert migrate_up(schema_db) == []
    assert database_bytes(schema_db) == before
    with TestClient(create_app(schema_db)) as client:
        assert client.get("/healthz").json()["status"] == "ok"
    assert schema_db.scalar("SELECT count(*) FROM users WHERE username='proefgebruiker'") == 1


def test_backup_and_restore_roundtrip(app: Any, db: Any, admin: Any) -> None:
    from mso import backups
    from mso.vault import get_vault

    get_vault().set("connector.sabnzbd.api_key", "BEHOUDEN")
    admin.put("/api/v1/settings", json={"values": {"backup.keep": 5}})
    b = backups.create_backup(actor="test")
    assert b["includes_secrets"] is False
    admin.put("/api/v1/settings", json={"values": {"backup.keep": 9}})
    result = backups.restore_backup(b["id"], "test")
    assert result["restored"] == b["file"]
    assert db.fetchone("SELECT value FROM settings WHERE key='backup.keep'")["value"] == 5
    # secrets were not in the dump but the current vault content survives the restore
    assert get_vault().get("connector.sabnzbd.api_key") == "BEHOUDEN"


def test_restore_refuses_corrupt_backup(app: Any, db: Any) -> None:
    from mso import backups
    from mso.config import get_settings

    b = backups.create_backup(actor="test")
    path = get_settings().backup_dir / b["file"]
    data = bytearray(path.read_bytes())
    data[100:140] = b"\x00" * 40
    path.write_bytes(bytes(data))
    with pytest.raises(backups.BackupError, match="beschadigd"):
        backups.restore_backup(b["id"], "test")
    path.unlink()
    with pytest.raises(backups.BackupError, match="ontbreekt"):
        backups.restore_backup(b["id"], "test")
    assert db.ping()


def test_restore_api_requires_typed_confirmation(app: Any, admin: Any) -> None:
    from mso import backups

    b = backups.create_backup(actor="test")
    assert admin.post(f"/api/v1/backups/{b['id']}/restore", json={"confirm": "fout"}).status_code == 422
    assert admin.post(f"/api/v1/backups/{b['id']}/restore", json={"confirm": b["file"]}).status_code == 200


def test_setup_complete_sets_mode(admin: Any) -> None:
    r = admin.post("/api/v1/setup/complete", json={"mode": "manage"})
    assert r.status_code == 200
    assert admin.get("/api/v1/system/mode").json()["mode"] == "manage"


def test_health_and_info(admin: Any) -> None:
    h = admin.get("/api/v1/system/health").json()
    assert h["components"][0]["name"] == "database" and h["components"][0]["status"] == "healthy"
    info = admin.get("/api/v1/system/info").json()
    assert info["schema_version"] >= 1


@pytest.mark.parametrize(("build", "expected_build_time"), [
    (("1.2.3", "abc123", "2026-01-02T03:04:05Z", "development"), "2026-01-02T03:04:05Z"),
    (("1.2.3", "abc123", " 2026-01-02T03:04:05.123+00:00 ", "release"), "2026-01-02T03:04:05.123Z"),
    ((None, None, None, None), "onbekend"),
    (("", "  ", "", "  "), "onbekend"),
    (("1.2.3", None, "2026-01-02T03:04:05Z", ""), "2026-01-02T03:04:05Z"),
], ids=["ingevuld", "utc-offset", "ontbreekt", "leeg", "gedeeltelijk"])
def test_system_info_build_metadata(viewer, client, monkeypatch, build, expected_build_time) -> None:
    variables = ("MSO_BUILD_VERSION", "MSO_BUILD_GIT_SHA", "MSO_BUILD_TIME", "MSO_BUILD_CHANNEL")
    for env, value in zip(variables, build, strict=True):
        if value is None:
            monkeypatch.delenv(env, raising=False)
        else:
            monkeypatch.setenv(env, value)

    monkeypatch.setattr(config, "_settings", replace(config.get_settings(), build=config.BuildMetadata()))

    assert client.get("/api/v1/system/info").status_code == 401
    response = viewer.get("/api/v1/system/info")
    assert response.status_code == 200
    info = response.json()
    version, git_sha, _, channel = build
    assert info["version"] == ((version or "").strip() or "onbekend")
    assert info["git_sha"] == ((git_sha or "").strip() or "onbekend")
    assert info["build_time"] == expected_build_time
    assert info["channel"] == ((channel or "").strip() or "onbekend")


@pytest.mark.parametrize("build_time", [
    "geen-datum",
    "2026-02-30T03:04:05Z",
    "2026-01-02",
    "2026-01-02T03:04:05",
    "2026-01-02T03:04:05+01:00",
])
def test_system_info_weigert_ongeldige_bouwtijd(viewer, monkeypatch, build_time) -> None:
    monkeypatch.setenv("MSO_BUILD_TIME", build_time)
    monkeypatch.setattr(config, "_settings", replace(config.get_settings(), build=config.BuildMetadata()))

    response = viewer.get("/api/v1/system/info")
    assert response.status_code == 200
    assert response.json()["build_time"] == "onbekend"


def test_healthz_unauthenticated(client: TestClient) -> None:
    assert client.get("/healthz").json()["status"] == "ok"


def test_backup_env_supports_unix_socket_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from mso import backups
    from mso.config import get_settings

    monkeypatch.setattr(get_settings(), "database_url", "postgresql://mso@/mso?host=/tmp/mso-pg")
    args, env = backups._pg_env()
    assert args[:2] == ["-h", "/tmp/mso-pg"] and env["PGDATABASE"] == "mso" and "-U" in args


def test_restore_keeps_newer_audit_and_cancels_old_jobs(app: Any, db: Any, admin: Any) -> None:
    from mso import backups
    from mso import jobs as jobs_mod

    jobs_mod.enqueue("test.never_rerun", {})  # queued at dump time
    b = backups.create_backup(actor="test")
    admin.put("/api/v1/settings", json={"values": {"backup.keep": 9}})  # audit entry AFTER the dump
    backups.restore_backup(b["id"], "test")
    actions = [r["action"] for r in db.fetchall("SELECT action FROM audit_log")]
    assert "settings.updated" in actions and "backup.restored" in actions
    assert db.scalar("SELECT status FROM jobs WHERE kind='test.never_rerun'") == "cancelled"


def test_failed_login_is_audited_without_password(app: Any, admin: Any, db: Any) -> None:
    c = TestClient(app)
    c.post("/api/v1/auth/login", json={"username": "beheerder", "password": "Fout-Wachtwoord-123"})
    row = db.fetchone("SELECT * FROM audit_log WHERE action='auth.login_failed' ORDER BY id DESC LIMIT 1")
    assert row is not None and row["actor"] == "beheerder"
    assert "Fout-Wachtwoord-123" not in str(row)


def test_destructive_ops_need_permission_never_automatic_and_irreversible_not_rolled_back(
        admin: Any, fake: FakeSystem, manage_mode: None) -> None:
    from fastapi import HTTPException
    with pytest.raises(ValueError):  # deleting is never automatic-safe
        changes.create("fake", "Weg", [{"path": "speed", "after": 0, "destructive": True, "irreversible": True}],
                       risk="automatisch_veilig")
    ch = changes.create("fake", "Weg", [{"path": "speed", "before": 100, "after": 0, "destructive": True,
                                         "irreversible": True}], risk="toestemming_nodig")
    with pytest.raises(HTTPException):
        changes.apply(ch["id"], "auto", automatic=True)
    assert admin.post(f"/api/v1/changes/{ch['id']}/apply").status_code == 409  # not approved yet
    admin.post(f"/api/v1/changes/{ch['id']}/approve")
    assert admin.post(f"/api/v1/changes/{ch['id']}/apply").status_code == 200
    r = admin.post(f"/api/v1/changes/{ch['id']}/rollback")
    assert r.status_code == 409 and "niet terug te draaien" in r.json()["detail"]


def test_switch_off_automatic_only_in_autopilot_and_delete_never(admin: Any, fake: FakeSystem) -> None:
    from fastapi import HTTPException
    off = changes.create("fake", "Uit", [{"path": "conns", "before": 50, "after": 0, "destructive": True}],
                         risk="automatisch_veilig")
    state.set_state("mode", "manage")
    with pytest.raises(HTTPException):
        changes.apply(off["id"], "auto", automatic=True)
    assert admin.put("/api/v1/system/mode", json={"mode": "autopilot"}).status_code == 200
    assert changes.apply(off["id"], "auto", automatic=True)["status"] == "applied"
    assert changes.rollback(off["id"], "auto")["status"] == "rolled_back"
    gone = changes.create("fake", "Weg", [{"path": "speed", "after": 0, "destructive": True, "irreversible": True}],
                          risk="toestemming_nodig")
    admin.post(f"/api/v1/changes/{gone['id']}/approve")
    with pytest.raises(HTTPException):  # even approved + autopilot: never by automation
        changes.apply(gone["id"], "auto", automatic=True)


def test_one_way_ops_allowed_automatically_but_not_rolled_back(admin: Any, fake: FakeSystem,
                                                               manage_mode: None) -> None:
    ch = changes.create("fake", "Versturen", [{"path": "speed", "before": 100, "after": 1, "one_way": True},
                                              {"path": "conns", "before": 50, "after": 60}], risk="automatisch_veilig")
    assert changes.apply(ch["id"], "auto", automatic=True)["status"] == "applied"
    r = admin.post(f"/api/v1/changes/{ch['id']}/rollback")
    assert r.status_code == 200
    ops = {o["path"]: o["result"] for o in r.json()["ops"]}
    assert ops == {"speed": "niet_terug_te_draaien", "conns": "teruggedraaid"}
    assert fake.values["speed"] == 1 and fake.values["conns"] == 50


def test_oude_ontvangstbewijzen_blijven_bewaard_bij_migratie(schema_db):
    from mso.db import migrate_down, migrate_up

    db = schema_db
    assert migrate_down(db, 612) == [770, 760, 750, 720, 710, 700, 613]
    for ref, form in [("enkel", "a"), ("dubbel", "b"), ("dubbel", "c")]:
        db.execute("INSERT INTO sab_send_receipts(instance,nzo_id,category,sha256,request_hash) "
                   "VALUES ('zelfde-bron',%s,'tv',%s,%s)", (ref, form, form))
    before = db.fetchall("SELECT * FROM sab_send_receipts ORDER BY id")
    for _ in range(2):
        assert migrate_up(db, 613) == [613]
        assert db.fetchall("SELECT download_id,disputed,proof FROM download_receipt_targets ORDER BY download_id") == [
            {"download_id": "dubbel", "disputed": True, "proof": None},
            {"download_id": "enkel", "disputed": False, "proof": None},
        ]
        assert migrate_down(db, 612) == [613]
        assert db.fetchall("SELECT * FROM sab_send_receipts ORDER BY id") == before
