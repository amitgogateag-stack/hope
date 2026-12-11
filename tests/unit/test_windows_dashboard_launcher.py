"""Static safety contract for the Windows read-only dashboard launcher."""

from pathlib import Path


ROOT = Path(__file__).parents[2]
LAUNCHER = ROOT / "tools" / "windows" / "Start-HopeDashboard.ps1"
WORKFLOW = ROOT / ".github" / "workflows" / "windows-dashboard-launcher.yml"
NATIVE_TEST = ROOT / "tests" / "windows" / "Test-HopeDashboardLauncher.ps1"


def source():
    return LAUNCHER.read_text(encoding="utf-8")


def test_launcher_requires_explicit_instance_and_bounded_ports():
    value = source()

    assert value.count("[Parameter(Mandatory = $true)]") == 2
    assert "[string] $ExpectedAccountId" in value
    assert "^[0-9]{12}$" in value
    assert "^i-[0-9a-f]{8,17}$" in value
    assert value.count("[ValidateRange(1024, 65535)]") == 2
    assert "[int] $RemotePort = 8795" in value
    assert "[int] $LocalPort = 18795" in value


def test_launcher_verifies_identity_and_exact_online_ssm_target():
    value = source()

    assert "get-caller-identity" in value
    assert "Confirm-AwsAccount $identity.Account $ExpectedAccountId" in value
    assert "AWS account identity mismatch" in value
    assert "describe-instance-information" in value
    assert "$nodes.Count -ne 1" in value
    assert "$node.InstanceId -ne $InstanceId" in value
    assert "$node.PingStatus -ne 'Online'" in value
    assert "CHECK_ONLY_OK" in value
    assert value.index("Confirm-AwsAccount $identity.Account") < value.index(
        "describe-instance-information"
    )


def test_launcher_restricts_profile_to_one_conservative_cli_token():
    value = source()

    assert "[ValidateLength(1, 128)]" in value
    assert "^[A-Za-z0-9][A-Za-z0-9_+=,.@-]*$" in value


def test_launcher_uses_loopback_only_port_forwarding():
    value = source()

    assert "AWS-StartPortForwardingSession" in value
    assert "127.0.0.1" in value
    assert "IPAddress]::Loopback" in value
    assert "0.0.0.0" not in value
    assert "Wait-LoopbackPort" in value
    assert "Stop-Process -Id $session.Id" in value


def test_launcher_authenticates_exact_page_bytes_before_opening_browser():
    value = source()

    assert "[string] $ExpectedPageSha256" in value
    assert "Tunnel mode requires -ExpectedPageSha256" in value
    assert "$handler.AllowAutoRedirect = $false" in value
    assert "[int] $response.StatusCode -ne 200" in value
    assert "$contentType.MediaType -cne $ExpectedMediaType" in value
    assert "Read-DashboardBytes $Url 'text/html' 1048576" in value
    assert "HttpCompletionOption]::ResponseHeadersRead" in value
    assert "Read-BoundedStreamBytes $stream $MaximumBytes $deadline.Token" in value
    assert "ReadAsByteArrayAsync" not in value
    assert "$output.Length + $read -gt $MaximumBytes" in value
    assert "return ,$output.ToArray()" in value
    assert "Dashboard response timed out" in value
    assert "System.Security.Cryptography.SHA256" in value
    assert "$actual -cne $ExpectedSha256" in value
    assert value.index("Confirm-DashboardPage $url") < value.index("Start-Process $url")


