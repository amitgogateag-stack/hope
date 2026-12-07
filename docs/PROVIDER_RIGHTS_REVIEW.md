# Provider rights review

`ProviderRightsReview` records an exact reviewer decision for one provider and
one market without contacting the provider or reading provider payload bytes.
It keeps the following rights independent:

- market-data access;
- research storage;
- private dashboard display;
- derived analytics;
- backtesting;
- PAPER simulation;
- backup retention; and
- exchange licensing.

Every right is explicitly `PENDING`, `GRANTED`, `DENIED` or `REVOKED`. An
unanswered, qualified or ambiguous provider response must remain `PENDING`.
Storage requires explicit access, research-storage and exchange-licensing grants.
Backups require an additional backup-retention grant. Display, analytics,
backtesting and PAPER simulation are never inferred from storage.

Every downstream analytics, backtesting or PAPER check also requires explicit
current grants for market-data access, research storage and exchange licensing.
A use-specific grant cannot revive bytes whose foundational access, storage or
licensing decision is pending, denied or revoked.

The canonical receipt binds the market, provider-contract digest, written
decision-receipt digest, validity window and retention deadline. India and USA
use separate receipts. The receipt can compile only its storage subset into the
existing `MarketDataStorageAuthorization`. The compiled authorization records
the SHA-256 of the complete review as its decision receipt, so it transitively
binds the original correspondence and cannot be substituted between India and
USA without changing the authorization digest. The transactional LAB importer
requires the exact review alongside its compiled authorization and verifies,
before opening provider bytes, that every destination instrument belongs to an
exchange allowed by that review's India or USA scope. A review for the other
market, a replaced rights matrix or a separately assembled storage receipt fails
closed. The dashboard gate continues to enforce storage and display authority
independently.

Provider-backed regime analytics and backtesting must carry the same review and
compiled storage receipt together. Their runtime gate requires explicit current
`DERIVED_ANALYTICS` and `BACKTESTING` grants for the exact research market.
Provider-backed certified PAPER work additionally requires an explicit current
`PAPER_SIMULATION` grant, rechecked against the PostgreSQL clock before binding
the cycle. Storage permission alone therefore cannot authorize analytics,
backtesting or PAPER simulation.

This review does not purchase a plan, accept provider terms, validate account
entitlements, access a provider payload, grant PAPER/LIVE authority or replace
independent release admission. Provider correspondence and current terms must be
reviewed outside HOPE, hashed, and classified without copying credentials into
the repository.
