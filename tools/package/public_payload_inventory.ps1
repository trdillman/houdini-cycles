param(
    [Parameter(Mandatory = $true)] [string] $Root,
    [Parameter(Mandatory = $true)] [string] $Archive,
    [Parameter(Mandatory = $true)] [string] $Output
)

$ErrorActionPreference = "Stop"

function Get-ComponentRoute([string] $relativePath) {
    $path = $relativePath.ToLowerInvariant()
    switch -Regex ($path) {
        '^manifest\.sha256$' { return @('release-manifest', 'Cycles for Houdini project', 'project review record') }
        '^(cycles_houdini\.json|package_manifest\.json|readme\.md|install_cycles_houdini\.ps1)$' { return @('cycles-houdini-package', 'Cycles for Houdini project', 'project license decision required') }
        '^license_notes\.md$|/license/' { return @('license-material', 'mixed routing material', 'human/legal applicability review required') }
        '/runtime_stage/(hydra/|source/)' { return @('cycles-hdcycles', 'Blender Foundation and Cycles for Houdini contributors', 'Apache-2.0 plus modification and NOTICE review') }
        '/runtime_stage/lib/kernel_(optix|sm_)' { return @('cycles-hdcycles-kernels', 'Blender Foundation and Cycles for Houdini contributors', 'Apache-2.0 plus modification and NOTICE review') }
        '/runtime_stage/houdini/' { return @('cycles-houdini-artist-tools', 'Cycles for Houdini project', 'project and bundled-asset license decision required') }
        '/runtime_stage/dependency_family_manifest\.json$' { return @('dependency-provenance', 'Cycles for Houdini project', 'source and hash provenance review') }
        '/aom\.dll$' { return @('libaom', 'Alliance for Open Media contributors', 'BSD-2-Clause and exact bundled-version review required') }
        '/bz2\.dll$' { return @('bzip2', 'Julian Seward and bzip2 contributors', 'bzip2 license and exact bundled-version review required') }
        '/libexpat\.dll$' { return @('expat', 'Expat contributors', 'MIT and exact bundled-version review required') }
        '/liblzma\.dll$' { return @('xz-utils', 'XZ Utils contributors', 'exact bundled-version license review required') }
        '/openjph\.[0-9.]+d?\.dll$' { return @('openjph', 'OpenJPH contributors', 'BSD-2-Clause and exact bundled-version review required') }
        '/yaml-cpp\.dll$' { return @('yaml-cpp', 'yaml-cpp contributors', 'MIT and exact bundled-version review required') }
        '/z\.dll$' { return @('zlib', 'zlib contributors', 'zlib license and exact bundled-version review required') }
        '/zstd\.dll$' { return @('zstd', 'Meta Platforms and zstd contributors', 'BSD-3-Clause and exact bundled-version review required') }
        '/(api-ms-|ucrtbase\.dll$|msvcp140|vcruntime140|concrt140)' { return @('microsoft-runtime', 'Microsoft Corporation', 'exact Visual C++ and UCRT REDIST review required') }
        '/boost_' { return @('boost', 'Boost contributors', 'BSL-1.0 and bundled-source review required') }
        '/materialx' { return @('materialx', 'Academy Software Foundation', 'Apache-2.0 and release THIRD-PARTY review required') }
        '/openimagedenoise' { return @('oidn', 'Intel', 'Apache-2.0 and release third-party-programs review required') }
        '/embree' { return @('embree', 'Intel', 'Apache-2.0 and release third-party-programs review required') }
        '/epoxy-' { return @('libepoxy', 'libepoxy contributors', 'MIT plus Khronos generated-code notice review required') }
        '/(openexr|iex|ilmthread)' { return @('openexr', 'Academy Software Foundation', 'BSD-3-Clause and release third-party review required') }
        '/imath' { return @('imath', 'Academy Software Foundation', 'BSD-3-Clause review required') }
        '/opencolorio' { return @('opencolorio', 'Academy Software Foundation', 'BSD-3-Clause and release THIRD-PARTY review required') }
        '/openimageio' { return @('openimageio', 'OpenImageIO contributors', 'Apache-2.0 and release THIRD-PARTY review required') }
        '/openvdb' { return @('openvdb', 'Academy Software Foundation', 'Apache-2.0 and release third-party review required') }
        '/(oslcomp|oslexec|oslnoise|oslquery)\.dll$' { return @('osl', 'Academy Software Foundation', 'BSD-3-Clause and release THIRD-PARTY review required') }
        '/(tbb12|tbb|tbbmalloc|tbbmalloc_proxy)\.dll$' { return @('onetbb', 'UXL Foundation', 'Apache-2.0 and release NOTICE review required') }
        '/(sycl[0-9]*|pi_.*)\.dll$' { return @('intel-sycl-runtime', 'Intel', 'exact oneAPI/DPC++ distribution terms and notices required') }
        '/vulkan-1\.dll$' { return @('vulkan-loader', 'Khronos Group', 'Apache-2.0 plus source-identified exception review required') }
        default { return @('unmapped', 'unknown', 'unresolved') }
    }
}

