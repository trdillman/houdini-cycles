# Cameras and motion blur

[Manual](index.md) · [Rendering](rendering.md)

Select the camera through the RenderSettings camera relationship or the USD
Render ROP override. Standard USD focal length, aperture, clipping range,
f-stop and focus distance are translated. Scene units and camera aperture units
affect the physical result: check focus with a ruler or a known-distance object.
For a sharp diagnostic render, disable depth of field before judging geometry.

Install the additional controls on a standard Camera LOP:

```python
from cycles_houdini.camera_settings_bridge import install_cycles_camera_controls
install_cycles_camera_controls(hou.node('/stage/camera1'))
```

Choose **Standard Perspective / Orthographic** or **Panorama / Fisheye**. Panorama
projection options are `equirectangular`, `fisheye_equidistant` and
`fisheye_equisolid`. The controls author token `cycles:camera:type`, token
`cycles:camera:panorama_type` and float `cycles:camera:fisheye_fov` in degrees.
They must be on the camera prim, not the RenderSettings prim.

Additional source-level camera attributes include float
`cycles:camera:fisheye_lens`, `cycles:camera:fisheye_sensor_width`,
`cycles:camera:latitude_min/max` and `cycles:camera:longitude_min/max`.
Use a native test scene before relying on values that are not exposed by the
standard camera-control installer.

For motion blur, author camera shutter open/close and actual transform or
deformation samples over that interval. USD shutter values are frame-relative;
scene FPS controls time conversion. A nonzero shutter with only a single static
sample cannot establish deformation blur. Compare the same moving object with
blur off/on and inspect both silhouette and travel direction.

Rolling-shutter source attributes are `cycles:camera:rolling_shutter_type` and
float `cycles:camera:rolling_shutter_duration`. They are separate from the normal
shutter interval. Validate the selected rolling mode in the final native package
before using it on a shot.

Source: [camera control installer](../../houdini/python3.11libs/cycles_houdini/camera_settings_bridge.py),
[camera translation and shutter conversion](../../src/hdCycles/camera.cpp).
