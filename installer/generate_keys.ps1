[CmdletBinding()]
param(
    [string]$PrivateKeyPath = '',
    [string]$PublicKeyPath = '',
    [int]$KeySize = 3072,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

if (-not $PrivateKeyPath) {
    $PrivateKeyPath = Join-Path $PSScriptRoot '..\.secrets\update-key.private.xml'
}
if (-not $PublicKeyPath) {
    $PublicKeyPath = Join-Path $PSScriptRoot 'update-key.public.xml'
}

function Convert-RsaParametersToXml {
    param(
        [Parameter(Mandatory = $true)]
        [System.Security.Cryptography.RSAParameters]$Parameters,
        [switch]$IncludePrivate
    )

    $builder = New-Object System.Text.StringBuilder
    [void]$builder.AppendLine('<RSAKeyValue>')
    foreach ($name in @('Modulus', 'Exponent')) {
        $value = $Parameters.$name
        if ($null -eq $value) {
            throw "В параметрах RSA отсутствует поле $name."
        }
        [void]$builder.Append('  <')
        [void]$builder.Append($name)
        [void]$builder.Append('>')
        [void]$builder.Append([Convert]::ToBase64String($value))
        [void]$builder.Append('</')
        [void]$builder.Append($name)
        [void]$builder.AppendLine('>')
    }
    if ($IncludePrivate) {
        foreach ($name in @('P', 'Q', 'DP', 'DQ', 'InverseQ', 'D')) {
            $value = $Parameters.$name
            if ($null -eq $value) {
                throw "В закрытом ключе RSA отсутствует поле $name."
            }
            [void]$builder.Append('  <')
            [void]$builder.Append($name)
            [void]$builder.Append('>')
            [void]$builder.Append([Convert]::ToBase64String($value))
            [void]$builder.Append('</')
            [void]$builder.Append($name)
            [void]$builder.AppendLine('>')
        }
    }
    [void]$builder.AppendLine('</RSAKeyValue>')
    return $builder.ToString()
}

$PrivateKeyPath = [System.IO.Path]::GetFullPath($PrivateKeyPath)
$PublicKeyPath = [System.IO.Path]::GetFullPath($PublicKeyPath)

if (-not (Test-Path -LiteralPath $PrivateKeyPath) -and (Test-Path -LiteralPath $PublicKeyPath) -and -not $Force) {
    throw "Публичный ключ $PublicKeyPath уже существует, а закрытый $PrivateKeyPath нет. Укажите другой путь или используйте -Force."
}
if ((Test-Path -LiteralPath $PrivateKeyPath) -and -not $Force) {
    throw "Закрытый ключ уже существует: $PrivateKeyPath. Используйте -Force, чтобы заменить его."
}

$privateDirectory = Split-Path -Parent $PrivateKeyPath
if ($privateDirectory) {
    [System.IO.Directory]::CreateDirectory($privateDirectory) | Out-Null
}
$publicDirectory = Split-Path -Parent $PublicKeyPath
if ($publicDirectory) {
    [System.IO.Directory]::CreateDirectory($publicDirectory) | Out-Null
}

$rsa = New-Object System.Security.Cryptography.RSACng $KeySize
try {
    $parameters = $rsa.ExportParameters($true)
} finally {
    $rsa.Dispose()
}

$utf8 = New-Object System.Text.UTF8Encoding($false)
$privateXml = Convert-RsaParametersToXml -Parameters $parameters -IncludePrivate
$publicXml = Convert-RsaParametersToXml -Parameters $parameters

[System.IO.File]::WriteAllText($PrivateKeyPath, $privateXml, $utf8)
[System.IO.File]::WriteAllText($PublicKeyPath, $publicXml, $utf8)

Write-Host "Закрытый ключ: $PrivateKeyPath"
Write-Host "Публичный ключ: $PublicKeyPath"
Write-Host 'Храните закрытый ключ вне репозитория в защищённом месте и не коммитьте его.'
