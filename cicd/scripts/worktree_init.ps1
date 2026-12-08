param(
    [Parameter(Position = 0)]
    [string]$WorktreePath = ".",
    [string]$SourceWorktree = "",
    [switch]$CheckOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$script:Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Normalize-FullPath {
    param([string]$PathValue)
    return ([System.IO.Path]::GetFullPath($PathValue)).TrimEnd('\', '/')
}

function Resolve-EffectiveTarget {
    param([string]$PathValue)
    $normalized = Normalize-FullPath $PathValue
    $item = Get-Item -LiteralPath $normalized -Force -ErrorAction SilentlyContinue
    if ($null -ne $item -and (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) -and $item.Target) {
        $rawTarget = if ($item.Target -is [System.Array]) { $item.Target[0] } else { $item.Target }
        if ($rawTarget) {
            return Normalize-FullPath $rawTarget
        }
    }
    return $normalized
}

function Resolve-RelativeOrFullPath {
    param(
        [string]$BaseDir,
        [string]$RawPath
    )
    $trimmed = $RawPath.Trim()
    if ([System.IO.Path]::IsPathRooted($trimmed)) {
        return Normalize-FullPath $trimmed
    }
    return Normalize-FullPath (Join-Path $BaseDir $trimmed)
}

function Write-Utf8LfFile {
    param(
        [string]$FilePath,
        [string]$ExpectedContent,
        [switch]$CheckOnlyMode
    )

    $needsWrite = $true
    if (Test-Path -LiteralPath $FilePath) {
        $existingBytes = [System.IO.File]::ReadAllBytes($FilePath)
        $expectedBytes = $script:Utf8NoBom.GetBytes($ExpectedContent)
        if ($existingBytes.Length -eq $expectedBytes.Length) {
            $same = $true
            for ($i = 0; $i -lt $existingBytes.Length; $i++) {
                if ($existingBytes[$i] -ne $expectedBytes[$i]) {
                    $same = $false
                    break
                }
            }
            if ($same) {
                $needsWrite = $false
            }
        }
    }

    if (-not $needsWrite) {
        return $true
    }

    if ($CheckOnlyMode) {
        Write-Error "Pointer file mismatch: $FilePath"
        return $false
    }

    if (Test-Path -LiteralPath $FilePath) {
        $attrs = [System.IO.File]::GetAttributes($FilePath)
        $cleanAttrs = $attrs -band (-bnot ([System.IO.FileAttributes]::ReadOnly -bor [System.IO.FileAttributes]::Hidden))
        if ($cleanAttrs -eq 0) {
            $cleanAttrs = [System.IO.FileAttributes]::Normal
        }
        [System.IO.File]::SetAttributes($FilePath, $cleanAttrs)
    }

    [System.IO.File]::WriteAllText($FilePath, $ExpectedContent, $script:Utf8NoBom)
    return $true
}

function Ensure-Junction {
    param(
        [string]$LinkPath,
        [string]$TargetPath,
        [switch]$CheckOnlyMode
    )

    if (-not (Test-Path -LiteralPath $TargetPath)) {
        Write-Host "[worktree_init] Skipping missing target: $TargetPath"
        return $true
    }

    $normalizedTarget = Normalize-FullPath $TargetPath
    $parentDir = Split-Path -Parent $LinkPath
    if (-not (Test-Path -LiteralPath $parentDir)) {
        if ($CheckOnlyMode) {
            Write-Error "Missing parent directory for junction: $LinkPath"
            return $false
        }
        New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
    }

    $existingItem = Get-Item -LiteralPath $LinkPath -Force -ErrorAction SilentlyContinue
    if ($null -ne $existingItem) {
        $isReparse = ($existingItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0
        if (-not $isReparse) {
            throw "Refusing to overwrite non-junction path: $LinkPath"
        }

        $currentTarget = $null
        if ($existingItem.Target) {
            $rawTarget = if ($existingItem.Target -is [System.Array]) { $existingItem.Target[0] } else { $existingItem.Target }
            if ($rawTarget) {
                $currentTarget = Normalize-FullPath $rawTarget
            }
        }

        if ($currentTarget -and ($currentTarget.Equals($normalizedTarget, [System.StringComparison]::OrdinalIgnoreCase))) {
            return $true
        }

        if ($CheckOnlyMode) {
            Write-Error "Junction target mismatch at $LinkPath (expected $normalizedTarget, got $currentTarget)"
            return $false
        }

        [System.IO.Directory]::Delete($LinkPath)
    }
    elseif ($CheckOnlyMode) {
        Write-Error "Missing junction: $LinkPath -> $normalizedTarget"
        return $false
    }

    New-Item -ItemType Junction -Path $LinkPath -Target $normalizedTarget | Out-Null
    Write-Host "[worktree_init] Linked $LinkPath -> $normalizedTarget"
    return $true
}

$worktreeDir = Normalize-FullPath (Resolve-Path -LiteralPath $WorktreePath).Path
$worktreeName = Split-Path -Leaf $worktreeDir
$bareRoot = Split-Path -Parent $worktreeDir
$bareGitDir = Join-Path $bareRoot ".git"
$bareConfigPath = Join-Path $bareGitDir "config"
$worktreesRoot = Normalize-FullPath (Join-Path $bareGitDir "worktrees")

if (-not (Test-Path -LiteralPath $bareConfigPath)) {
    throw "Expected bare Git repository at $bareGitDir (parent of $worktreeDir)."
}

$configText = Get-Content -LiteralPath $bareConfigPath -Raw
if ($configText -notmatch "(?m)^\s*repositoryformatversion\s*=\s*0\s*$") {
    throw "Bare repo config must use repositoryformatversion = 0 ($bareConfigPath)."
}
if ($configText -match "(?mi)^\s*relativeworktrees\s*=\s*true\s*$") {
    throw "Bare repo config must not enable extensions.relativeWorktrees ($bareConfigPath)."
}

# Resolve the registered admin directory from the worktree's existing .git pointer
$dotGitPath = Join-Path $worktreeDir ".git"
if (-not (Test-Path -LiteralPath $dotGitPath -PathType Leaf)) {
    throw "Expected worktree .git pointer file at $dotGitPath."
}

$dotGitText = [System.IO.File]::ReadAllText($dotGitPath, $script:Utf8NoBom).Trim()
if ($dotGitText -notmatch "^gitdir:\s*(.+)$") {
    throw "Invalid .git pointer format in ${dotGitPath}: $dotGitText"
}

$worktreeGitAdmin = Resolve-RelativeOrFullPath -BaseDir $worktreeDir -RawPath $Matches[1]
$adminParent = Normalize-FullPath (Split-Path -Parent $worktreeGitAdmin)
if (-not $adminParent.Equals($worktreesRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Worktree pointer $dotGitPath resolves outside ${worktreesRoot}: $worktreeGitAdmin"
}
if (-not (Test-Path -LiteralPath $worktreeGitAdmin -PathType Container)) {
    throw "Missing worktree admin directory: $worktreeGitAdmin"
}

$adminName = Split-Path -Leaf $worktreeGitAdmin
$gitDirAdminPath = Join-Path $worktreeGitAdmin "gitdir"
if (-not (Test-Path -LiteralPath $gitDirAdminPath -PathType Leaf)) {
    throw "Missing worktree admin backlink file: $gitDirAdminPath"
}

# Verify the admin backlink belongs to this exact worktree before modifying either pointer
$backlinkRaw = [System.IO.File]::ReadAllText($gitDirAdminPath, $script:Utf8NoBom).Trim()
$resolvedBacklink = Resolve-RelativeOrFullPath -BaseDir $worktreeGitAdmin -RawPath $backlinkRaw
$expectedDotGit = Normalize-FullPath $dotGitPath
if (-not $resolvedBacklink.Equals($expectedDotGit, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Worktree admin $worktreeGitAdmin points to $resolvedBacklink instead of $expectedDotGit; refusing to overwrite."
}

$ok = $true
$ok = (Write-Utf8LfFile -FilePath $dotGitPath -ExpectedContent "gitdir: ../.git/worktrees/$adminName`n" -CheckOnlyMode:$CheckOnly) -and $ok
$ok = (Write-Utf8LfFile -FilePath $gitDirAdminPath -ExpectedContent "../../../$worktreeName/.git`n" -CheckOnlyMode:$CheckOnly) -and $ok

# Per-worktree watcher junction for root-level python -m watcher commands
$watcherTarget = Join-Path $worktreeDir "src\LumiTracker.Watcher\watcher"
$ok = (Ensure-Junction -LinkPath (Join-Path $worktreeDir "watcher") -TargetPath $watcherTarget -CheckOnlyMode:$CheckOnly) -and $ok

# Link heavy untracked/runtime directories from the reference worktree (default: <bare-root>\develop).
# Legacy <bare-root>\_shared is only used as a fallback when a target is absent in the reference worktree.
$sourceDir = if ([string]::IsNullOrWhiteSpace($SourceWorktree)) {
    Join-Path $bareRoot "develop"
} else {
    Resolve-RelativeOrFullPath -BaseDir (Get-Location).Path -RawPath $SourceWorktree
}
$sourceDir = Normalize-FullPath $sourceDir
$sharedRoot = Join-Path $bareRoot "_shared"

if (-not $worktreeDir.Equals($sourceDir, [System.StringComparison]::OrdinalIgnoreCase)) {
    $resourceSpecs = @(
        @{ Rel = "cards";          LegacyRel = "cards" },
        @{ Rel = "assets\images";  LegacyRel = "assets_images" },
        @{ Rel = "python\Lib";     LegacyRel = "python_env\Lib" },
        @{ Rel = "python\Scripts"; LegacyRel = "python_env\Scripts" }
    )
    foreach ($spec in $resourceSpecs) {
        $primaryTarget = Join-Path $sourceDir $spec.Rel
        $legacyTarget  = Join-Path $sharedRoot $spec.LegacyRel
        $selectedTarget = if (Test-Path -LiteralPath $primaryTarget) {
            Resolve-EffectiveTarget $primaryTarget
        } elseif (Test-Path -LiteralPath $legacyTarget) {
            Resolve-EffectiveTarget $legacyTarget
        } else {
            $primaryTarget
        }
        $linkPath = Join-Path $worktreeDir $spec.Rel
        $ok = (Ensure-Junction -LinkPath $linkPath -TargetPath $selectedTarget -CheckOnlyMode:$CheckOnly) -and $ok
    }
}

if (-not $ok) {
    exit 1
}

$gitCheck = & git -C $worktreeDir rev-parse --is-inside-work-tree 2>&1
if ($LASTEXITCODE -ne 0 -or ($gitCheck -join "").Trim() -ne "true") {
    throw "Git worktree verification failed in ${worktreeDir}: $gitCheck"
}

Write-Host "[worktree_init] Worktree ready: $worktreeDir (admin: $adminName)"
exit 0
