$ErrorActionPreference = 'Stop'
$launcher = (Resolve-Path "$PSScriptRoot/../../tools/windows/Start-HopeDashboard.ps1").Path

function Assert-UnsafeProfileRejected([string] $Value, [string] $Name) {
    $rejected = $false
    try {
        & $launcher -ExpectedAccountId 123456789012 `
            -InstanceId i-12345678 -Profile $Value -CheckOnly
    }
    catch {
        if (-not $_.FullyQualifiedErrorId.StartsWith('ParameterArgumentValidationError')) {
            throw
        }
        Write-Host "PASS unsafe profile argument: $Name"
        $rejected = $true
    }
    if (-not $rejected) {
        throw "unsafe profile argument unexpectedly passed parameter validation: $Name"
    }
}

Assert-UnsafeProfileRejected 'operator --region us-east-1' 'whitespace split'
Assert-UnsafeProfileRejected '--region' 'standalone option'

. $launcher -ExpectedAccountId 123456789012 -InstanceId i-12345678

Confirm-AwsAccount '123456789012' '123456789012'
$wrongAccountRejected = $false
try {
    Confirm-AwsAccount '210987654321' '123456789012'
}
catch {
    if ($_.Exception.Message -cne 'AWS account identity mismatch.') {
        throw
    }
    Write-Host 'PASS wrong AWS account'
    $wrongAccountRejected = $true
}
if (-not $wrongAccountRejected) {
    throw 'wrong AWS account unexpectedly passed.'
}

$utf8 = [System.Text.UTF8Encoding]::new($false, $true)
$now = [DateTimeOffset]::Parse('2026-12-03T16:00:00+00:00')
$sourceCommit = 'a' * 40
$testedCommit = 'b' * 40
$caseNames = @(
    'SYNTHETIC_LAB_INDIA_FILLED.json',
    'SYNTHETIC_LAB_INDIA_NO_TRADE.json',
    'SYNTHETIC_LAB_INDIA_RISK_BLOCKED.json',
    'SYNTHETIC_LAB_USA_FILLED.json',
    'SYNTHETIC_LAB_USA_NO_TRADE.json',
    'SYNTHETIC_LAB_USA_RISK_BLOCKED.json'
)

function Encode-Json($Value) {
    return $utf8.GetBytes(($Value | ConvertTo-Json -Compress -Depth 12))
}

function Set-Metrics($Publication, [string] $EvidenceSha, [string[]] $Names = $caseNames) {
    $cases = [ordered]@{}
    foreach ($name in $Names) {
        $cases[$name] = [ordered]@{ state = 'VERIFIED' }
    }
    $metrics = [ordered]@{ evidence_sha256 = $EvidenceSha; cases = $cases } |
        ConvertTo-Json -Compress -Depth 12
    $Publication.metrics = $metrics
    $Publication.metrics_sha256 = Get-Sha256Hex ($utf8.GetBytes($metrics))
}

function Json-Text($Value) {
    return $Value | ConvertTo-Json -Compress -Depth 30
}

function New-ResearchEvidence {
    $receipts = [ordered]@{}
    $receiptDigests = [ordered]@{}
    foreach ($name in $caseNames) {
        $raw = Json-Text ([ordered]@{ name = $name; scope = 'SYNTHETIC_LAB' })
        $receipts[$name] = $raw
        $receiptDigests[$name] = Get-Sha256Hex ($utf8.GetBytes($raw))
    }
    $manifest = Json-Text ([ordered]@{
        independent_production_admission = $false
        live_enabled = $false
        operational_paper = $false
        receipts = $receiptDigests
        schema_version = 1
        scope = 'SYNTHETIC_LAB_RECEIPT_BUNDLE'
        source_commit = $sourceCommit
        tested_commit = $testedCommit
    })
    $regimeEvidence = [ordered]@{}
    $holdoutEvidence = [ordered]@{}
    $rankingEvidence = [ordered]@{}
    $hypotheses = @(
        'BREAKOUT', 'DEFENSIVE_RELATIVE_STRENGTH',
        'RELATIVE_STRENGTH_RECOVERY', 'RSI2_REVERSAL'
    )
    $holdoutScopes = @{
        BREAKOUT = @('BULL_TREND', 'TIME_SERIES_TREND')
        DEFENSIVE_RELATIVE_STRENGTH = @(
            'BEAR_TREND', 'LOW_VOLATILITY_DEFENSIVE'
        )
        RELATIVE_STRENGTH_RECOVERY = @(
            'RECOVERY', 'CROSS_SECTIONAL_MOMENTUM'
        )
        RSI2_REVERSAL = @('SIDEWAYS', 'SHORT_TERM_REVERSAL')
    }
    $regimes = @('BEAR_TREND', 'BULL_TREND', 'RECOVERY', 'SIDEWAYS')
    $eligibilityFamilies = @(
        'CROSS_SECTIONAL_MOMENTUM', 'FIFTY_TWO_WEEK_HIGH',
        'TIME_SERIES_TREND', 'LOW_VOLATILITY_DEFENSIVE',
        'QUALITY_DEFENSIVE', 'MULTIFACTOR_QMV',
        'SECTOR_INDUSTRY_MOMENTUM', 'SHORT_TERM_REVERSAL',
        'EARNINGS_DRIFT', 'VALUE_RECOVERY'
    )
    foreach ($market in @('INDIA', 'USA')) {
        $otherMarket = if ($market -eq 'INDIA') { 'USA' } else { 'INDIA' }
        $history = @([ordered]@{
            config_sha256 = 'd' * 64
            decision_at = '2026-12-03T15:59:00+00:00'
            disposition = 'NO_TRADE'
            fresh_until = $null
            input_sha256 = $null
            label = 'UNKNOWN'
            reason = 'AMBIGUOUS_FEATURES'
            session_end = $null
        })
        $regimeReceipt = Json-Text ([ordered]@{
            generated_at = '2026-12-03T15:59:30+00:00'
            market = $market
            postgres_major = 16
            projection = [ordered]@{
                markets = [ordered]@{
                    $market = [ordered]@{
                        eligibility_at_decision = @($eligibilityFamilies | ForEach-Object {
                            [ordered]@{ family = $_; reason = 'REGIME_UNKNOWN' }
                        })
                        freshness = 'UNAVAILABLE'
                        history = $history
                        portfolio_at_decision = [ordered]@{
                            as_of = '2026-12-03T15:59:00+00:00'
                            cash = '898'
                            cash_to_equity = '0.88385826771653543307086614173228346457'
                            commissions = '2'
                            currency = $(if ($market -eq 'INDIA') { 'INR' } else { 'USD' })
                            drawdown = '0'
                            equity = '1016'
                            gross_pnl = '18'
                            gross_to_equity = '0.34842519685039370078740157480314960630'
                            long_gross_exposure = '236'
                            max_exit_bars_at_observed_volume = '0.02'
                            net_exposure = '118'
                            realized_pnl = '0'
                            regime_input_sha256 = $null
                            scope_sha256 = 'e' * 64
                            sectors = @([ordered]@{
                                sector = 'TECHNOLOGY'
                                long_exposure = '236'
                                short_exposure = '118'
                            })
                            short_gross_exposure = '118'
                            total_pnl = '16'
                            unrealized_pnl = '18'
                        }
                    }
                    $otherMarket = [ordered]@{
                        freshness = 'UNAVAILABLE'
                        history = @()
                    }
                }
                schema = 'hope.dashboard.synthetic-regimes.v1'
            }
            schema = 'hope.synthetic-regime-receipt.v1'
            source_commit = $sourceCommit
            tested_commit = $testedCommit
        })
        $regimeEvidence[$market] = [ordered]@{
            receipt = $regimeReceipt
            sha256 = Get-Sha256Hex ($utf8.GetBytes($regimeReceipt))
        }

        $marketHoldouts = [ordered]@{}
        foreach ($hypothesis in $hypotheses) {
            $holdoutScope = $holdoutScopes[$hypothesis]
            $study = Json-Text ([ordered]@{
                folds = @()
                hypothesis = $hypothesis
                market = $market
                minimum_completed_trades = 2
                regime = $holdoutScope[0]
                sample_sufficient = $false
                schema = 'hope.research.synthetic-hypothesis-evidence.v1'
                strategy_family = $holdoutScope[1]
                study_sha256 = 'c' * 64
            })
            $marketHoldouts[$hypothesis] = [ordered]@{
                evidence = $study
                sha256 = Get-Sha256Hex ($utf8.GetBytes($study))
                source_commit = $sourceCommit
                tested_commit = $testedCommit
            }
        }
        $holdoutEvidence[$market] = $marketHoldouts

        $marketRankings = [ordered]@{}
        foreach ($regime in $regimes) {
            $expectedHypothesis = @{
                BULL_TREND = 'BREAKOUT'
                BEAR_TREND = 'DEFENSIVE_RELATIVE_STRENGTH'
                SIDEWAYS = 'RSI2_REVERSAL'
                RECOVERY = 'RELATIVE_STRENGTH_RECOVERY'
            }[$regime]
            $expectedFamily = @{
                BULL_TREND = 'TIME_SERIES_TREND'
                BEAR_TREND = 'LOW_VOLATILITY_DEFENSIVE'
                SIDEWAYS = 'SHORT_TERM_REVERSAL'
                RECOVERY = 'CROSS_SECTIONAL_MOMENTUM'
            }[$regime]
            $studyTexts = @()
            $studyIdentities = @()
            $candidates = @()
            foreach ($marker in @('a', 'b')) {
                $studyIdentity = $marker * 64
                $study = Json-Text ([ordered]@{
                    folds = @([ordered]@{
                        bars_sha256 = 'c' * 64
                        decisions = @()
                        end = '2026-12-01T01:00:00+00:00'
                        fills = @()
                        measurements = [ordered]@{
                            commissions = '0'
                            completed_trades = '2'
                            decisions = '2'
                            drawdown = '0.10'
                            executed_slippage = '0'
                            fills = '2'
                            gross_pnl = '0'
                            gross_profit_factor = $null
                            matched_trade_lots = '2'
                            missing_regime_decisions = '0'
                            net_pnl = '0'
                            net_profit_factor = $null
                            open_quantity = '0'
                            peak_gross_exposure = '0'
                            pending_orders = '0'
                            return_over_cash = $(if ($marker -eq 'a') { '0.08' } else { '0.04' })
                        }
                        start = '2026-12-01T00:00:00+00:00'
                        trace = @()
                    })
                    hypothesis = $expectedHypothesis
                    market = $market
                    minimum_completed_trades = 1
                    regime = $regime
                    sample_sufficient = $true
                    schema = 'hope.research.synthetic-hypothesis-evidence.v1'
                    strategy_family = $expectedFamily
                    study_sha256 = $studyIdentity
                })
                $studyTexts += $study
                $studyIdentities += $studyIdentity
                $candidates += [ordered]@{
                    completed_trades = 2
                    evidence_sha256 = Get-Sha256Hex ($utf8.GetBytes($study))
                    hypothesis = $expectedHypothesis
                    maximum_drawdown = '0.10'
                    rank = $candidates.Count + 1
                    strategy_family = $expectedFamily
                    study_sha256 = $studyIdentity
                    total_return = $(if ($marker -eq 'a') { '0.08' } else { '0.04' })
                    worst_fold_return = $(if ($marker -eq 'a') { '0.08' } else { '0.04' })
                }
            }
            $policy = Json-Text ([ordered]@{
                currency = $(if ($market -eq 'INDIA') { 'INR' } else { 'USD' })
                expected_study_sha256s = $studyIdentities
                market = $market
                minimum_completed_trades = 1
                minimum_folds = 1
                regime = $regime
                schema = 'hope.research.regime-ranking-policy.v1'
            })
            $policySha = Get-Sha256Hex ($utf8.GetBytes($policy))
            $result = Json-Text ([ordered]@{
                candidates = $candidates
                currency = $(if ($market -eq 'INDIA') { 'INR' } else { 'USD' })
                market = $market
                policy_sha256 = $policySha
                regime = $regime
                research_only = $true
                schema = 'hope.research.regime-ranking-result.v1'
            })
            $ranking = Json-Text ([ordered]@{
                policy = $policy
                policy_sha256 = $policySha
                research_only = $true
                result = $result
                result_sha256 = Get-Sha256Hex ($utf8.GetBytes($result))
                schema = 'hope.research.regime-ranking-receipt.v1'
                source_commit = $sourceCommit
                studies = $studyTexts
                tested_commit = $testedCommit
            })
            $marketRankings[$regime] = [ordered]@{
                receipt = $ranking
                sha256 = Get-Sha256Hex ($utf8.GetBytes($ranking))
            }
        }
        $rankingEvidence[$market] = $marketRankings
    }
    return Json-Text ([ordered]@{
        holdout_evidence = $holdoutEvidence
        manifest = $manifest
        ranking_evidence = $rankingEvidence
        receipts = $receipts
        regime_evidence = $regimeEvidence
        schema = 'hope.synthetic-preview.v1'
    })
}

function Set-PublicationEvidence($Publication, $Evidence) {
    $raw = if ($Evidence -is [string]) { $Evidence } else { Json-Text $Evidence }
    $Publication.evidence = $raw
    $Publication.sha256 = Get-Sha256Hex ($utf8.GetBytes($raw))
    Set-Metrics $Publication $Publication.sha256
}

function New-Publication {
    $evidence = New-ResearchEvidence
    $evidenceSha = Get-Sha256Hex ($utf8.GetBytes($evidence))
    $value = [ordered]@{
        source = $sourceCommit
        tested = $testedCommit
        state = 'CURRENT'
        slot = 1
        research_started_at = '2026-12-03T15:59:00+00:00'
        research_finished_at = '2026-12-03T15:59:30+00:00'
        postgres_major = '16'
        evidence = $evidence
        sha256 = $evidenceSha
        metrics = ''
        metrics_sha256 = ''
    }
    Set-Metrics $value $evidenceSha
    return $value
}

function Assert-Rejected([string] $Name, $Publication, [string] $Message) {
    try {
        Confirm-DashboardPublicationBytes (Encode-Json $Publication) `
            $sourceCommit $testedCommit 390 $now | Out-Null
    }
    catch {
        if ($_.Exception.Message -cne $Message) {
            throw "$Name returned '$($_.Exception.Message)', expected '$Message'."
        }
        Write-Host "PASS $Name"
        return
    }
    throw "$Name unexpectedly passed."
}

