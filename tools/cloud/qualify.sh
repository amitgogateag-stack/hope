#!/usr/bin/env bash
# Readiness smoke for a fresh Linux task. PostgreSQL servers are supplied separately.
set -euo pipefail

usage() {
    printf 'Usage: %s EXPECTED_COMMIT EXPECTED_TREE [--postgres-major 16|17] [--check-authority-host OPENSSL_SHA256]\n' "$0"
}
die() {
    printf '%s\n' "$1" >&2
    exit 1
}
if [[ ${1:-} == --help ]]; then usage; exit 0; fi
if [[ $# -lt 2 ]]; then usage >&2; exit 2; fi
expected_commit=$1
expected_tree=$2
shift 2
postgres_major=
check_authority_host=false
authority_verifier_sha256=
while [[ $# -gt 0 ]]; do
    case $1 in
        --postgres-major)
            [[ -z $postgres_major && $# -ge 2 && ($2 == 16 || $2 == 17) ]] || die 'Invalid PostgreSQL major.'
            postgres_major=$2
            shift 2
            ;;
        --check-authority-host)
            [[ $check_authority_host == false && $# -ge 2 && $2 =~ ^[0-9a-f]{64}$ ]] \
                || die 'Invalid or duplicate authority host check.'
            check_authority_host=true
            authority_verifier_sha256=$2
            shift 2
            ;;
        *) usage >&2; exit 2 ;;
    esac
done
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
cd "$root"
[[ $(uname -s) == Linux ]] || die 'This smoke test requires Linux.'
[[ $(git rev-parse HEAD) == "$expected_commit" ]] || die 'Unexpected checkout commit.'
[[ $(git rev-parse HEAD^{tree}) == "$expected_tree" ]] || die 'Unexpected checkout tree.'
[[ -z $(git status --porcelain --untracked-files=no) ]] || die 'Tracked checkout differs from the verified tree.'
printf 'commit %s\ntree %s\n' "$expected_commit" "$expected_tree"

python3.13 -c 'import sys; assert sys.version_info[:2] == (3, 13); print(sys.version.split()[0])'     || die 'Python 3.13 is required.'
[[ $(node -p 'process.versions.node.split(".")[0]') == 22 ]] || die 'Node 22 is required.'
node --version
sha256sum constraints/ci-test.txt constraints/type-review.txt constraints/security-review.txt tools/cloud/toolchain.txt

scratch=$(mktemp -d)
cleanup() {
    rm -rf -- "${scratch:?}"
}
trap cleanup EXIT
export PYTHONDONTWRITEBYTECODE=1
python3.13 -m venv "$scratch/test"
py=$scratch/test/bin/python
"$py" -m pip --disable-pip-version-check install --only-binary=:all: -c tools/cloud/toolchain.txt setuptools wheel
"$py" -m pip --disable-pip-version-check install --only-binary=:all: --no-build-isolation \
    -c constraints/ci-test.txt -c tools/cloud/toolchain.txt -r constraints/type-review.txt -e '.[test]'
"$py" -m pip check
"$py" -m pip freeze --exclude-editable | sort > "$scratch/requirements-resolved.txt"
printf 'Resolved test/type toolchain SHA-256 '
sha256sum "$scratch/requirements-resolved.txt" | cut -d ' ' -f1
if [[ $check_authority_host == true ]]; then
    "$py" tools/cloud/authority_host_check.py "$authority_verifier_sha256"
fi
"$py" -m pytest -q -p no:cacheprovider     tests/unit/test_runtime_bootstrap.py     tests/unit/test_market_context_storage_authorization.py     tests/unit/test_dashboard_market_data_permission.py     tests/unit/test_dashboard_regimes.py     tests/unit/test_regime_hypotheses.py     tests/unit/test_regime_portfolio.py
"$py" -m mypy --follow-imports=silent --check-untyped-defs     src/hope/api/dashboard_snapshot_refresh.py src/hope/api/dashboard_projection.py src/hope/api/dashboard_m2_snapshot.py
node tests/browser/synthetic_preview_behavior.cjs
node tests/browser/synthetic_runtime_freshness.cjs
node tests/browser/synthetic_runtime_publication_identity.cjs
python3.13 -m venv "$scratch/security"
security_py=$scratch/security/bin/python
"$security_py" -m pip --disable-pip-version-check install --only-binary=:all: -r constraints/security-review.txt
"$security_py" -m pip check
"$security_py" -m bandit -q -r src/hope --severity-level high
if command -v chromium >/dev/null; then
    chromium --version
elif command -v google-chrome >/dev/null; then
    google-chrome --version
else
    printf 'Chromium/Chrome executable unavailable\n'
fi
printf 'Browser mode: Node script checks only\n'

if [[ -z $postgres_major ]]; then
    printf 'Database integration not requested; supply a disposable local PG16 or PG17 database.\n'
    exit 0
fi
: "${HOPE_CLOUD_TEST_DATABASE_URL:?Specify a disposable local PostgreSQL database URL.}"
"$py" - "$postgres_major" <<'PY'
import os
import re
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

url = make_url(os.environ["HOPE_CLOUD_TEST_DATABASE_URL"])
if (url.drivername != "postgresql+psycopg" or url.host not in ("localhost", "127.0.0.1", "::1")
        or url.query or not re.fullmatch(r"hope_cloud_[a-z0-9_]+", url.database or "")):
    raise SystemExit("Expected an explicitly named disposable loopback database.")
try:
    engine = create_engine(url, connect_args={"connect_timeout": 5})
    with engine.connect() as connection:
        major = int(connection.exec_driver_sql("SHOW server_version_num").scalar_one()) // 10000
        database = connection.exec_driver_sql("SELECT current_database()").scalar_one()
        occupied = connection.execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
            "ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f'))"
        )).scalar_one()
    engine.dispose()
except Exception:
    raise SystemExit("Could not verify the disposable PostgreSQL server.") from None
if str(major) != sys.argv[1] or database != url.database or occupied:
    raise SystemExit("Unexpected PostgreSQL major, database identity, or nonempty database.")
print(f"Verified empty disposable PostgreSQL {major}.")
PY
mkdir "$scratch/scenarios" "$scratch/regimes" "$scratch/holdouts" "$scratch/rankings"
export HOPE_DATABASE_URL="$HOPE_CLOUD_TEST_DATABASE_URL" HOPE_TEST_POSTGRES_MAJOR="$postgres_major"
export HOPE_DISPOSABLE_POSTGRES_ACCEPTANCE=1 HOPE_SOURCE_COMMIT="$expected_commit" HOPE_TESTED_COMMIT="$expected_commit"
export HOPE_SYNTHETIC_RECEIPT_DIR="$scratch/scenarios" HOPE_SYNTHETIC_REGIME_RECEIPT_DIR="$scratch/regimes"
export HOPE_SYNTHETIC_HOLDOUT_RECEIPT_DIR="$scratch/holdouts"
export HOPE_SYNTHETIC_RANKING_RECEIPT_DIR="$scratch/rankings"
"$py" -m pytest -q -p no:cacheprovider \
    tests/integration/test_synthetic_research_chain_postgres.py \
    tests/integration/test_certified_regime_postgres.py \
    tests/integration/test_dashboard_market_data_permission_pg.py \
    tests/unit/test_regime_hypotheses.py
"$py" tests/synthetic_receipt_bundle.py --directory "$scratch/scenarios" \
    --source-commit "$expected_commit" --tested-commit "$expected_commit"
"$py" -m hope.api.synthetic_preview --directory "$scratch/scenarios" --output "$scratch/preview" \
    --source "$expected_commit" --tested "$expected_commit" --regime-directory "$scratch/regimes" \
    --holdout-directory "$scratch/holdouts" --ranking-directory "$scratch/rankings" \
    --postgres-major "$postgres_major"
printf 'Verified preview file digests\n'
cat "$scratch/preview/FILES.sha256.json"
if [[ -n ${HOPE_CLOUD_EVIDENCE_DIR:-} ]]; then
    mkdir -- "$HOPE_CLOUD_EVIDENCE_DIR"
    cp -R -- "$scratch/scenarios" "$scratch/regimes" "$scratch/holdouts" "$scratch/rankings" "$scratch/preview" "$HOPE_CLOUD_EVIDENCE_DIR"
    printf 'Synthetic qualification evidence saved to %s\n' "$HOPE_CLOUD_EVIDENCE_DIR"
fi
