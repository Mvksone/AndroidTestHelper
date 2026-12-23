[CmdletBinding()]
param(
    [string]$BuildDirectory = '',
    [string]$PayloadZip = '',
    [string]$PublicKeyPath = '',
    [switch]$SkipTests,
    [switch]$RunTests
)

$ErrorActionPreference = 'Stop'

if (-not $BuildDirectory) {
    $BuildDirectory = Join-Path $PSScriptRoot 'build'
}
if (-not $PublicKeyPath) {
    $PublicKeyPath = Join-Path $PSScriptRoot 'update-key.public.xml'
}
$BuildDirectory = [System.IO.Path]::GetFullPath($BuildDirectory)
$PublicKeyPath = [System.IO.Path]::GetFullPath($PublicKeyPath)
$repoRoot = Split-Path -Parent $PSScriptRoot

function Resolve-Csc {
    if ($env:ATH_CSC -and (Test-Path -LiteralPath $env:ATH_CSC)) {
        return $env:ATH_CSC
    }
    $candidates = @(
        (Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'),
        (Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe')
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }
    $command = Get-Command csc.exe -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }
    throw 'Не найден компилятор C# (.NET Framework csc.exe). Установите .NET Framework 4.7.2 Developer Pack.'
}

function Resolve-ReferenceAssemblies {
    $candidates = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Reference Assemblies\Microsoft\Framework\.NETFramework'),
        (Join-Path $env:ProgramFiles 'Reference Assemblies\Microsoft\Framework\.NETFramework')
    )
    foreach ($root in $candidates) {
        if (-not $root -or -not (Test-Path -LiteralPath $root)) {
            continue
        }
        $directories = Get-ChildItem -LiteralPath $root -Directory |
            Where-Object { $_.Name -match '^v4\.\d+(\.\d+)?$' } |
            Sort-Object @{ Expression = {
                try { [version]($_.Name.Substring(1)) } catch { [version]'0.0' }
            } } -Descending
        foreach ($directory in $directories) {
            $version = [version]($directory.Name.Substring(1))
            if ($version -ge [version]'4.7.2') {
                return $directory.FullName
            }
        }
    }
    throw 'Не найдены reference assemblies .NET Framework 4.7.2+. Установите .NET Framework 4.7.2 Developer Pack.'
}

function Invoke-Csc {
    param(
        [Parameter(Mandatory = $true)][string]$Output,
        [Parameter(Mandatory = $true)][string]$Target,
        [Parameter(Mandatory = $true)][string[]]$Sources,
        [string[]]$Resources = @(),
        [string]$Icon = '',
        [string]$Manifest = '',
        [string[]]$References = @()
    )
    $arguments = New-Object System.Collections.Generic.List[string]
    $arguments.Add('/nologo')
    $arguments.Add('/noconfig')
    $arguments.Add('/nostdlib')
    $arguments.Add('/codepage:65001')
    $arguments.Add('/nowarn:0649')
    $arguments.Add("/target:$Target")
    $arguments.Add('/platform:anycpu')
    $arguments.Add('/optimize+')
    $arguments.Add('/debug-')
    $arguments.Add("/out:$Output")
    if ($Icon) {
        $arguments.Add("/win32icon:$Icon")
    }
    if ($Manifest) {
        $arguments.Add("/win32manifest:$Manifest")
    }
    foreach ($reference in $References) {
        $arguments.Add("/r:$reference")
    }
    foreach ($resource in $Resources) {
        $arguments.Add("/resource:$resource")
    }
    foreach ($source in $Sources) {
        $arguments.Add($source)
    }

    $argumentArray = $arguments.ToArray()
    & $script:csc @argumentArray
    if ($LASTEXITCODE -ne 0) {
        throw "Компиляция $Output завершилась с кодом $LASTEXITCODE."
    }
    $file = Get-Item -LiteralPath $Output
    Write-Host ("Собрано: {0} ({1:N0} байт)" -f $file.FullName, $file.Length)
}

