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

function Confirm-ExactFields($Value, [string[]] $Expected, [string] $Message) {
    if ($null -eq $Value -or $Value -isnot [pscustomobject]) {
        throw $Message
    }
    $actual = @($Value.PSObject.Properties.Name) | Sort-Object
    $wanted = @($Expected) | Sort-Object
    if (($actual -join "`n") -cne ($wanted -join "`n")) {
        throw $Message
    }
}

function Confirm-UniqueJsonProperties(
    [System.Text.Json.JsonElement] $Element,
    [string] $Message
) {
    if ($Element.ValueKind -eq [System.Text.Json.JsonValueKind]::Object) {
        $names = [System.Collections.Generic.HashSet[string]]::new(
            [System.StringComparer]::OrdinalIgnoreCase
        )
        foreach ($property in $Element.EnumerateObject()) {
            if (-not $names.Add($property.Name)) {
                throw $Message
            }
            Confirm-UniqueJsonProperties $property.Value $Message
        }
    }
    elseif ($Element.ValueKind -eq [System.Text.Json.JsonValueKind]::Array) {
        foreach ($item in $Element.EnumerateArray()) {
            Confirm-UniqueJsonProperties $item $Message
        }
    }
}

function Convert-JsonObject([string] $Raw, [string] $Message) {
    $document = $null
    try {
        $options = [System.Text.Json.JsonDocumentOptions]::new()
        $options.MaxDepth = 32
        $options.CommentHandling = [System.Text.Json.JsonCommentHandling]::Disallow
        $options.AllowTrailingCommas = $false
        $document = [System.Text.Json.JsonDocument]::Parse($Raw, $options)
        Confirm-UniqueJsonProperties $document.RootElement $Message
        $value = $Raw | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        throw $Message
    }
    finally {
        if ($null -ne $document) {
            $document.Dispose()
        }
    }
    if ($null -eq $value -or $value -isnot [pscustomobject]) {
        throw $Message
    }
    return $value
}

function Convert-RankingDecimal($Value, [string] $Message) {
    if ($Value -isnot [string] -or $Value.Length -gt 256) {
        throw $Message
    }
    $parsed = [decimal]::Zero
    if (-not [decimal]::TryParse(
            $Value,
            [Globalization.NumberStyles]::Float,
            [Globalization.CultureInfo]::InvariantCulture,
            [ref]$parsed
        )) {
        throw $Message
    }
    return $parsed
}

function Compare-RankingOrder($Left, $Right) {
    foreach ($comparison in @(
            [decimal]::Compare($Right.Worst, $Left.Worst),
            [decimal]::Compare($Right.Total, $Left.Total),
            [decimal]::Compare($Left.Drawdown, $Right.Drawdown),
            [decimal]::Compare($Right.Completed, $Left.Completed)
        )) {
        if ($comparison -ne 0) {
            return $comparison
        }
    }
    return [string]::CompareOrdinal($Left.Identity, $Right.Identity)
}

function Confirm-BoundJson(
    $Bound,
    [string] $ContentField,
    [string[]] $ExpectedFields,
    [string] $Message
) {
    Confirm-ExactFields $Bound $ExpectedFields $Message
    $raw = $Bound.$ContentField
    if ($raw -isnot [string] -or
        $Bound.sha256 -isnot [string] -or
        (Get-Sha256Hex ([System.Text.UTF8Encoding]::new($false, $true).GetBytes($raw))) `
            -cne $Bound.sha256) {
        throw $Message
    }
    return Convert-JsonObject $raw $Message
}

function Convert-RegimeTimestamp($Value, [string] $Message) {
    $stamp = [DateTimeOffset]::MinValue
    if ($Value -is [string]) {
        if ($Value -cnotmatch `
                '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})$' -or
            -not [DateTimeOffset]::TryParse($Value, [ref]$stamp)) {
            throw $Message
        }
    }
    elseif ($Value -is [DateTimeOffset]) {
        $stamp = $Value
    }
    elseif ($Value -is [DateTime] -and
        $Value.Kind -ne [DateTimeKind]::Unspecified) {
        $stamp = [DateTimeOffset]$Value
    }
    else {
        throw $Message
    }
    return $stamp
}

function Confirm-RegimeTimestampLexemes([string] $RawReceipt, [string] $Message) {
    $document = $null
    try {
        $document = [System.Text.Json.JsonDocument]::Parse($RawReceipt)
        $root = $document.RootElement
        $canonical = '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})$'
        $timestamps = @($root.GetProperty('generated_at'))
        foreach ($market in @('INDIA', 'USA')) {
            $payload = $root.GetProperty('projection').GetProperty('markets').GetProperty($market)
            foreach ($row in $payload.GetProperty('history').EnumerateArray()) {
                $timestamps += $row.GetProperty('decision_at')
                foreach ($optional in @('session_end', 'fresh_until')) {
                    $value = $row.GetProperty($optional)
                    if ($value.ValueKind -ne [System.Text.Json.JsonValueKind]::Null) {
                        $timestamps += $value
                    }
                }
            }
            $portfolio = [System.Text.Json.JsonElement]::new()
            if ($payload.TryGetProperty('portfolio_at_decision', [ref]$portfolio)) {
                $timestamps += $portfolio.GetProperty('as_of')
            }
        }
        foreach ($timestamp in $timestamps) {
            if ($timestamp.ValueKind -ne [System.Text.Json.JsonValueKind]::String -or
                $timestamp.GetString() -cnotmatch $canonical) {
                throw $Message
            }
        }
    }
    catch {
        throw $Message
    }
    finally {
        if ($null -ne $document) {
            $document.Dispose()
        }
    }
}

