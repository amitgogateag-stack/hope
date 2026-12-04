# Independent admission verifier: fail-closed implementation

Status: HIGH A1 OPEN, existing containment preserved. Engineering integration NO-GO;
operational PAPER NO-GO. This is an incomplete implementation, not an admission verifier
capable of issuing approvals. Related candidates: #85 and #86 remain draft/unmerged.
Base: 7a97efdbb871b362f26456e882d5c2eeb53395f3. Frozen baseline
7e9d341742818a97accce3e2301b1c7f96596795 is not modified.

## Threat model and missing trust capability

The worker may control its arguments, SQL, Permit objects, signature-result flags,
claimed PID, database backend PID, namespace hashes and runtime metadata. It may
reconnect, fork, replace a process, race mutable policy or borrow another session's
approval. Database owner/administrator, kernel, deployment operator and independently
provisioned authority roots are trust boundaries. Owner compromise is out of scope;
owner-written rows are NOT evidence of independent worker authentication.

There is no configured trusted kernel/runtime observer that cryptographically binds
an authenticated target controller to its actual PostgreSQL client connection and
transaction. SO_PEERCRED alone authenticates a local socket peer, not that peer's
separate PostgreSQL session; pg_stat_activity PID and client addresses alone are not
such a binding. Existing self-observation routines cannot establish it from a separate
process. Accepting signed worker claims would conceal this gap. Neither a trusted
session-terminating proxy nor a reviewed server-side attestation extension is present.
Disposable Docker/PostgreSQL test runtimes are available in this workspace and CI.
They supply synthetic denial evidence, not a configured production session attestor.

## Implemented executable boundary

`python -m hope.security.admission_verifier` accepts one bounded JSON object on stdin,
returns DENY and exit 78, and never connects to a database. There is no configurable
allow switch, worker-selected provider, synthetic identity fallback, approval INSERT,
or production credential. Its protocol identifier is versioned; no challenge-response
protocol is falsely advertised as implemented. Invalid, oversized, duplicate-key and
non-UTF-8 inputs return the same exact versioned denial envelope with
`INVALID_REQUEST`. Requests are strictly UTF-8, at most16384bytes and64container levels (including the root object); non-finite JSON constants and decoder resource refusals also return `INVALID_REQUEST`. Accepted objects return only the exact missing-capability reason. Responses are exact compact sorted UTF-8 bytes plus one LF on every platform; no CRLF translation or stderr is permitted.
The standalone security runner independently asserts the complete canonical envelope,
empty stderr, exact canonical response bytes and unavailable exit status, rather than accepting a generic DENY label. This validates refusal evidence; it is not cryptographic publisher authentication or independent positive admission.
The unit suite launches the executable as a subprocess in addition to direct checks.
Separate runtime OS identity and authenticated IPC are deployment prerequisites,
NOT implemented by launching a subprocess in CI.

## Required protocol before issuance can be implemented

A reviewed deployment must first supply a verifier-controlled session proxy or server
extension that binds the TLS/client connection, database cluster identity, backend
start identity, actual transaction xid8, login OID/name and controller kernel identity.
A PID, application_name, user-set GUC or worker-generated digest cannot be that proof.
A verifier-created random one-use challenge should bind a canonical domain-separated
transcript containing all those identities plus release commit, content-addressed
runtime image, executable, namespaces, process start time/pidfd, authorization digest,
transaction/cycle, authority issuer role/scope/key, policy generation and deadline.
The attestor response must be authenticated by a root unavailable to the worker and
must attest observations, not sign worker-supplied assertions. Independently verify
Ed25519 authority bytes, pinned roots, issuer role, exact scope, expiry and current
revocation before issuing anything. A session-bound channel and single-use database
consumption must prevent borrowing; migration 237 approvals currently do not provide
that session binding. Do not enable issuance using the proposed transcript alone.

