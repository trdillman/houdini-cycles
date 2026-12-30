from pathlib import Path
import re


def test_delegate_uses_local_hydra_class_definitions():
    """The engine headers define smaller classes under the same namespace."""
    root = Path(__file__).resolve().parents[2] / "src" / "hdCycles"
    for path in [*root.glob("*.cpp"), *root.glob("*.h")]:
        assert not re.search(r'^\s*#\s*include\s*[<"]hydra/', path.read_text(encoding="utf-8"), re.M), path


def test_mesh_motion_reserves_for_expanded_triangle_corners():
    """A quad with face-varying normals uploads six corners from four points."""
    mesh = Path(__file__).resolve().parents[2] / "src" / "hdCycles" / "mesh.cpp"
    body = mesh.read_text(encoding="utf-8").split("float PopulateMeshMotion(", 1)[1]
    # Cycles push_back_reserved requires capacity for the actual iteration range.
    for buffer, points in (("frameVerts", "frame"), ("middleVerts", "midKeys")):
        upload = body.split(f"{buffer}.push_back_reserved(", 1)[0]
        assert f"{buffer}.reserve({points}.size());" in upload
