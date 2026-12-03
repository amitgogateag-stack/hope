$ErrorActionPreference = 'Stop'
$launcher = (Resolve-Path "$PSScriptRoot/../../tools/windows/Start-HopeDashboard.ps1").Path
. $launcher -InstanceId i-12345678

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