function Confirm-RegimeEligibility(
    $Value,
    [string] $Market,
    [string] $Label,
    [string] $Message
) {
    if ($Value -isnot [System.Array]) {
        throw $Message
    }
    $families = @(
        'CROSS_SECTIONAL_MOMENTUM', 'FIFTY_TWO_WEEK_HIGH',
        'TIME_SERIES_TREND', 'LOW_VOLATILITY_DEFENSIVE',
        'QUALITY_DEFENSIVE', 'MULTIFACTOR_QMV',
        'SECTOR_INDUSTRY_MOMENTUM', 'SHORT_TERM_REVERSAL',
        'EARNINGS_DRIFT', 'VALUE_RECOVERY'
    )
    $eligibleRegimes = @{
        CROSS_SECTIONAL_MOMENTUM = @('BULL_TREND', 'RECOVERY')
        FIFTY_TWO_WEEK_HIGH = @('BULL_TREND', 'RECOVERY')
        TIME_SERIES_TREND = @('BULL_TREND', 'BEAR_TREND')
        LOW_VOLATILITY_DEFENSIVE = @('BEAR_TREND', 'SIDEWAYS')
        QUALITY_DEFENSIVE = @('BEAR_TREND', 'SIDEWAYS', 'RECOVERY')
        MULTIFACTOR_QMV = @('BEAR_TREND', 'SIDEWAYS')
        SECTOR_INDUSTRY_MOMENTUM = @('BULL_TREND')
        SHORT_TERM_REVERSAL = @('SIDEWAYS', 'RECOVERY')
        EARNINGS_DRIFT = @('BULL_TREND', 'SIDEWAYS', 'RECOVERY')
        VALUE_RECOVERY = @('SIDEWAYS', 'RECOVERY')
    }
    $items = @($Value)
    if ($items.Count -ne $families.Count) {
        throw $Message
    }
    for ($index = 0; $index -lt $families.Count; $index += 1) {
        $item = $items[$index]
        $family = $families[$index]
        Confirm-ExactFields $item @('family', 'reason') $Message
        $reason = if ($Label -ceq 'UNKNOWN') {
            'REGIME_UNKNOWN'
        }
        elseif ($family -ceq 'EARNINGS_DRIFT' -and $Market -cne 'USA') {
            'FAMILY_MARKET_INELIGIBLE'
        }
        elseif ($eligibleRegimes[$family] -cnotcontains $Label) {
            'FAMILY_REGIME_INELIGIBLE'
        }
        else {
            'ELIGIBLE_FOR_RESEARCH'
        }
        if ($item.family -cne $family -or $item.reason -cne $reason) {
            throw $Message
        }
    }
}

function Convert-RegimePortfolioNumber(
    $Value,
    [bool] $Optional,
    [string] $Message
) {
    if ($Optional -and $null -eq $Value) {
        return $null
    }
    if ($Value -isnot [string] -or $Value.Length -lt 1 -or
        $Value.Length -gt 64 -or
        $Value -cnotmatch '^-?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?$') {
        throw $Message
    }
    $number = [double]0
    if (-not [double]::TryParse(
            $Value,
            [Globalization.NumberStyles]::Float,
            [Globalization.CultureInfo]::InvariantCulture,
            [ref]$number
        ) -or [double]::IsNaN($number) -or [double]::IsInfinity($number)) {
        throw $Message
    }
    $magnitude = [Math]::Abs($number)
    if ($number -ne 0 -and ($magnitude -lt 1e-100 -or $magnitude -ge 1e101)) {
        throw $Message
    }
    return $number
}

function Convert-RegimePortfolioDecimal(
    [string] $Value,
    [string] $Message
) {
    $match = [regex]::Match(
        $Value,
        '^(?<sign>-?)(?<integer>[0-9]+)(?:\.(?<fraction>[0-9]+))?(?:[Ee](?<exponent>[+-]?[0-9]+))?$'
    )
    if (-not $match.Success) {
        throw $Message
    }
    $exponent = 0
    if ($match.Groups['exponent'].Success -and -not [int]::TryParse(
            $match.Groups['exponent'].Value,
            [Globalization.NumberStyles]::Integer,
            [Globalization.CultureInfo]::InvariantCulture,
            [ref]$exponent
        )) {
        throw $Message
    }
    $fraction = $match.Groups['fraction'].Value
    $digits = $match.Groups['integer'].Value + $fraction
    $coefficient = [System.Numerics.BigInteger]::Parse(
        $digits,
        [Globalization.CultureInfo]::InvariantCulture
    )
    if ($match.Groups['sign'].Value -ceq '-') {
        $coefficient = -$coefficient
    }
    return [pscustomobject]@{
        Coefficient = $coefficient
        Scale = $fraction.Length - $exponent
    }
}

function Round-RegimePortfolioDecimal($Value) {
    $coefficient = [System.Numerics.BigInteger]$Value.Coefficient
    $scale = [int]$Value.Scale
    if ($coefficient -eq 0) {
        return [pscustomobject]@{
            Coefficient = [System.Numerics.BigInteger]0
            Scale = 0
        }
    }
    $negative = $coefficient.Sign -lt 0
    $magnitude = [System.Numerics.BigInteger]::Abs($coefficient)
    $digits = $magnitude.ToString(
        [Globalization.CultureInfo]::InvariantCulture
    ).Length
    if ($digits -gt 38) {
        $discarded = $digits - 38
        $divisor = [System.Numerics.BigInteger]::Pow(
            [System.Numerics.BigInteger]10,
            $discarded
        )
        $remainder = [System.Numerics.BigInteger]0
        $magnitude = [System.Numerics.BigInteger]::DivRem(
            $magnitude,
            $divisor,
            [ref]$remainder
        )
        $twiceRemainder = $remainder * 2
        if ($twiceRemainder -gt $divisor -or
            ($twiceRemainder -eq $divisor -and $magnitude % 2 -ne 0)) {
            $magnitude = $magnitude + [System.Numerics.BigInteger]1
        }
        $scale -= $discarded
        while ($magnitude.ToString(
                [Globalization.CultureInfo]::InvariantCulture
            ).Length -gt 38 -and $magnitude % 10 -eq 0) {
            $magnitude /= [System.Numerics.BigInteger]10
            $scale--
        }
    }
    if ($negative) {
        $magnitude = -$magnitude
    }
    return [pscustomobject]@{
        Coefficient = $magnitude
        Scale = $scale
    }
}