$overDepthRaw = '{"value":' + ('[' * 33) + 'null' + (']' * 33) + '}'
try {
    Convert-JsonObject $overDepthRaw 'Authenticated JSON nesting exceeds the limit.' |
        Out-Null
}
catch {
    if ($_.Exception.Message -cne 'Authenticated JSON nesting exceeds the limit.') {
        throw
    }
    Write-Host 'PASS over-depth authenticated JSON'
    $overDepthRaw = $null
}
if ($null -ne $overDepthRaw) {
    throw 'over-depth authenticated JSON unexpectedly passed.'
}

$bounded = [System.IO.MemoryStream]::new($utf8.GetBytes('12345678'))
try {
    $boundedResult = Read-BoundedStreamBytes $bounded 8 `
        ([System.Threading.CancellationToken]::None)
    if ($utf8.GetString($boundedResult) -cne '12345678') {
        throw 'bounded response returned different bytes.'
    }
}
finally {
    $bounded.Dispose()
}
Write-Host 'PASS exact-size bounded response'

$oversized = [System.IO.MemoryStream]::new($utf8.GetBytes('123456789'))
$oversizedRejected = $false
try {
    try {
        Read-BoundedStreamBytes $oversized 8 `
            ([System.Threading.CancellationToken]::None) | Out-Null
    }
    catch {
        if ($_.Exception.Message -cne 'Dashboard response exceeds the approved size limit.') {
            throw
        }
        Write-Host 'PASS chunked oversized response'
        $oversizedRejected = $true
    }
    if (-not $oversizedRejected) {
        throw 'chunked oversized response unexpectedly passed.'
    }
}
finally {
    $oversized.Dispose()
}

