param(
    [string]$BaselineReport,
    [ValidateSet('fast', 'all')][string]$Suite = 'fast',
    [switch]$Benchmark,
    [ValidateRange(1, 61)][int]$Jobs = 1,
    [ValidateRange(1, 2147483647)][int]$Repeat = 1,
    [switch]$CompareSubset,
    [switch]$SkipBuild,
    [switch]$CheckClean
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($Benchmark -and $Jobs -gt 1) { throw '-Benchmark requires -Jobs 1 for noise-free latency measurements.' }
$effectiveJobs = if ($Benchmark) { 1 } elseif ($PSBoundParameters.ContainsKey('Jobs')) { $Jobs } else { [Math]::Min(6, [Math]::Max(1, [Environment]::ProcessorCount)) }
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
if ($BaselineReport) { $BaselineReport = [IO.Path]::GetFullPath($BaselineReport) }

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments, [int[]]$Accepted = @(0))
    Write-Host ('> ' + $Executable + ' ' + ($Arguments -join ' '))
    & $Executable @Arguments
    if ($LASTEXITCODE -notin $Accepted) { throw "$Executable exited with code $LASTEXITCODE" }
}

function Find-MSBuild {
    $command = Get-Command MSBuild.exe -ErrorAction SilentlyContinue
    if ($command -and [Diagnostics.FileVersionInfo]::GetVersionInfo($command.Source).FileMajorPart -eq 17) {
        return $command.Source
    }
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (Test-Path -LiteralPath $vswhere) {
        $found = & $vswhere -latest -version '[17.0,18.0)' -products '*' -requires Microsoft.Component.MSBuild -find 'MSBuild\**\Bin\MSBuild.exe'
        if ($LASTEXITCODE -eq 0 -and $found) { return @($found)[0] }
    }
    throw 'Visual Studio 2022 MSBuild.exe was not found via PATH or vswhere.'
}

function Get-AppOutputSnapshot {
    $snapshot = @{}
    foreach ($configuration in @('Debug', 'Release')) {
        $pattern = Join-Path $repoRoot "bin\x64\$configuration\LumiTrackerApp-*"
        foreach ($app in @(Get-ChildItem -Path $pattern -Directory -ErrorAction SilentlyContinue)) {
            foreach ($entry in @(Get-ChildItem -LiteralPath $app.FullName -Force -ErrorAction SilentlyContinue)) {
                $length = if ($entry -is [IO.FileInfo]) { $entry.Length } else { -1 }
                $isLink = (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)
                $snapshot[$entry.FullName] = "$length|$($entry.LastWriteTimeUtc.Ticks)|$isLink"
            }
        }
    }
    return $snapshot
}

function Assert-TestIsolation {
    param([hashtable]$BeforeAppSnapshot)
    $testDlls = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'bin\tests') -Filter LumiTracker.Tests.dll -Recurse -File)
    if ($testDlls.Count -eq 0) { throw 'Missing isolated test output under bin\tests.' }
    foreach ($configuration in @('Debug', 'Release')) {
        $apps = @(Get-ChildItem -Path (Join-Path $repoRoot "bin\x64\$configuration\LumiTrackerApp-*") -Directory -ErrorAction SilentlyContinue)
        foreach ($app in $apps) {
            $leaked = @(Get-ChildItem -LiteralPath $app.FullName -File | Where-Object {
                $_.Name -eq 'LumiTracker.Tests.dll' -or $_.Name -like 'xunit.*.dll'
            })
            if ($leaked.Count) { throw "Test assemblies leaked into $($app.FullName): $($leaked.Name -join ', ')" }
        }
    }
    $afterSnapshot = Get-AppOutputSnapshot
    if ($null -ne $BeforeAppSnapshot) {
        foreach ($key in $afterSnapshot.Keys) {
            if (-not $BeforeAppSnapshot.ContainsKey($key)) {
                throw "Isolated test build created unexpected entry in app output: $key"
            }
            if ($BeforeAppSnapshot[$key] -ne $afterSnapshot[$key]) {
                throw "Isolated test build modified app output entry: $key"
            }
        }
    }
    $junctions = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'bin\tests') -Recurse -Force |
        Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint })
    if ($junctions.Count) { throw 'Test outputs contain runtime junctions.' }
    Write-Host 'Test output isolation: PASS'
}

