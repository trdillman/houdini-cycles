"""Deep Solaris graph-authoring interface shared by artist workflows."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Iterable, Protocol


GENERATED_NODE_OWNER_KEY = "cycles_houdini_generated_owner"
_USD_PRIM_COMPONENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_single_usd_prim_path(value: Any, *, label: str = "USD Prim Path") -> str:
    """Return one absolute USD prim path, rejecting patterns and property paths."""
    path = str(value)
    if (
        not path
        or path == "/"
        or not path.startswith("/")
        or path.endswith("/")
        or "//" in path
        or any(character.isspace() for character in path)
        or any(token in path for token in ("*", "?", "[", "]", "{", "}", "."))
    ):
        raise ValueError(f"{label} must be one absolute, non-root USD prim path")

    try:
        from pxr import Sdf
    except ImportError:
        components = path.split("/")[1:]
        if not components or any(
            _USD_PRIM_COMPONENT.fullmatch(component) is None
            for component in components
        ):
            raise ValueError(
                f"{label} must not contain properties, wildcards, or multiple paths"
            )
    else:
        parsed = Sdf.Path(path)
        if not parsed.IsAbsolutePath() or not parsed.IsPrimPath():
            raise ValueError(
                f"{label} must not contain properties, wildcards, or multiple paths"
            )
    return path


def mark_generated_node(node: Any, owner: str) -> None:
    """Persist the exact Cycles workflow that owns a generated Houdini node."""
    setter = getattr(node, "setUserData", None)
    if not callable(setter):
        raise RuntimeError(
            f"{node_path(node)} cannot record generated-node ownership safely"
        )
    setter(GENERATED_NODE_OWNER_KEY, str(owner))


def generated_node_is_owned(node: Any, parent: Any, owner: str) -> bool:
    """Require both an exact owner marker and the expected network parent."""
    if node is None or parent is None:
        return False
    try:
        reader = getattr(node, "userData", None)
        node_parent = getattr(node, "parent", None)
        if not callable(reader) or not callable(node_parent):
            return False
        return (
            reader(GENERATED_NODE_OWNER_KEY) == str(owner)
            and node_path(node_parent()) == node_path(parent)
        )
    except Exception:
        return False


def unique_child_name(parent: Any, base_name: str) -> str:
    """Choose a non-destructive child name without trusting Houdini auto-renaming."""
    candidate = str(base_name)
    suffix = 1
    while parent.node(candidate) is not None:
        candidate = f"{base_name}_{suffix}"
        suffix += 1
    return candidate


@dataclass(frozen=True)
class NodeRequest:
    name: str
    type_names: tuple[str, ...]
    label: str
    input_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class AuthoringIssue:
    operation: str
    target: str
    reason: str


@dataclass
class AuthoringReport:
    created: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    mutations: list[str] = field(default_factory=list)
    issues: list[AuthoringIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "created": list(self.created),
            "reused": list(self.reused),
            "mutations": list(self.mutations),
            "issues": [issue.__dict__.copy() for issue in self.issues],
        }


class AuthoringAdapter(Protocol):
    def node(self, path: str) -> Any | None: ...
    def ensure_stage(self) -> Any: ...
    def create_node(self, parent: Any, type_name: str, name: str) -> Any: ...
    def focus(self, node: Any) -> None: ...


def node_path(node: Any) -> str:
    path = getattr(node, "path", None)
    return str(path()) if callable(path) else str(node)


class SolarisAuthoring:
    """Hide Houdini graph lookup, fallback, mutation, and diagnostics."""

    def __init__(self, adapter: AuthoringAdapter) -> None:
        self.adapter = adapter
        self.report = AuthoringReport()

    @classmethod
    def for_houdini(cls, hou_module: Any) -> "SolarisAuthoring":
        return cls(HoudiniAuthoringAdapter(hou_module))

    def ensure_stage(self) -> Any:
        stage = self.adapter.node("/stage")
        if stage is not None:
            self.report.reused.append("/stage")
            return stage
        try:
            stage = self.adapter.ensure_stage()
        except Exception as exc:
            self._fail("ensure_stage", "/stage", f"could not create Solaris stage: {exc}")
        self.report.created.append(node_path(stage))
        return stage

    def ensure_node(self, parent: Any, request: NodeRequest) -> Any:
        existing = parent.node(request.name) if hasattr(parent, "node") else None
        if existing is not None:
            self.report.reused.append(node_path(existing))
            return existing
        errors: list[str] = []
        for type_name in request.type_names:
            try:
                node = self.adapter.create_node(parent, type_name, request.name)
                if request.input_names and hasattr(node, "input_names"):
                    node.input_names = request.input_names
                self.report.created.append(node_path(node))
                return node
            except Exception as exc:
                errors.append(f"{type_name}: {exc}")
        self._fail(
            "ensure_node",
            f"{node_path(parent)}/{request.name}",
            f"could not create required {request.label}; " + "; ".join(errors),
        )

    def set_parameter(
        self,
        node: Any,
        names: Iterable[str],
        value: Any,
        *,
        label: str,
        required: bool = True,
    ) -> bool:
        candidates = tuple(names)
        for name in candidates:
            parm = node.parm(name) if hasattr(node, "parm") else None
            if parm is None:
                continue
            if hasattr(parm, "deleteAllKeyframes"):
                parm.deleteAllKeyframes()
            parm.set(value)
            self.report.mutations.append(f"{node_path(node)}:{name}")
            return True
        reason = f"required {label} parameter is missing ({', '.join(candidates)})"
        if required:
            self._fail("set_parameter", node_path(node), reason)
        self.report.issues.append(AuthoringIssue("set_parameter", node_path(node), reason))
        return False

    def connect(
        self,
        node: Any,
        input_name: str | int,
        source: Any,
        output_index: int = 0,
        *,
        required: bool = True,
    ) -> bool:
        if isinstance(input_name, int):
            index = input_name
        else:
            names = tuple(node.inputNames()) if hasattr(node, "inputNames") else ()
            if input_name not in names:
                reason = f"required {input_name} connector is missing"
                if required:
                    self._fail("connect", node_path(node), reason)
                self.report.issues.append(AuthoringIssue("connect", node_path(node), reason))
                return False
            index = names.index(input_name)
        try:
            node.setInput(index, source, output_index)
        except Exception as exc:
            if required:
                self._fail("connect", node_path(node), str(exc))
            self.report.issues.append(AuthoringIssue("connect", node_path(node), str(exc)))
            return False
        self.report.mutations.append(f"{node_path(node)}:input[{index}]")
        return True

    def focus(self, node: Any) -> None:
        try:
            self.adapter.focus(node)
        except Exception as exc:
            self._fail("focus", node_path(node), str(exc))
        self.report.mutations.append(f"{node_path(node)}:focus")

    def _fail(self, operation: str, target: str, reason: str) -> None:
        self.report.issues.append(AuthoringIssue(operation, target, reason))
        raise RuntimeError(f"{target}: {reason}")


class HoudiniAuthoringAdapter:
    def __init__(self, hou_module: Any) -> None:
        self.hou = hou_module

    def node(self, path: str) -> Any | None:
        return self.hou.node(path)

    def ensure_stage(self) -> Any:
        root = self.hou.node("/")
        if root is None:
            raise RuntimeError("Could not find Houdini's root network manager")
        stage = root.createNode("lopnet", "stage")
        actual_path = node_path(stage)
        if actual_path != "/stage":
            raise RuntimeError(
                f"Solaris network was created at {actual_path}, expected /stage"
            )
        return stage

    def create_node(self, parent: Any, type_name: str, name: str) -> Any:
        return parent.createNode(type_name, name)

    def focus(self, node: Any) -> None:
        node.setSelected(True, clear_all_selected=True)
        node.setCurrent(True, clear_all_selected=True)
        pane_type = getattr(getattr(self.hou, "paneTabType", None), "NetworkEditor", None)
        desktop = self.hou.ui.curDesktop() if hasattr(self.hou, "ui") else None
        editor = desktop.paneTabOfType(pane_type) if desktop is not None else None
        if editor is None and hasattr(self.hou, "ui"):
            editor = next(
                (pane for pane in self.hou.ui.paneTabs() if hasattr(pane, "setPwd")),
                None,
            )
        if editor is not None:
            editor.setPwd(node)
            if hasattr(editor, "pwd") and editor.pwd() != node:
                raise RuntimeError("network editor did not enter the requested node")


class DetachedAuthoringAdapter:
    """Adapter for mutation operations that already have their target nodes."""

    def node(self, _path: str) -> Any | None:
        return None

    def ensure_stage(self) -> Any:
        raise RuntimeError("a Houdini module is required to create /stage")

    def create_node(self, parent: Any, type_name: str, name: str) -> Any:
        return parent.createNode(type_name, name)

    def focus(self, _node: Any) -> None:
        raise RuntimeError("a Houdini module is required to focus a network editor")


def set_parameter(
    node: Any,
    names: str | Iterable[str],
    value: Any,
    *,
    label: str,
    required: bool = True,
) -> bool:
    candidates = (names,) if isinstance(names, str) else tuple(names)
    return SolarisAuthoring(DetachedAuthoringAdapter()).set_parameter(
        node, candidates, value, label=label, required=required
    )


def connect(
    node: Any,
    input_name: str | int,
    source: Any,
    output_index: int = 0,
    *,
    required: bool = True,
) -> bool:
    return SolarisAuthoring(DetachedAuthoringAdapter()).connect(
        node, input_name, source, output_index, required=required
    )


def ensure_node(parent: Any, request: NodeRequest) -> Any:
    return SolarisAuthoring(DetachedAuthoringAdapter()).ensure_node(parent, request)


def focus(hou_module: Any, node: Any) -> None:
    SolarisAuthoring.for_houdini(hou_module).focus(node)


def ensure_stage(hou_module: Any) -> Any:
    """Create or adopt the canonical Solaris stage network."""
    return SolarisAuthoring.for_houdini(hou_module).ensure_stage()


class MemoryParm:
    def __init__(self) -> None:
        self.value: Any = None
        self.delete_count = 0

    def set(self, value: Any) -> None:
        self.value = value

    def eval(self) -> Any:
        return self.value

    def deleteAllKeyframes(self) -> None:
        self.delete_count += 1


class MemoryNode:
    def __init__(
        self,
        path: str,
        type_name: str,
        *,
        parent: "MemoryNode | None" = None,
        input_names: tuple[str, ...] = (),
    ) -> None:
        self._path = path
        self.type_name = type_name
        self.parent_node = parent
        self.input_names = input_names
        self.children: dict[str, MemoryNode] = {}
        self.parms: dict[str, MemoryParm] = {}
        self.connections: dict[int, MemoryNode] = {}

    def path(self) -> str:
        return self._path

    def node(self, name: str) -> "MemoryNode | None":
        return self.children.get(name)

    def add_parm(self, name: str) -> MemoryParm:
        return self.parms.setdefault(name, MemoryParm())

    def parm(self, name: str) -> MemoryParm | None:
        return self.parms.get(name)

    def inputNames(self) -> tuple[str, ...]:
        return self.input_names

    def setInput(self, index: int, source: "MemoryNode", _output_index: int = 0) -> None:
        self.connections[index] = source

    def inputs(self) -> tuple["MemoryNode | None", ...]:
        size = max(len(self.input_names), max(self.connections, default=-1) + 1)
        return tuple(self.connections.get(index) for index in range(size))


class MemoryAuthoringAdapter:
    def __init__(self) -> None:
        self.root = MemoryNode("/", "root")
        self.nodes: dict[str, MemoryNode] = {"/": self.root}
        self.focused: MemoryNode | None = None

    def node(self, path: str) -> MemoryNode | None:
        return self.nodes.get(path)

    def ensure_stage(self) -> MemoryNode:
        return self.create_node(self.root, "lopnet", "stage")

    def create_node(self, parent: MemoryNode, type_name: str, name: str) -> MemoryNode:
        path = f"/{name}" if parent.path() == "/" else f"{parent.path()}/{name}"
        node = MemoryNode(path, type_name, parent=parent)
        parent.children[name] = node
        self.nodes[path] = node
        return node

    def focus(self, node: MemoryNode) -> None:
        self.focused = node
