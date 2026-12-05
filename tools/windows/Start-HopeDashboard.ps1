[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9]{12}$')]
    [string] $ExpectedAccountId,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^i-[0-9a-f]{8,17}$')]
    [string] $InstanceId,

    [ValidatePattern('^[a-z]{2}(?:-gov)?-[a-z]+-[0-9]+$')]
    [string] $Region = 'ap-south-1',

    [ValidateRange(1024, 65535)]
    [int] $RemotePort = 8795,

    [ValidateRange(1024, 65535)]
    [int] $LocalPort = 18795,

    [ValidatePattern('^[0-9a-f]{64}$')]
    [string] $ExpectedPageSha256,

    [ValidatePattern('^[0-9a-f]{40}$')]
    [string] $ExpectedSourceCommit,

    [ValidatePattern('^[0-9a-f]{40}$')]
    [string] $ExpectedTestedCommit,

    [ValidateRange(60, 900)]
    [int] $MaximumPublicationAgeSeconds = 390,

    [ValidateLength(1, 128)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_+=,.@-]*$')]
    [string] $Profile,
    [switch] $CheckOnly,
    [switch] $NoBrowser
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Require-Command([string] $Name) {
    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if ($null -eq $command) {
        throw "Required command is unavailable: $Name"
    }
    return $command
}

function Aws-Arguments([string[]] $Arguments) {
    $result = @()
    if ($Profile) {
        $result += @('--profile', $Profile)
    }
    $result += @('--region', $Region)
    $result += $Arguments
    return $result
}

function Invoke-AwsJson([string[]] $Arguments) {
    $awsArguments = Aws-Arguments -Arguments ($Arguments + @('--output', 'json'))
    $raw = & $script:AwsCommand.Source @awsArguments
    if ($LASTEXITCODE -ne 0) {
        throw "AWS read-only preflight failed: aws $($Arguments -join ' ')"
    }
    return $raw | ConvertFrom-Json
}

function Confirm-AwsAccount([string] $Actual, [string] $Expected) {
    if ($Actual -cne $Expected) {
        throw "AWS account identity mismatch."
    }
}

function Test-LoopbackPortAvailable([int] $Port) {
    $listener = [System.Net.Sockets.TcpListener]::new(
        [System.Net.IPAddress]::Loopback, $Port
    )
    try {
        $listener.Start()
    }
    catch {
        throw "Local loopback port $Port is already in use. Choose -LocalPort explicitly."
    }
    finally {
        $listener.Stop()
    }
}

function Wait-LoopbackPort([int] $Port, [System.Diagnostics.Process] $Session) {
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($Session.HasExited) {
            throw "The SSM session exited before local port $Port became ready."
        }
        $client = [System.Net.Sockets.TcpClient]::new()
        try {
            if ($client.ConnectAsync('127.0.0.1', $Port).Wait(500) -and $client.Connected) {
                return
            }
        }
        catch {
            # The tunnel is not ready yet.
        }
        finally {
            $client.Dispose()
        }
        Start-Sleep -Milliseconds 250
    }
    throw "Timed out waiting for the loopback-only SSM tunnel on port $Port."
}

function Get-Sha256Hex([byte[]] $Bytes) {
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        return ([BitConverter]::ToString($sha256.ComputeHash($Bytes))).Replace('-', '').ToLowerInvariant()
    }
    finally {
        $sha256.Dispose()
    }
}

function Read-BoundedStreamBytes(
    [System.IO.Stream] $Stream,
    [int] $MaximumBytes,
    [System.Threading.CancellationToken] $CancellationToken
) {
    $buffer = [byte[]]::new(65536)
    $output = [System.IO.MemoryStream]::new()
    try {
        while ($true) {
            $read = $Stream.ReadAsync(
                $buffer, 0, $buffer.Length, $CancellationToken
            ).GetAwaiter().GetResult()
            if ($read -eq 0) {
                break
            }
            if ($output.Length + $read -gt $MaximumBytes) {
                throw "Dashboard response exceeds the approved size limit."
            }
            $output.Write($buffer, 0, $read)
        }
        if ($output.Length -eq 0) {
            throw "Dashboard response has an invalid size."
        }
        return ,$output.ToArray()
    }
    finally {
        $output.Dispose()
    }
}