$empty = [System.IO.MemoryStream]::new()
$emptyRejected = $false
try {
    try {
        Read-BoundedStreamBytes $empty 8 `
            ([System.Threading.CancellationToken]::None) | Out-Null
    }
    catch {
        if ($_.Exception.Message -cne 'Dashboard response has an invalid size.') {
            throw
        }
        Write-Host 'PASS empty streamed response'
        $emptyRejected = $true
    }
    if (-not $emptyRejected) {
        throw 'empty streamed response unexpectedly passed.'
    }
}
finally {
    $empty.Dispose()
}

$valid = New-Publication
$result = Confirm-DashboardPublicationBytes (Encode-Json $valid) `
    $sourceCommit $testedCommit 390 $now
if ($result.Slot -ne 1 -or $result.AgeSeconds -ne 30) {
    throw 'valid publication returned the wrong authenticated identity.'
}
Write-Host 'PASS valid publication'

$escapedDuplicatePublication = $utf8.GetString((Encode-Json (New-Publication)))
$escapedDuplicatePublication = $escapedDuplicatePublication.Replace(
    '{"source":',
    ('{"\u0073ource":"' + ('c' * 40) + '","source":')
)
try {
    Confirm-DashboardPublicationBytes ($utf8.GetBytes($escapedDuplicatePublication)) `
        $sourceCommit $testedCommit 390 $now | Out-Null
}
catch {
    if ($_.Exception.Message -cne 'Dashboard publication schema mismatch.') {
        throw
    }
    Write-Host 'PASS escaped duplicate publication field'
    $escapedDuplicatePublication = $null
}
if ($null -ne $escapedDuplicatePublication) {
    throw 'escaped duplicate publication field unexpectedly passed.'
}

$escapedDuplicateMetrics = New-Publication
$escapedDuplicateMetrics.metrics = $escapedDuplicateMetrics.metrics.Replace(
    '{"evidence_sha256":',
    ('{"\u0065vidence_sha256":"' + ('f' * 64) + '","evidence_sha256":')
)
$escapedDuplicateMetrics.metrics_sha256 = Get-Sha256Hex (
    $utf8.GetBytes($escapedDuplicateMetrics.metrics)
)
Assert-Rejected 'escaped duplicate metrics field' $escapedDuplicateMetrics `
    'Dashboard metrics are not valid JSON.'

$stale = New-Publication
$stale.research_started_at = '2026-12-03T15:49:00+00:00'
$stale.research_finished_at = '2026-12-03T15:50:00+00:00'
Assert-Rejected 'stale publication' $stale 'Dashboard publication is stale.'

$future = New-Publication
$future.research_started_at = '2026-12-03T16:00:10+00:00'
$future.research_finished_at = '2026-12-03T16:00:20+00:00'
Assert-Rejected 'future publication' $future 'Dashboard publication is stale.'

$wrongSource = New-Publication
$wrongSource.source = 'c' * 40
Assert-Rejected 'wrong source' $wrongSource 'Dashboard publication identity mismatch.'

$wrongTested = New-Publication
$wrongTested.tested = 'c' * 40
Assert-Rejected 'wrong tested commit' $wrongTested 'Dashboard publication identity mismatch.'

$failed = New-Publication
$failed.state = 'FAILED'
Assert-Rejected 'failed publication' $failed 'Dashboard publication is not CURRENT.'

$badEvidence = New-Publication
$badEvidence.evidence = '{"receipts":["tampered"]}'
Assert-Rejected 'tampered evidence' $badEvidence 'Dashboard evidence digest mismatch.'

$badMetrics = New-Publication
$badMetrics.metrics = '{"tampered":true}'
Assert-Rejected 'tampered metrics' $badMetrics 'Dashboard metrics digest mismatch.'

$unbound = New-Publication
Set-Metrics $unbound ('d' * 64)
Assert-Rejected 'unbound metrics' $unbound 'Dashboard metrics are not bound to evidence.'

$incomplete = New-Publication
Set-Metrics $incomplete $incomplete.sha256 $caseNames[0..4]
Assert-Rejected 'incomplete receipt set' $incomplete 'Dashboard receipt set mismatch.'

$missingBull = New-Publication
$missingBullEvidence = $missingBull.evidence | ConvertFrom-Json
$missingBullEvidence.ranking_evidence.INDIA.PSObject.Properties.Remove('BULL_TREND')
Set-PublicationEvidence $missingBull $missingBullEvidence
Assert-Rejected 'missing bull ranking' $missingBull 'Dashboard ranking regime set mismatch.'

$missingRegimeMarkets = New-Publication
$missingRegimeEvidence = $missingRegimeMarkets.evidence | ConvertFrom-Json
$missingRegimeBound = $missingRegimeEvidence.regime_evidence.INDIA
$missingRegimeReceipt = $missingRegimeBound.receipt | ConvertFrom-Json
$missingRegimeReceipt.projection.PSObject.Properties.Remove('markets')
$missingRegimeBound.receipt = Json-Text $missingRegimeReceipt
$missingRegimeBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($missingRegimeBound.receipt)
)
Set-PublicationEvidence $missingRegimeMarkets $missingRegimeEvidence
Assert-Rejected 'missing regime markets' $missingRegimeMarkets `
    'Dashboard regime projection mismatch.'

$invalidRegimeHistory = New-Publication
$invalidRegimeEvidence = $invalidRegimeHistory.evidence | ConvertFrom-Json
$invalidRegimeBound = $invalidRegimeEvidence.regime_evidence.USA
$invalidRegimeReceipt = $invalidRegimeBound.receipt | ConvertFrom-Json
$invalidRegimeReceipt.projection.markets.USA.history[0].config_sha256 = 'invalid'
$invalidRegimeBound.receipt = Json-Text $invalidRegimeReceipt
$invalidRegimeBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($invalidRegimeBound.receipt)
)
Set-PublicationEvidence $invalidRegimeHistory $invalidRegimeEvidence
Assert-Rejected 'invalid regime history digest' $invalidRegimeHistory `
    'Dashboard regime projection mismatch.'

$nonIsoRegimeTimestamp = New-Publication
$nonIsoTimestampEvidence = $nonIsoRegimeTimestamp.evidence | ConvertFrom-Json
$nonIsoTimestampBound = $nonIsoTimestampEvidence.regime_evidence.USA
$nonIsoTimestampReceipt = $nonIsoTimestampBound.receipt | ConvertFrom-Json
$nonIsoTimestampReceipt.projection.markets.USA.history[0].decision_at = `
    '2026/12/03 15:59:00+00:00'
$nonIsoTimestampBound.receipt = Json-Text $nonIsoTimestampReceipt
$nonIsoTimestampBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($nonIsoTimestampBound.receipt)
)
Set-PublicationEvidence $nonIsoRegimeTimestamp $nonIsoTimestampEvidence
Assert-Rejected 'non-ISO regime timestamp' $nonIsoRegimeTimestamp `
    'Dashboard regime projection mismatch.'

$nonCanonicalRawTimestamp = New-Publication
$nonCanonicalRawEvidence = $nonCanonicalRawTimestamp.evidence | ConvertFrom-Json
$nonCanonicalRawBound = $nonCanonicalRawEvidence.regime_evidence.INDIA
$nonCanonicalRawReceipt = $nonCanonicalRawBound.receipt | ConvertFrom-Json
$nonCanonicalRawReceipt.generated_at = '2026-12-03T16:00:00.0000000+00:00'
$nonCanonicalRawBound.receipt = Json-Text $nonCanonicalRawReceipt
$nonCanonicalRawBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($nonCanonicalRawBound.receipt)
)
Set-PublicationEvidence $nonCanonicalRawTimestamp $nonCanonicalRawEvidence
Assert-Rejected 'non-canonical raw regime timestamp' $nonCanonicalRawTimestamp `
    'Dashboard regime projection mismatch.'

$futureRegimeReceipt = New-Publication
$futureRegimeEvidence = $futureRegimeReceipt.evidence | ConvertFrom-Json
$futureRegimeBound = $futureRegimeEvidence.regime_evidence.USA
$futureRegime = $futureRegimeBound.receipt | ConvertFrom-Json
$futureRegime.generated_at = '2026-12-03T16:00:01+00:00'
$futureRegimeBound.receipt = Json-Text $futureRegime
$futureRegimeBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($futureRegimeBound.receipt)
)
Set-PublicationEvidence $futureRegimeReceipt $futureRegimeEvidence
Assert-Rejected 'future regime receipt' $futureRegimeReceipt `
    'Dashboard regime projection mismatch.'

$incorrectRegimeFreshness = New-Publication
$incorrectFreshnessEvidence = $incorrectRegimeFreshness.evidence | ConvertFrom-Json
$incorrectFreshnessBound = $incorrectFreshnessEvidence.regime_evidence.USA
$incorrectFreshnessReceipt = $incorrectFreshnessBound.receipt | ConvertFrom-Json
$incorrectFreshnessReceipt.projection.markets.USA.freshness = 'CURRENT'
$incorrectFreshnessBound.receipt = Json-Text $incorrectFreshnessReceipt
$incorrectFreshnessBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($incorrectFreshnessBound.receipt)
)
Set-PublicationEvidence $incorrectRegimeFreshness $incorrectFreshnessEvidence
Assert-Rejected 'incorrect regime freshness' $incorrectRegimeFreshness `
    'Dashboard regime projection mismatch.'

$duplicateRegimeField = New-Publication
$duplicateFieldEvidence = $duplicateRegimeField.evidence | ConvertFrom-Json
$duplicateFieldBound = $duplicateFieldEvidence.regime_evidence.USA
$duplicateFieldBound.receipt = $duplicateFieldBound.receipt.Replace(
    '{"generated_at":',
    '{"schema":"hope.synthetic-regime-receipt.v1","generated_at":'
)
$duplicateFieldBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($duplicateFieldBound.receipt)
)
Set-PublicationEvidence $duplicateRegimeField $duplicateFieldEvidence
Assert-Rejected 'duplicate regime receipt field' $duplicateRegimeField `
    'Dashboard regime evidence mismatch.'