`hope.security.positive_proof_matrix` now defines a strict offline handoff contract for
that future independent observer. The operator must pin the Ed25519 public key, signer
identity, observer-host identity, distinct PostgreSQL 16/17 cluster identities,
per-major random challenges, source/tested commits and harness digest outside the
bundle. Signed evidence binds the observer host, PostgreSQL cluster, policy
generation, precise UTC interval, a short expiry and distinct evidence/derived nonce for
every one of the 20 mandatory scenarios. Matrix observation cannot begin before the
operator request and matrix expiry cannot extend beyond the request deadline. A complete
PostgreSQL 16+17 pair requires distinct challenges and clusters with the same policy
generation. Unknown fields,
duplicate JSON keys, stale or replayed challenges, reused case evidence, reordered or
failed cases, key/commit/harness drift and signature changes fail closed. Validation
returns `admission_issued: false`: this is an evidence transport boundary, not an issuer,
session proxy, proof executor, database approval or substitute for an independent host.
The canonical request manifest additionally binds the exact expected policy generation,
source/tested commits, harness, pinned observer key, observer host, distinct cluster
identities and separate PG16/17 challenges to an operator-pinned request digest. Each
signed matrix must carry that digest and match its requested host and cluster. This
prevents a valid reviewer key from satisfying the request on an unintended execution
host or database cluster, and prevents two mutually consistent but rolled-back matrices
from satisfying a current request.
Challenge generation, request-digest distribution, key custody and execution remain
external operator/reviewer responsibilities; HOPE neither generates nor stores private
keys and the manifest's `admission_authority` is always false.

Operator custody sequence (not yet production-qualified):
1. The independent reviewer supplies its managed-host identity, raw Ed25519 public key,
   reviewer identity and separate PostgreSQL 16/17 cluster identities. The private key
   never enters the HOPE repository, worker host, request or verifier process.
2. A trusted operator creates two unpredictable challenges outside the HOPE worker,
   independently confirms the supplied host/cluster identities, builds the canonical
   request and records/distributes its SHA-256 over an authenticated channel. The worker
   must not choose the expected digest or execution identities used for verification.
3. The reviewer verifies that exact request digest, checks out the pinned source/tested
   commits and runs the separately pinned harness on both independently managed clusters.
4. The reviewer signs each complete matrix. The operator validates both signed responses
   with `verify_matrices_from_request`, the pinned public key and the original request
   digest before its deadline. Validation also requires all 20 content-addressed case
   artifacts for each PostgreSQL major; missing, extra, empty, non-byte, oversized or
   digest-mismatched artifacts fail closed under per-artifact and aggregate byte limits.
   Each artifact is canonical JSON that repeats and binds the requirement/outcome,
   PostgreSQL major, request/execution-plan/challenge/case nonce, commits, harness,
   observer host, database cluster, policy generation, in-window observation time and a
   unique transcript digest. A case artifact produced for another plan, host or cluster
   cannot be substituted under a signed matrix. Cross-major transcript reuse is rejected.
   These are evidence identities, not proof that a transcript is true; the independent
   reviewer's signature and custody remain indispensable.
5. A complete result remains evidence only. No current function converts it into a
   migration-237 approval, session binding or financial authority; that issuer and its
   independent review remain mandatory future work.

On the independent Linux verifier, `python -m hope.security.positive_proof_cli` reads the
pinned request/digest, raw reviewer public key, two signed matrices and two 20-file
evidence directories. Every path component is traversed through pinned read-only POSIX
directory descriptors with no-follow semantics; parent traversal, intermediate and final
symlinks are rejected. Regular-file checks and bounded reads apply; evidence names must
be lowercase SHA-256 plus `.json`, with exactly 20 entries per major. Success prints one
canonical summary with `admission_issued:false` and a reproducible
`verification_input_sha256`
over the request, public key, both signed matrices and both exact artifact-digest sets.
The directory inventory is re-read after bounded file loading to reject concurrent name
changes. Missing/unknown arguments and unavailable POSIX no-follow primitives use the
same fail-closed path. Any data, path, signature, freshness or contract
failure emits only `POSITIVE_PROOF_VALIDATION_FAILED` and exits 65. Exit zero validates
archive completeness only and must never be interpreted as PAPER admission.

