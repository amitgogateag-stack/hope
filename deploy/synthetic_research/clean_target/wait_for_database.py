"""Wait for the dedicated clean PostgreSQL identity before starting dependents."""
from pathlib import Path
import subprocess
import time

SOCKET = Path("/run/hope-synthetic-postgres-next")
PORT = "55439"
DATABASE = "hope_research_fixture_control"
OWNER = "hope_synth_next_dbo"
EXPECTED = f"{DATABASE}|{OWNER}|t||{PORT}"
SQL = """
SELECT current_database(), session_user, inet_server_addr() IS NULL,
       current_setting('listen_addresses'), current_setting('port')
"""
RETRYABLE = (
    "No such file or directory",
    "Connection refused",
    "the database system is starting up",
)


def wait_until_ready(timeout=30, *, invoke=subprocess.run, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + timeout
    command = [
        "/usr/bin/psql", "-XqAtw", "-v", "ON_ERROR_STOP=1",
        "-h", str(SOCKET), "-p", PORT, "-U", OWNER, "-d", DATABASE, "-c", SQL,
    ]
    environment = {"LC_ALL": "C", "PGCONNECT_TIMEOUT": "2"}
    while (remaining := deadline - clock()) > 0:
        result = invoke(command, capture_output=True, text=True, env=environment,
                        timeout=min(remaining, 3))
        if result.returncode == 0:
            if result.stdout.strip() != EXPECTED:
                raise RuntimeError("unexpected clean PostgreSQL identity")
            return
        if not any(reason in result.stderr for reason in RETRYABLE):
            raise RuntimeError("clean PostgreSQL readiness connection rejected")
        sleep(min(max(deadline - clock(), 0), 0.1))
    raise TimeoutError("clean PostgreSQL did not reach readiness")


if __name__ == "__main__":
    wait_until_ready()