function Invoke-ResourceSmoke {
    $smokeRoot = Join-Path $repoRoot ('agent\temp\smoke-resources\' + [Guid]::NewGuid().ToString('N'))
    $processes = @{}
    try {
        foreach ($configuration in @('Debug', 'Release')) {
            $apps = @(Get-ChildItem -Path (Join-Path $repoRoot "bin\x64\$configuration\LumiTrackerApp-*") -Directory)
            if ($apps.Count -ne 1) { throw "Expected one $configuration application directory; found $($apps.Count)." }
            foreach ($name in @('LumiTrackerApp.exe', 'LumiTrackerOB.exe')) {
                $info = [Diagnostics.ProcessStartInfo]::new((Join-Path $apps[0].FullName $name), '--smoke-resources')
                $info.UseShellExecute = $false
                $info.CreateNoWindow = $true
                $info.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
                $info.WorkingDirectory = $apps[0].FullName
                $info.EnvironmentVariables['LUMITRACKER_DATA_ROOT'] = Join-Path $smokeRoot "$configuration-$name"
                $info.EnvironmentVariables['LUMITRACKER_INSTANCE_ID'] = [Guid]::NewGuid().ToString('N')
                $processes["$configuration $name"] = [Diagnostics.Process]::Start($info)
            }
        }
        $timer = [Diagnostics.Stopwatch]::StartNew()
        foreach ($label in $processes.Keys) {
            $process = $processes[$label]
            if (-not $process.WaitForExit([Math]::Max(0, 60000 - [int]$timer.ElapsedMilliseconds))) {
                throw "$label resource smoke timed out."
            }
            if ($process.ExitCode -ne 0) { throw "$label resource smoke exited $($process.ExitCode)." }
            Write-Host "$label --smoke-resources: PASS"
        }
    }
    finally {
        foreach ($process in $processes.Values) {
            try {
                if (-not $process.HasExited) {
                    $process.Kill()
                    $process.WaitForExit()
                }
            }
            finally { $process.Dispose() }
        }
        $allowedRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot 'agent\temp\smoke-resources')) + [IO.Path]::DirectorySeparatorChar
        if (-not [IO.Path]::GetFullPath($smokeRoot).StartsWith($allowedRoot, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Refusing to remove a smoke directory outside agent/temp/smoke-resources.'
        }
        if (Test-Path -LiteralPath $smokeRoot) { Remove-Item -LiteralPath $smokeRoot -Recurse -Force }
    }
}