$caseCollidingRegimeField = New-Publication
$caseCollisionEvidence = $caseCollidingRegimeField.evidence | ConvertFrom-Json
$caseCollisionBound = $caseCollisionEvidence.regime_evidence.USA
$caseCollisionBound.receipt = $caseCollisionBound.receipt.Replace(
    '{"generated_at":',
    '{"Schema":"hope.synthetic-regime-receipt.v1","generated_at":'
)
$caseCollisionBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($caseCollisionBound.receipt)
)
Set-PublicationEvidence $caseCollidingRegimeField $caseCollisionEvidence
Assert-Rejected 'case-colliding regime receipt field' $caseCollidingRegimeField `
    'Dashboard regime evidence mismatch.'

$tamperedRegimeEligibility = New-Publication
$tamperedEligibilityEvidence = $tamperedRegimeEligibility.evidence | ConvertFrom-Json
$tamperedEligibilityBound = $tamperedEligibilityEvidence.regime_evidence.INDIA
$tamperedEligibilityReceipt = $tamperedEligibilityBound.receipt | ConvertFrom-Json
$tamperedEligibilityReceipt.projection.markets.INDIA.eligibility_at_decision[0].reason = `
    'ELIGIBLE_FOR_RESEARCH'
$tamperedEligibilityBound.receipt = Json-Text $tamperedEligibilityReceipt
$tamperedEligibilityBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($tamperedEligibilityBound.receipt)
)
Set-PublicationEvidence $tamperedRegimeEligibility $tamperedEligibilityEvidence
Assert-Rejected 'tampered regime eligibility' $tamperedRegimeEligibility `
    'Dashboard regime projection mismatch.'

$invalidRegimePortfolio = New-Publication
$invalidPortfolioEvidence = $invalidRegimePortfolio.evidence | ConvertFrom-Json
$invalidPortfolioBound = $invalidPortfolioEvidence.regime_evidence.INDIA
$invalidPortfolioReceipt = $invalidPortfolioBound.receipt | ConvertFrom-Json
$invalidPortfolioReceipt.projection.markets.INDIA.portfolio_at_decision.scope_sha256 = `
    'invalid'
