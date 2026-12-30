# Install Cycles for Houdini

Supported package target: Windows x64, Houdini 21.0.440.

## Install

1. Close Houdini 21.0.440.
2. Extract the Cycles installer ZIP to a writable folder.
3. Open PowerShell in that folder and audit the destination without changing it:

   ```powershell
   .\install_cycles_houdini.ps1 -AuditOnly -HoudiniVersion 21.0
   ```

4. Install the hash-verified package into Houdini 21.0:

   ```powershell
   .\install_cycles_houdini.ps1 -HoudiniVersion 21.0 -HoudiniUserPrefDir "$env:USERPROFILE\Documents\houdini21.0"
   ```

   The installer verifies both manifests, writes `packages\cycles_houdini.json`, preserves any complete prior Cycles installation as a timestamped backup, and prints the installed package, HDA, Python, and DLL paths and hashes. Do not overlay-copy a new payload over an old one.
5. Start Houdini 21.0.440. Confirm **Cycles** appears in the main menu. **Render > Create Render Nodes** contains both **Cycles ROP** and **Cycles Render Setup**. Create the Render Setup and inspect the linked direct nodes:

   ```text
   /obj  cycles::render_setup::3.0
   /mat  cycles::render_target::2.0
   /out  cycles::rop::2.0
   ```

Select **Cycles Render Setup** and press **Cycles Viewport On / Off** to start or stop direct viewport rendering. Its Cycles, Quality, Light Paths, Camera, Image, AOVs, and Output tabs provide the main renderer workflow while writing through to the linked Target and ROP.

Choose **Cycles > Help & Learning > Open Guided Studio** to confirm the writable direct learning scene opens.

## Uninstall

Close Houdini first, then run:

```powershell
.\install_cycles_houdini.ps1 -Uninstall -HoudiniVersion 21.0 -HoudiniUserPrefDir "$env:USERPROFILE\Documents\houdini21.0"
```

The command removes only the receipted Cycles provider. Start Houdini again and confirm the Cycles menu and direct node types are absent.
