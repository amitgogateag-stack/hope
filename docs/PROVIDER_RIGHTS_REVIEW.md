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

The canonical receipt binds the market, provider-contract digest, written
decision-receipt digest, validity window and retention deadline. India and USA
use separate receipts. The receipt can compile only its storage subset into the
existing `MarketDataStorageAuthorization`; the transactional import and
dashboard gates continue to enforce that authorization independently.

This review does not purchase a plan, accept provider terms, validate account
entitlements, access a provider payload, grant PAPER/LIVE authority or replace
independent release admission. Provider correspondence and current terms must be
reviewed outside HOPE, hashed, and classified without copying credentials into
the repository.
