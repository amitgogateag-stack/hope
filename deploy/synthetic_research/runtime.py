"""Restricted disposable synthetic research scheduler and loopback preview."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import islice
from pathlib import Path

# The deployed unit uses Python isolated mode. The verified overlay is an
# absolute, root-owned package directory and is excluded from writable state.
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

SOURCE = "96910a5a5f75514bb174480d563539dfc7a28464"
TESTED = "7b19b08ab7f7d1fe95f93f0f1a70e9ca30e00c14"
CONTROL = "hope_research_fixture_control"
EVIDENCE_LIMIT = 700_000
METRIC_CASE_LIMIT = 500_000
QUALIFICATION_METRICS_LIMIT = 3_100_000
LIMIT = 850_000
SLOT_SECONDS = 300
RUNTIME_EVENT = "HOPE_SYNTHETIC_RUNTIME_V1"
EXPECTED_METRIC_CASES = frozenset(
    f"SYNTHETIC_LAB_{market}_{scenario}.json"
    for market in ("INDIA", "USA")
    for scenario in ("FILLED", "NO_TRADE", "RISK_BLOCKED")
)


def timestamp():
    return datetime.now(UTC).isoformat()


def encode(body):
    return (json.dumps(body, separators=(",", ":"), sort_keys=True) + "\n").encode()


def emit_event(**body):
    print(json.dumps({**body, "runtime_event": RUNTIME_EVENT}))


def _trusted_descriptor(descriptor, limit):
    with os.fdopen(descriptor, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o022:
            raise ValueError("untrusted file")
        if metadata.st_size > limit:
            raise ValueError("file too large")
        data = stream.read(limit + 1)
        if not 0 < len(data) <= limit or len(data) != metadata.st_size:
            raise ValueError("file length changed")
        return data


def trusted_file(path, limit):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    return _trusted_descriptor(descriptor, limit)


def _trusted_file_at(directory_fd, name, limit):
    descriptor = os.open(
        name,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
        dir_fd=directory_fd,
    )
    return _trusted_descriptor(descriptor, limit)


def _verify_metric_inventory(directory_fd):
    with os.scandir(directory_fd) as entries:
        names = [
            entry.name
            for entry in islice(entries, len(EXPECTED_METRIC_CASES) + 1)
        ]
    if len(names) != len(EXPECTED_METRIC_CASES) or set(names) != EXPECTED_METRIC_CASES:
        raise ValueError("stored metrics set mismatch")


def _verified_metric_cases(directory, *, qualification):
    directory_fd = os.open(
        directory,
        os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW,
    )
    try:
        metadata = os.fstat(directory_fd)
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_mode & 0o022:
            raise ValueError("untrusted metrics directory")
        _verify_metric_inventory(directory_fd)
        snapshots = {
            name: _trusted_file_at(directory_fd, name, METRIC_CASE_LIMIT)
            for name in sorted(EXPECTED_METRIC_CASES)
        }
        _verify_metric_inventory(directory_fd)
    finally:
        os.close(directory_fd)
    cases = {}
    for name, raw in snapshots.items():
        case = json.loads(raw)
        if not qualification:
            case.pop("canonical_result", None)
        cases[name] = case
    return cases


def atomic_publish(path, value):
    encoded = encode(value)
    if len(encoded) > LIMIT:
        raise ValueError("publication too large")
    descriptor, temporary = tempfile.mkstemp(prefix=".publication-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            os.fchmod(stream.fileno(), 0o640)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return hashlib.sha256(encoded).hexdigest()


def read_publication(path):
    try:
        result = json.loads(trusted_file(path, LIMIT))
    except (OSError, ValueError):
        return None
    evidence = result.get("evidence") if type(result) is dict else None
    if (type(evidence) is not str or result.get("source") != SOURCE
            or hashlib.sha256(evidence.encode()).hexdigest() != result.get("sha256")):
        return None
    return result


def probe_socket(args):
    from sqlalchemy import URL, create_engine, text

    socket = args.socket.resolve(strict=True)
    if (str(socket), args.pg_port, args.pg_user) != (
        "/run/hope-synthetic-postgres-next", 55439, "hope_synth_next_runner"
    ) and not (
        args.local_fixture and (str(socket), args.pg_port, args.pg_user)
        == ("/run/postgresql", 5432, "hope_synth_next_runner")
    ):
        raise ValueError("unexpected synthetic socket")
    if not stat.S_ISSOCK((socket / f".s.PGSQL.{args.pg_port}").lstat().st_mode):
        raise ValueError("unexpected synthetic socket file")
    url = URL.create(
        "postgresql+psycopg", username=args.pg_user, database=CONTROL,
        query={"host": str(socket), "port": str(args.pg_port)},
    )
    engine = create_engine(url, connect_args={"connect_timeout": 4})
    try:
        with engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            identity = connection.execute(text(
                "SELECT current_database(), session_user, inet_server_addr(), "
                "current_setting('listen_addresses'), current_setting('port'), "
                "current_setting('server_version_num'), "
                "(SELECT rolcreatedb AND NOT (rolsuper OR rolcreaterole OR "
                "rolreplication OR rolbypassrls) FROM pg_roles WHERE rolname=session_user)"
            )).one()
            if (tuple(identity[:5]) != (CONTROL, args.pg_user, None, "", str(args.pg_port))
                    or int(identity[5]) // 10000 not in {16, 17}
                    or identity[6] is not True):
                raise ValueError("unexpected synthetic PostgreSQL identity")
    finally:
        engine.dispose()
    return url.render_as_string(hide_password=False), str(int(identity[5]) // 10000)


def run_research(
    args, scratch, url, postgres, lock_fd, *, reservation_path,
    qualification=False,
):
    receipts = scratch / "receipts"
    regimes = scratch / "regimes"
    holdouts = scratch / "holdouts"
    rankings = scratch / "rankings"
    for directory in (receipts, regimes, holdouts, rankings):
        directory.mkdir()
    env = {
        "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONPATH": os.pathsep.join((str(args.repo / "src"), str(Path(__file__).resolve().parent))),
        "HOPE_DATABASE_URL": url, "HOPE_TEST_POSTGRES_MAJOR": postgres,
        "HOPE_SOURCE_COMMIT": SOURCE, "HOPE_TESTED_COMMIT": TESTED,
        "HOPE_DISPOSABLE_POSTGRES_ACCEPTANCE": "1",
        "HOPE_SYNTHETIC_RECEIPT_DIR": str(receipts),
        "HOPE_SYNTHETIC_REGIME_RECEIPT_DIR": str(regimes),
        "HOPE_SYNTHETIC_HOLDOUT_RECEIPT_DIR": str(holdouts),
        "HOPE_SYNTHETIC_RANKING_RECEIPT_DIR": str(rankings),
    }
    if reservation_path is not None:
        env["HOPE_SYNTHETIC_DATABASE_RESERVATION"] = str(reservation_path)
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-s", "--tb=short", "-p", "no:cacheprovider", "-p", "runtime_receipt",
         f"--basetemp={scratch / 'pytest'}",
         "tests/integration/test_synthetic_research_chain_postgres.py",
         "tests/integration/test_certified_regime_postgres.py",
         "tests/unit/test_regime_hypotheses.py"],
        cwd=args.repo, env=env, timeout=210, check=True, pass_fds=(lock_fd,),
    )
    subprocess.run(
        [sys.executable, "tests/synthetic_receipt_bundle.py", "--directory", str(receipts),
         "--source-commit", SOURCE, "--tested-commit", TESTED],
        cwd=args.repo, env=env, timeout=15, check=True, stdout=subprocess.DEVNULL,
    )
    subprocess.run(
        [sys.executable, "-m", "hope.api.synthetic_preview", "--directory", str(receipts),
         "--output", str(scratch / "preview"), "--source", SOURCE, "--tested", TESTED,
         "--regime-directory", str(regimes), "--holdout-directory", str(holdouts),
         "--ranking-directory", str(rankings), "--postgres-major", postgres],
        cwd=args.repo, env=env, timeout=15, check=True, stdout=subprocess.DEVNULL,
    )
    evidence = trusted_file(scratch / "preview/evidence.json", EVIDENCE_LIMIT)
    names = set(json.loads(evidence)["receipts"])
    metrics_dir = scratch / "metrics"
    if names != EXPECTED_METRIC_CASES:
        raise ValueError("stored metrics set mismatch")
    evidence_sha = hashlib.sha256(evidence).hexdigest()
    cases = _verified_metric_cases(metrics_dir, qualification=qualification)
    metrics_bytes = encode({
        "evidence_sha256": evidence_sha,
        "cases": cases,
    })
    if qualification and len(metrics_bytes) > QUALIFICATION_METRICS_LIMIT:
        raise ValueError("qualification metrics too large")
    return evidence.decode(), postgres, metrics_bytes.decode()


def refresh(args):
    from database_lifecycle import DatabaseLifecycle
    from sqlalchemy.exc import SQLAlchemyError

    state = args.state
    mode = state.lstat()
    if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_mode & 0o022:
        raise ValueError("unexpected state directory ownership")
    descriptor = os.open(state / ".writer.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "rb") as lock:
        metadata = os.fstat(lock.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise ValueError("unexpected lock file")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            emit_event(state="BUSY")
            return 0
        path = state / "current.json"
        previous = read_publication(path) or {}
        started_epoch = time.time()
        slot = int(started_epoch) // SLOT_SECONDS
        if previous.get("slot", -1) >= slot:
            emit_event(state="ALREADY_CURRENT")
            return 0
        # Derive the slot and its authenticated start timestamp from the same
        # clock sample. This avoids a boundary race at each five-minute rollover.
        started = datetime.fromtimestamp(started_epoch, UTC).isoformat()
        stage = "database_identity"
        try:
            url, postgres = probe_socket(args)
            lifecycle = DatabaseLifecycle(state / ".database-reservation.json", url)
            stage = "recovery"
            lifecycle.cleanup(recovery=True)
            stage = "research"
            with tempfile.TemporaryDirectory(prefix="research-", dir=state) as directory:
                try:
                    evidence, postgres, metrics = run_research(
                        args, Path(directory), url, postgres, lock.fileno(),
                        reservation_path=state / ".database-reservation.json",
                    )
                finally:
                    lifecycle.cleanup(recovery=True)
        except (OSError, ValueError, SQLAlchemyError, subprocess.SubprocessError) as error:
            code = ("RESEARCH_TIMEOUT" if isinstance(error, subprocess.TimeoutExpired)
                    else "RESEARCH_REFRESH_FAILED")
            failure = {**previous, "source": SOURCE, "state": "FAILED",
                       "error": code, "attempt_started_at": started, "attempt_finished_at": timestamp()}
            atomic_publish(path, failure)
            emit_event(
                state="FAILED", slot=slot, code=code, stage=stage,
                exception=type(error).__name__,
            )
            return 1
        result = {
            "source": SOURCE, "tested": TESTED, "state": "CURRENT", "slot": slot,
            "research_started_at": started, "research_finished_at": timestamp(),
            "postgres_major": postgres, "evidence": evidence,
            "sha256": hashlib.sha256(evidence.encode()).hexdigest(),
            "metrics": metrics, "metrics_sha256": hashlib.sha256(metrics.encode()).hexdigest(),
        }
        try:
            publication_sha256 = atomic_publish(path, result)
        except OSError as error:
            emit_event(
                state="FAILED", slot=slot, code="PUBLICATION_IO_ERROR",
                stage="publication", exception=type(error).__name__,
            )
            return 1
        emit_event(
            state="CURRENT", slot=slot, sha256=result["sha256"],
            publication_sha256=publication_sha256,
        )
        return 0


def serve(args):
    assets = Path(__file__).resolve().parent
    static = {
        "/": (assets / "index.html", "text/html; charset=utf-8"),
        "/index.html": (assets / "index.html", "text/html; charset=utf-8"),
        "/runtime.js": (assets / "runtime.js", "text/javascript; charset=utf-8"),
        "/synthetic.js": (assets / "verified_renderer.js", "text/javascript; charset=utf-8"),
    }

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def do_GET(self):
            route, _, _ = self.path.partition("?")
            if route == "/current.json":
                path, content_type = args.state / "current.json", "application/json"
            elif route in static:
                path, content_type = static[route]
            else:
                self.send_error(404)
                return
            try:
                data = trusted_file(path, LIMIT)
            except (OSError, ValueError):
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "serve"))
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--socket", type=Path, default=Path("/run/hope-synthetic-postgres-next"))
    parser.add_argument("--pg-port", type=int, default=55439)
    parser.add_argument("--pg-user", default="hope_synth_next_runner")
    parser.add_argument("--port", type=int, default=8798)
    parser.add_argument("--local-fixture", action="store_true")
    args = parser.parse_args()
    args.state = args.state.absolute()
    if args.action == "serve":
        serve(args)
        return 0
    if args.repo is None:
        parser.error("--repo required for refresh")
    args.repo = args.repo.resolve(strict=True)
    return refresh(args)


if __name__ == "__main__":
    raise SystemExit(main())
