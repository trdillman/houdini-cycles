[CmdletBinding()]
param(
    [string]$BundleRoot = $PSScriptRoot,
    [string]$HoudiniUserPrefDir,
    [string]$HoudiniVersion = "20.5",
    [switch]$AuditOnly,
    [string]$ReconcileProviderIdentity = "",
    [switch]$Uninstall,
    # Every install moves the provider it replaces into a full .cycles_houdini.backup-*
    # copy, so a profile reinstalled often accumulates one payload per install and never
    # sheds any. Keep this many of the newest, and prune the rest once the new install has
    # been receipted and verified. 0 keeps every backup, which is the pre-retention
    # behaviour.
    [ValidateRange(0, 1000)]
    [int]$BackupRetention = 3,
    [ValidateSet("", "backup_payload", "install_payload")]
    [string]$TestFaultAfter = "",
    [string[]]$HoudiniProcessNames = @(
        "houdini", "houdinifx", "houdinicore", "hindie", "hmaster", "hython", "husk"
    )
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Resolve-FullPath([string]$Path) {
    [System.IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($Path))
}

function Assert-ChildPath([string]$Path, [string]$Parent, [string]$Label) {
    $full = Resolve-FullPath $Path
    $parentFull = (Resolve-FullPath $Parent).TrimEnd("\", "/")
    $prefix = $parentFull + [System.IO.Path]::DirectorySeparatorChar
    if (-not $full.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "$Label escapes its expected parent: $full"
    }
    $full
}

# Exactly the shape $suffix builds below, so nothing else under packages/ can match -- not
# a hand-made folder, and not the legacy cycles_houdini_r*_previous directories some
# profiles still carry.
$script:BackupDirectoryPattern = '^\.cycles_houdini\.backup-(\d{8}T\d{6}Z)-\d+-[0-9a-f]{8}$'

# Newest first. The embedded stamp is authoritative but only second-resolution, and two
# installs can land in the same second, so the directory's own write time breaks the tie.
function Get-InstallerBackupDirectory([string]$Packages) {
    if (-not (Test-Path -LiteralPath $Packages -PathType Container)) {
        return @()
    }
    @(
        Get-ChildItem -LiteralPath $Packages -Directory -Force -ErrorAction SilentlyContinue |
            ForEach-Object {
                if ($_.Name -match $script:BackupDirectoryPattern) {
                    [PSCustomObject]@{
                        Name = $_.Name
                        FullName = $_.FullName
                        Stamp = $Matches[1]
                        Written = $_.LastWriteTimeUtc
                    }
                }
            } |
            Sort-Object -Property Stamp, Written, Name -Descending
    )
}

$script:BackupPruneWarnings = @()

# Runs only after the new install is receipted and verified, so the newest backup -- the
# rollback target for the next install -- is always among those kept.
function Remove-StaleInstallerBackup([string[]]$PackagesRoots, [int]$Retention) {
    $pruned = @()
    if ($Retention -le 0) {
        return $pruned
    }
    foreach ($packages in ($PackagesRoots | Sort-Object -Unique)) {
        $existing = @(Get-InstallerBackupDirectory $packages)
        if ($existing.Count -le $Retention) {
            continue
        }
        foreach ($stale in $existing[$Retention..($existing.Count - 1)]) {
            $target = Assert-ChildPath $stale.FullName $packages "Stale backup directory"
            try {
                Remove-Item -LiteralPath $target -Recurse -Force
                $pruned += $target
            } catch {
                # The install already succeeded; a backup we cannot delete is clutter, not
                # a failure, so record it and leave it in place. It is collected rather
                # than written here because this function's output is the pruned list.
                $script:BackupPruneWarnings += "${target}: $($_.Exception.Message)"
            }
        }
    }
    $pruned
}

function Get-Sha256([string]$Path) {
    $stream = [System.IO.File]::OpenRead($Path)
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    try {
        -join ($hasher.ComputeHash($stream) | ForEach-Object { $_.ToString("X2") })
    } finally {
        $hasher.Dispose()
        $stream.Dispose()
    }
}

function Assert-SafeRelativePath([string]$Relative) {
    if (
        [string]::IsNullOrWhiteSpace($Relative) -or
        [System.IO.Path]::IsPathRooted($Relative) -or
        $Relative -match '(^|[\\/])\.\.([\\/]|$)'
    ) {
        throw "Unsafe manifest path: $Relative"
    }
}

function Test-ArchiveLedger([string]$Root) {
    $ledger = Join-Path $Root "MANIFEST.sha256"
    if (-not (Test-Path -LiteralPath $ledger -PathType Leaf)) {
        throw "Bundle checksum ledger is missing: $ledger"
    }
    $seen = [System.Collections.Generic.HashSet[string]]::new(
        [System.StringComparer]::Ordinal
    )
    foreach ($line in Get-Content -LiteralPath $ledger) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        if ($line -notmatch '^(?<hash>[0-9A-Fa-f]{64})  (?<path>.+)$') {
            throw "Invalid MANIFEST.sha256 entry: $line"
        }
        $relative = $Matches.path.Replace("\", "/")
        Assert-SafeRelativePath $relative
        if (-not $seen.Add($relative)) {
            throw "Duplicate MANIFEST.sha256 path: $relative"
        }
        $path = Assert-ChildPath (Join-Path $Root $relative) $Root "Archive member"
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw "Archive member is missing: $relative"
        }
        if ((Get-Sha256 $path) -ne $Matches.hash.ToUpperInvariant()) {
            throw "Archive checksum mismatch: $relative"
        }
    }
    foreach ($required in @(
        "install_cycles_houdini.ps1", "package_manifest.json", "cycles_houdini.json"
    )) {
        if (-not $seen.Contains($required)) {
            throw "MANIFEST.sha256 does not bind required file: $required"
        }
    }
}

function Get-PackageEntries([string]$Root) {
    $manifestPath = Join-Path $Root "package_manifest.json"
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw "Package manifest is missing: $manifestPath"
    }
    $manifest = Get-Content -Raw -LiteralPath $manifestPath | ConvertFrom-Json
    $buildProperty = $manifest.PSObject.Properties['houdini_build']
    if ($null -ne $buildProperty) {
        $declaredBuild = [string]$buildProperty.Value
        if ($declaredBuild -notmatch '^(\d+\.\d+)\.\d+$') {
            throw "Invalid package Houdini build: $declaredBuild"
        }
        $requiredVersion = $Matches[1]
        if ($HoudiniVersion -ne $requiredVersion) {
            throw "Package requires Houdini $requiredVersion ($declaredBuild); requested $HoudiniVersion. Pass -HoudiniVersion $requiredVersion with its matching isolated profile."
        }
    }
    $entries = @($manifest.files)
    if ($entries.Count -eq 0) {
        throw "package_manifest.json has no files"
    }
    $seen = [System.Collections.Generic.HashSet[string]]::new(
        [System.StringComparer]::Ordinal
    )
    $metadata = [System.Collections.Generic.HashSet[string]]::new(
        [System.StringComparer]::Ordinal
    )
    [void]$metadata.Add("direct_package_identity.json")
    [void]$metadata.Add("runtime_dll_closure.json")
    # Diagnostic provenance is hash-bound archive metadata, never profile payload.
    [void]$metadata.Add("diagnostic_inventory.json")
    [void]$metadata.Add("TASK321_SOURCE_OVERLAY.json")
    $installEntries = @()
    foreach ($entry in $entries) {
        $relative = ([string]$entry.path).Replace("\", "/")
        Assert-SafeRelativePath $relative
        $isInstallPayload = (
            $relative -eq "cycles_houdini.json" -or
            $relative.StartsWith("cycles_houdini/", [System.StringComparison]::Ordinal)
        )
        if (-not $isInstallPayload -and -not $metadata.Contains($relative)) {
            throw "Package manifest path is outside the install payload: $relative"
        }
        if (-not $seen.Add($relative)) {
            throw "Duplicate package manifest path: $relative"
        }
        if ($isInstallPayload) {
            $installEntries += $entry
        }
    }
    $installEntries
}

function Test-Payload(
    [string]$Root,
    [object[]]$Entries,
    [switch]$IgnoreGeneratedPythonCache
) {
    $expected = [System.Collections.Generic.HashSet[string]]::new(
        [System.StringComparer]::Ordinal
    )
    foreach ($entry in $Entries) {
        $relative = ([string]$entry.path).Replace("\", "/")
        if (
            $IgnoreGeneratedPythonCache -and
            $relative -match '(^|/)__pycache__/.*\.pyc$'
        ) {
            continue
        }
        [void]$expected.Add($relative)
        $path = Assert-ChildPath (Join-Path $Root $relative) $Root "Package file"
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw "Package file is missing: $relative"
        }
        if ((Get-Item -LiteralPath $path).Length -ne [int64]$entry.bytes) {
            throw "Package file size mismatch: $relative"
        }
        if ((Get-Sha256 $path) -ne ([string]$entry.sha256).ToUpperInvariant()) {
            throw "Package file checksum mismatch: $relative"
        }
    }

    $actual = [System.Collections.Generic.HashSet[string]]::new(
        [System.StringComparer]::Ordinal
    )
    $json = Join-Path $Root "cycles_houdini.json"
    if (Test-Path -LiteralPath $json -PathType Leaf) {
        [void]$actual.Add("cycles_houdini.json")
    }
    $payload = Join-Path $Root "cycles_houdini"
    if (Test-Path -LiteralPath $payload -PathType Container) {
        foreach ($path in Get-ChildItem -LiteralPath $payload -File -Recurse) {
            $relative = $path.FullName.Substring((Resolve-FullPath $Root).Length).TrimStart("\", "/").Replace("\", "/")
            if (
                $IgnoreGeneratedPythonCache -and
                $relative -match '(^|/)__pycache__/.*\.pyc$'
            ) {
                continue
            }
            [void]$actual.Add($relative)
        }
    }
    if (-not $actual.SetEquals($expected)) {
        $unexpected = @($actual | Where-Object { -not $expected.Contains($_) } | Sort-Object)
        $missing = @($expected | Where-Object { -not $actual.Contains($_) } | Sort-Object)
        throw "Package inventory mismatch: unexpected=$($unexpected -join ','); missing=$($missing -join ',')"
    }
}

function Resolve-HoudiniPreferenceRoot {
    if (-not [string]::IsNullOrWhiteSpace($HoudiniUserPrefDir)) {
        return Resolve-FullPath $HoudiniUserPrefDir
    }
    if (-not [string]::IsNullOrWhiteSpace($env:HOUDINI_USER_PREF_DIR)) {
        return Resolve-FullPath $env:HOUDINI_USER_PREF_DIR
    }
    if ([string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
        throw "USERPROFILE is unavailable; pass -HoudiniUserPrefDir explicitly"
    }
    $houdiniHomeRoot = $(
        if (-not [string]::IsNullOrWhiteSpace($env:HOME)) {
            Resolve-FullPath $env:HOME
        } else {
            Resolve-FullPath $env:USERPROFILE
        }
    )
    Resolve-FullPath (Join-Path $houdiniHomeRoot "houdini$HoudiniVersion")
}

function Get-StringSha256([string]$Text) {
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.UTF8Encoding]::new($false).GetBytes($Text)
        -join ($hasher.ComputeHash($bytes) | ForEach-Object { $_.ToString("X2") })
    } finally {
        $hasher.Dispose()
    }
}

function Get-HoudiniPreferenceRoots([string]$Primary) {
    if (
        -not [string]::IsNullOrWhiteSpace($HoudiniUserPrefDir) -or
        -not [string]::IsNullOrWhiteSpace($env:HOUDINI_USER_PREF_DIR)
    ) {
        return ,$Primary
    }
    if ([string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
        throw "USERPROFILE is unavailable; pass -HoudiniUserPrefDir explicitly"
    }
    $profile = Resolve-FullPath $env:USERPROFILE
    $roots = @(
        $Primary,
        (Resolve-FullPath (Join-Path $profile "houdini$HoudiniVersion")),
        (Resolve-FullPath (Join-Path $profile "Documents\houdini$HoudiniVersion"))
    ) | Select-Object -Unique | Where-Object {
        $_ -eq $Primary -or (Test-Path -LiteralPath $_ -PathType Container)
    }
    @($roots)
}

function Get-CyclesPackageProvider([string]$PreferenceRoot) {
    $packagesRoot = Assert-ChildPath (Join-Path $PreferenceRoot "packages") $PreferenceRoot "Provider packages directory"
    $payload = Assert-ChildPath (Join-Path $packagesRoot "cycles_houdini") $packagesRoot "Provider payload"
    $json = Assert-ChildPath (Join-Path $packagesRoot "cycles_houdini.json") $packagesRoot "Provider package JSON"
    $receipt = Assert-ChildPath (Join-Path $packagesRoot ".cycles_houdini.install-receipt.json") $packagesRoot "Provider install receipt"
    $hasPayload = Test-Path -LiteralPath $payload -PathType Container
    $hasJson = Test-Path -LiteralPath $json -PathType Leaf
    if (-not $hasPayload -and -not $hasJson) {
        return
    }
    $renderTarget = Join-Path $payload "runtime_stage\houdini\otls\cycles_render_setup.hda"
    $renderer = Join-Path $payload "runtime_stage\hydra\hdCycles.dll"
    $discovery = Join-Path $payload "runtime_stage\hydra\hdCyclesDiscovery.dll"
    $artistTools = Join-Path $payload "runtime_stage\houdini\scripts\python\cycles_houdini\artist_tools.py"
    $packageJsonSha256 = $(if ($hasJson) { Get-Sha256 $json } else { "missing" })
    $renderTargetSha256 = $(if (Test-Path -LiteralPath $renderTarget -PathType Leaf) { Get-Sha256 $renderTarget } else { "missing" })
    $rendererSha256 = $(if (Test-Path -LiteralPath $renderer -PathType Leaf) { Get-Sha256 $renderer } else { "missing" })
    $discoverySha256 = $(if (Test-Path -LiteralPath $discovery -PathType Leaf) { Get-Sha256 $discovery } else { "missing" })
    $artistToolsSha256 = $(if (Test-Path -LiteralPath $artistTools -PathType Leaf) { Get-Sha256 $artistTools } else { "missing" })
    $identityText = @(
        "PACKAGE_JSON_SHA256=$packageJsonSha256"
        "RENDER_TARGET_SHA256=$renderTargetSha256"
        "RENDERER_DLL_SHA256=$rendererSha256"
        "DISCOVERY_DLL_SHA256=$discoverySha256"
        "ARTIST_TOOLS_SHA256=$artistToolsSha256"
    ) -join "`n"
    [PSCustomObject]@{
        Kind = "managed"
        PreferenceRoot = $PreferenceRoot
        SourcePath = $json
        Packages = $packagesRoot
        Payload = $payload
        Json = $json
        Receipt = $receipt
        Complete = $hasPayload -and $hasJson
        PackageJsonSha256 = $packageJsonSha256
        RenderTargetSha256 = $renderTargetSha256
        RendererSha256 = $rendererSha256
        DiscoverySha256 = $discoverySha256
        ArtistToolsSha256 = $artistToolsSha256
        IdentitySha256 = $(Get-StringSha256 ($identityText + "`n"))
    }
}

function Get-ExternalCyclesProviders([string[]]$PreferenceRoots, [object[]]$ManagedProviders) {
    $managedJson = [System.Collections.Generic.HashSet[string]]::new(
        [System.StringComparer]::OrdinalIgnoreCase
    )
    foreach ($provider in $ManagedProviders) {
        [void]$managedJson.Add((Resolve-FullPath $provider.Json))
    }
    $packageDirs = @(
        foreach ($root in $PreferenceRoots) { Join-Path $root "packages" }
        if (-not [string]::IsNullOrWhiteSpace($env:HOUDINI_PACKAGE_DIR)) {
            $env:HOUDINI_PACKAGE_DIR -split [System.IO.Path]::PathSeparator
        }
    ) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object {
        Resolve-FullPath $_
    } | Select-Object -Unique

    $seen = [System.Collections.Generic.HashSet[string]]::new(
        [System.StringComparer]::OrdinalIgnoreCase
    )
    foreach ($directory in $packageDirs) {
        if (-not (Test-Path -LiteralPath $directory -PathType Container)) { continue }
        foreach ($json in Get-ChildItem -LiteralPath $directory -File -Filter "*.json") {
            if ($json.Name.StartsWith(".cycles_houdini.")) { continue }
            if ($managedJson.Contains($json.FullName)) { continue }
            $raw = Get-Content -Raw -LiteralPath $json.FullName
            if ($raw -notmatch '(?i)(cycles_houdini|hdcycles|cycles::render_setup)') { continue }
            if ($seen.Add($json.FullName)) {
                [PSCustomObject]@{
                    Kind = "external_package_json"
                    SourcePath = $json.FullName
                    IdentitySha256 = $(Get-Sha256 $json.FullName)
                }
            }
        }
    }
    foreach ($root in $PreferenceRoots) {
        $looseHda = Join-Path $root "otls\cycles_render_setup.hda"
        if ((Test-Path -LiteralPath $looseHda -PathType Leaf) -and $seen.Add($looseHda)) {
            [PSCustomObject]@{
                Kind = "loose_hda"
                SourcePath = $looseHda
                IdentitySha256 = $(Get-Sha256 $looseHda)
            }
        }
    }
}

function Assert-CleanReceiptedProvider([object]$Provider) {
    if (-not (Test-Path -LiteralPath $Provider.Receipt -PathType Leaf)) {
        return
    }
    try {
        $receipt = Get-Content -Raw -LiteralPath $Provider.Receipt | ConvertFrom-Json
        if ([string]$receipt.schema -ne "cycles_houdini.install_receipt.v1") {
            throw "unsupported receipt schema"
        }
        $receiptEntries = @($receipt.files)
        if ($receiptEntries.Count -eq 0) {
            throw "receipt has no files"
        }
        Test-Payload $Provider.Packages $receiptEntries -IgnoreGeneratedPythonCache
    } catch {
        throw "Dirty Cycles provider does not match its install receipt: $($Provider.PreferenceRoot). $($_.Exception.Message)"
    }
}

$bundle = Resolve-FullPath $BundleRoot
if (-not (Test-Path -LiteralPath $bundle -PathType Container)) {
    throw "Bundle root is missing: $bundle"
}
Test-ArchiveLedger $bundle
$entries = @(Get-PackageEntries $bundle)
Test-Payload $bundle $entries
$bundleManifest = Join-Path $bundle "package_manifest.json"
$installedManifestEntry = [PSCustomObject]@{
    path = "cycles_houdini/package_manifest.json"
    bytes = [int64](Get-Item -LiteralPath $bundleManifest).Length
    sha256 = Get-Sha256 $bundleManifest
}
$installedEntries = @($entries) + @($installedManifestEntry)

$running = @(
    Get-Process -Name $HoudiniProcessNames -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty ProcessName -Unique
)
if ($running.Count -gt 0) {
    throw "Close Houdini and renderer processes before installing or uninstalling: $($running -join ', ')"
}

$pref = Resolve-HoudiniPreferenceRoot
if ([System.IO.Path]::GetFileName($pref.TrimEnd("\", "/")) -ne "houdini$HoudiniVersion") {
    throw "Houdini preference root must end in houdini${HoudiniVersion}: $pref"
}
$packages = Assert-ChildPath (Join-Path $pref "packages") $pref "Packages directory"
$livePayload = Assert-ChildPath (Join-Path $packages "cycles_houdini") $packages "Installed payload"
$liveJson = Assert-ChildPath (Join-Path $packages "cycles_houdini.json") $packages "Installed package JSON"
$liveManifest = Assert-ChildPath (Join-Path $livePayload "package_manifest.json") $livePayload "Installed package manifest"
$liveReceipt = Assert-ChildPath (Join-Path $packages ".cycles_houdini.install-receipt.json") $packages "Installed package receipt"
$providerRoots = @(Get-HoudiniPreferenceRoots $pref)
$providers = @(
    foreach ($root in $providerRoots) {
        $provider = Get-CyclesPackageProvider $root
        if ($null -ne $provider) { $provider }
    }
)
$externalProviders = @(Get-ExternalCyclesProviders $providerRoots $providers)
foreach ($provider in $providers) {
    Assert-CleanReceiptedProvider $provider
    Write-Output "DISCOVERED_PROVIDER=$($provider.Kind)|$($provider.SourcePath)|PROVIDER_IDENTITY_SHA256=$($provider.IdentitySha256)|PACKAGE_JSON_SHA256=$($provider.PackageJsonSha256)|RENDER_TARGET_SHA256=$($provider.RenderTargetSha256)"
}
foreach ($provider in $externalProviders) {
    Write-Output "DISCOVERED_PROVIDER=$($provider.Kind)|$($provider.SourcePath)|PROVIDER_IDENTITY_SHA256=$($provider.IdentitySha256)"
}
Write-Output "DISCOVERED_PROVIDER_COUNT=$($providers.Count + $externalProviders.Count)"

if ($AuditOnly) {
    Write-Output "AUDIT_CONFLICT_COUNT=$(@($providers | Where-Object { -not $_.Complete }).Count + $externalProviders.Count)"
    Write-Output "PASS: Cycles provider audit"
    Write-Output "PRIMARY_HOUDINI_USER_PREF_DIR=$pref"
    return
}
$incompleteProviders = @($providers | Where-Object { -not $_.Complete })
if ($incompleteProviders.Count -gt 0) {
    $paths = @($incompleteProviders | ForEach-Object { $_.PreferenceRoot })
    throw "Incomplete or unknown Cycles provider found: $($paths -join ', '). Restore or remove the unmatched cycles_houdini payload/package JSON before installing."
}
if ($externalProviders.Count -gt 0) {
    $paths = @($externalProviders | ForEach-Object { $_.SourcePath })
    throw "External Cycles provider is active outside the managed install roots: $($paths -join ', '). Remove it from Houdini's package search path before installing."
}
$unreceiptedProviders = @(
    $providers | Where-Object {
        -not (Test-Path -LiteralPath $_.Receipt -PathType Leaf)
    }
)
$allowedIdentities = [System.Collections.Generic.HashSet[string]]::new(
    [System.StringComparer]::OrdinalIgnoreCase
)
foreach ($identity in @($ReconcileProviderIdentity -split '[,;]' | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })) {
    if ($identity -notmatch '^[0-9A-Fa-f]{64}$') {
        throw "Invalid reconciled provider identity: $identity"
    }
    [void]$allowedIdentities.Add($identity)
}
$unapprovedProviders = @(
    $unreceiptedProviders | Where-Object {
        -not $allowedIdentities.Contains($_.IdentitySha256)
    }
)
if ($unapprovedProviders.Count -gt 0) {
    $required = @($unapprovedProviders | ForEach-Object { "$($_.PreferenceRoot)=$($_.IdentitySha256)" })
    throw "Unreceipted Cycles provider requires explicit reconciliation by exact identity: $($required -join ', '). Run -AuditOnly, preserve any local work, then pass each reviewed hash with -ReconcileProviderIdentity."
}

if ($Uninstall) {
    $removedProviderCount = 0
    foreach ($provider in $providers) {
        Remove-Item -LiteralPath $provider.Payload -Recurse
        Remove-Item -LiteralPath $provider.Json
        if (Test-Path -LiteralPath $provider.Receipt -PathType Leaf) {
            Remove-Item -LiteralPath $provider.Receipt
        }
        $removedProviderCount += 1
    }
    Write-Output "PASS: Cycles for Houdini uninstalled"
    Write-Output "HOUDINI_USER_PREF_DIR=$pref"
    Write-Output "REMOVED_PROVIDER_COUNT=$removedProviderCount"
    Write-Output "ALREADY_UNINSTALLED=$($(if ($removedProviderCount -gt 0) { 'false' } else { 'true' }))"
    return
}

New-Item -ItemType Directory -Path $packages -Force | Out-Null

$suffix = "$((Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ'))-$PID-$([Guid]::NewGuid().ToString('N').Substring(0, 8))"
$stage = Assert-ChildPath (Join-Path $packages ".cycles_houdini.installing-$suffix") $packages "Staging directory"
$failed = Assert-ChildPath (Join-Path $packages ".cycles_houdini.failed-$suffix") $packages "Failed-install directory"

New-Item -ItemType Directory -Path $stage | Out-Null
Copy-Item -LiteralPath (Join-Path $bundle "cycles_houdini") -Destination (Join-Path $stage "cycles_houdini") -Recurse
Copy-Item -LiteralPath (Join-Path $bundle "cycles_houdini.json") -Destination (Join-Path $stage "cycles_houdini.json")
Copy-Item -LiteralPath $bundleManifest -Destination (Join-Path $stage "cycles_houdini\package_manifest.json")
Test-Payload $stage $installedEntries

$backups = @()
$newInstallState = [ordered]@{
    Payload = $false
    Json = $false
    Receipt = $false
}

try {
    foreach ($provider in $providers) {
        $backup = Assert-ChildPath (Join-Path $provider.Packages ".cycles_houdini.backup-$suffix") $provider.Packages "Provider backup directory"
        New-Item -ItemType Directory -Path $backup | Out-Null
        $backupEntry = [PSCustomObject]@{
            Provider = $provider
            Path = $backup
            PayloadMoved = $false
            JsonMoved = $false
            ReceiptMoved = $false
        }
        $backups += $backupEntry
        Move-Item -LiteralPath $provider.Payload -Destination (Join-Path $backup "cycles_houdini")
        $backupEntry.PayloadMoved = $true
        if ($TestFaultAfter -eq "backup_payload") {
            throw "Injected test failure after backup payload move"
        }
        Move-Item -LiteralPath $provider.Json -Destination (Join-Path $backup "cycles_houdini.json")
        $backupEntry.JsonMoved = $true
        if (Test-Path -LiteralPath $provider.Receipt -PathType Leaf) {
            Move-Item -LiteralPath $provider.Receipt -Destination (Join-Path $backup "install-receipt.json")
            $backupEntry.ReceiptMoved = $true
        }
    }
    Move-Item -LiteralPath (Join-Path $stage "cycles_houdini") -Destination $livePayload
    $newInstallState.Payload = $true
    if ($TestFaultAfter -eq "install_payload") {
        throw "Injected test failure after new payload move"
    }
    Move-Item -LiteralPath (Join-Path $stage "cycles_houdini.json") -Destination $liveJson
    $newInstallState.Json = $true
    Remove-Item -LiteralPath $stage
    Test-Payload $packages $installedEntries
    [ordered]@{
        schema = "cycles_houdini.install_receipt.v1"
        installed_utc = (Get-Date).ToUniversalTime().ToString("o")
        files = @(
            $installedEntries | ForEach-Object {
                [ordered]@{
                    path = [string]$_.path
                    bytes = [int64]$_.bytes
                    sha256 = ([string]$_.sha256).ToUpperInvariant()
                }
            }
        )
    } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $liveReceipt -Encoding UTF8
    $newInstallState.Receipt = $true
    Assert-CleanReceiptedProvider (Get-CyclesPackageProvider $pref)
} catch {
    New-Item -ItemType Directory -Path $failed -Force | Out-Null
    if ($newInstallState.Payload -and (Test-Path -LiteralPath $livePayload)) {
        Move-Item -LiteralPath $livePayload -Destination (Join-Path $failed "cycles_houdini")
    }
    if ($newInstallState.Json -and (Test-Path -LiteralPath $liveJson)) {
        Move-Item -LiteralPath $liveJson -Destination (Join-Path $failed "cycles_houdini.json")
    }
    if ($newInstallState.Receipt -and (Test-Path -LiteralPath $liveReceipt -PathType Leaf)) {
        Move-Item -LiteralPath $liveReceipt -Destination (Join-Path $failed "install-receipt.json")
    }
    foreach ($entry in $backups) {
        if ($entry.PayloadMoved -and (Test-Path -LiteralPath (Join-Path $entry.Path "cycles_houdini"))) {
            Move-Item -LiteralPath (Join-Path $entry.Path "cycles_houdini") -Destination $entry.Provider.Payload
        }
        if ($entry.JsonMoved -and (Test-Path -LiteralPath (Join-Path $entry.Path "cycles_houdini.json"))) {
            Move-Item -LiteralPath (Join-Path $entry.Path "cycles_houdini.json") -Destination $entry.Provider.Json
        }
        if ($entry.ReceiptMoved -and (Test-Path -LiteralPath (Join-Path $entry.Path "install-receipt.json"))) {
            Move-Item -LiteralPath (Join-Path $entry.Path "install-receipt.json") -Destination $entry.Provider.Receipt
        }
    }
    throw
}

$prunedBackups = @(Remove-StaleInstallerBackup (@($packages) + @($backups | ForEach-Object { $_.Provider.Packages })) $BackupRetention)

Write-Output "PASS: Cycles for Houdini installed"
Write-Output "HOUDINI_USER_PREF_DIR=$pref"
$installedProviders = [ordered]@{
    PACKAGE_JSON = $liveJson
    PACKAGE_MANIFEST = $liveManifest
    RENDERER_DLL = (Join-Path $livePayload "runtime_stage\hydra\hdCycles.dll")
    DISCOVERY_DLL = (Join-Path $livePayload "runtime_stage\hydra\hdCyclesDiscovery.dll")
    RENDER_TARGET_HDA = (Join-Path $livePayload "runtime_stage\houdini\otls\cycles_render_setup.hda")
    ARTIST_TOOLS = (Join-Path $livePayload "runtime_stage\houdini\scripts\python\cycles_houdini\artist_tools.py")
}
foreach ($label in $installedProviders.Keys) {
    $path = [string]$installedProviders[$label]
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        Write-Output "${label}_PATH=$path"
        Write-Output "${label}_SHA256=$(Get-Sha256 $path)"
    }
}
Write-Output "BACKUP=$($(if ($backups.Count -gt 0) { @($backups | ForEach-Object { $_.Path }) -join ';' } else { 'none' }))"
Write-Output "BACKUP_RETENTION=$BackupRetention"
Write-Output "BACKUP_PRUNED=$($(if ($prunedBackups.Count -gt 0) { $prunedBackups -join ';' } else { 'none' }))"
foreach ($warning in $script:BackupPruneWarnings) {
    Write-Output "BACKUP_PRUNE_WARNING=$warning"
}