function Add-RegimePortfolioDecimals($Left, $Right) {
    $scale = [Math]::Max([int]$Left.Scale, [int]$Right.Scale)
    $leftCoefficient = $Left.Coefficient * [System.Numerics.BigInteger]::Pow(
        [System.Numerics.BigInteger]10,
        $scale - [int]$Left.Scale
    )
    $rightCoefficient = $Right.Coefficient * [System.Numerics.BigInteger]::Pow(
        [System.Numerics.BigInteger]10,
        $scale - [int]$Right.Scale
    )
    return Round-RegimePortfolioDecimal ([pscustomobject]@{
        Coefficient = $leftCoefficient + $rightCoefficient
        Scale = $scale
    })
}

function Subtract-RegimePortfolioDecimals($Left, $Right) {
    $negative = [pscustomobject]@{
        Coefficient = -$Right.Coefficient
        Scale = $Right.Scale
    }
    return Add-RegimePortfolioDecimals $Left $negative
}

function Test-RegimePortfolioDecimalEqual($Left, $Right) {
    return (Subtract-RegimePortfolioDecimals $Left $Right).Coefficient -eq 0
}

function Divide-RegimePortfolioDecimals($Numerator, $Denominator, [string] $Message) {
    if ($Denominator.Coefficient -eq 0) {
        throw $Message
    }
    if ($Numerator.Coefficient -eq 0) {
        return [pscustomobject]@{
            Coefficient = [System.Numerics.BigInteger]0
            Scale = 0
        }
    }
    $negative = ($Numerator.Coefficient.Sign -lt 0) -xor
        ($Denominator.Coefficient.Sign -lt 0)
    $numeratorCoefficient = [System.Numerics.BigInteger]::Abs(
        $Numerator.Coefficient
    )
    $denominatorCoefficient = [System.Numerics.BigInteger]::Abs(
        $Denominator.Coefficient
    )
    $shift = [int]$Denominator.Scale - [int]$Numerator.Scale
    if ($shift -ge 0) {
        $numeratorCoefficient *= [System.Numerics.BigInteger]::Pow(
            [System.Numerics.BigInteger]10,
            $shift
        )
    }
    else {
        $denominatorCoefficient *= [System.Numerics.BigInteger]::Pow(
            [System.Numerics.BigInteger]10,
            -$shift
        )
    }
    $numeratorDigits = $numeratorCoefficient.ToString(
        [Globalization.CultureInfo]::InvariantCulture
    ).Length
    $denominatorDigits = $denominatorCoefficient.ToString(
        [Globalization.CultureInfo]::InvariantCulture
    ).Length
    $adjusted = $numeratorDigits - $denominatorDigits
    if ($adjusted -ge 0) {
        if ($numeratorCoefficient -lt $denominatorCoefficient *
                [System.Numerics.BigInteger]::Pow(
                    [System.Numerics.BigInteger]10,
                    $adjusted
                )) {
            $adjusted--
        }
    }
    elseif ($numeratorCoefficient * [System.Numerics.BigInteger]::Pow(
                [System.Numerics.BigInteger]10,
                -$adjusted
            ) -lt $denominatorCoefficient) {
        $adjusted--
    }
    $scale = 37 - $adjusted
    if ($scale -ge 0) {
        $numeratorCoefficient *= [System.Numerics.BigInteger]::Pow(
            [System.Numerics.BigInteger]10,
            $scale
        )
    }
    else {
        $denominatorCoefficient *= [System.Numerics.BigInteger]::Pow(
            [System.Numerics.BigInteger]10,
            -$scale
        )
    }
    $remainder = [System.Numerics.BigInteger]0
    $coefficient = [System.Numerics.BigInteger]::DivRem(
        $numeratorCoefficient,
        $denominatorCoefficient,
        [ref]$remainder
    )
    $twiceRemainder = $remainder * 2
    if ($twiceRemainder -gt $denominatorCoefficient -or
        ($twiceRemainder -eq $denominatorCoefficient -and
            $coefficient % 2 -ne 0)) {
        $coefficient = $coefficient + [System.Numerics.BigInteger]1
    }
    if ($negative) {
        $coefficient = -$coefficient
    }
    return [pscustomobject]@{
        Coefficient = $coefficient
        Scale = $scale
    }
}

