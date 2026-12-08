param(
    [ValidateSet('Build', 'Publish')]
    [string]$Action = 'Build',
    [ValidateSet('Release', 'Debug')]
    [string]$Configuration = 'Release',
    [string]$PublishDir = '',
    [ValidateSet('full', 'patch')]
    [string]$PackageMode = 'full',
    [string]$Version = '',
    [switch]$SkipBuild,
    [switch]$SkipPrepareStaging,
    [switch]$SkipSmoke,
    [string]$PythonBaseline = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))

function Find-MSBuild {
    $command = Get-Command MSBuild.exe -ErrorAction SilentlyContinue
    if ($command -and [Diagnostics.FileVersionInfo]::GetVersionInfo($command.Source).FileMajorPart -eq 17) {
        return $command.Source
    }
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (Test-Path -LiteralPath $vswhere) {
        $found = & $vswhere -latest -version '[17.0,18.0)' -products '*' -requires Microsoft.Component.MSBuild -find 'MSBuild\**\Bin\MSBuild.exe'
        if ($LASTEXITCODE -eq 0 -and $found) {
            return @($found)[0]
        }
    }
    throw 'Visual Studio 2022 MSBuild.exe was not found via PATH or vswhere.'
}

function Read-InformationalVersion {
    param([string]$Root)
    $propsPath = Join-Path $Root 'Directory.Build.props'
    if (-not (Test-Path -LiteralPath $propsPath)) {
        throw "Directory.Build.props not found: $propsPath"
    }
    $content = Get-Content -LiteralPath $propsPath -Raw -Encoding UTF8
    $ver = if ($content -match '<VersionNumber>(.*?)</VersionNumber>') { $matches[1].Trim() } else { '' }
    $beta = if ($content -match '<BetaNumber>(.*?)</BetaNumber>') { $matches[1].Trim() } else { '' }
    if (-not $ver) {
        throw 'VersionNumber is empty in Directory.Build.props'
    }
    if ($beta) { return "$ver-beta$beta" }
    return $ver
}

$msbuild = Find-MSBuild
$sln = Join-Path $repoRoot 'LumiTracker.sln'
Write-Host "Using MSBuild: $msbuild"

if (-not $SkipBuild) {
    Write-Host "Building LumiTracker.sln ($Configuration|x64)..."
    & $msbuild $sln /t:Restore,Build /p:Configuration=$Configuration /p:Platform=x64 /m /v:minimal
    if ($LASTEXITCODE -ne 0) {
        throw "MSBuild failed with exit code $LASTEXITCODE"
    }
    Write-Host "Build succeeded ($Configuration|x64)."
}

if ($Action -eq 'Publish') {
    $dest = if ($PublishDir) { [IO.Path]::GetFullPath($PublishDir) } else { Join-Path $repoRoot 'publish' }
    $infoVer = if ($Version) { $Version.Trim() } else { Read-InformationalVersion -Root $repoRoot }
    $pkgScript = Join-Path $repoRoot 'cicd\packaging\package.py'

    if (-not $SkipPrepareStaging) {
        Write-Host "Preparing publish staging directory: $dest ..."
        & python -B $pkgScript $dest --prepare-staging
        if ($LASTEXITCODE -ne 0) {
            throw "package.py --prepare-staging failed with exit code $LASTEXITCODE"
        }
    }

    $appStageDir = Join-Path (Join-Path $dest 'LumiTracker') ("LumiTrackerApp-$infoVer")
    $appStageDirWithSlash = $appStageDir.TrimEnd('\') + '\'
    $mainProj = Join-Path $repoRoot 'src\LumiTracker\LumiTracker.csproj'

    Write-Host "Publishing LumiTracker + OB ($Configuration|x64) to $appStageDirWithSlash ..."
    & $msbuild $mainProj /t:Publish /p:Configuration=$Configuration /p:Platform=x64 /p:PublishProfile=publish-x64 "/p:PublishDir=$appStageDirWithSlash" /v:minimal
    if ($LASTEXITCODE -ne 0) {
        throw "MSBuild Publish failed with exit code $LASTEXITCODE"
    }

    $pkgArgs = @('-B', $pkgScript, $dest)
    if ($PackageMode -eq 'patch') {
        $pkgArgs += 'skip_full'
    }
    $pkgArgs += @('--version', $infoVer)
    if (-not $SkipSmoke) {
        $pkgArgs += '--smoke-staged'
    }
    if ($PythonBaseline) {
        $pkgArgs += @('--python-baseline', $PythonBaseline)
    }

    Write-Host "Running packaging ($PackageMode) into $dest ..."
    & python @pkgArgs
    if ($LASTEXITCODE -ne 0) {
        throw "package.py failed with exit code $LASTEXITCODE"
    }
    Write-Host "Publish & packaging ($PackageMode) succeeded for v$infoVer."
}
