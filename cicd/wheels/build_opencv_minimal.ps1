param(
    [Parameter(Mandatory = $true)][string]$OpenCvPythonDir,
    [string]$OpenCvDir,
    [string]$PythonExe = 'python',
    [string]$OutputDir = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$pythonPath = (Get-Command -Name $PythonExe -CommandType Application -ErrorAction Stop).Source
$wrapperRoot = (Resolve-Path -LiteralPath $OpenCvPythonDir).Path
$outputRoot = [IO.Path]::GetFullPath($(if ($OutputDir) { $OutputDir } else { $PSScriptRoot }))
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$scratch = Join-Path $repoRoot 'agent\temp\opencv-minimal-build'
New-Item -ItemType Directory -Path $scratch -Force | Out-Null

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable exited with code $LASTEXITCODE" }
}

$head = & git -C $wrapperRoot rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Cannot read the opencv-python checkout.' }
$tag = & git -C $wrapperRoot rev-parse '84^{commit}'
if ($LASTEXITCODE -ne 0 -or $head -ne $tag) { throw 'Check out opencv-python tag 84 before building.' }
Invoke-Checked 'git' @('-C', $wrapperRoot, 'diff', '--exit-code', 'HEAD', '--', 'setup.py')

$sourceRoot = Join-Path $wrapperRoot 'opencv'
if ($OpenCvDir) {
    $externalSource = (Resolve-Path -LiteralPath $OpenCvDir).Path
    $sourceHead = & git -C $externalSource rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $sourceHead -ne '71d3237a093b60a27601c20e9ee6c3e52154e8b1') {
        throw 'OpenCvDir must contain the official OpenCV 4.10.0 source commit.'
    }
    $item = Get-Item -LiteralPath $sourceRoot -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        if ([IO.Path]::GetFullPath($item.Target[0]) -ne $externalSource) {
            throw 'The existing opencv junction points to a different source tree.'
        }
    }
    elseif ($item -and @(Get-ChildItem -LiteralPath $sourceRoot -Force).Count -gt 0) {
        if ([IO.Path]::GetFullPath($sourceRoot) -ne $externalSource) {
            throw 'The opencv directory is not empty; use its checkout or supply an empty submodule directory.'
        }
    }
    else {
        if ($item) { Remove-Item -LiteralPath $sourceRoot }
        New-Item -ItemType Junction -Path $sourceRoot -Target $externalSource | Out-Null
    }
}
$sourceHead = & git -C $sourceRoot rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $sourceHead -ne '71d3237a093b60a27601c20e9ee6c3e52154e8b1') {
    throw 'Initialize the opencv submodule at the official OpenCV 4.10.0 commit.'
}
Invoke-Checked 'git' @('-C', $sourceRoot, 'diff', '--exit-code', 'HEAD', '--')

$probe = @'
import struct, sys, numpy, skbuild, setuptools, wheel
assert sys.version_info[:2] == (3, 9) and struct.calcsize('P') == 8, 'Python 3.9 x64 is required'
assert numpy.__version__ == '1.26.4', 'Install numpy==1.26.4 in the build interpreter'
assert skbuild.__version__ == '0.18.1', 'Install scikit-build==0.18.1'
assert setuptools.__version__ == '59.2.0', 'Install setuptools==59.2.0'
assert wheel.__version__ == '0.43.0', 'Install wheel==0.43.0'
'@
Invoke-Checked $pythonPath @('-B', '-c', $probe)

$environment = @{
    ENABLE_HEADLESS = '1'
    ENABLE_CONTRIB = '0'
    ENABLE_JAVA = '0'
    ENABLE_ROLLING = '0'
    CI_BUILD = '0'
    CMAKE_GENERATOR = 'Visual Studio 17 2022'
    CMAKE_BUILD_PARALLEL_LEVEL = '8'
    SKBUILD_CONFIGURE_OPTIONS = $null
    PYTHONDONTWRITEBYTECODE = '1'
    CMAKE_ARGS = @(
        '-DBUILD_LIST=core,flann,imgproc,imgcodecs,videoio,features2d,python3',
        '-DWITH_FFMPEG=OFF -DWITH_MSMF=ON -DWITH_DSHOW=OFF -DWITH_PROTOBUF=OFF -DBUILD_PROTOBUF=OFF -DWITH_ITT=OFF',
        '-DBUILD_OPENEXR=OFF -DWITH_OPENEXR=OFF -DWITH_TIFF=OFF -DWITH_OPENJPEG=OFF -DWITH_JASPER=OFF -DWITH_IMGCODEC_HDR=OFF -DWITH_IMGCODEC_SUNRASTER=OFF -DWITH_IMGCODEC_PXM=OFF -DWITH_IMGCODEC_PFM=OFF'
    ) -join ' '
}
$previous = @{}
$setupPath = Join-Path $wrapperRoot 'setup.py'
$setupBytes = [IO.File]::ReadAllBytes($setupPath)
$setup = [Text.Encoding]::UTF8.GetString($setupBytes)
$matcher = '            if os.name == "nt"'
$replacement = '            if os.name == "nt" and not re.search(r"(?:^|\s)-DWITH_FFMPEG(?::BOOL)?=OFF(?:\s|$)", os.environ.get("CMAKE_ARGS", ""), re.IGNORECASE)'
if ([regex]::Matches($setup, [regex]::Escape($matcher)).Count -ne 1) {
    throw 'Unexpected upstream FFmpeg matcher; refusing to patch setup.py.'
}
$gapiGuard = '                    if not found and "gapi" not in relpath_re:'
$gapiReplacement = '                    if not found and "gapi" not in relpath_re and "py.typed" not in relpath_re and "/typing/" not in relpath_re:'
if ([regex]::Matches($setup, [regex]::Escape($gapiGuard)).Count -ne 1) {
    throw 'Unexpected upstream gapi optional-output guard; refusing to patch setup.py.'
}
$dist = Join-Path $scratch ([Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $dist | Out-Null
try {
    foreach ($name in $environment.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $environment[$name], 'Process')
    }
    # Only wheel file selection changes; the OpenCV source remains untouched.
    $patched = $setup.Replace($matcher, $replacement).Replace($gapiGuard, $gapiReplacement)
    [IO.File]::WriteAllText($setupPath, $patched, [Text.UTF8Encoding]::new($false))
    Push-Location -LiteralPath $wrapperRoot
    try {
        Invoke-Checked $pythonPath @('-B', 'setup.py', 'bdist_wheel', '--py-limited-api=cp39', '--dist-dir', $dist)
    }
    finally { Pop-Location }
    $wheels = @(Get-ChildItem -LiteralPath $dist -Filter 'opencv_python_headless-4.10.0.84-cp39-abi3-win_amd64.whl' -File)
    if ($wheels.Count -ne 1) { throw 'Expected one OpenCV 4.10.0.84 cp39-abi3 Windows x64 wheel.' }
    New-Item -ItemType Directory -Path $outputRoot -Force | Out-Null
    Copy-Item -LiteralPath $wheels[0].FullName -Destination $outputRoot
    Write-Host "Minimal OpenCV wheel: $($wheels[0].Name) ($($wheels[0].Length) bytes)"
}
finally {
    [IO.File]::WriteAllBytes($setupPath, $setupBytes)
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