function Confirm-RegimePortfolioIdentity(
    $Value,
    [string] $Market,
    $Decision,
    [string] $Message
) {
    Confirm-ExactFields $Value @(
        'as_of', 'cash', 'cash_to_equity', 'commissions', 'currency',
        'drawdown', 'equity', 'gross_pnl', 'gross_to_equity',
        'long_gross_exposure', 'max_exit_bars_at_observed_volume',
        'net_exposure', 'realized_pnl', 'regime_input_sha256', 'scope_sha256',
        'sectors', 'short_gross_exposure', 'total_pnl', 'unrealized_pnl'
    ) $Message
    if ($null -eq $Decision) {
        throw $Message
    }
    $asOf = Convert-RegimeTimestamp $Value.as_of $Message
    $decisionAt = Convert-RegimeTimestamp $Decision.decision_at $Message
    $currency = if ($Market -ceq 'INDIA') { 'INR' } else { 'USD' }
    if ($Value.currency -cne $currency -or
        $Value.scope_sha256 -isnot [string] -or
        $Value.scope_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
        $Value.regime_input_sha256 -cne $Decision.input_sha256 -or
        $asOf -ne $decisionAt) {
        throw $Message
    }
    $numbers = @{}
    $exact = @{}
    foreach ($field in @(
            'long_gross_exposure', 'short_gross_exposure', 'net_exposure',
            'drawdown', 'cash', 'equity', 'total_pnl', 'commissions',
            'realized_pnl', 'unrealized_pnl', 'gross_pnl'
        )) {
        $numbers[$field] = Convert-RegimePortfolioNumber $Value.$field $false $Message
        $exact[$field] = Convert-RegimePortfolioDecimal $Value.$field $Message
    }
    foreach ($field in @(
            'gross_to_equity', 'cash_to_equity',
            'max_exit_bars_at_observed_volume'
        )) {
        $numbers[$field] = Convert-RegimePortfolioNumber $Value.$field $true $Message
        if ($null -ne $Value.$field) {
            $exact[$field] = Convert-RegimePortfolioDecimal $Value.$field $Message
        }
        else {
            $exact[$field] = $null
        }
    }
    if ($numbers.long_gross_exposure -lt 0 -or
        $numbers.short_gross_exposure -lt 0 -or
        $numbers.commissions -lt 0 -or $numbers.drawdown -lt 0 -or
        ($null -ne $numbers.max_exit_bars_at_observed_volume -and
            $numbers.max_exit_bars_at_observed_volume -lt 0) -or
        $Value.sectors -isnot [System.Array] -or
        @($Value.sectors).Count -gt 24) {
        throw $Message
    }
    $priorSector = $null
    $zero = Convert-RegimePortfolioDecimal '0' $Message
    $sectorLongs = $zero
    $sectorShorts = $zero
    foreach ($sector in @($Value.sectors)) {
        Confirm-ExactFields $sector @(
            'sector', 'long_exposure', 'short_exposure'
        ) $Message
        if ($sector.sector -isnot [string] -or
            $sector.sector -cnotmatch '^[A-Z][A-Z_]{0,31}$' -or
            ($null -ne $priorSector -and
                [string]::CompareOrdinal($priorSector, $sector.sector) -ge 0)) {
            throw $Message
        }
        $long = Convert-RegimePortfolioNumber $sector.long_exposure $false $Message
        $short = Convert-RegimePortfolioNumber $sector.short_exposure $false $Message
        if ($long -lt 0 -or $short -lt 0 -or $long + $short -le 0) {
            throw $Message
        }
        $sectorLongs = Add-RegimePortfolioDecimals $sectorLongs `
            (Convert-RegimePortfolioDecimal $sector.long_exposure $Message)
        $sectorShorts = Add-RegimePortfolioDecimals $sectorShorts `
            (Convert-RegimePortfolioDecimal $sector.short_exposure $Message)
        $priorSector = $sector.sector
    }
    if (-not (Test-RegimePortfolioDecimalEqual $sectorLongs $exact.long_gross_exposure) -or
        -not (Test-RegimePortfolioDecimalEqual $sectorShorts $exact.short_gross_exposure) -or
        -not (Test-RegimePortfolioDecimalEqual `
            (Subtract-RegimePortfolioDecimals $exact.long_gross_exposure $exact.short_gross_exposure) `
            $exact.net_exposure) -or
        -not (Test-RegimePortfolioDecimalEqual `
            (Add-RegimePortfolioDecimals $exact.cash $exact.net_exposure) $exact.equity) -or
        -not (Test-RegimePortfolioDecimalEqual `
            (Add-RegimePortfolioDecimals $exact.realized_pnl $exact.unrealized_pnl) `
            $exact.gross_pnl) -or
        -not (Test-RegimePortfolioDecimalEqual `
            (Subtract-RegimePortfolioDecimals $exact.gross_pnl $exact.commissions) `
            $exact.total_pnl)) {
        throw $Message
    }
    if ($numbers.equity -gt 0) {
        if ($null -eq $exact.gross_to_equity -or
            $null -eq $exact.cash_to_equity -or
            -not (Test-RegimePortfolioDecimalEqual `
                (Divide-RegimePortfolioDecimals `
                    (Add-RegimePortfolioDecimals `
                        $exact.long_gross_exposure $exact.short_gross_exposure) `
                    $exact.equity $Message) `
                $exact.gross_to_equity) -or
            -not (Test-RegimePortfolioDecimalEqual `
                (Divide-RegimePortfolioDecimals $exact.cash $exact.equity $Message) `
                $exact.cash_to_equity)) {
            throw $Message
        }
    }
    elseif ($null -ne $exact.gross_to_equity -or
        $null -ne $exact.cash_to_equity) {
        throw $Message
    }
}

