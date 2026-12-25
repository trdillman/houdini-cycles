# Gate 4 Package Runtime Wrapper

Lane D owns the no-render wrapper for package-derived Houdini/`husk`
execution. The accepted package-derived runtime for this sprint is:

```text
C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\artifacts\packages\task_086\cycles_houdini.json
```

The wrapper reads that package JSON and applies its environment directly. It
does not copy package files, mutate staging, mutate Houdini install/user package
directories, configure, build, install, restage, or render.

This wrapper contract is about consuming an already-reviewed package JSON as
read-only input. It is not evidence that the build/install workflow itself was
fully prefix-clean for Hydra; on the current Windows Gate 5 workflow, accepted
package/runtime evidence remains separate from upstream absolute Hydra install
emissions classified in TASK-G5-006.

## Recorded Runtime Contract

Package path:

```text
C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\artifacts\staging\cycles-houdini\20.5.278\task_086
```

`PXR_PLUGINPATH_NAME`:

```text
C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\artifacts\staging\cycles-houdini\20.5.278\task_086\usd_plugins\hydra
```

PATH additions:

```text
C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\artifacts\staging\cycles-houdini\20.5.278\task_086\bin
C:\Program Files\Side Effects Software\Houdini 20.5.278\bin
```

`HOUDINI_USER_PREF_DIR` isolation:

```text
C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\artifacts\logs\gate4_package_runtime_wrapper\prefs__HVER__
```

`HOUDINI_PACKAGE_SKIP` behavior:

```text
HOUDINI_PACKAGE_SKIP=1
HOUDINI_PACKAGE_DIR=<lane log dir>\empty_packages
HOUDINI_NO_ENV_FILE=1
HOUDINIXCODEX_AUTOSTART=0
```

With `HOUDINI_PACKAGE_SKIP=1`, Houdini package discovery is disabled for the
process. The wrapper still uses the package JSON as read-only input by applying
its `env` entries directly to the child process environment.

## Commands

Print the derived environment and command templates:

```powershell
python tools/render_test/houdini_runtime_env.py --mode print-env
```

No-render validation command:

```powershell
python tools/render_test/houdini_runtime_env.py --mode validate-list-renderers
```

The child process command is:

```text
"C:\Program Files\Side Effects Software\Houdini 20.5.278\bin\husk.exe" --list-renderers
```

Render command template only, not for Lane D execution:

```powershell
python tools/render_test/houdini_runtime_env.py --mode render-template --scene tests/scenes/001_camera_mesh_light.usda --output out/001.exr
```

The template child command is:

```text
"C:\Program Files\Side Effects Software\Houdini 20.5.278\bin\husk.exe" -R Cycles -o out/001.exr tests/scenes/001_camera_mesh_light.usda
```

## Lane-Owned Outputs

The wrapper writes validation logs to:

```text
C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\artifacts\logs\gate4_package_runtime_wrapper\
```

The wrapper writes structured reports to:

```text
C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\artifacts\reports\gate4_package_runtime_wrapper\
```
