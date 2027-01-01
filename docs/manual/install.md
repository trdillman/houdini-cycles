# Installation

[Manual](index.md) · [Next: quickstart](quickstart.md)

Use a package built for your exact Houdini version. The current Windows target
is `21.0.440`; its `cycles.json` version guard deliberately prevents loading into
another daily build. Keep Houdini's installation directory unchanged.

1. Download or stage a package and its matching checksums and qualification receipts.
2. In PowerShell, verify the actual archive filename against its published checksum:

   ```powershell
   Get-FileHash -LiteralPath .\cycles-package.zip -Algorithm SHA256
   Unblock-File -LiteralPath .\cycles-package.zip
   ```

3. Extract so the package directory contains `cycles.json` beside `cycles/`.
   For a personal installation, that directory is normally
   `$HOME/Documents/houdini21.0/packages`.
4. Restart the matching Houdini. In Solaris, the renderer menu should contain
   **Cycles**. Its `husk` renderer ID is `HdCyclesPlugin`.

For a worker or an isolated test, open a separate PowerShell window and use a
fresh preference directory and exactly one package root:

```powershell
$env:HFS = 'C:/Program Files/Side Effects Software/Houdini 21.0.440'
$env:HOUDINI_PACKAGE_DIR = 'D:/pipeline/cycles-package'
$env:HOUDINI_USER_PREF_DIR = 'D:/render-tests/cycles-clean-prefs/houdini__HVER__'
& "$env:HFS/bin/hython.exe" -c 'import hou; print(hou.applicationVersionString())'
```

The package root must contain `cycles.json`, not just a DLL. A fresh preference
directory alone does not override studio package paths in the launch environment.
The literal `__HVER__` token is required: Houdini 21.0.440 ignores a preference
override that lacks it. Houdini expands the token to its version at launch.
If an older Cycles copy still loads, inspect package search paths and the loaded
module identity in the support report before changing renderer settings.

To upgrade, close processes using the old package and replace that package as a
unit. Keep previous packages in separate directories for rollback. To uninstall,
remove its package registration and package directory after those processes exit.
Do not combine DLLs from different package builds.

Source builds and local acceptance commands are in the
[repository README](../../README.md).
Full builds need the exact SDK and declared engine/dependency revisions. Host
CTest success verifies contracts; it does not qualify an installed renderer.

Source: [package staging](../../tools/package/stage_monorepo_package.py),
[package identity/support](../../houdini/python3.11libs/cycles_houdini/about_support.py).
