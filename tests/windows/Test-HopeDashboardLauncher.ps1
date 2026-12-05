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

function New-Publication {
    $evidence = '{"receipts":[]}'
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

$extraField = New-Publication
$extraField['debug'] = 'not-approved'
Assert-Rejected 'unknown publication field' $extraField 'Dashboard publication schema mismatch.'

Write-Host 'NATIVE_ADVERSARIAL_PUBLICATION_CHECKS_OK'