On the trusted operator workstation,
`python -m hope.security.positive_proof_request_cli` accepts an externally generated
PG16/17 challenge pair plus the pinned reviewer public key, signer, commits, harness,
policy generation, observer host, distinct clusters and UTC request interval. It emits
only the canonical request bytes, with no trailing framing byte, so shell redirection
creates the exact artifact whose SHA-256 the operator distributes out of band. The CLI
does not generate a challenge or key, hold a private key, contact a database, sign a
request, or grant authority. It requires the same component-wise POSIX no-follow file
boundary for the public key and uses one sanitized failure response.

Before execution, `python -m hope.security.positive_proof_plan_cli` can derive one
canonical, content-digested PG16/17 work plan from the pinned request, digest and reviewer
public key. The plan enumerates all 20 ordered requirement/nonces per major and repeats
the exact commits, harness, policy generation, observer host, per-major cluster and
deadline. It generates no challenge,
holds no private key, connects to no database, executes no proof and always declares
`admission_authority:false`. The independent reviewer must still run the pinned harness
on its separately managed host and sign the resulting evidence matrices. Each matrix
must repeat the exact execution-plan digest; missing or substituted plan bindings fail
before a complete PG16/17 pair can be reported. The planner also emits exact canonical
bytes without a trailing newline, so a redirected plan file is accepted unchanged by the
plan verifier.

The reviewer can validate a received plan before execution with
`python -m hope.security.positive_proof_plan_verify_cli --request REQUEST
--request-sha256 DIGEST --public-key REVIEWER_PUB --plan PLAN`. The verifier traverses
every path with the same POSIX component-wise no-follow and bounded-read contract as the
archive verifier, recomputes the entire canonical plan from the operator-pinned request
and key, and requires byte-for-byte equality. Reordered cases, altered fields or digests,
non-canonical encoding, stale requests and unsafe paths fail with one sanitized error.
Exit zero reports only a matching work inventory with `admission_issued:false`; it does
not execute or attest any proof and does not grant admission authority.

## Database privileges and COMMIT limitations

Disposable CI role matrix:

| Role | LOGIN | Own schema/DDL | Approval writes | Financial INSERT |
|---|---|---|---|---|
| owner | yes | yes | existing owner boundary | trusted test migration only |
| verifier | yes | no | no (issuance disabled) | no |
| worker | yes | no | broad accidental INSERT tested, trigger denies | broad INSERT tested, admission denies |

All three roles are NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
NOINHERIT, with random credentials and no role memberships. PostgreSQL service admin
only provisions disposable roles; the worker never uses that connection. Public schema
CREATE and database TEMPORARY are revoked. Owner migrates; workers cannot self-classify,
become superuser, or SET ROLE to verifier. No production roles/grants are installed.
Migrations 001-237 are retained byte-for-byte; no new migration is appropriate while
there is no authenticated issuer or deployable COMMIT coordination protocol.

Existing migrations 234-237 enforce their documented transaction/deferred constraints,
expiry and owner-protected exact-row checks. This change adds no new HALT/revocation
atomicity guarantee. A future design needs a common database serialization fence for
policy generation, revocation and HALT mutations and every admitted financial transaction,
with row locks held through COMMIT and mandatory writer interfaces. Specify whether a
mutation takes effect before a transaction or waits behind it; do not promise that a
revocation cancels an already serialized COMMIT. Recheck current principal, transaction,
cycle, consumption, deadline and policy at admission and financial commit. External
signing-authority state and kernel observations cannot be atomically committed with
PostgreSQL; pin bounded attestation leases, define observation/serialization instants
and refuse stale evidence. Deadline checks do not guarantee client acknowledgment or
WAL durability before an absolute wall-clock instant. Unknown commit outcome must be
reconciled from durable witnesses, never retried as a fresh authorization.

## Independent evidence and CI

