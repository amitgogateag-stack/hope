# Synthetic refresh lifecycle review

This directory contains the portable runtime overlay from the Dec 3 reliability review. The AWS deployment and separate orphan-remediation procedures are tracked in [issue #156](https://github.com/amitgogateag-stack/hope/issues/156).

The runtime records one exact database reservation under the writer lock. The database is created in autocommit. Cleanup validates the reserved name, owner and recorded OID on the dedicated socket, then uses ordinary DROP with bounded retries. Recovery only considers the recorded resource. An interrupted worker cannot grant itself access to another cluster. Legacy databases require a separately evidenced, operator-approved removal.

To reproduce locally, use fresh PostgreSQL 16 and 17 instances on an isolated Unix socket. The qualification harness expects the Linux socket at `/run/postgresql` on port 5432, with no TCP listener. Run `reproduce.sh` inside the database container to create the disposable runner and control database and reproduce the old forced-termination error. Add one disposable unrelated database named `hope_unrelated` owned by `unrelated_backend`. With the pinned Python dependencies installed from the reviewed offline wheel set, mount this directory at `/candidate/overlay` and the repository at `/candidate/repo`, then run:

```sh
PYTHONPATH=/candidate/overlay python -B /candidate/overlay/qualification.py
```

The Python harness starts the isolated refresh entry point, exercises all six actual research cases, and checks failure handlers and recovery. The displayed evidence source and tested commit identify the upstream receipt schema. The separate release artifact and its manifest identify the approved AWS review package.

For a 24-hour observation, run `operational_health.py` once after the clean
preflight and record its `inventory_identity_sha256`. Do not start the window
unless that report contains exactly the dedicated control database and no
temporary or candidate identities. Pass the recorded lowercase digest, database bytes and cluster disk KiB back
on every observation with `--baseline-inventory-identity-sha256`,
`--baseline-db-bytes` and `--baseline-disk-kib`. Missing or positive growth
evidence means the clean-window acceptance check fails. Omitting it,
changing it, or recreating the control database makes `runtime_acceptance`
fail closed. A PASS is synthetic-runtime evidence only; it never authorizes
operational PAPER or LIVE activity.

The report includes `refresh_service_resources` from systemd completion records
matched to successful publications in the same slot. It lists CPU time and peak
memory coverage separately because some journals omit one of the fields. These
measurements cover the refresh unit. PostgreSQL and disk use are measured
separately. Resource coverage does not change clean-window acceptance.