$rootPath = (Get-Item -LiteralPath $Root).FullName.TrimEnd('\')
$archivePath = (Get-Item -LiteralPath $Archive).FullName
$manifestPath = Join-Path $rootPath 'MANIFEST.sha256'
$manifest = @{}
foreach ($line in Get-Content -LiteralPath $manifestPath) {
    if ($line -notmatch '^([0-9a-fA-F]{64})  (.+)$') {
        throw "invalid manifest line: $line"
    }
    $relative = $Matches[2].Replace('\', '/')
    if ($relative.StartsWith('/') -or $relative.Split('/') -contains '..') {
        throw "unsafe manifest path: $relative"
    }
    $manifest[$relative] = $Matches[1].ToUpperInvariant()
}

$files = @(Get-ChildItem -LiteralPath $rootPath -File -Recurse | Sort-Object FullName)
$rows = @()
$errors = @()
foreach ($file in $files) {
    $relative = $file.FullName.Substring($rootPath.Length + 1).Replace('\', '/')
    $sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $file.FullName).Hash
    if ($relative -ne 'MANIFEST.sha256') {
        if (-not $manifest.ContainsKey($relative)) {
            $errors += "file missing from manifest: $relative"
        } elseif ($manifest[$relative] -ne $sha256) {
            $errors += "manifest hash mismatch: $relative"
        }
    }
    $route = Get-ComponentRoute $relative
    $version = $null
    $signatureStatus = $null
    $signer = $null
    if ($file.Extension -in @('.dll', '.exe')) {
        $versionInfo = $file.VersionInfo
        $version = $versionInfo.FileVersion
        $signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
        $signatureStatus = [string] $signature.Status
        if ($signature.SignerCertificate) {
            $signer = $signature.SignerCertificate.Subject
        }
    }
    $rows += [pscustomobject] [ordered]@{
        path = $relative
        bytes = $file.Length
        sha256 = $sha256
        component = $route[0]
        producer = $route[1]
        observed_file_version = $version
        authenticode_status = $signatureStatus
        authenticode_signer = $signer
        license_review_route = $route[2]
    }
}

$unmapped = @($rows | Where-Object component -eq 'unmapped')
if ($unmapped) {
    $errors += $unmapped | ForEach-Object { "unmapped file: $($_.path)" }
}
if ($manifest.Count -ne ($files.Count - 1)) {
    $errors += "manifest/file count mismatch: $($manifest.Count) entries for $($files.Count) files"
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($archivePath)
try {
    $archiveFiles = @($zip.Entries | Where-Object Name | ForEach-Object FullName | Sort-Object)
} finally {
    $zip.Dispose()
}
$rootFiles = @($rows.path | Sort-Object)
$archiveDelta = @(Compare-Object $rootFiles $archiveFiles)
if ($archiveDelta) {
    $errors += $archiveDelta | ForEach-Object { "archive/extraction mismatch: $($_.SideIndicator) $($_.InputObject)" }
}

$components = @($rows | Group-Object component | Sort-Object Name | ForEach-Object {
    [ordered]@{
        component = $_.Name
        file_count = $_.Count
        bytes = ($_.Group | Measure-Object bytes -Sum).Sum
        observed_versions = @($_.Group.observed_file_version | Where-Object { $_ } | Sort-Object -Unique)
        producers = @($_.Group.producer | Sort-Object -Unique)
        license_review_routes = @($_.Group.license_review_route | Sort-Object -Unique)
    }
})

$result = [ordered]@{
    schema = 'cycles-houdini-public-payload-inventory-v1'
    status = if ($errors) { 'FAIL' } else { 'PASS' }
    archive = $archivePath
    archive_bytes = (Get-Item -LiteralPath $archivePath).Length
    archive_sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $archivePath).Hash
    extraction_root = $rootPath
    file_count = $files.Count
    manifest_entries = $manifest.Count
    manifest_sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $manifestPath).Hash
    unmapped_count = $unmapped.Count
    component_count = $components.Count
    components = $components
    files = $rows
    errors = $errors
    claim_boundary = 'Technical file/component routing only; no legal sufficiency, redistribution, or publication conclusion.'
}
$resultObject = [pscustomobject] $result

$outputPath = [IO.Path]::GetFullPath($Output)
[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($outputPath)) | Out-Null
[IO.File]::WriteAllText($outputPath, ($resultObject | ConvertTo-Json -Depth 8) + "`n", [Text.UTF8Encoding]::new($false))
$resultObject | Select-Object status, archive_bytes, archive_sha256, file_count, manifest_entries, unmapped_count, component_count, errors | ConvertTo-Json -Depth 5
if ($errors) { exit 1 }
