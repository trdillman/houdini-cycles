# Build-declared Houdini SDK object ABI

The renderer keeps private Cycles OSL, OIIO and Embree dependencies outside
Houdini's ABI. Two explicit SDK interfaces have a different ownership:

* `src/hdCycles/light_materialx.cpp` passes SDK `MaterialX::DocumentPtr` objects
  through `HdMtlxStdLibraries` and
  `HdMtlxCreateMtlxDocumentFromHdMaterialNetworkInterface`. Its Core, Format
  and HdMtlx import libraries must come from the selected Houdini SDK.
  A private MaterialX copy cannot safely own the other half of that C++ boundary.
* The selected Ptex provider is `Ptex_sidefx.lib` from that SDK. Cycles' Ptex
  image loader calls the standard WDAS API in `Ptex::v2_4`, using the reviewed
  official 2.4.3 headers. It does not exchange Ptex objects with IMG/RAT APIs.
  This is an explicit host provider choice, rather than an inferred filename
  exception. An isolated static provider would require a different declared
  build contract and new qualification.

On Windows, configuration captures the actual SYS version header, complete
MaterialX Core/Format/HdMtlx public header sets, selected import libraries and
SDK runtime DLL hashes. Ptex also retains its pinned header manifest. The build
recorder rechecks every input after compilation, records the contract as both
a dependency receipt and a package artifact, and staging copies the same JSON
to `cycles/runtime_stage/config/houdini_sdk_abi.json`.

The ABI auditor keeps its generic collision allowlist unchanged. A collision
may pass only for the declared consumer, with an exact unchanged SDK contract,
no bundled copy of any declared SDK runtime, and actual PE import names that
resolve in both the selected COFF import archive and SDK runtime export table.
MaterialX and Ptex imported names must use the declared versioned C++ namespace.
Ordinal imports do not qualify. The receipt retains each resolved symbol and
the runtime, import-library and complete header-set hashes.

An old package without this configure-time artifact retains its original ABI
failure. Generating a diagnostic contract after a build cannot qualify that
package. Native rendering tests remain required after a new declared build;
symbol resolution does not prove runtime C++ layout or renderer behavior.

Focused checks:

```powershell
python -m pytest tests/harness/test_check_dll_abi.py tests/harness/test_sdk_abi_contract.py tools/package/test_package_provenance.py -q
```
