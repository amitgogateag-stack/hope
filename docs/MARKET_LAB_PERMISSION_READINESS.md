# Market LAB permission readiness

The read-only compatibility probe distinguishes canonical schema readiness from
permission to ingest. An exact migration history and all canonical columns set
`schema_ready=true`; they do not set `ingestion_ready=true` by themselves.

The `hope.market-lab-compatibility.v7` report keeps ingestion fail closed unless
the caller supplies all four permission inputs:

- the complete market-specific `ProviderRightsReview`;
- the exact `MarketDataStorageAuthorization` compiled from that review;
- matching `MarketDataFileEvidence` containing the provider contract and payload
  digests, source and acquisition time; and
- the trusted database evaluation time inside both the authorization and
  retention windows.

The probe evaluates those objects without opening or reading the provider
payload. Missing metadata reports `NOT_EVALUATED`. A denied, revoked, expired,
future, source-mismatched, contract-mismatched, or rights-review-mismatched
receipt reports `DENIED` and keeps ingestion unavailable. Partial permission
inputs are rejected rather than silently treated as a schema-only success.

Every evaluated verdict also carries a `provider_permission_binding` containing
the market and canonical SHA-256 identities of the complete rights review,
compiled storage authorization and file-evidence receipt. This binds a saved
readiness report to the exact non-payload evidence that produced it; the report
does not expose or read provider payload bytes. When permission is not evaluated,
the binding is null.

`ingestion_ready=true` therefore means only that the inspected isolated database
has the canonical schema and that the supplied storage permission is current
for the supplied evidence and exactly bound to the supplied rights review. It
does not establish display permission, provider authenticity, strategy
qualification, independent release admission, PAPER authority or LIVE
authority. The later manifest, transactional ingestion, PIT-read and
dashboard-display gates remain independently mandatory.

The transactional importer carries the complete market-specific
`ProviderRightsReview` into the immutable coverage manifest alongside the
compiled storage authorization. Declaration, preflight, final sealing and
receipt verification require the pair to match exactly. A private dashboard
projection reparses that durable review and requires an explicit current
`PRIVATE_DASHBOARD_DISPLAY` grant before exposing even aggregate bar counts or
timestamps. A legacy manifest containing only the compact storage receipt fails
closed; storage permission is never inferred to include display permission.

New transactional LAB receipts use schema `hope.lab-market-data-import.v5` and
carry the canonical `provider_rights_review_sha256` in their own binding. This
makes the exact market decision independently visible to receipt auditors while
the persisted manifest and compiled storage authorization remain the authority.
Previously issued v4 receipts remain canonically parseable and still require
their exact manifest/authorization context for bound verification.

The CLI intentionally supplies no provider metadata, so its report can confirm
schema compatibility but must show `ingestion_ready=false` and
`PROVIDER_PERMISSION_NOT_EVALUATED`. No reported provider rows should be read,
persisted or displayed until separately reviewed permission evidence is
available.