Push-Location -LiteralPath $repoRoot
try {
    if (-not $SkipBuild) {
        $msbuild = Find-MSBuild
        foreach ($configuration in @('Debug', 'Release')) {
            Invoke-Checked $msbuild @('LumiTracker.sln', '/restore', '/m', "/p:Configuration=$configuration", '/p:Platform=x64', '/verbosity:minimal')
        }
    }
    $beforeAppSnapshot = Get-AppOutputSnapshot
    Invoke-Checked 'dotnet' @('test', 'tests\LumiTracker.Tests\LumiTracker.Tests.csproj', '-p:Configuration=Debug', '-p:Platform=x64', '-p:LumiTestBuild=true', '--verbosity', 'normal')
    Assert-TestIsolation -BeforeAppSnapshot $beforeAppSnapshot
    Invoke-ResourceSmoke

    $python = Join-Path $repoRoot 'python\python.exe'
    $pipeline = 'src\LumiTracker.Watcher\watcher\test\run_pipeline.py'
    Invoke-Checked $python @('-E', '-B', 'cicd\scripts\run_py_tests.py', '--jobs', [string]$effectiveJobs, '--files',
        'src\LumiTracker.Watcher\watcher\test\pipeline\test_pipeline.py',
        'src\LumiTracker.Watcher\watcher\test\pipeline\test_remote_media.py',
        'src\LumiTracker.Watcher\watcher\test\test_protocol.py',
        'src\LumiTracker.Watcher\watcher\test\test_runtime.py',
        'src\LumiTracker.Watcher\watcher\test\test_m5_config_events.py',
        'src\LumiTracker.Watcher\watcher\test\test_m5_threading.py',
        'src\LumiTracker.Watcher\watcher\test\test_triple_buffer.py',
        'src\LumiTracker.Watcher\watcher\test\test_backend_runtime.py',
        'src\LumiTracker.Watcher\watcher\test\test_stage2_correctness.py',
        'src\LumiTracker.Watcher\watcher\test\test_stream_filter.py',
        'src\LumiTracker.Watcher\watcher\test\test_cv_engine.py',
        'src\LumiTracker.Watcher\watcher\test\test_center_layout.py',
        'src\LumiTracker.Watcher\watcher\test\test_cv_tasks.py',
        'src\LumiTracker.Watcher\watcher\test\test_logic_pipeline_v2.py',
        'src\LumiTracker.Watcher\watcher\test\test_logic_engine_pure.py',
        'src\LumiTracker.Watcher\watcher\test\test_v23_architecture.py',
        'src\LumiTracker.Watcher\watcher\test\test_v24_phase9.py',
        'src\LumiTracker.Watcher\watcher\test\test_database_builder.py',
        'src\LumiTracker.Watcher\watcher\test\test_multi_resolution.py')
    $cardScriptTest = Join-Path $repoRoot 'src\LumiTracker.Watcher\watcher\test\test_card_scripts.py'
    $toolingPython = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $toolingPython) { throw 'Tooling python is required to run card-script and cicd tests.' }
    $toolingTests = @('src\LumiTracker.Watcher\watcher\test\test_v25_phase10.py')
    if (Test-Path -LiteralPath $cardScriptTest) { $toolingTests += $cardScriptTest }
    Invoke-Checked $toolingPython.Source (@('-B', 'cicd\scripts\run_py_tests.py', '--jobs', [string]$effectiveJobs, '--files') + $toolingTests)
    Invoke-Checked $toolingPython.Source @('-B', 'cicd\scripts\run_py_tests.py', '--jobs', [string]$effectiveJobs, '--discover', 'cicd\tests', '--pattern', 'test_*.py')
    Invoke-Checked $python @('-E', '-B', $pipeline, 'validate', '--all')
    $arguments = @('-E', '-B', $pipeline, 'run', '--suite', $Suite)
    if ($Benchmark) { $arguments += @('--benchmark', '--repeat', [string]$Repeat) }
    if (-not $Benchmark -and -not $PSBoundParameters.ContainsKey('Jobs')) {
        $Jobs = $effectiveJobs
    }
    if ($Jobs -gt 1 -and -not $Benchmark) { $arguments += @('--jobs', [string]$Jobs) }
    Write-Host ('> ' + $python + ' ' + ($arguments -join ' '))
    # Capture UTF-8 stdout cleanly regardless of host Windows console code page.
    $prevOutEncoding = [Console]::OutputEncoding
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    try {
        $reportJson = & $python @arguments
        $stageExit = $LASTEXITCODE
    }
    finally {
        [Console]::OutputEncoding = $prevOutEncoding
    }
    if ($stageExit -notin @(0, 3)) { throw "Stage 1A run exited with code $stageExit" }
    $report = ($reportJson -join "`n") | ConvertFrom-Json
    $results = @($report.results)
    if ($results.Count -eq 0) { throw "Stage 1A suite '$Suite' produced zero results." }
    $disallowed = @($results | Where-Object { $_.status -notin @('PASS', 'XFAIL', 'OBSERVED') })
    if ($disallowed.Count -gt 0) {
        $summary = ($disallowed | ForEach-Object { "$($_.id)=$($_.status)" }) -join ', '
        throw "Stage 1A suite '$Suite' reported disallowed statuses: $summary"
    }
    $reportPath = Join-Path $report.run_dir 'report.json'
    Write-Host "Stage 1A report: $reportPath"
    if ($BaselineReport) {
        $compare = @('-E', '-B', 'cicd\scripts\compare_runs.py', '--base', $BaselineReport, '--target', $reportPath)
        if ($CompareSubset -or $Suite -eq 'fast') { $compare += '--allow-subset' }
        if (-not $Benchmark) { $compare += '--skip-latency' }
        Invoke-Checked $python $compare
    }
    if ($CheckClean) {
        $status = & git status --porcelain
        if ($LASTEXITCODE -ne 0) { throw 'git status failed.' }
        if ($status) { throw "Working tree is not clean:`n$($status -join "`n")" }
    }
    Write-Host 'Milestone verification: PASS'
}
catch {
    Write-Error $_ -ErrorAction Continue
    exit 1
}
finally {
    Pop-Location
}
