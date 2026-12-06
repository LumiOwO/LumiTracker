param(
    [ValidateSet('Build', 'Publish')]
    [string]$Action = 'Build',
    [ValidateSet('Release', 'Debug')]
    [string]$Configuration = 'Release',
    [string]$PublishDir = ''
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

$msbuild = Find-MSBuild
$sln = Join-Path $repoRoot 'LumiTracker.sln'
Write-Host "Using MSBuild: $msbuild"
Write-Host "Building LumiTracker.sln ($Configuration|x64)..."

& $msbuild $sln /t:Restore,Build /p:Configuration=$Configuration /p:Platform=x64 /m /v:minimal
if ($LASTEXITCODE -ne 0) {
    throw "MSBuild failed with exit code $LASTEXITCODE"
}

Write-Host "Build succeeded ($Configuration|x64)."

if ($Action -eq 'Publish') {
    $dest = if ($PublishDir) { [IO.Path]::GetFullPath($PublishDir) } else { Join-Path $repoRoot 'publish' }
    Write-Host "Running packaging into $dest ..."
    $pkgScript = Join-Path $repoRoot 'cicd\packaging\package.py'
    & python -B $pkgScript $dest
    if ($LASTEXITCODE -ne 0) {
        throw "package.py failed with exit code $LASTEXITCODE"
    }
}
