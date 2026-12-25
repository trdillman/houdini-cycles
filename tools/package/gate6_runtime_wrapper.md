# Gate 6 Package Runtime Wrapper

Lane D hardens the package-derived command surface for repeatable local
Houdini/`husk` usage. This document records the Gate 6 wrapper contract and the
user-facing commands mirrored in `docs/RUNTIME_WRAPPER.md`.

## Contract

- Reads an existing package JSON as input.
- Applies package `env` entries directly to the child process environment.
- Uses isolated Houdini startup directories.
- Writes only lane-owned reports/logs when commands are run.
- Does not mutate Houdini installs, user package directories, staging, source,
  dependencies, configure/build/install outputs, or package policy.

Default accepted package baseline:

```text
C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\artifacts\packages\task_086\cycles_houdini.json
```

Gate 6 lane-owned output root:

```text
C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\artifacts\reports\gate6_runtime_wrapper
```

## PowerShell Setup

```powershell
$Workspace = "C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2"
$Repo = "$Workspace\worktrees\gate6-runtime-wrapper"
$PackageJson = "$Workspace\artifacts\packages\task_086\cycles_houdini.json"
$ReportDir = "$Workspace\artifacts\reports\gate6_runtime_wrapper"
$LogDir = "$ReportDir\logs"
$HoudiniBin = "C:\Program Files\Side Effects Software\Houdini 20.5.278\bin"
```

## Environment-Only Probe

```powershell
cd $Repo
python tools/render_test/houdini_runtime_env.py `
  --package-json $PackageJson `
  --houdini-bin-dir $HoudiniBin `
  --log-dir $LogDir `
  --report-dir $ReportDir `
  --mode print-env
```

Expected deltas:

```text
PXR_PLUGINPATH_NAME=<package path>\usd_plugins\hydra
PATH prepend=<package path>\bin
PATH prepend=C:\Program Files\Side Effects Software\Houdini 20.5.278\bin
HOUDINI_USER_PREF_DIR=<log dir>\prefs__HVER__
HOUDINI_PACKAGE_DIR=<log dir>\empty_packages
HOUDINI_PACKAGE_SKIP=1
HOUDINI_NO_ENV_FILE=1
HOUDINIXCODEX_AUTOSTART=0
```

## Template Generation

```powershell
cd $Repo
python tools/render_test/houdini_runtime_env.py `
  --package-json $PackageJson `
  --houdini-bin-dir $HoudiniBin `
  --log-dir $LogDir `
  --report-dir $ReportDir `
  --mode render-template `
  --scene tests/scenes/001_camera_mesh_light.usda `
  --output out/001.exr
```

Template child command:

```text
"C:\Program Files\Side Effects Software\Houdini 20.5.278\bin\husk.exe" -R Cycles -o out/001.exr tests/scenes/001_camera_mesh_light.usda
```

This is command documentation only. It is not render evidence and should not be
used to close visual, material, release, or production-readiness gates.

## Optional No-Render Validation

Run only when the task allows package/runtime validation:

```powershell
cd $Repo
python tools/render_test/houdini_runtime_env.py `
  --package-json $PackageJson `
  --husk "$HoudiniBin\husk.exe" `
  --houdini-bin-dir $HoudiniBin `
  --log-dir $LogDir `
  --report-dir $ReportDir `
  --mode validate-list-renderers `
  --timeout 60
```

Child command:

```text
"C:\Program Files\Side Effects Software\Houdini 20.5.278\bin\husk.exe" --list-renderers
```

Before and after validation:

```powershell
Get-Process husk,hython,houdini -ErrorAction SilentlyContinue |
  Select-Object Id,ProcessName,Path
```

Only terminate a timed-out task-owned child process. Leave unrelated Houdini
sessions alone.

## Troubleshooting Boundaries

- Missing package JSON: fix the input path or stop; do not install into user
  package directories.
- Missing `usd_plugins\hydra` or `bin`: the advertised artifact layout is not
  valid for this wrapper.
- `HdCyclesPlugin (Cycles) - unsupported`: plugin metadata was seen, but this
  is not render-support proof.
- `Can't find Hydra plugin` / `Unable to load render plugin`: record the exact
  renderer id, package path, and `PXR_PLUGINPATH_NAME`; do not change shader or
  renderer policy in this lane.
- `The specified module could not be found`: classify as runtime dependency
  provider work outside this wrapper-doc lane.
- User startup noise: verify the isolated `HOUDINI_*` and `HOUDINIXCODEX_*`
  values in the wrapper report.