function Confirm-RegimeProjection(
    $Receipt,
    [string] $RawReceipt,
    [DateTimeOffset] $ObservedAt,
    [string] $Market
) {
    $message = 'Dashboard regime projection mismatch.'
    Confirm-RegimeTimestampLexemes $RawReceipt $message
    $generated = Convert-RegimeTimestamp $Receipt.generated_at $message
    if ($generated -gt $ObservedAt) {
        throw $message
    }
    $projection = $Receipt.projection
    Confirm-ExactFields $projection @('markets', 'schema') $message
    if ($projection.schema -cne 'hope.dashboard.synthetic-regimes.v1') {
        throw $message
    }
    $markets = @('INDIA', 'USA')
    Confirm-ExactFields $projection.markets $markets $message
    foreach ($name in $markets) {
        $payload = $projection.markets.$name
        if ($null -eq $payload -or $payload -isnot [pscustomobject]) {
            throw $message
        }
        $fields = @($payload.PSObject.Properties.Name)
        $allowed = @(
            'eligibility_at_decision', 'freshness', 'history',
            'portfolio_at_decision'
        )
        if ($fields -notcontains 'freshness' -or
            $fields -notcontains 'history' -or
            @($fields | Where-Object { $_ -cnotin $allowed }).Count -ne 0 -or
            $payload.freshness -cnotin @('CURRENT', 'STALE', 'UNAVAILABLE') -or
            $payload.history -isnot [System.Array] -or
            @($payload.history).Count -gt 12) {
            throw $message
        }
        if (($name -ceq $Market -and @($payload.history).Count -eq 0) -or
            ($name -cne $Market -and @($payload.history).Count -ne 0)) {
            throw $message
        }
        $priorDecision = [DateTimeOffset]::MinValue
        foreach ($row in @($payload.history)) {
            Confirm-ExactFields $row @(
                'config_sha256', 'decision_at', 'disposition', 'fresh_until',
                'input_sha256', 'label', 'reason', 'session_end'
            ) $message
            $labels = @(
                'BEAR_TREND', 'BULL_TREND', 'RECOVERY', 'SIDEWAYS', 'UNKNOWN'
            )
            $reasons = @(
                'AMBIGUOUS_FEATURES', 'BENCHMARK_OR_BREADTH_UNAVAILABLE',
                'CALENDAR_UNAVAILABLE_AT_DECISION', 'CERTIFIED_DATA_REFUSED',
                'CERTIFIED_DATA_UNAVAILABLE', 'CERTIFIED_UNIVERSE_UNAVAILABLE',
                'INCOMPLETE_PANEL_COVERAGE', 'INCONSISTENT_PANEL_COVERAGE',
                'INSUFFICIENT_SESSIONS', 'INSTRUMENT_MARKET_MISMATCH',
                'INVALID_COMPLETED_SESSIONS', 'INVALID_PANEL_IDENTITY',
                'INVALID_SESSION_TIME', 'INVALID_SESSION_WINDOW',
                'OBSERVATION_UNAVAILABLE_AT_DECISION',
                'PERSISTENT_CLASSIFICATION', 'SCOPE_PREDECLARATION_MISMATCH',
                'STALE_SESSION', 'TRANSITION_PENDING',
                'UNIVERSE_MEMBERSHIP_CHANGED'
            )
            $classified = $row.label -cne 'UNKNOWN'
            $decision = Convert-RegimeTimestamp $row.decision_at $message
            if ($row.label -cnotin $labels -or $row.reason -cnotin $reasons -or
                $row.config_sha256 -isnot [string] -or
                $row.config_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                $decision -gt $generated -or $decision -le $priorDecision -or
                $classified -ne ($row.reason -ceq 'PERSISTENT_CLASSIFICATION') -or
                $row.disposition -cne $(if ($classified) {
                    'RESEARCH_ONLY'
                } else {
                    'NO_TRADE'
                })) {
                throw $message
            }
            $priorDecision = $decision
            if ($null -eq $row.input_sha256) {
                if ($classified -or $null -ne $row.session_end -or
                    $null -ne $row.fresh_until) {
                    throw $message
                }
            }
            else {
                if ($row.input_sha256 -isnot [string] -or
                    $row.input_sha256 -cnotmatch '^[0-9a-f]{64}$') {
                    throw $message
                }
                $session = Convert-RegimeTimestamp $row.session_end $message
                $fresh = Convert-RegimeTimestamp $row.fresh_until $message
                if ($session -gt $decision -or $decision -gt $fresh -or
                    $session -ge $fresh) {
                    throw $message
                }
            }
        }
        $expectedFreshness = 'UNAVAILABLE'
        if (@($payload.history).Count -gt 0) {
            $latest = @($payload.history)[-1]
            if ($null -ne $latest.fresh_until) {
                $deadline = Convert-RegimeTimestamp $latest.fresh_until $message
                $expectedFreshness = if ($generated -le $deadline) {
                    'CURRENT'
                } else {
                    'STALE'
                }
            }
            elseif ($latest.reason -ceq 'STALE_SESSION') {
                $expectedFreshness = 'STALE'
            }
        }
        if ($payload.freshness -cne $expectedFreshness) {
            throw $message
        }
        if ($fields -contains 'eligibility_at_decision') {
            Confirm-RegimeEligibility $payload.eligibility_at_decision $name `
                @($payload.history)[-1].label $message
        }
        if ($fields -contains 'portfolio_at_decision') {
            Confirm-RegimePortfolioIdentity $payload.portfolio_at_decision $name `
                @($payload.history)[-1] $message
        }
    }
}

