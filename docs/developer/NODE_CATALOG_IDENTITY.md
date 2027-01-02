# Native node catalog identity

`catalog_sha256` identifies native node/socket reflection, the Cycles engine
commit and source tree, renderer extension sources, and configured Cycles build
features. The `cycles_houdini.node_catalog_identity.v2` projection excludes only
`catalog_sha256` itself and `generation_audit`.

The exact executable used to generate the catalog is recorded as
`generation_audit.exporter_sha256`, with role
`generation_executable_not_final_binary`. It is not the identity of a later
rebuilt executable. Embedding that executable hash in the generated header would
make rebuilding the exporter change its own input identity indefinitely.

Build the native exporter, capture its actual stdout, and run
`tools/generate_hdcycles_node_catalog.py` with that reflection, executable,
engine source and build cache. Generate the shader HDAs and discovery resources
from the resulting catalog, rebuild the native targets, then stage the package.
Changes to exporter bytes or the renderer repository stamp alone do not change
the semantic catalog ID. Socket, engine source, extension source or feature
changes do.

The final mandatory native gate runs:

```text
python tools/verify_hdcycles_node_catalog.py --package-dir PACKAGE --native-build-dir BUILD --out-dir FRESH_OUTPUT
```

It executes the exporter from the final configured build, checks its canonical
raw reflection against the catalog's stored raw hash, and reconstructs the
semantic catalog from the current engine/extension sources and build features.
It also validates the generated header, UI annotation binding, source and staged
authoring/discovery copies, build/package provenance and unchanged inputs. The
receipt records both generation and final executable hashes independently;
equality between them is not required. Transferred qualification packets retain
the raw reflection and catalog evidence for revalidation.

Existing catalogs without the identity marker remain readable to bootstrap the
first native build. They cannot pass the final native catalog gate and must be
regenerated. Host synthetic tests check hash behavior; they do not qualify a
native exporter or staged package.

Regenerate source HDAs only after exporting the intended native engine and SDK
build. Capture that exporter's stdout as UTF-8 JSON, then invoke the generator
with `--reflection-json`, `--exporter`, `--engine-source`, `--build-cache`, and
`--repo-root`. The generator executes the exporter again and rejects stale raw
reflection before writing the catalog, bound annotations, or C++ header.

Run the following from the repository in a disposable PowerShell process. Use a
new work directory and the exact SDK version for the intended package. This
avoids loading a staged package's preferred HDA definitions while rebuilding the
source libraries.

```powershell
$hdaWork = 'H:/Codex/hc-parity-builds/source-hdas-FRESH'
if (Test-Path -LiteralPath $hdaWork) { throw 'Use a new HDA generation directory' }
New-Item -ItemType Directory -Path "$hdaWork/packages" | Out-Null
$env:HOUDINI_NO_ENV_FILE = '1'
$env:HOUDINI_USER_PREF_DIR = "$hdaWork/profile__HVER__"
$env:HOUDINI_PACKAGE_DIR = "$hdaWork/packages"
foreach ($name in @('HOUDINI_PATH', 'HOUDINI_OTLSCAN_PATH', 'HOUDINI_TOOLBAR_PATH',
    'HOUDINI_SCRIPT_PATH', 'HOUDINI_DSO_PATH', 'HOUDINI_VEX_PATH', 'HSITE',
    'PXR_PLUGINPATH_NAME', 'PYTHONPATH', 'CYCLES_HOUDINI_ROOT')) {
    Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
}
$env:HFS = 'C:/Program Files/Side Effects Software/Houdini 21.0.440'
& "$env:HFS/bin/hython.exe" tools/package/rebuild_source_hdas.py `
    --expected-houdini 21.0.440 --receipt "$hdaWork/source_hdas.json"
if ($LASTEXITCODE -ne 0) { throw 'Source HDA generation failed' }
```

The helper loads Python builders from this checkout, rejects foreign installed
Cycles definitions, validates catalog/UI binding, rebuilds all source shader,
material, render setup, direct, and Solaris/lookdev libraries, and retains their
on-disk definition names and hashes. Its receipt says `generated_not_qualified`:
generation does not replace fresh-profile installed-package checks or rendered
proof. Rebuild the native header consumers, stage a new package, then run the
mandatory native catalog and package gates against those final bytes.
