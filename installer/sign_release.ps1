[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ManifestPath,
    [string]$SignaturePath = '',
    [string]$PrivateKeyPath = ''
)

$ErrorActionPreference = 'Stop'

if (-not $PrivateKeyPath) {
    $PrivateKeyPath = Join-Path $PSScriptRoot '..\.secrets\update-key.private.xml'
}
if (-not $SignaturePath) {
    $SignaturePath = "$ManifestPath.sig"
}
$ManifestPath = [System.IO.Path]::GetFullPath($ManifestPath)
$SignaturePath = [System.IO.Path]::GetFullPath($SignaturePath)
$PrivateKeyPath = [System.IO.Path]::GetFullPath($PrivateKeyPath)

if (-not (Test-Path -LiteralPath $ManifestPath -PathType Leaf)) {
    throw "Манифест не найден: $ManifestPath"
}
if (-not (Test-Path -LiteralPath $PrivateKeyPath -PathType Leaf)) {
    throw "Закрытый ключ не найден: $PrivateKeyPath. Создайте его командой installer\generate_keys.ps1."
}

[xml]$document = Get-Content -LiteralPath $PrivateKeyPath -Raw -Encoding UTF8
if ($null -eq $document.RSAKeyValue) {
    throw "Файл закрытого ключа имеет неверный формат: $PrivateKeyPath"
}

function Read-RsaValue {
    param([string]$Name)
    $node = $document.RSAKeyValue.SelectSingleNode($Name)
    if ($null -eq $node -or [string]::IsNullOrWhiteSpace($node.InnerText)) {
        throw "В закрытом ключе нет поля $Name."
    }
    return [Convert]::FromBase64String($node.InnerText.Trim())
}

$parameters = New-Object System.Security.Cryptography.RSAParameters
$parameters.Modulus = Read-RsaValue 'Modulus'
$parameters.Exponent = Read-RsaValue 'Exponent'
$parameters.P = Read-RsaValue 'P'
$parameters.Q = Read-RsaValue 'Q'
$parameters.DP = Read-RsaValue 'DP'
$parameters.DQ = Read-RsaValue 'DQ'
$parameters.InverseQ = Read-RsaValue 'InverseQ'
$parameters.D = Read-RsaValue 'D'

$manifestBytes = [System.IO.File]::ReadAllBytes($ManifestPath)
$rsa = New-Object System.Security.Cryptography.RSACng
try {
    $rsa.ImportParameters($parameters)
    $signature = $rsa.SignData(
        $manifestBytes,
        [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pss
    )
}
finally {
    $rsa.Dispose()
}

$utf8 = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText(
    $SignaturePath,
    [Convert]::ToBase64String($signature) + "`n",
    $utf8
)

Write-Host "Подпись RSA-PSS (SHA-256): $SignaturePath"
