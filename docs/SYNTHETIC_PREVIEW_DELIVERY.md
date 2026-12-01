# Static synthetic research preview

This separate preview reuses the existing dashboard visual style and the
canonical six-receipt verifier. It never connects to a database or provider.
It displays actual disposable PostgreSQL acceptance results, not current
market observations, independent admission or qualified strategy returns.

After downloading a successful exact-head CI artifact, independently verify
the archive SHA-256 from GitHub and its source/tested tree identity. Extract
only the seven bounded, flat JSON evidence files. Then run:

```text
python -m hope.api.synthetic_preview --directory <receipts> --output <new-empty-output> --source <source-SHA> --tested <tested-SHA>
python -m http.server 18794 --bind 127.0.0.1 --directory <new-empty-output>
```

The builder checks the original immutable manifest against the existing
verifier without rewriting evidence. Existing output directories are refused.
The browser pins the evidence hash in the HTML, verifies all six receipt
digests and validates identity, classification, timestamps, currencies, ledger
counts and chronological folds. A transport/validation failure retains only
previously verified static evidence, clearly marked failed. Page check times
never replace original database generation times. Historical evidence remains
visible with a stale label. These unsigned hashes establish byte integrity
relative to the reviewed package; they are not independent signatures.

Historical receipts lack numeric indicators, order details and positions.
Those sections remain UNAVAILABLE. The updated test harness serializes actual
indicator observations, research summary and ledger positions for new runs.
NO_TRADE/RISK_BLOCKED portfolios stay UNAVAILABLE. INR/USD are never combined.
Costs remain illustrative, with statutory charges unqualified.

An AWS package must pin each generated file, source/tested commits and CI
artifact/run. Reconcile the intended existing private preview root, service,
user, listener, original files and rollback state before choosing an exact
target. The PR125 three-file approval does not cover this preview. No host
installation, service/database change, provider ingestion or activation is
authorized by this document. Production and operational PAPER remain NO-GO.