$invalidPortfolioBound.receipt = Json-Text $invalidPortfolioReceipt
$invalidPortfolioBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($invalidPortfolioBound.receipt)
)
Set-PublicationEvidence $invalidRegimePortfolio $invalidPortfolioEvidence
Assert-Rejected 'invalid regime portfolio scope' $invalidRegimePortfolio `
    'Dashboard regime projection mismatch.'

$invalidRegimePortfolioCash = New-Publication
$invalidPortfolioCashEvidence = $invalidRegimePortfolioCash.evidence | ConvertFrom-Json
$invalidPortfolioCashBound = $invalidPortfolioCashEvidence.regime_evidence.USA
$invalidPortfolioCashReceipt = $invalidPortfolioCashBound.receipt | ConvertFrom-Json
$invalidPortfolioCashReceipt.projection.markets.USA.portfolio_at_decision.cash = `
    'not-a-number'
$invalidPortfolioCashBound.receipt = Json-Text $invalidPortfolioCashReceipt
$invalidPortfolioCashBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($invalidPortfolioCashBound.receipt)
)
Set-PublicationEvidence $invalidRegimePortfolioCash $invalidPortfolioCashEvidence
Assert-Rejected 'invalid regime portfolio cash' $invalidRegimePortfolioCash `
    'Dashboard regime projection mismatch.'

$unreconciledRegimePortfolio = New-Publication
$unreconciledPortfolioEvidence = $unreconciledRegimePortfolio.evidence | ConvertFrom-Json
$unreconciledPortfolioBound = $unreconciledPortfolioEvidence.regime_evidence.INDIA
$unreconciledPortfolioReceipt = $unreconciledPortfolioBound.receipt | ConvertFrom-Json
$unreconciledPortfolioReceipt.projection.markets.INDIA.portfolio_at_decision.net_exposure = `
    '1'
