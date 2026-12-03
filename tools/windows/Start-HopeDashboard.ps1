[CmdletBinding()]
param(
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

function Confirm-DashboardPage([string] $Url, [string] $ExpectedSha256) {
    $handler = [System.Net.Http.HttpClientHandler]::new()
    $handler.AllowAutoRedirect = $false
    $client = [System.Net.Http.HttpClient]::new($handler)
    $client.Timeout = [TimeSpan]::FromSeconds(10)
    try {
        $response = $client.GetAsync($Url).GetAwaiter().GetResult()
        if ([int] $response.StatusCode -ne 200) {
            throw "Dashboard returned HTTP $([int] $response.StatusCode), expected 200."
        }
        $contentType = $response.Content.Headers.ContentType
        if ($null -eq $contentType -or $contentType.MediaType -ne 'text/html') {
            throw "Dashboard returned an unexpected Content-Type."
        }
        $bytes = $response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
        $sha256 = [System.Security.Cryptography.SHA256]::Create()
        try {
            $actual = ([BitConverter]::ToString($sha256.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant()
        }
        finally {
            $sha256.Dispose()
        }
        if ($actual -cne $ExpectedSha256) {
            throw "Dashboard page SHA-256 mismatch. Expected $ExpectedSha256, received $actual."
        }
        Write-Host "Dashboard page SHA-256 verified: $actual"
    }
    finally {
        $client.Dispose()
        $handler.Dispose()
    }
}

$script:AwsCommand = Require-Command 'aws'
$identity = Invoke-AwsJson -Arguments @('sts', 'get-caller-identity')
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
if ([string]::IsNullOrWhiteSpace($ExpectedPageSha256)) {
    throw 'Tunnel mode requires -ExpectedPageSha256 from approved deployment evidence.'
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
