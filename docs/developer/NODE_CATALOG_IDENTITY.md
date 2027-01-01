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
