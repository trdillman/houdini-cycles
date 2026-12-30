"""Non-fatal package startup behavior for Cycles artist tools."""

try:
    import hou
except Exception as exc:
    print(f"Cycles startup warning: Houdini HOM is unavailable: {exc}")
else:
    try:
        from cycles_houdini.geometry_settings_bridge import upgrade_managed_object_controls

        upgrade_managed_object_controls(hou_module=hou)
    except Exception as exc:
        print(f"Cycles object migration startup warning: {exc}")

    try:
        from cycles_houdini.direct_ipr_scene_lifecycle import (
            install_direct_ipr_scene_lifecycle,
        )

        install_direct_ipr_scene_lifecycle(hou)
    except Exception as exc:
        print(f"Cycles IPR scene-lifecycle startup warning: {exc}")

    try:
        from cycles_houdini.direct_hdas import install_setup_ipr_status_watch

        install_setup_ipr_status_watch(hou)
    except Exception as exc:
        print(f"Cycles Render Setup status startup warning: {exc}")

    try:
        from cycles_houdini.guided_scene_startup import install_guided_scene_startup

        install_guided_scene_startup(hou)
    except Exception as exc:
        print(f"Cycles guided-scene startup warning: {exc}")

    try:
        from cycles_houdini.direct_hotkeys import install_direct_hotkeys_at_startup

        install_direct_hotkeys_at_startup(hou_module=hou)
    except Exception as exc:
        print(f"Cycles direct hotkey startup warning: {exc}")