`security/run_adversarial.py` is a standalone runner, outside pytest discovery and without
imports from tests/admission_fixture.py. It applies the complete canonical migration
inventory and re-applies it to verify recorded checksums. It records version/checksums,
SQLSTATE denial evidence and zero rows in financial/admission tables after attacks.
It requires PostgreSQL 16/17 and refuses a populated public schema. Run only on disposable
infrastructure: it deliberately leaves randomly named roles to the service's destruction.
It never writes connection secrets into evidence.

The standalone runner now attempts twelve deny-only containment experiments:
worker self-classification, self-approval, superuser grant, verifier impersonation,
schema-owner impersonation, self-granted verifier membership, shadow attestor function
creation, direct cash insertion; separately, the restricted verifier attempts approval
issuance, portfolio funding, and self-classification; finally the missing-attestor
executable must deny. These checks require genuine PostgreSQL privilege/trigger
denials and leave the protected financial/admission tables empty. They do NOT
constitute the twenty required lifecycle/security proofs. All twenty are separately
inventoried as FAIL, including the genuine authorized PAPER cycle. The independent
negative-evidence validator now demands the exact 12-probe name/SQLSTATE set,
rejecting omitted, duplicated, unexpected or forged PASS records before setting
`containment_verified`. This label applies only to disposable denial checks and
never changes `production_verification: false` or the required A1 FAIL gate. No case is skipped,
xfail, or passed merely because a verifier is absent. The runner always exits nonzero
until implemented proofs can replace this incomplete gate. The JSON and Markdown reports
explicitly label this distinction. Infrastructure exceptions also fail and produce evidence.
The full existing CI and its coverage threshold remain unchanged.

`.github/workflows/m4-independent-security.yml` independently runs on PR and dispatch,
checks out the PR head SHA (not a mutable branch or merge ref), provisions fresh PostgreSQL
16 and 17 service instances, creates random role credentials, runs the standalone runner
and uploads machine/human reports. It has read-only repository permissions and no AWS,
production secrets or operational activation. It does not rely on existing CI or fixtures.
Same-PR workflow/runner code remains attacker-modifiable: require branch protection,
security CODEOWNERS review and a required trusted base-branch/external-repository workflow
that runs a pinned harness against the candidate SHA. This PR cannot make its own workflow
independently trusted or prevent a repository administrator removing required checks.

## Findings and delivery evidence

HIGH A1 remains OPEN: independent authenticated runtime-to-session binding, authenticated
issuer, commit-coordinated mutable policy and the 20 scenario proofs are incomplete.
MEDIUM: same-PR CI trust; resolve via trusted external/base workflow and branch protection.
No independent human review has occurred. Implementing-agent tests are not human approval.
Positive existing lifecycle tests model the external authority and cannot close A1.
See the final chat/PR and Actions artifacts for exact run counts; never infer PostgreSQL
success from a Windows local run or historical #86 CI. An intentionally red acceptance gate
is a correct record of missing proof, not a successful security certification.

Changed source inventory:
- src/hope/security/__init__.py
- src/hope/security/admission_verifier.py
- tests/unit/test_independent_admission_verifier.py
- security/requirements.json
- security/run_adversarial.py
- .github/workflows/m4-independent-security.yml
- docs/M4_INDEPENDENT_ADMISSION_SECURITY.md

Next action: commission and review the trusted kernel/controller-to-PostgreSQL-session
attestation interface before implementing any approval issuer or granting it privileges.

## Selective integration provenance

The earlier PR113 refusal-only batch selected the four-file denial-envelope patch from b34b6b46750058727416e06e467c151b5ab30798 onto the preserved PR112 integration at3b47fe02e00c9a3c93434b4d1babadbc501484bc, then strengthens parser and wire boundaries with regression-first tests. That earlier batch did not integrate the separate LAB-display or market-provenance commits preceding b34; the later market integration includes them while preserving the stricter refusal implementation. Those remain separately reviewable work; no full-branch integration, human approval or production capability is claimed. No threshold/assertion or financial gate is weakened.