def test_launcher_requires_fresh_digest_bound_runtime_publication():
    value = source()

    assert "[string] $ExpectedSourceCommit" in value
    assert "[string] $ExpectedTestedCommit" in value
    assert "[int] $MaximumPublicationAgeSeconds = 390" in value
    assert "Confirm-DashboardPublication" in value
    assert "Dashboard publication is not CURRENT" in value
    assert "Dashboard publication identity mismatch" in value
    assert "Dashboard publication is stale" in value
    assert "Dashboard evidence digest mismatch" in value
    assert "Dashboard metrics digest mismatch" in value
    assert "Dashboard metrics are not bound to evidence" in value
    assert "Dashboard receipt set mismatch" in value
    assert "Confirm-UniqueJsonProperties" in value
    assert "HashSet[string]" in value
    assert "StringComparer]::OrdinalIgnoreCase" in value
    assert "JsonDocumentOptions]::new()" in value
    assert "$options.MaxDepth = 32" in value
    assert "JsonCommentHandling]::Disallow" in value
    assert "$options.AllowTrailingCommas = $false" in value
    assert "JsonDocument]::Parse($Raw, $options)" in value
    assert "Convert-JsonObject $rawDocument 'Dashboard publication schema mismatch.'" in value
    assert "Convert-JsonObject $document.metrics 'Dashboard metrics are not valid JSON.'" in value
    assert "$fieldCountsValid" not in value
    assert "Confirm-DashboardResearchEvidence" in value
    assert "Dashboard evidence authority mismatch" in value
    assert "$hypothesisScopes[$hypothesis]" in value
    assert "$study.regime -cne $expectedScope[0]" in value
    assert "$study.strategy_family -cne $expectedScope[1]" in value
    assert "$evidence.regime_evidence.$market.receipt $ObservedAt $market" in value
    assert "hope.dashboard.synthetic-regimes.v1" in value
    assert "$projection.markets $markets" in value
    assert "Confirm-RegimeTimestampLexemes $RawReceipt" in value
    assert "[System.Text.Json.JsonDocument]::Parse($RawReceipt)" in value
    assert "GetProperty('portfolio_at_decision'" in value
    assert "Convert-RegimeTimestamp $row.decision_at" in value
    assert "$generated -gt $ObservedAt" in value
    assert "$payload.freshness -cne $expectedFreshness" in value
    assert "^[0-9]{4}-[0-9]{2}-[0-9]{2}T" in value
    assert "$row.config_sha256 -cnotmatch '^[0-9a-f]{64}$'" in value
    assert "Confirm-RegimeEligibility $payload.eligibility_at_decision" in value
    assert "'REGIME_UNKNOWN'" in value
    assert "Confirm-RegimePortfolioIdentity $payload.portfolio_at_decision" in value
    assert "$Value.regime_input_sha256 -cne $Decision.input_sha256" in value
    assert "Convert-RegimePortfolioNumber $Value.$field" in value
    assert "Convert-RegimePortfolioDecimal $Value.$field" in value
    assert "Round-RegimePortfolioDecimal ([pscustomobject]@{" in value
    assert "Test-RegimePortfolioDecimalEqual $sectorLongs" in value
    assert "Subtract-RegimePortfolioDecimals $exact.gross_pnl $exact.commissions" in value
    assert "Divide-RegimePortfolioDecimals $exact.cash $exact.equity" in value
    assert "0.88385826771653543307086614173228346457" in NATIVE_TEST.read_text(
        encoding="utf-8"
    )
    assert "CompareOrdinal($priorSector, $sector.sector)" in value
    assert "Dashboard ranking regime set mismatch" in value
    assert "$result.policy_sha256 -cne $ranking.policy_sha256" in value
    assert "$expectedStudySha256s.Count -lt 2" in value
    assert "$folds.Count -lt $policy.minimum_folds" in value
    assert "$publishedStudies.ContainsKey($study.study_sha256)" in value
    assert "$publishedStudyOrder += $study.study_sha256" in value
    assert "$publishedStudyOrder -join \"`n\"" in value
    assert "$publishedStudies[$candidate.study_sha256]" in value
    assert "Convert-RankingDecimal $fold.measurements.return_over_cash" in value
    assert "Compare-RankingOrder $priorCandidate $ordering" in value
    for regime in ("BULL_TREND", "BEAR_TREND", "SIDEWAYS", "RECOVERY"):
        assert regime in value
    assert value.index("Confirm-DashboardPublication") < value.index("Start-Process $url")


def test_launcher_contains_no_deployment_or_remote_command_path():
    value = source().lower()

    for forbidden in (
        "send-command", "start-automation-execution", "aws s3", "scp ",
        "put-object", "delete-object", "update-service", "restart-service",
    ):
        assert forbidden not in value


def test_windows_native_validation_is_secretless_and_path_scoped():
    value = WORKFLOW.read_text(encoding="utf-8")

    assert "runs-on: windows-latest" in value
    assert "timeout-minutes: 10" in value
    assert "contents: read" in value
    assert "Language.Parser]::ParseFile" in value
    assert "tests/unit/test_windows_dashboard_launcher.py" in value
    assert "tests/windows/Test-HopeDashboardLauncher.ps1" in value
    assert "tools/windows/Start-HopeDashboard.ps1" in value
    for served_contract in (
        "deploy/synthetic_research/runtime.py",
        "deploy/synthetic_research/index.html",
        "deploy/synthetic_research/runtime.js",
        "deploy/synthetic_research/verified_renderer.js",
    ):
        assert value.count(served_contract) == 2
    assert "Run native adversarial publication checks" in value
    assert "secrets." not in value
    assert "aws " not in value.lower()


def test_native_adversarial_contract_covers_stale_identity_and_digest_failures():
    value = NATIVE_TEST.read_text(encoding="utf-8")

    assert ". $launcher" in value
    assert "Confirm-DashboardPublicationBytes" in value
    for case in (
        "valid publication",
        "stale publication",
        "future publication",
        "wrong source",
        "wrong tested commit",
        "failed publication",
        "tampered evidence",
        "tampered metrics",
        "unbound metrics",
        "incomplete receipt set",
        "missing bull ranking",
        "missing regime markets",
        "invalid regime history digest",
        "non-ISO regime timestamp",
        "tampered regime eligibility",
        "non-canonical raw regime timestamp",
        "future regime receipt",
        "incorrect regime freshness",
        "duplicate regime receipt field",
        "case-colliding regime receipt field",
        "over-depth authenticated JSON",
        "escaped duplicate publication field",
        "escaped duplicate metrics field",
        "invalid regime portfolio scope",
        "invalid regime portfolio cash",
        "unreconciled regime portfolio",
        "unreconciled regime portfolio ratio",
        "unrounded regime portfolio arithmetic",
        "crossed holdout scope",
        "tampered sideways ranking",
        "detached ranking policy",
        "empty ranking inventory",
        "missing embedded ranking study",
        "reordered embedded ranking studies",
        "insufficient ranking folds",
        "detached ranking metrics",
        "operational PAPER evidence",
        "unknown publication field",
        "exact-size bounded response",
        "chunked oversized response",
        "empty streamed response",
        "unsafe profile argument",
        "wrong AWS account",
    ):
        assert case in value

    assert "ParameterArgumentValidationError" in value