$script:csc = Resolve-Csc
$referenceRoot = Resolve-ReferenceAssemblies
Write-Host "Компилятор: $script:csc"
Write-Host "Reference assemblies: $referenceRoot"

if (-not (Test-Path -LiteralPath $BuildDirectory)) {
    [System.IO.Directory]::CreateDirectory($BuildDirectory) | Out-Null
}
if (-not (Test-Path -LiteralPath $PublicKeyPath -PathType Leaf)) {
    throw "Не найден открытый ключ подписи: $PublicKeyPath"
}

$referenceNames = @(
    'mscorlib.dll', 'System.dll', 'System.Core.dll', 'System.Drawing.dll',
    'System.Windows.Forms.dll', 'System.Web.Extensions.dll',
    'System.IO.Compression.dll', 'System.IO.Compression.FileSystem.dll', 'System.Xml.dll'
)
$references = @()
foreach ($name in $referenceNames) {
    $path = Join-Path $referenceRoot $name
    if (-not (Test-Path -LiteralPath $path)) {
        throw "В reference assemblies нет $name"
    }
    $references += $path
}

$sharedSources = @(Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'src\Shared') -Filter '*.cs' -File |
    ForEach-Object { $_.FullName })

$updaterSources = @()
$updaterSources += $sharedSources
$updaterSources += @(Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'src\AndroidTestHelper.Updater') -Filter '*.cs' -File |
    ForEach-Object { $_.FullName })
$updaterSources += (Join-Path $PSScriptRoot 'src\AndroidTestHelper.Updater\Properties\AssemblyInfo.cs')

$updaterPath = Join-Path $BuildDirectory 'AndroidTestHelper.Updater.exe'
Invoke-Csc -Output $updaterPath -Target 'winexe' -Sources $updaterSources `
    -References $references `
    -Icon (Join-Path $repoRoot 'assets\icon.ico') `
    -Manifest (Join-Path $PSScriptRoot 'src\AndroidTestHelper.Updater\app.manifest') `
    -Resources @("$PublicKeyPath,AndroidTestHelper.Updater.update-key.public.xml")

if (-not $SkipTests) {
    $testSources = @()
    $testSources += $sharedSources
    $testSources += (Join-Path $PSScriptRoot 'src\AndroidTestHelper.Installer\InstallFileTransaction.cs')
    $testSources += (Join-Path $PSScriptRoot 'src\AndroidTestHelper.Installer\InstallerOptions.cs')
    $testSources += (Join-Path $PSScriptRoot 'tests\UpdateTests.cs')
    $testPath = Join-Path $BuildDirectory 'UpdateTests.exe'
    Invoke-Csc -Output $testPath -Target 'exe' -Sources $testSources `
        -References $references
    if ($RunTests) {
        Write-Host 'Запуск тестов обновления...'
        & $testPath
        if ($LASTEXITCODE -ne 0) {
            throw "Тесты обновления завершились с кодом $LASTEXITCODE."
        }
    }
}

if ($PayloadZip) {
    $PayloadZip = [System.IO.Path]::GetFullPath($PayloadZip)
    if (-not (Test-Path -LiteralPath $PayloadZip -PathType Leaf)) {
        throw "Не найден payload.zip: $PayloadZip"
    }
    $installerSources = @()
    $installerSources += $sharedSources
    $installerSources += @(Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'src\AndroidTestHelper.Installer') -Filter '*.cs' -File |
        ForEach-Object { $_.FullName })
    $installerSources += (Join-Path $PSScriptRoot 'src\AndroidTestHelper.Installer\Properties\AssemblyInfo.cs')
    $installerPath = Join-Path $BuildDirectory 'AndroidTestHelper.Setup.exe'
    Invoke-Csc -Output $installerPath -Target 'winexe' -Sources $installerSources `
        -References $references `
        -Icon (Join-Path $repoRoot 'assets\icon.ico') `
        -Manifest (Join-Path $PSScriptRoot 'src\AndroidTestHelper.Installer\app.manifest') `
        -Resources @("$PayloadZip,AndroidTestHelper.Installer.payload.zip")
}