function Confirm-DashboardResearchEvidence(
    [string] $RawEvidence,
    [string] $ExpectedSource,
    [string] $ExpectedTested,
    [string] $ExpectedPostgresMajor,
    [DateTimeOffset] $ObservedAt
) {
    $evidence = Convert-JsonObject $RawEvidence 'Dashboard evidence schema mismatch.'
    Confirm-ExactFields $evidence @(
        'holdout_evidence', 'manifest', 'ranking_evidence', 'receipts',
        'regime_evidence', 'schema'
    ) 'Dashboard evidence schema mismatch.'
    if ($evidence.schema -cne 'hope.synthetic-preview.v1' -or
        $evidence.manifest -isnot [string]) {
        throw 'Dashboard evidence schema mismatch.'
    }

    $manifest = Convert-JsonObject $evidence.manifest 'Dashboard manifest mismatch.'
    Confirm-ExactFields $manifest @(
        'independent_production_admission', 'live_enabled', 'operational_paper',
        'receipts', 'schema_version', 'scope', 'source_commit', 'tested_commit'
    ) 'Dashboard manifest mismatch.'
    if ($manifest.schema_version -ne 1 -or
        $manifest.scope -cne 'SYNTHETIC_LAB_RECEIPT_BUNDLE' -or
        $manifest.source_commit -cne $ExpectedSource -or
        $manifest.tested_commit -cne $ExpectedTested -or
        $manifest.independent_production_admission -isnot [bool] -or
        $manifest.independent_production_admission -or
        $manifest.operational_paper -isnot [bool] -or $manifest.operational_paper -or
        $manifest.live_enabled -isnot [bool] -or $manifest.live_enabled) {
        throw 'Dashboard evidence authority mismatch.'
    }

    $expectedCases = @(
        'SYNTHETIC_LAB_INDIA_FILLED.json',
        'SYNTHETIC_LAB_INDIA_NO_TRADE.json',
        'SYNTHETIC_LAB_INDIA_RISK_BLOCKED.json',
        'SYNTHETIC_LAB_USA_FILLED.json',
        'SYNTHETIC_LAB_USA_NO_TRADE.json',
        'SYNTHETIC_LAB_USA_RISK_BLOCKED.json'
    )
    Confirm-ExactFields $evidence.receipts $expectedCases 'Dashboard receipt set mismatch.'
    Confirm-ExactFields $manifest.receipts $expectedCases 'Dashboard receipt set mismatch.'
    $utf8 = [System.Text.UTF8Encoding]::new($false, $true)
    foreach ($name in $expectedCases) {
        $raw = $evidence.receipts.$name
        if ($raw -isnot [string] -or
            (Get-Sha256Hex ($utf8.GetBytes($raw))) -cne $manifest.receipts.$name) {
            throw 'Dashboard research evidence digest mismatch.'
        }
    }

    $markets = @('INDIA', 'USA')
    Confirm-ExactFields $evidence.regime_evidence $markets 'Dashboard regime evidence mismatch.'
    Confirm-ExactFields $evidence.holdout_evidence $markets 'Dashboard holdout evidence mismatch.'
    Confirm-ExactFields $evidence.ranking_evidence $markets 'Dashboard ranking evidence mismatch.'
    $hypotheses = @(
        'BREAKOUT', 'DEFENSIVE_RELATIVE_STRENGTH',
        'RELATIVE_STRENGTH_RECOVERY', 'RSI2_REVERSAL'
    )
    $hypothesisScopes = @{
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

    foreach ($market in $markets) {
        $regime = Confirm-BoundJson $evidence.regime_evidence.$market 'receipt' `
            @('receipt', 'sha256') 'Dashboard regime evidence mismatch.'
        Confirm-ExactFields $regime @(
            'generated_at', 'market', 'postgres_major', 'projection', 'schema',
            'source_commit', 'tested_commit'
        ) 'Dashboard regime evidence mismatch.'
        if ($regime.schema -cne 'hope.synthetic-regime-receipt.v1' -or
            $regime.market -cne $market -or
            $regime.source_commit -cne $ExpectedSource -or
            $regime.tested_commit -cne $ExpectedTested -or
            "$($regime.postgres_major)" -cne $ExpectedPostgresMajor) {
            throw 'Dashboard regime evidence mismatch.'
        }
        Confirm-RegimeProjection $regime `
            $evidence.regime_evidence.$market.receipt $ObservedAt $market

        Confirm-ExactFields $evidence.holdout_evidence.$market $hypotheses `
            'Dashboard holdout evidence mismatch.'
        foreach ($hypothesis in $hypotheses) {
            $bound = $evidence.holdout_evidence.$market.$hypothesis
            $expectedScope = $hypothesisScopes[$hypothesis]
            $study = Confirm-BoundJson $bound 'evidence' `
                @('evidence', 'sha256', 'source_commit', 'tested_commit') `
                'Dashboard holdout evidence mismatch.'
            Confirm-ExactFields $study @(
                'folds', 'hypothesis', 'market', 'minimum_completed_trades',
                'regime', 'sample_sufficient', 'schema', 'strategy_family',
                'study_sha256'
            ) 'Dashboard holdout evidence mismatch.'
            if ($bound.source_commit -cne $ExpectedSource -or
                $bound.tested_commit -cne $ExpectedTested -or
                $study.schema -cne 'hope.research.synthetic-hypothesis-evidence.v1' -or
                $study.market -cne $market -or
                $study.hypothesis -cne $hypothesis -or
                $study.regime -cne $expectedScope[0] -or
                $study.strategy_family -cne $expectedScope[1] -or
                $study.study_sha256 -isnot [string] -or
                $study.study_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                ($study.minimum_completed_trades -isnot [int] -and
                    $study.minimum_completed_trades -isnot [long]) -or
                $study.minimum_completed_trades -lt 1 -or
                $study.sample_sufficient -isnot [bool] -or
                $study.folds -isnot [System.Array]) {
                throw 'Dashboard holdout evidence mismatch.'
            }
        }

        Confirm-ExactFields $evidence.ranking_evidence.$market $regimes `
            'Dashboard ranking regime set mismatch.'
        foreach ($regimeName in $regimes) {
            $ranking = Confirm-BoundJson $evidence.ranking_evidence.$market.$regimeName `
                'receipt' @('receipt', 'sha256') 'Dashboard ranking evidence mismatch.'
            Confirm-ExactFields $ranking @(
                'policy', 'policy_sha256', 'research_only', 'result',
                'result_sha256', 'schema', 'source_commit', 'studies',
                'tested_commit'
            ) 'Dashboard ranking evidence mismatch.'
            if ($ranking.schema -cne 'hope.research.regime-ranking-receipt.v1' -or
                $ranking.source_commit -cne $ExpectedSource -or
                $ranking.tested_commit -cne $ExpectedTested -or
                $ranking.research_only -isnot [bool] -or -not $ranking.research_only -or
                $ranking.policy -isnot [string] -or $ranking.result -isnot [string] -or
                (Get-Sha256Hex ($utf8.GetBytes($ranking.policy))) -cne $ranking.policy_sha256 -or
                (Get-Sha256Hex ($utf8.GetBytes($ranking.result))) -cne $ranking.result_sha256) {
                throw 'Dashboard ranking evidence mismatch.'
            }
            $policy = Convert-JsonObject $ranking.policy 'Dashboard ranking evidence mismatch.'
            $result = Convert-JsonObject $ranking.result 'Dashboard ranking evidence mismatch.'
            Confirm-ExactFields $policy @(
                'currency', 'expected_study_sha256s', 'market',
                'minimum_completed_trades', 'minimum_folds', 'regime', 'schema'
            ) 'Dashboard ranking evidence mismatch.'
            Confirm-ExactFields $result @(
                'candidates', 'currency', 'market', 'policy_sha256', 'regime',
                'research_only', 'schema'
            ) 'Dashboard ranking evidence mismatch.'
            if ($policy.schema -cne 'hope.research.regime-ranking-policy.v1' -or
                $result.schema -cne 'hope.research.regime-ranking-result.v1' -or
                $policy.market -cne $market -or $result.market -cne $market -or
                $policy.regime -cne $regimeName -or $result.regime -cne $regimeName -or
                $policy.currency -cne $(if ($market -eq 'INDIA') { 'INR' } else { 'USD' }) -or
                $result.currency -cne $policy.currency -or
                $result.policy_sha256 -cne $ranking.policy_sha256 -or
                $result.research_only -isnot [bool] -or -not $result.research_only -or
                ($policy.minimum_folds -isnot [int] -and
                    $policy.minimum_folds -isnot [long]) -or
                $policy.minimum_folds -lt 1 -or
                ($policy.minimum_completed_trades -isnot [int] -and
                    $policy.minimum_completed_trades -isnot [long]) -or
                $policy.minimum_completed_trades -lt 1 -or
                $policy.expected_study_sha256s -isnot [System.Array] -or
                $result.candidates -isnot [System.Array] -or
                $ranking.studies -isnot [System.Array]) {
                throw 'Dashboard ranking evidence mismatch.'
            }

            $expectedStudySha256s = @($policy.expected_study_sha256s)
            $candidates = @($result.candidates)
            $publishedStudyTexts = @($ranking.studies)
            $sortedExpected = @($expectedStudySha256s | Sort-Object)
            $uniqueExpected = @($expectedStudySha256s | Sort-Object -Unique)
            if ($expectedStudySha256s.Count -lt 2 -or
                $candidates.Count -ne $expectedStudySha256s.Count -or
                $publishedStudyTexts.Count -ne $expectedStudySha256s.Count -or
                $uniqueExpected.Count -ne $expectedStudySha256s.Count -or
                ($expectedStudySha256s -join "`n") -cne ($sortedExpected -join "`n")) {
                throw 'Dashboard ranking evidence mismatch.'
            }
            foreach ($identity in $expectedStudySha256s) {
                if ($identity -isnot [string] -or
                    $identity -cnotmatch '^[0-9a-f]{64}$') {
                    throw 'Dashboard ranking evidence mismatch.'
                }
            }

            $expectedHypothesis = @{
                BULL_TREND = 'BREAKOUT'
                BEAR_TREND = 'DEFENSIVE_RELATIVE_STRENGTH'
                SIDEWAYS = 'RSI2_REVERSAL'
                RECOVERY = 'RELATIVE_STRENGTH_RECOVERY'
            }[$regimeName]
            $expectedFamily = @{
                BULL_TREND = 'TIME_SERIES_TREND'
                BEAR_TREND = 'LOW_VOLATILITY_DEFENSIVE'
                SIDEWAYS = 'SHORT_TERM_REVERSAL'
                RECOVERY = 'CROSS_SECTIONAL_MOMENTUM'
            }[$regimeName]
            $publishedStudies = @{}
            $publishedStudyOrder = @()
            $studyFacts = @{}
            $commonWindows = $null
            foreach ($studyText in $publishedStudyTexts) {
                if ($studyText -isnot [string] -or
                    $utf8.GetByteCount($studyText) -gt 65536) {
                    throw 'Dashboard ranking evidence mismatch.'
                }
                $study = Convert-JsonObject $studyText `
                    'Dashboard ranking evidence mismatch.'
                Confirm-ExactFields $study @(
                    'folds', 'hypothesis', 'market', 'minimum_completed_trades',
                    'regime', 'sample_sufficient', 'schema', 'strategy_family',
                    'study_sha256'
                ) 'Dashboard ranking evidence mismatch.'
                if ($study.schema -cne 'hope.research.synthetic-hypothesis-evidence.v1' -or
                    $study.market -cne $market -or
                    $study.regime -cne $regimeName -or
                    $study.hypothesis -cne $expectedHypothesis -or
                    $study.strategy_family -cne $expectedFamily -or
                    $study.sample_sufficient -isnot [bool] -or
                    -not $study.sample_sufficient -or
                    $study.study_sha256 -isnot [string] -or
                    $study.study_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                    ($study.minimum_completed_trades -isnot [int] -and
                        $study.minimum_completed_trades -isnot [long]) -or
                    $study.minimum_completed_trades -lt 1 -or
                    $study.folds -isnot [System.Array] -or
                    $publishedStudies.ContainsKey($study.study_sha256)) {
                    throw 'Dashboard ranking evidence mismatch.'
                }
                $folds = @($study.folds)
                if ($folds.Count -lt $policy.minimum_folds) {
                    throw 'Dashboard ranking evidence mismatch.'
                }
                $priorFoldEnd = [DateTimeOffset]::MinValue
                $completedTrades = [decimal]::Zero
                $totalReturn = [decimal]::Zero
                $worstFoldReturn = $null
                $maximumDrawdown = $null
                $studyWindows = @()
                foreach ($fold in $folds) {
                    Confirm-ExactFields $fold @(
                        'bars_sha256', 'decisions', 'end', 'fills',
                        'measurements', 'start', 'trace'
                    ) 'Dashboard ranking evidence mismatch.'
                    $foldStart = [DateTimeOffset]::MinValue
                    $foldEnd = [DateTimeOffset]::MinValue
                    if ($fold.bars_sha256 -isnot [string] -or
                        $fold.bars_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                        $fold.trace -isnot [System.Array] -or
                        $fold.fills -isnot [System.Array] -or
                        $fold.decisions -isnot [System.Array] -or
                        $null -eq $fold.measurements -or
                        -not [DateTimeOffset]::TryParse($fold.start, [ref]$foldStart) -or
                        -not [DateTimeOffset]::TryParse($fold.end, [ref]$foldEnd) -or
                        $foldStart -lt $priorFoldEnd -or $foldEnd -le $foldStart) {
                        throw 'Dashboard ranking evidence mismatch.'
                    }
                    $priorFoldEnd = $foldEnd
                    $studyWindows += "$($foldStart.UtcTicks):$($foldEnd.UtcTicks)"
                    Confirm-ExactFields $fold.measurements @(
                        'commissions', 'completed_trades', 'decisions', 'drawdown',
                        'executed_slippage', 'fills', 'gross_pnl',
                        'gross_profit_factor', 'matched_trade_lots',
                        'missing_regime_decisions', 'net_pnl', 'net_profit_factor',
                        'open_quantity', 'peak_gross_exposure', 'pending_orders',
                        'return_over_cash'
                    ) 'Dashboard ranking evidence mismatch.'
                    $tradeCount = Convert-RankingDecimal $fold.measurements.completed_trades `
                        'Dashboard ranking evidence mismatch.'
                    $pendingOrders = Convert-RankingDecimal $fold.measurements.pending_orders `
                        'Dashboard ranking evidence mismatch.'
                    $openQuantity = Convert-RankingDecimal $fold.measurements.open_quantity `
                        'Dashboard ranking evidence mismatch.'
                    $missingDecisions = Convert-RankingDecimal `
                        $fold.measurements.missing_regime_decisions `
                        'Dashboard ranking evidence mismatch.'
                    $matchedLots = Convert-RankingDecimal $fold.measurements.matched_trade_lots `
                        'Dashboard ranking evidence mismatch.'
                    $foldReturn = Convert-RankingDecimal $fold.measurements.return_over_cash `
                        'Dashboard ranking evidence mismatch.'
                    $drawdown = Convert-RankingDecimal $fold.measurements.drawdown `
                        'Dashboard ranking evidence mismatch.'
                    if ([decimal]::Truncate($tradeCount) -ne $tradeCount -or
                        $tradeCount -lt 0 -or $pendingOrders -ne 0 -or
                        $openQuantity -ne 0 -or $missingDecisions -ne 0 -or
                        $matchedLots -ne $tradeCount -or
                        $drawdown -lt 0 -or $drawdown -gt 1) {
                        throw 'Dashboard ranking evidence mismatch.'
                    }
                    $completedTrades += $tradeCount
                    $totalReturn += $foldReturn
                    if ($null -eq $worstFoldReturn -or $foldReturn -lt $worstFoldReturn) {
                        $worstFoldReturn = $foldReturn
                    }
                    if ($null -eq $maximumDrawdown -or $drawdown -gt $maximumDrawdown) {
                        $maximumDrawdown = $drawdown
                    }
                }
                $windowIdentity = $studyWindows -join "`n"
                if ($null -eq $commonWindows) {
                    $commonWindows = $windowIdentity
                }
                elseif ($commonWindows -cne $windowIdentity) {
                    throw 'Dashboard ranking evidence mismatch.'
                }
                if ($completedTrades -lt $study.minimum_completed_trades -or
                    $completedTrades -lt $policy.minimum_completed_trades) {
                    throw 'Dashboard ranking evidence mismatch.'
                }
                $publishedStudies[$study.study_sha256] = Get-Sha256Hex (
                    $utf8.GetBytes($studyText)
                )
                $publishedStudyOrder += $study.study_sha256
                $studyFacts[$study.study_sha256] = [pscustomobject]@{
                    Completed = $completedTrades
                    Drawdown = $maximumDrawdown
                    Total = $totalReturn
                    Worst = $worstFoldReturn
                }
            }
            $publishedIdentities = @($publishedStudies.Keys | Sort-Object)
            if (($publishedIdentities -join "`n") -cne ($sortedExpected -join "`n") -or
                ($publishedStudyOrder -join "`n") -cne ($expectedStudySha256s -join "`n")) {
                throw 'Dashboard ranking evidence mismatch.'
            }

            $candidateIdentities = @()
            $candidateEvidenceDigests = @()
            $priorCandidate = $null
            for ($index = 0; $index -lt $candidates.Count; $index++) {
                $candidate = $candidates[$index]
                Confirm-ExactFields $candidate @(
                    'completed_trades', 'evidence_sha256', 'hypothesis',
                    'maximum_drawdown', 'rank', 'strategy_family',
                    'study_sha256', 'total_return', 'worst_fold_return'
                ) 'Dashboard ranking evidence mismatch.'
                if (($candidate.rank -isnot [int] -and
                        $candidate.rank -isnot [long]) -or
                    $candidate.rank -ne ($index + 1) -or
                    $candidate.hypothesis -cne $expectedHypothesis -or
                    $candidate.strategy_family -cne $expectedFamily -or
                    $candidate.study_sha256 -isnot [string] -or
                    $candidate.study_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                    $candidate.evidence_sha256 -isnot [string] -or
                    $candidate.evidence_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                    ($candidate.completed_trades -isnot [int] -and
                        $candidate.completed_trades -isnot [long]) -or
                    $candidate.completed_trades -lt $policy.minimum_completed_trades -or
                    -not $publishedStudies.ContainsKey($candidate.study_sha256) -or
                    $publishedStudies[$candidate.study_sha256] -cne `
                        $candidate.evidence_sha256 -or
                    $candidateIdentities -ccontains $candidate.study_sha256 -or
                    $candidateEvidenceDigests -ccontains $candidate.evidence_sha256) {
                    throw 'Dashboard ranking evidence mismatch.'
                }
                $candidateWorst = Convert-RankingDecimal $candidate.worst_fold_return `
                    'Dashboard ranking evidence mismatch.'
                $candidateTotal = Convert-RankingDecimal $candidate.total_return `
                    'Dashboard ranking evidence mismatch.'
                $candidateDrawdown = Convert-RankingDecimal $candidate.maximum_drawdown `
                    'Dashboard ranking evidence mismatch.'
                $facts = $studyFacts[$candidate.study_sha256]
                if ($candidate.completed_trades -ne $facts.Completed -or
                    $candidateWorst -ne $facts.Worst -or
                    $candidateTotal -ne $facts.Total -or
                    $candidateDrawdown -ne $facts.Drawdown) {
                    throw 'Dashboard ranking evidence mismatch.'
                }
                $ordering = [pscustomobject]@{
                    Completed = [decimal]$candidate.completed_trades
                    Drawdown = $candidateDrawdown
                    Identity = $candidate.study_sha256
                    Total = $candidateTotal
                    Worst = $candidateWorst
                }
                if ($null -ne $priorCandidate -and
                    (Compare-RankingOrder $priorCandidate $ordering) -gt 0) {
                    throw 'Dashboard ranking evidence mismatch.'
                }
                $priorCandidate = $ordering
                $candidateIdentities += $candidate.study_sha256
                $candidateEvidenceDigests += $candidate.evidence_sha256
            }
            $sortedCandidates = @($candidateIdentities | Sort-Object)
            if (($sortedCandidates -join "`n") -cne ($sortedExpected -join "`n")) {
                throw 'Dashboard ranking evidence mismatch.'
            }
        }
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
    Confirm-DashboardResearchEvidence $document.evidence $ExpectedSource `
        $ExpectedTested "$($document.postgres_major)" $Now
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
