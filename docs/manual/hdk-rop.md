# Classic Direct HDK rendering

[Manual](index.md) · [Solaris quickstart](quickstart.md)

The classic path renders `/obj`/SOP geometry through `cycles_houdini_rop.dll`.
It has its own extraction, camera and IPR lifecycle. Solaris settings or
`husk -s` do not configure this ROP.

The current product graph uses `cycles::render_setup::3.0`,
`cycles::render_target::2.0` and output `cycles::rop::2.0`. Use the package's
Direct Render Setup tools to create linked nodes rather than wiring an arbitrary
legacy asset. Existing `cycles::render_setup::2.0` graphs have a dedicated
migration path; save a copy before migrating a shot.

Link the source object(s), a native Cycles material, camera, render target,
lights and the authoritative output ROP. The setup validates these links before
applying them. Lights are optional: use a dome alone, emissive geometry, or no
illumination for an intentionally black scene. It accepts one environment light.

| ROP parameter | Meaning |
| --- | --- |
| `source_obj`, `source_objs` | Single or ordered multiple source objects |
| `camera`, `use_dof` | Camera and depth of field |
| `lights`, `environment`, `material` | Light paths, environment and native material |
| `output`, `resolution`, `samples` | Output EXR, dimensions and sampling |
| `device_type`, `device_id` | GPU API and exact device ID |
| `active_device_type`, `active_device_id`, `active_device_description` | Renderer readback of the active device |
| `use_adaptive_sampling`, `adaptive_threshold`, `adaptive_min_samples` | Adaptive sampling |
| `max_bounces`, `max_diffuse_bounces`, `max_glossy_bounces`, `max_transmission_bounces`, `max_volume_bounces` | Light-path limits |
| `use_denoise`, `exposure`, `transparent_background` | Beauty processing/background |
| `aovs`, `aov_outputs` | Pass selection and per-pass output settings |
| `motion_blur`, `shutter_open`, `shutter_close`, `motion_samples` | Motion sampling |

Use **Start IPR**, **Pause IPR**, **Resume IPR** and **Cancel IPR** on the linked
workflow. After changing a device, check the renderer's active readback rather
than only the menu selection. If an edit produces no update, verify which setup,
target and ROP own the live session before creating another session.

Keep Solaris-only checkpoint/deep/bake/guiding recipes separate unless a classic
control is explicitly implemented. Sharing the Cycles engine does not make every
front-end feature interchangeable.

Source: [ROP parameters](../../src/hdk_bridge/cycles_rop_node.cpp),
[direct setup validation](../../houdini/python3.11libs/cycles_houdini/direct_hdas.py),
[product graph/migration](../../houdini/python3.11libs/cycles_houdini/direct_product_graph.py).
