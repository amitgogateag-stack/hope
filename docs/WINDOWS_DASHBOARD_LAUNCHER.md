# Windows dashboard launcher

`tools/windows/Start-HopeDashboard.ps1` opens a loopback-only AWS Systems
Manager port-forwarding session. It performs read-only identity checks before
starting the session and does not install, deploy, restart or modify anything
on the instance.

First verify the current AWS login and exact online managed node without
opening a tunnel:

```powershell
PowerShell -File .\tools\windows\Start-HopeDashboard.ps1 `
  -ExpectedAccountId <approved-12-digit-account-id> `
  -InstanceId <approved-instance-id> -RemotePort <verified-dashboard-port> `
  -CheckOnly
```

Then open the dashboard after independently confirming the deployed service's
loopback port from the current release evidence:

```powershell
PowerShell -File .\tools\windows\Start-HopeDashboard.ps1 `
  -ExpectedAccountId <approved-12-digit-account-id> `
  -InstanceId <approved-instance-id> -RemotePort <verified-dashboard-port> `
  -ExpectedPageSha256 <approved-lowercase-index-sha256> `
  -ExpectedSourceCommit <approved-source-commit> `
  -ExpectedTestedCommit <approved-tested-commit>
```

Use `-Profile <aws-profile>` when the approved AWS session is profile-scoped,
`-LocalPort <port>` when 18795 is already occupied, or `-NoBrowser` to print
the local URL without opening it. Keep the PowerShell window open while using
the dashboard. Closing it terminates the local SSM process. Profile names must
be a single 1-128 character token, start with a letter or digit, and then use
only letters, digits, `_+=,.@-`; whitespace and option-shaped values fail
before the AWS CLI is invoked.

The account ID must come from the same approved deployment evidence as the
instance ID. The launcher compares it to STS before querying SSM, so a matching
instance ID in a different AWS account fails closed.

Tunnel mode requires the exact lowercase SHA-256 of the approved served index
bytes. Before opening a browser the launcher requires HTTP 200, refuses
redirects, requires `text/html`, hashes the response bytes and compares them to
that value. It reads the response as a bounded stream under a ten-second
deadline; a missing or false `Content-Length` cannot make it buffer beyond the
approved limit. A reachable unrelated, oversized or stale page therefore does
not pass.

The launcher also authenticates `/current.json` before opening the browser. It
requires the approved source and tested commit identities, a `CURRENT`
publication no older than 390 seconds, matching evidence and metrics digests,
an evidence-bound metrics document, and the exact six India/USA synthetic LAB
receipt names. It independently checks the digest-bound India and USA regime
receipts, all four holdout hypotheses, and the research-only ranking receipts
for `BULL_TREND`, `BEAR_TREND`, `SIDEWAYS`, and `RECOVERY`. Missing,
cross-labelled, policy-detached, mutated, PAPER-authorizing, or LIVE-authorizing
research evidence fails before the browser opens. Ranking preflight also
requires a non-empty, sorted, unique study inventory for every market/regime;
each ranked candidate must match an embedded study identity and evidence digest.
Every embedded study must also carry at least the policy's minimum fold count,
with ordered, non-overlapping timestamped fold envelopes. Empty/short fold
inventories, empty rankings, missing embedded studies and detached candidates
therefore fail closed before the browser opens. The maximum age can be reduced with
`-MaximumPublicationAgeSeconds`; it cannot be raised above 900 seconds.

The launcher never treats a reachable page as release qualification. Snapshot
provenance, synthetic-runtime acceptance, independent admission, PAPER and
LIVE gates remain separate.