$unreconciledPortfolioBound.receipt = Json-Text $unreconciledPortfolioReceipt
$unreconciledPortfolioBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($unreconciledPortfolioBound.receipt)
)
Set-PublicationEvidence $unreconciledRegimePortfolio $unreconciledPortfolioEvidence
Assert-Rejected 'unreconciled regime portfolio' $unreconciledRegimePortfolio `
    'Dashboard regime projection mismatch.'

$unreconciledRegimePortfolioRatio = New-Publication
$unreconciledRatioEvidence = $unreconciledRegimePortfolioRatio.evidence | ConvertFrom-Json
$unreconciledRatioBound = $unreconciledRatioEvidence.regime_evidence.USA
$unreconciledRatioReceipt = $unreconciledRatioBound.receipt | ConvertFrom-Json
$unreconciledRatioReceipt.projection.markets.USA.portfolio_at_decision.gross_to_equity = `
    '0.3'
$unreconciledRatioBound.receipt = Json-Text $unreconciledRatioReceipt
$unreconciledRatioBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($unreconciledRatioBound.receipt)
)
Set-PublicationEvidence $unreconciledRegimePortfolioRatio $unreconciledRatioEvidence
Assert-Rejected 'unreconciled regime portfolio ratio' `
    $unreconciledRegimePortfolioRatio 'Dashboard regime projection mismatch.'

$unroundedRegimePortfolioArithmetic = New-Publication
$unroundedArithmeticEvidence = $unroundedRegimePortfolioArithmetic.evidence | ConvertFrom-Json
$unroundedArithmeticBound = $unroundedArithmeticEvidence.regime_evidence.USA
$unroundedArithmeticReceipt = $unroundedArithmeticBound.receipt | ConvertFrom-Json
$unroundedArithmeticPortfolio = `
    $unroundedArithmeticReceipt.projection.markets.USA.portfolio_at_decision
