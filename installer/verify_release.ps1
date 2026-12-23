[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ManifestPath,
    [Parameter(Mandatory = $true)]
    [string]$SignaturePath,
    [Parameter(Mandatory = $true)]
    [string]$PublicKeyPath,
    [Parameter(Mandatory = $true)]
    [string]$InstallerPath
)

$ErrorActionPreference = 'Stop'

$ManifestPath = [System.IO.Path]::GetFullPath($ManifestPath)
$SignaturePath = [System.IO.Path]::GetFullPath($SignaturePath)
$PublicKeyPath = [System.IO.Path]::GetFullPath($PublicKeyPath)
$InstallerPath = [System.IO.Path]::GetFullPath($InstallerPath)

foreach ($path in @($ManifestPath, $SignaturePath, $PublicKeyPath, $InstallerPath)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Файл не найден: $path"
    }
}

[xml]$keyDocument = Get-Content -LiteralPath $PublicKeyPath -Raw -Encoding UTF8
if ($null -eq $keyDocument.RSAKeyValue) {
    throw "Файл открытого ключа имеет неверный формат: $PublicKeyPath"
}

function Read-PublicValue {
    param([string]$Name)
    $node = $keyDocument.RSAKeyValue.SelectSingleNode($Name)
    if ($null -eq $node -or [string]::IsNullOrWhiteSpace($node.InnerText)) {
        throw "В открытом ключе нет поля $Name."
    }
    return [Convert]::FromBase64String($node.InnerText.Trim())
}

$parameters = New-Object System.Security.Cryptography.RSAParameters
$parameters.Modulus = Read-PublicValue 'Modulus'
$parameters.Exponent = Read-PublicValue 'Exponent'

$manifestBytes = [System.IO.File]::ReadAllBytes($ManifestPath)
$signatureText = ([System.IO.File]::ReadAllText($SignaturePath, [System.Text.Encoding]::UTF8)).Trim()
try {
    $signature = [Convert]::FromBase64String($signatureText)
}
catch {
    throw "Файл подписи повреждён: $SignaturePath"
}

$rsa = New-Object System.Security.Cryptography.RSACng
try {
    $rsa.ImportParameters($parameters)
    $valid = $rsa.VerifyData(
        $manifestBytes,
        $signature,
        [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pss
    )
}
finally {
    $rsa.Dispose()
}
if (-not $valid) {
    throw 'Подпись манифеста недействительна.'
}

$manifest = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$installerName = [string]$manifest.installer.name
if ([System.IO.Path]::GetFileName($InstallerPath) -ne $installerName) {
    throw "Имя установщика не совпадает с манифестом: $installerName"
}
$installer = Get-Item -LiteralPath $InstallerPath
if ($installer.Length -ne [long]$manifest.installer.size) {
    throw 'Размер установщика не совпадает с подписанным манифестом.'
}
$hash = (Get-FileHash -LiteralPath $InstallerPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($hash -ne ([string]$manifest.installer.sha256).ToLowerInvariant()) {
    throw 'Сумма SHA-256 установщика не совпадает с подписанным манифестом.'
}

Write-Host "Подпись RSA-PSS и SHA-256 подтверждены для версии $($manifest.version)."