function Read-DashboardBytes(
    [string] $Url,
    [string] $ExpectedMediaType,
    [int] $MaximumBytes
) {
    $handler = [System.Net.Http.HttpClientHandler]::new()
    $handler.AllowAutoRedirect = $false
    $client = [System.Net.Http.HttpClient]::new($handler)
    $deadline = [System.Threading.CancellationTokenSource]::new(
        [TimeSpan]::FromSeconds(10)
    )
    $response = $null
    $stream = $null
    try {
        $response = $client.GetAsync(
            $Url,
            [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead,
            $deadline.Token
        ).GetAwaiter().GetResult()
        if ([int] $response.StatusCode -ne 200) {
            throw "Dashboard returned HTTP $([int] $response.StatusCode), expected 200."
        }
        $contentType = $response.Content.Headers.ContentType
        if ($null -eq $contentType -or $contentType.MediaType -cne $ExpectedMediaType) {
            throw "Dashboard returned an unexpected Content-Type."
        }
        if ($response.Content.Headers.ContentLength -gt $MaximumBytes) {
            throw "Dashboard response exceeds the approved size limit."
        }
        $stream = $response.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
        return Read-BoundedStreamBytes $stream $MaximumBytes $deadline.Token
    }
    catch [System.OperationCanceledException] {
        throw "Dashboard response timed out."
    }
    finally {
        if ($null -ne $stream) {
            $stream.Dispose()
        }
        if ($null -ne $response) {
            $response.Dispose()
        }
        $deadline.Dispose()
        $client.Dispose()
        $handler.Dispose()
    }
}

function Confirm-DashboardPage([string] $Url, [string] $ExpectedSha256) {
    $bytes = Read-DashboardBytes $Url 'text/html' 1048576
    $actual = Get-Sha256Hex $bytes
    if ($actual -cne $ExpectedSha256) {
        throw "Dashboard page SHA-256 mismatch. Expected $ExpectedSha256, received $actual."
    }
    Write-Host "Dashboard page SHA-256 verified: $actual"
}

function Confirm-DashboardPublicationBytes(
    [byte[]] $Bytes,
    [string] $ExpectedSource,
    [string] $ExpectedTested,
    [int] $MaximumAgeSeconds,
    [DateTimeOffset] $Now = [DateTimeOffset]::UtcNow
) {
    try {
        $utf8 = [System.Text.UTF8Encoding]::new($false, $true)
        $rawDocument = $utf8.GetString($Bytes)
        $document = $rawDocument | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        throw "Dashboard publication is not valid UTF-8 JSON."
    }
    $expectedFields = @(
        'evidence', 'metrics', 'metrics_sha256', 'postgres_major',
        'research_finished_at', 'research_started_at', 'sha256', 'slot',
        'source', 'state', 'tested'
    ) | Sort-Object
    $actualFields = @($document.PSObject.Properties.Name) | Sort-Object
    $fieldCountsValid = $true
    foreach ($field in $expectedFields) {
        if ([regex]::Matches($rawDocument, '"' + [regex]::Escape($field) + '"\s*:').Count -ne 1) {
            $fieldCountsValid = $false
        }
    }
    if (-not $fieldCountsValid -or
        ($actualFields -join "`n") -cne ($expectedFields -join "`n")) {
        throw "Dashboard publication schema mismatch."
    }
    if ($document.state -cne 'CURRENT') {
        throw "Dashboard publication is not CURRENT."
    }
    if ($document.source -cne $ExpectedSource -or $document.tested -cne $ExpectedTested) {
        throw "Dashboard publication identity mismatch."
    }
    if (($document.slot -isnot [int] -and $document.slot -isnot [long]) -or $document.slot -lt 0) {
        throw "Dashboard publication slot is invalid."
    }
    if ($document.postgres_major -notin @('16', '17')) {
        throw "Dashboard publication PostgreSQL identity is invalid."
    }
    $started = [DateTimeOffset]::MinValue
    $finished = [DateTimeOffset]::MinValue
    $startedMatch = [regex]::Match(
        $rawDocument, '"research_started_at"\s*:\s*"([^"\\]+)"'
    )
    $finishedMatch = [regex]::Match(
        $rawDocument, '"research_finished_at"\s*:\s*"([^"\\]+)"'
    )
    if (-not $startedMatch.Success -or -not $finishedMatch.Success -or
        -not $startedMatch.Groups[1].Value.EndsWith('+00:00') -or
        -not $finishedMatch.Groups[1].Value.EndsWith('+00:00') -or
        -not [DateTimeOffset]::TryParse(
            $startedMatch.Groups[1].Value,
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::RoundtripKind,
            [ref] $started
        ) -or
        -not [DateTimeOffset]::TryParse(
            $finishedMatch.Groups[1].Value,
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::RoundtripKind,
            [ref] $finished
        ) -or $finished.Offset -ne [TimeSpan]::Zero -or $started -gt $finished) {
        throw "Dashboard publication completion time is invalid."
    }
    $age = ($Now.ToUniversalTime() - $finished.ToUniversalTime()).TotalSeconds
    if ($age -lt 0 -or $age -gt $MaximumAgeSeconds) {
        throw "Dashboard publication is stale."
    }
    if ($document.evidence -isnot [string] -or
        (Get-Sha256Hex ($utf8.GetBytes($document.evidence))) -cne $document.sha256) {
        throw "Dashboard evidence digest mismatch."
    }
    if ($document.metrics -isnot [string] -or
        (Get-Sha256Hex ($utf8.GetBytes($document.metrics))) -cne $document.metrics_sha256) {
        throw "Dashboard metrics digest mismatch."
    }
    try {
        $metrics = $document.metrics | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        throw "Dashboard metrics are not valid JSON."
    }
    $metricFields = @($metrics.PSObject.Properties.Name) | Sort-Object
    if (($metricFields -join "`n") -cne ((@('cases', 'evidence_sha256') | Sort-Object) -join "`n") -or
        $metrics.evidence_sha256 -cne $document.sha256) {
        throw "Dashboard metrics are not bound to evidence."
    }
    $expectedCases = @(
        'SYNTHETIC_LAB_INDIA_FILLED.json',
        'SYNTHETIC_LAB_INDIA_NO_TRADE.json',
        'SYNTHETIC_LAB_INDIA_RISK_BLOCKED.json',
        'SYNTHETIC_LAB_USA_FILLED.json',
        'SYNTHETIC_LAB_USA_NO_TRADE.json',
        'SYNTHETIC_LAB_USA_RISK_BLOCKED.json'
    ) | Sort-Object
    if ($null -eq $metrics.cases -or $metrics.cases -isnot [pscustomobject]) {
        throw "Dashboard receipt set mismatch."
    }
    $actualCases = @($metrics.cases.PSObject.Properties.Name) | Sort-Object
    if (($actualCases -join "`n") -cne ($expectedCases -join "`n")) {
        throw "Dashboard receipt set mismatch."
    }
    return [pscustomobject]@{
        AgeSeconds = [Math]::Floor($age)
        Slot = $document.slot
        EvidenceSha256 = $document.sha256
        MetricsSha256 = $document.metrics_sha256
    }
}

function Confirm-DashboardPublication(
    [string] $BaseUrl,
    [string] $ExpectedSource,
    [string] $ExpectedTested,
    [int] $MaximumAgeSeconds
) {
    $bytes = Read-DashboardBytes ($BaseUrl.TrimEnd('/') + '/current.json') 'application/json' 850000
    $result = Confirm-DashboardPublicationBytes $bytes $ExpectedSource $ExpectedTested $MaximumAgeSeconds
    Write-Host "Dashboard publication verified: slot $($result.Slot), age $($result.AgeSeconds)s"
}

function Start-HopeDashboard {
    $script:AwsCommand = Require-Command 'aws'
    $identity = Invoke-AwsJson -Arguments @('sts', 'get-caller-identity')
    Confirm-AwsAccount $identity.Account $ExpectedAccountId
    $information = Invoke-AwsJson -Arguments @(
        'ssm', 'describe-instance-information',
        '--filters', "Key=InstanceIds,Values=$InstanceId"
    )
    $nodes = @($information.InstanceInformationList)
    if ($nodes.Count -ne 1) {
        throw "SSM did not return exactly one managed node for $InstanceId in $Region."
    }
    $node = $nodes[0]
    if ($node.InstanceId -ne $InstanceId -or $node.PingStatus -ne 'Online') {
        throw "The requested SSM node is not the exact online instance: $InstanceId."
    }

    Write-Host "AWS account: $($identity.Account)"
    Write-Host "Caller ARN:  $($identity.Arn)"
    Write-Host "SSM target:  $($node.InstanceId) ($($node.PlatformName), $($node.PingStatus))"
    Write-Host "Forwarding:   127.0.0.1:$LocalPort -> instance loopback:$RemotePort"

    if ($CheckOnly) {
        Write-Host 'CHECK_ONLY_OK: authentication and exact online SSM target verified.'
        return
    }
    if ([string]::IsNullOrWhiteSpace($ExpectedPageSha256) -or
        [string]::IsNullOrWhiteSpace($ExpectedSourceCommit) -or
        [string]::IsNullOrWhiteSpace($ExpectedTestedCommit)) {
        throw 'Tunnel mode requires -ExpectedPageSha256, -ExpectedSourceCommit and -ExpectedTestedCommit from approved deployment evidence.'
    }

    Require-Command 'session-manager-plugin' | Out-Null
    Test-LoopbackPortAvailable $LocalPort
    $sessionArguments = Aws-Arguments -Arguments @(
        'ssm', 'start-session',
        '--target', $InstanceId,
        '--document-name', 'AWS-StartPortForwardingSession',
        '--parameters', "portNumber=$RemotePort,localPortNumber=$LocalPort"
    )
    $session = Start-Process -FilePath $script:AwsCommand.Source `
        -ArgumentList $sessionArguments -PassThru -NoNewWindow

    try {
        Wait-LoopbackPort $LocalPort $session
        $url = "http://127.0.0.1:$LocalPort/"
        Confirm-DashboardPage $url $ExpectedPageSha256
        Confirm-DashboardPublication $url $ExpectedSourceCommit $ExpectedTestedCommit $MaximumPublicationAgeSeconds
        Write-Host "Dashboard tunnel ready: $url"
        if (-not $NoBrowser) {
            Start-Process $url
        }
        Write-Host 'Keep this window open. Press Ctrl+C to close the tunnel.'
        Wait-Process -Id $session.Id
    }
    finally {
        if (-not $session.HasExited) {
            Stop-Process -Id $session.Id
        }
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    Start-HopeDashboard
}