$unroundedArithmeticPortfolio.realized_pnl = `
    '12345678901234567890123456789012345678'
$unroundedArithmeticPortfolio.unrealized_pnl = '0.5'
$unroundedArithmeticPortfolio.gross_pnl = `
    '12345678901234567890123456789012345678.5'
$unroundedArithmeticPortfolio.total_pnl = `
    '12345678901234567890123456789012345676.5'
$unroundedArithmeticBound.receipt = Json-Text $unroundedArithmeticReceipt
$unroundedArithmeticBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($unroundedArithmeticBound.receipt)
)
Set-PublicationEvidence $unroundedRegimePortfolioArithmetic `
    $unroundedArithmeticEvidence
Assert-Rejected 'unrounded regime portfolio arithmetic' `
    $unroundedRegimePortfolioArithmetic 'Dashboard regime projection mismatch.'

$crossedHoldout = New-Publication
$crossedHoldoutEvidence = $crossedHoldout.evidence | ConvertFrom-Json
$crossedHoldoutBound = $crossedHoldoutEvidence.holdout_evidence.INDIA.BREAKOUT
$crossedHoldoutStudy = $crossedHoldoutBound.evidence | ConvertFrom-Json
$crossedHoldoutStudy.regime = 'SIDEWAYS'
$crossedHoldoutStudy.strategy_family = 'SHORT_TERM_REVERSAL'
$crossedHoldoutBound.evidence = Json-Text $crossedHoldoutStudy
$crossedHoldoutBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($crossedHoldoutBound.evidence)
)
Set-PublicationEvidence $crossedHoldout $crossedHoldoutEvidence
Assert-Rejected 'crossed holdout scope' $crossedHoldout `
    'Dashboard holdout evidence mismatch.'

$tamperedRanking = New-Publication
$tamperedRankingEvidence = $tamperedRanking.evidence | ConvertFrom-Json
$tamperedRankingEvidence.ranking_evidence.USA.SIDEWAYS.receipt += ' '
Set-PublicationEvidence $tamperedRanking $tamperedRankingEvidence
Assert-Rejected 'tampered sideways ranking' $tamperedRanking 'Dashboard ranking evidence mismatch.'

$detachedPolicy = New-Publication
$detachedPolicyEvidence = $detachedPolicy.evidence | ConvertFrom-Json
$detachedPolicyBound = $detachedPolicyEvidence.ranking_evidence.INDIA.BEAR_TREND
$detachedPolicyRanking = $detachedPolicyBound.receipt | ConvertFrom-Json
$detachedPolicyResult = $detachedPolicyRanking.result | ConvertFrom-Json
$detachedPolicyResult.policy_sha256 = 'd' * 64
$detachedPolicyRanking.result = Json-Text $detachedPolicyResult
$detachedPolicyRanking.result_sha256 = Get-Sha256Hex (
    $utf8.GetBytes($detachedPolicyRanking.result)
)
$detachedPolicyBound.receipt = Json-Text $detachedPolicyRanking
$detachedPolicyBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($detachedPolicyBound.receipt)
)
Set-PublicationEvidence $detachedPolicy $detachedPolicyEvidence
Assert-Rejected 'detached ranking policy' $detachedPolicy 'Dashboard ranking evidence mismatch.'

$emptyRanking = New-Publication
$emptyRankingEvidence = $emptyRanking.evidence | ConvertFrom-Json
$emptyRankingBound = $emptyRankingEvidence.ranking_evidence.INDIA.BULL_TREND
$emptyRankingReceipt = $emptyRankingBound.receipt | ConvertFrom-Json
$emptyRankingPolicy = $emptyRankingReceipt.policy | ConvertFrom-Json
$emptyRankingResult = $emptyRankingReceipt.result | ConvertFrom-Json
$emptyRankingPolicy.expected_study_sha256s = @()
$emptyRankingResult.candidates = @()
$emptyRankingReceipt.policy = Json-Text $emptyRankingPolicy
$emptyRankingReceipt.policy_sha256 = Get-Sha256Hex (
    $utf8.GetBytes($emptyRankingReceipt.policy)
)
$emptyRankingResult.policy_sha256 = $emptyRankingReceipt.policy_sha256
$emptyRankingReceipt.result = Json-Text $emptyRankingResult
$emptyRankingReceipt.result_sha256 = Get-Sha256Hex (
    $utf8.GetBytes($emptyRankingReceipt.result)
)
$emptyRankingReceipt.studies = @()
$emptyRankingBound.receipt = Json-Text $emptyRankingReceipt
$emptyRankingBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($emptyRankingBound.receipt)
)
Set-PublicationEvidence $emptyRanking $emptyRankingEvidence
Assert-Rejected 'empty ranking inventory' $emptyRanking 'Dashboard ranking evidence mismatch.'

$missingStudy = New-Publication
$missingStudyEvidence = $missingStudy.evidence | ConvertFrom-Json
$missingStudyBound = $missingStudyEvidence.ranking_evidence.USA.RECOVERY
$missingStudyReceipt = $missingStudyBound.receipt | ConvertFrom-Json
$missingStudyReceipt.studies = @($missingStudyReceipt.studies[0])
$missingStudyBound.receipt = Json-Text $missingStudyReceipt
$missingStudyBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($missingStudyBound.receipt)
)
Set-PublicationEvidence $missingStudy $missingStudyEvidence
Assert-Rejected 'missing embedded ranking study' $missingStudy `
    'Dashboard ranking evidence mismatch.'

$reorderedStudies = New-Publication
$reorderedStudiesEvidence = $reorderedStudies.evidence | ConvertFrom-Json
$reorderedStudiesBound = $reorderedStudiesEvidence.ranking_evidence.INDIA.RECOVERY
$reorderedStudiesReceipt = $reorderedStudiesBound.receipt | ConvertFrom-Json
$reorderedStudiesReceipt.studies = @(
    $reorderedStudiesReceipt.studies[1],
    $reorderedStudiesReceipt.studies[0]
)
$reorderedStudiesBound.receipt = Json-Text $reorderedStudiesReceipt
$reorderedStudiesBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($reorderedStudiesBound.receipt)
)
Set-PublicationEvidence $reorderedStudies $reorderedStudiesEvidence
Assert-Rejected 'reordered embedded ranking studies' $reorderedStudies `
    'Dashboard ranking evidence mismatch.'

$emptyFolds = New-Publication
$emptyFoldsEvidence = $emptyFolds.evidence | ConvertFrom-Json
$emptyFoldsBound = $emptyFoldsEvidence.ranking_evidence.USA.BULL_TREND
$emptyFoldsReceipt = $emptyFoldsBound.receipt | ConvertFrom-Json
$emptyFoldsStudy = $emptyFoldsReceipt.studies[0] | ConvertFrom-Json
$emptyFoldsStudy.folds = @()
$emptyFoldsReceipt.studies[0] = Json-Text $emptyFoldsStudy
$emptyFoldsBound.receipt = Json-Text $emptyFoldsReceipt
$emptyFoldsBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($emptyFoldsBound.receipt)
)
Set-PublicationEvidence $emptyFolds $emptyFoldsEvidence
Assert-Rejected 'insufficient ranking folds' $emptyFolds `
    'Dashboard ranking evidence mismatch.'

$detachedMetrics = New-Publication
$detachedMetricsEvidence = $detachedMetrics.evidence | ConvertFrom-Json
$detachedMetricsBound = $detachedMetricsEvidence.ranking_evidence.USA.RECOVERY
$detachedMetricsReceipt = $detachedMetricsBound.receipt | ConvertFrom-Json
$detachedMetricsStudy = $detachedMetricsReceipt.studies[0] | ConvertFrom-Json
$detachedMetricsStudy.folds[0].measurements.return_over_cash = '99'
$detachedMetricsReceipt.studies[0] = Json-Text $detachedMetricsStudy
$detachedMetricsResult = $detachedMetricsReceipt.result | ConvertFrom-Json
$detachedMetricsResult.candidates[0].evidence_sha256 = Get-Sha256Hex (
    $utf8.GetBytes($detachedMetricsReceipt.studies[0])
)
$detachedMetricsReceipt.result = Json-Text $detachedMetricsResult
$detachedMetricsReceipt.result_sha256 = Get-Sha256Hex (
    $utf8.GetBytes($detachedMetricsReceipt.result)
)
$detachedMetricsBound.receipt = Json-Text $detachedMetricsReceipt
$detachedMetricsBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($detachedMetricsBound.receipt)
)
Set-PublicationEvidence $detachedMetrics $detachedMetricsEvidence
Assert-Rejected 'detached ranking metrics' $detachedMetrics `
    'Dashboard ranking evidence mismatch.'

$detachedCandidate = New-Publication
$detachedCandidateEvidence = $detachedCandidate.evidence | ConvertFrom-Json
$detachedCandidateBound = $detachedCandidateEvidence.ranking_evidence.INDIA.SIDEWAYS
$detachedCandidateReceipt = $detachedCandidateBound.receipt | ConvertFrom-Json
$detachedCandidateResult = $detachedCandidateReceipt.result | ConvertFrom-Json
$detachedCandidateResult.candidates[0].evidence_sha256 = 'd' * 64
$detachedCandidateReceipt.result = Json-Text $detachedCandidateResult
$detachedCandidateReceipt.result_sha256 = Get-Sha256Hex (
    $utf8.GetBytes($detachedCandidateReceipt.result)
)
$detachedCandidateBound.receipt = Json-Text $detachedCandidateReceipt
$detachedCandidateBound.sha256 = Get-Sha256Hex (
    $utf8.GetBytes($detachedCandidateBound.receipt)
)
Set-PublicationEvidence $detachedCandidate $detachedCandidateEvidence
Assert-Rejected 'detached candidate evidence' $detachedCandidate `
    'Dashboard ranking evidence mismatch.'

$paperAuthority = New-Publication
$paperAuthorityEvidence = $paperAuthority.evidence | ConvertFrom-Json
$paperAuthorityManifest = $paperAuthorityEvidence.manifest | ConvertFrom-Json
$paperAuthorityManifest.operational_paper = $true
$paperAuthorityEvidence.manifest = Json-Text $paperAuthorityManifest
Set-PublicationEvidence $paperAuthority $paperAuthorityEvidence
Assert-Rejected 'operational PAPER evidence' $paperAuthority 'Dashboard evidence authority mismatch.'

$extraField = New-Publication
$extraField['debug'] = 'not-approved'
Assert-Rejected 'unknown publication field' $extraField 'Dashboard publication schema mismatch.'

Write-Host 'NATIVE_ADVERSARIAL_PUBLICATION_CHECKS_OK'
