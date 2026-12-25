"""Small Houdini-side render queue controls for the Cycles artist panel."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from cycles_houdini import artist_tools


SUPPORTED_PENDING_CONTROLS = (
    "pause_before_start",
    "resume",
    "cancel_pending",
    "clear_pending",
    "clear_completed",
    "clear_failed",
    "restart_finished",
    "requeue_failed",
)
UNSUPPORTED_ACTIVE_CONTROLS = ("active_render_pause", "active_render_cancel", "renderer_cooperative_cancel")
FINISHED_STATUSES = ("completed", "cancelled", "failed")
ALPHA_DEMO_AOV_PRESETS = {
    "beauty": ("beauty",),
    "artist-alpha": ("beauty", "depth"),
    "lookdev": ("beauty", "depth", "normal", "position", "emission"),
}


@dataclass
class QueuedRenderJob:
    job_id: str
    node_path: str
    output_path: str | None
    frame_range: tuple[int, int] | None
    frame_increment: int | None = None
    resolution: tuple[int, int] | None = None
    samples: int | None = None
    setup_kind: str | None = None
    setup_kwargs: dict[str, Any] = field(default_factory=dict)
    demo_preset: str | None = None
    status: str = "queued"
    label: str | None = None
    execute_attempted: bool = False
    execute_control: str | None = None
    pressed_execute: bool = False
    message: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "node_path": self.node_path,
            "output_path": self.output_path,
            "frame_range": list(self.frame_range) if self.frame_range is not None else None,
            "frame_increment": self.frame_increment,
            "resolution": list(self.resolution) if self.resolution is not None else None,
            "samples": self.samples,
            "setup_kind": self.setup_kind,
            "setup_kwargs": {
                key: list(value) if isinstance(value, tuple) else value for key, value in self.setup_kwargs.items()
            },
            "demo_preset": self.demo_preset,
            "status": self.status,
            "label": self.label,
            "execute_attempted": self.execute_attempted,
            "execute_control": self.execute_control,
            "pressed_execute": self.pressed_execute,
            "message": self.message,
        }


@dataclass
class QueueSnapshot:
    paused: bool
    cancel_pending_requested: bool
    jobs: list[QueuedRenderJob] = field(default_factory=list)
    last_action: str | None = None
    last_action_supported: bool = True
    last_message: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "cycles_houdini.artist_queue.v1",
            "paused": self.paused,
            "cancel_pending_requested": self.cancel_pending_requested,
            "queued_count": sum(1 for job in self.jobs if job.status == "queued"),
            "running_count": sum(1 for job in self.jobs if job.status == "running"),
            "completed_count": sum(1 for job in self.jobs if job.status == "completed"),
            "cancelled_count": sum(1 for job in self.jobs if job.status == "cancelled"),
            "failed_count": sum(1 for job in self.jobs if job.status == "failed"),
            "supported_pending_controls": list(SUPPORTED_PENDING_CONTROLS),
            "unsupported_active_controls": list(UNSUPPORTED_ACTIVE_CONTROLS),
            "last_action": self.last_action,
            "last_action_supported": self.last_action_supported,
            "last_message": self.last_message,
            "jobs": [job.as_dict() for job in self.jobs],
        }


def queue_result_manifest(
    snapshot: QueueSnapshot,
    *,
    outputs: dict[str, Any] | None = None,
    output_subimages: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a compact reviewable manifest for the current artist queue state."""
    state = snapshot.as_dict()
    jobs = state["jobs"]
    total = len(jobs)
    finished = sum(1 for job in jobs if job.get("status") in FINISHED_STATUSES)
    queued = state["queued_count"]
    running = state["running_count"]
    failed = state["failed_count"]
    cancelled = state["cancelled_count"]
    completed = state["completed_count"]
    status = "idle"
    if running:
        status = "running"
    elif queued:
        status = "queued"
    elif failed:
        status = "failed"
    elif cancelled and not completed:
        status = "cancelled"
    elif total and finished == total:
        status = "complete"
    return {
        "schema": "cycles_houdini.artist_queue_result_manifest.v1",
        "status": status,
        "progress": {
            "total": total,
            "finished": finished,
            "queued": queued,
            "running": running,
            "completed": completed,
            "cancelled": cancelled,
            "failed": failed,
        },
        "last_action": state["last_action"],
        "last_action_supported": state["last_action_supported"],
        "last_message": state["last_message"],
        "supported_pending_controls": state["supported_pending_controls"],
        "unsupported_active_controls": state["unsupported_active_controls"],
        "jobs": [
            {
                "job_id": job.get("job_id"),
                "label": job.get("label"),
                "status": job.get("status"),
                "node_path": job.get("node_path"),
                "output_path": job.get("output_path"),
                "frame_range": job.get("frame_range"),
                "frame_increment": job.get("frame_increment"),
                "resolution": job.get("resolution"),
                "samples": job.get("samples"),
                "setup_kind": job.get("setup_kind"),
                "execute_attempted": job.get("execute_attempted"),
                "pressed_execute": job.get("pressed_execute"),
                "execute_control": job.get("execute_control"),
                "message": job.get("message"),
                "aov_names": job.get("setup_kwargs", {}).get("aov_names"),
                "demo_preset": job.get("demo_preset"),
                "setup_kwargs": job.get("setup_kwargs", {}),
            }
            for job in jobs
        ],
        "outputs": outputs or {},
        "output_subimages": output_subimages or {},
        "non_claim_boundary": (
            "artist queue/result manifest only; pending-job pause/cancel/restart controls only; "
            "no active-render pause/resume, renderer cooperative cancel, process-tree render management, "
            "viewport/IPR, parity, release, or production claim"
        ),
    }


class RenderQueueController:
    """In-process queue for artist panel jobs.

    Pause and cancel are pending-job controls. Active render cancellation remains
    delegated to Houdini/ROP execution behavior.
    """

    def __init__(self) -> None:
        self.jobs: list[QueuedRenderJob] = []
        self.paused = False
        self.cancel_pending_requested = False
        self.last_action: str | None = None
        self.last_action_supported = True
        self.last_message: str | None = None

    def _remember(self, action: str, *, supported: bool = True, message: str | None = None) -> None:
        self.last_action = action
        self.last_action_supported = supported
        self.last_message = message

    def snapshot(self) -> QueueSnapshot:
        return QueueSnapshot(
            paused=self.paused,
            cancel_pending_requested=self.cancel_pending_requested,
            jobs=[QueuedRenderJob(**job.__dict__) for job in self.jobs],
            last_action=self.last_action,
            last_action_supported=self.last_action_supported,
            last_message=self.last_message,
        )

    def enqueue_render_result(
        self,
        render_result: Any,
        label: str | None = None,
        *,
        setup_kind: str | None = None,
        setup_kwargs: dict[str, Any] | None = None,
        demo_preset: str | None = None,
    ) -> QueueSnapshot:
        frame_range = None
        if getattr(render_result, "frame_range", None) is not None:
            frame_range = tuple(render_result.frame_range)
        resolution = None
        if getattr(render_result, "resolution", None) is not None:
            resolution = tuple(render_result.resolution)
        self.jobs.append(
            QueuedRenderJob(
                job_id=uuid4().hex,
                node_path=render_result.node_path,
                output_path=getattr(render_result, "output_path", None),
                frame_range=frame_range,
                frame_increment=getattr(render_result, "frame_increment", None),
                resolution=resolution,
                samples=getattr(render_result, "samples", None),
                setup_kind=setup_kind,
                setup_kwargs=dict(setup_kwargs or {}),
                demo_preset=demo_preset,
                label=label,
                message="Queued USD Render ROP",
            )
        )
        self._remember("queue", message="Queued render setup for later execution.")
        return self.snapshot()

    def pause(self) -> QueueSnapshot:
        self.paused = True
        self._remember("pause", message="Queue pause applies before the next job starts.")
        return self.snapshot()

    def resume(self) -> QueueSnapshot:
        self.paused = False
        self._remember("resume", message="Queue resumed; the next queued job may run.")
        return self.snapshot()

    def cancel_pending(self) -> QueueSnapshot:
        self.cancel_pending_requested = True
        cancelled = 0
        for job in self.jobs:
            if job.status == "queued":
                job.status = "cancelled"
                job.message = "Cancelled before render start"
                cancelled += 1
        self.cancel_pending_requested = False
        self._remember("cancel_pending", message=f"Cancelled {cancelled} pending queued job(s).")
        return self.snapshot()

    def cancel_active(self) -> QueueSnapshot:
        running_count = sum(1 for job in self.jobs if job.status == "running")
        if running_count:
            message = "Active render cancel is not supported by this Houdini panel foundation."
        else:
            message = "No active render is running; pending jobs can be cancelled."
        self._remember("cancel_active", supported=False, message=message)
        return self.snapshot()

    def refresh_running_outputs(self, *, hou_module: Any | None = None) -> QueueSnapshot:
        completed = 0
        checked = 0
        for job in self.jobs:
            if job.status != "running" or not job.output_path:
                continue
            checked += 1
            output_path = _first_existing_output_path(
                job.output_path,
                frame_range=job.frame_range,
                hou_module=hou_module,
            )
            if output_path is not None:
                job.status = "completed"
                job.message = f"Completed; output exists: {output_path}"
                completed += 1
        self._remember(
            "refresh_running_outputs",
            message=f"Refreshed {checked} running job output(s); marked {completed} completed.",
        )
        return self.snapshot()

    def restart_job(self, job_id: str) -> QueueSnapshot:
        job = next((item for item in self.jobs if item.job_id == job_id), None)
        if job is None:
            self._remember("restart_job", supported=False, message=f"Queue job not found: {job_id}")
            return self.snapshot()
        if job.status == "running":
            self._remember("restart_job", supported=False, message="Running jobs cannot be restarted from the panel.")
            return self.snapshot()
        job.status = "queued"
        job.execute_attempted = False
        job.execute_control = None
        job.pressed_execute = False
        job.message = "Restarted and queued"
        self.cancel_pending_requested = False
        self._remember("restart_job", message=f"Restarted job request: {job.label or job.job_id}")
        return self.snapshot()

    def restart_finished(self) -> QueueSnapshot:
        restarted = 0
        for job in self.jobs:
            if job.status in {"completed", "cancelled", "failed"}:
                job.status = "queued"
                job.execute_attempted = False
                job.execute_control = None
                job.pressed_execute = False
                job.message = "Restarted and queued"
                restarted += 1
        if restarted:
            self.cancel_pending_requested = False
        self._remember("restart_finished", message=f"Restarted {restarted} finished/cancelled/failed job(s).")
        return self.snapshot()

    def requeue_failed(self) -> QueueSnapshot:
        restarted = 0
        for job in self.jobs:
            if job.status == "failed":
                job.status = "queued"
                job.execute_attempted = False
                job.execute_control = None
                job.pressed_execute = False
                job.message = "Requeued failed job"
                restarted += 1
        if restarted:
            self.cancel_pending_requested = False
        self._remember("requeue_failed", message=f"Requeued {restarted} failed job(s).")
        return self.snapshot()

    def clear_pending(self) -> QueueSnapshot:
        cleared = sum(1 for job in self.jobs if job.status == "queued")
        self.jobs = [job for job in self.jobs if job.status != "queued"]
        self.cancel_pending_requested = False
        self._remember("clear_pending", message=f"Cleared {cleared} pending queued job(s).")
        return self.snapshot()

    def clear_completed(self) -> QueueSnapshot:
        cleared = sum(1 for job in self.jobs if job.status == "completed")
        self.jobs = [job for job in self.jobs if job.status != "completed"]
        self._remember("clear_completed", message=f"Cleared {cleared} completed job(s).")
        return self.snapshot()

    def clear_failed(self) -> QueueSnapshot:
        cleared = sum(1 for job in self.jobs if job.status == "failed")
        self.jobs = [job for job in self.jobs if job.status != "failed"]
        self._remember("clear_failed", message=f"Cleared {cleared} failed job(s).")
        return self.snapshot()

    def clear_finished(self) -> QueueSnapshot:
        self.jobs = [job for job in self.jobs if job.status in {"queued", "running"}]
        if not any(job.status == "queued" for job in self.jobs):
            self.cancel_pending_requested = False
        self._remember("clear_finished", message="Cleared completed, failed, and cancelled queue entries.")
        return self.snapshot()

    def run_next(
        self,
        *,
        hou_module: Any | None = None,
        execute: bool = True,
        foreground: bool = True,
    ) -> QueueSnapshot:
        if self.paused:
            self._remember("run_next", message="Queue is paused; no job was started.")
            return self.snapshot()
        if self.cancel_pending_requested:
            return self.cancel_pending()

        job = next((item for item in self.jobs if item.status == "queued"), None)
        if job is None:
            self._remember("run_next", message="No queued job is available.")
            return self.snapshot()

        job.status = "running"
        if execute:
            job.execute_attempted = True
            hou = hou_module
            if hou is None:
                import hou as hou  # type: ignore[no-redef]
            rebuilt_message = self._rebuild_job_setup(job, hou_module=hou)
            if rebuilt_message is None:
                node_name = job.node_path.rsplit("/", 1)[-1]
                artist_tools.create_cycles_usd_render_rop(
                    hou_module=hou,
                    node_name=node_name,
                    output_path=job.output_path or artist_tools.DEFAULT_OUTPUT,
                    resolution=job.resolution or artist_tools.DEFAULT_RESOLUTION,
                    frame_range=job.frame_range,
                    frame_increment=job.frame_increment or 1,
                    samples=job.samples,
                    render_now=False,
                )
            node = hou.node(job.node_path) if hasattr(hou, "node") else None
            if node is None:
                job.status = "failed"
                job.message = f"ROP node not found: {job.node_path}"
                self._remember("run_next", supported=False, message=job.message)
                return self.snapshot()
            execute_name = None
            execute_parm = None
            for name in ("execute", "render", "rendernow"):
                execute_parm = node.parm(name)
                if execute_parm is not None:
                    execute_name = name
                    break
            if execute_parm is None:
                job.status = "failed"
                job.message = f"ROP execute parameter not found: {job.node_path}"
                self._remember("run_next", supported=False, message=job.message)
                return self.snapshot()
            foreground_parm = node.parm("soho_foreground")
            if foreground_parm is not None:
                try:
                    foreground_parm.set(1 if foreground else 0)
                except Exception:
                    pass
            try:
                execute_parm.pressButton()
            except Exception as exc:
                job.status = "failed"
                job.execute_control = execute_name
                job.message = f"ROP execute failed for {job.node_path}.{execute_name}: {exc}"
                self._remember("run_next", supported=False, message=job.message)
                return self.snapshot()
            job.execute_control = execute_name
            job.pressed_execute = True
            pressed_message = f"Pressed {job.node_path}.{execute_name}"
            job.message = f"{rebuilt_message}; {pressed_message}" if rebuilt_message else pressed_message
            if not foreground:
                job.status = "running"
                job.message = f"{job.message}; background render started"
                self._remember("run_next", message=f"Started background queued job: {job.label or job.job_id}")
                return self.snapshot()
        job.status = "completed"
        if job.message is None:
            job.message = "Completed without pressing execute"
        self._remember("run_next", message=f"Completed queued job: {job.label or job.job_id}")
        return self.snapshot()

    def run_all(
        self,
        *,
        hou_module: Any | None = None,
        execute: bool = True,
        foreground: bool = True,
    ) -> QueueSnapshot:
        if self.paused:
            self._remember("run_all", message="Queue is paused; no jobs were started.")
            return self.snapshot()
        started = sum(1 for job in self.jobs if job.status == "queued")
        while any(job.status == "queued" for job in self.jobs):
            before = self.snapshot().as_dict()
            self.run_next(hou_module=hou_module, execute=execute, foreground=foreground)
            after = self.snapshot().as_dict()
            if before["queued_count"] == after["queued_count"]:
                break
        completed = sum(1 for job in self.jobs if job.status == "completed")
        failed = sum(1 for job in self.jobs if job.status == "failed")
        running = sum(1 for job in self.jobs if job.status == "running")
        mode = "foreground" if foreground else "background"
        self._remember(
            "run_all",
            message=f"Run-all processed {started} queued jobs in {mode} mode; completed={completed}, running={running}, failed={failed}.",
        )
        return self.snapshot()

    def _rebuild_job_setup(self, job: QueuedRenderJob, *, hou_module: Any) -> str | None:
        if job.setup_kind == "native_sop_pighead_demo":
            artist_tools.create_native_sop_pighead_demo(
                hou_module=hou_module,
                output_path=job.output_path or artist_tools.DEFAULT_NATIVE_SOP_OUTPUT,
                resolution=job.resolution or artist_tools.DEFAULT_RESOLUTION,
                frame_range=job.frame_range,
                samples=job.samples,
                render_now=False,
                **job.setup_kwargs,
            )
            return "Rebuilt native SOP pighead demo"
        if job.setup_kind == "native_sop_gallery_demo":
            artist_tools.create_native_sop_gallery_demo(
                hou_module=hou_module,
                output_path=job.output_path or artist_tools.DEFAULT_NATIVE_SOP_GALLERY_OUTPUT,
                resolution=job.resolution or artist_tools.DEFAULT_RESOLUTION,
                frame_range=job.frame_range,
                samples=job.samples,
                render_now=False,
                **job.setup_kwargs,
            )
            return "Rebuilt native SOP gallery demo"
        return None


_DEFAULT_CONTROLLER = RenderQueueController()


def default_controller() -> RenderQueueController:
    return _DEFAULT_CONTROLLER


def reset_default_controller() -> QueueSnapshot:
    global _DEFAULT_CONTROLLER
    _DEFAULT_CONTROLLER = RenderQueueController()
    return _DEFAULT_CONTROLLER.snapshot()


def queue_scene_controls(
    values: Any | None = None,
    *,
    hou_module: Any | None = None,
    label: str | None = None,
    controller: RenderQueueController | None = None,
) -> QueueSnapshot:
    from cycles_houdini import render_controls_panel

    owner = controller or _DEFAULT_CONTROLLER
    if values is None:
        values = render_controls_panel.SceneControlsValues()
    render_values = values.render or render_controls_panel.RenderControlsValues()
    if getattr(render_values, "render_now", False):
        values = replace(values, render=replace(render_values, render_now=False))
    result = render_controls_panel.apply_scene_controls(values, hou_module=hou_module)
    return owner.enqueue_render_result(result.render, label=label)


def queue_native_sop_gallery_demo(
    *,
    hou_module: Any | None = None,
    label: str | None = None,
    controller: RenderQueueController | None = None,
    output_path: str | None = None,
    resolution: tuple[int, int] | None = None,
    frame_range: tuple[int, int] | None = (1, 1),
    samples: int | None = 64,
    aov_names: Any | None = None,
    demo_preset: str | None = None,
) -> QueueSnapshot:
    owner = controller or _DEFAULT_CONTROLLER
    result = artist_tools.create_native_sop_gallery_demo(
        hou_module=hou_module,
        output_path=output_path or artist_tools.DEFAULT_NATIVE_SOP_GALLERY_OUTPUT,
        resolution=resolution or artist_tools.DEFAULT_RESOLUTION,
        frame_range=frame_range,
        samples=samples,
        aov_names=aov_names,
        render_now=False,
    )
    return owner.enqueue_render_result(
        result.render_result,
        label=label or "Native SOP gallery demo",
        setup_kind="native_sop_gallery_demo",
        setup_kwargs={"aov_names": aov_names},
        demo_preset=demo_preset,
    )


def queue_native_sop_pighead_demo(
    *,
    hou_module: Any | None = None,
    label: str | None = None,
    controller: RenderQueueController | None = None,
    **demo_kwargs: Any,
) -> QueueSnapshot:
    owner = controller or _DEFAULT_CONTROLLER
    job_kwargs = dict(demo_kwargs)
    output_path = job_kwargs.pop("output_path", None) or artist_tools.DEFAULT_NATIVE_SOP_OUTPUT
    resolution = job_kwargs.pop("resolution", None) or artist_tools.DEFAULT_RESOLUTION
    frame_range = job_kwargs.pop("frame_range", None)
    samples = job_kwargs.pop("samples", None)
    demo_preset = job_kwargs.pop("demo_preset", None)
    result = artist_tools.create_native_sop_pighead_demo(
        hou_module=hou_module,
        output_path=output_path,
        resolution=resolution,
        frame_range=frame_range,
        samples=samples,
        render_now=False,
        **job_kwargs,
    )
    return owner.enqueue_render_result(
        result.render_result,
        label=label or "Native SOP pighead demo",
        setup_kind="native_sop_pighead_demo",
        setup_kwargs=job_kwargs,
        demo_preset=demo_preset,
    )


def queue_native_sop_demo_pack(
    *,
    hou_module: Any | None = None,
    controller: RenderQueueController | None = None,
    output_path: str | None = None,
    resolution: tuple[int, int] | None = None,
    frame_range: tuple[int, int] | None = (1, 1),
    samples: int | None = 64,
    aov_names: Any | None = None,
    demo_preset: str | None = None,
) -> QueueSnapshot:
    owner = controller or _DEFAULT_CONTROLLER
    queue_native_sop_pighead_demo(
        hou_module=hou_module,
        label="Native SOP pighead demo",
        controller=owner,
        output_path=output_path,
        resolution=resolution or artist_tools.DEFAULT_RESOLUTION,
        frame_range=frame_range,
        samples=samples,
        aov_names=aov_names,
        demo_preset=demo_preset,
    )
    return queue_native_sop_gallery_demo(
        hou_module=hou_module,
        label="Native SOP gallery demo",
        controller=owner,
        output_path=output_path,
        resolution=resolution or artist_tools.DEFAULT_RESOLUTION,
        frame_range=frame_range,
        samples=samples,
        aov_names=aov_names,
        demo_preset=demo_preset,
    )


def _alpha_demo_aov_names(aov_preset: str) -> tuple[str, ...]:
    try:
        return ALPHA_DEMO_AOV_PRESETS[aov_preset]
    except KeyError as exc:
        known = ", ".join(sorted(ALPHA_DEMO_AOV_PRESETS))
        raise ValueError(f"Unknown Alpha demo AOV preset '{aov_preset}'. Known presets: {known}") from exc


def _derived_alpha_demo_output_path(output_path: str | None, label: str) -> str | None:
    if not output_path:
        return None
    frame_token = output_path.rfind(".$F")
    if frame_token >= 0:
        return f"{output_path[:frame_token]}_{label}{output_path[frame_token:]}"
    extension = output_path.rfind(".")
    slash = max(output_path.rfind("/"), output_path.rfind("\\"))
    if extension > slash:
        return f"{output_path[:extension]}_{label}{output_path[extension:]}"
    return f"{output_path}_{label}"


def queue_alpha_demo_pack(
    *,
    hou_module: Any | None = None,
    controller: RenderQueueController | None = None,
    output_path: str | None = None,
    resolution: tuple[int, int] | None = None,
    frame_range: tuple[int, int] | None = (1, 1),
    samples: int | None = 64,
    aov_preset: str = "lookdev",
    aov_names: Any | None = None,
) -> QueueSnapshot:
    owner = controller or _DEFAULT_CONTROLLER
    selected_aov_names = aov_names if aov_names is not None else _alpha_demo_aov_names(aov_preset)
    demo_preset = "alpha-demo:custom" if aov_names is not None else f"alpha-demo:{aov_preset}"
    queue_native_sop_pighead_demo(
        hou_module=hou_module,
        label="Native SOP pighead demo",
        controller=owner,
        output_path=_derived_alpha_demo_output_path(output_path, "pighead"),
        resolution=resolution or artist_tools.DEFAULT_RESOLUTION,
        frame_range=frame_range,
        samples=samples,
        aov_names=selected_aov_names,
        demo_preset=demo_preset,
    )
    return queue_native_sop_gallery_demo(
        hou_module=hou_module,
        label="Native SOP gallery demo",
        controller=owner,
        output_path=_derived_alpha_demo_output_path(output_path, "gallery"),
        resolution=resolution or artist_tools.DEFAULT_RESOLUTION,
        frame_range=frame_range,
        samples=samples,
        aov_names=selected_aov_names,
        demo_preset=demo_preset,
    )


def pause_queue(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).pause()


def resume_queue(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).resume()


def cancel_pending(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).cancel_pending()


def cancel_active(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).cancel_active()


def restart_job(job_id: str, controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).restart_job(job_id)


def restart_finished(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).restart_finished()


def requeue_failed(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).requeue_failed()


def clear_pending(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).clear_pending()


def clear_completed(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).clear_completed()


def clear_failed(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).clear_failed()


def clear_finished(controller: RenderQueueController | None = None) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).clear_finished()


def _expanded_output_path(output_path: str, *, hou_module: Any | None = None) -> Path | None:
    expanded = output_path
    hou = hou_module
    if hou is None:
        try:
            import hou as hou  # type: ignore[no-redef]
        except ImportError:
            hou = None
    if "$HIP" in expanded and hou is not None:
        try:
            hip = hou.expandString("$HIP")
        except Exception:
            hip = None
        if hip:
            expanded = expanded.replace("$HIP", str(hip))
    try:
        expanded = str(Path(expanded).expanduser())
        return Path(expanded)
    except Exception:
        return None


def _frame_expanded_output_path(output_path: str, *, frame_range: tuple[int, int] | None = None) -> str | None:
    frame = frame_range[0] if frame_range else 1
    result = ""
    index = 0
    changed = False
    while index < len(output_path):
        if output_path[index : index + 2] != "$F":
            result += output_path[index]
            index += 1
            continue
        index += 2
        width_text = ""
        while index < len(output_path) and output_path[index].isdigit():
            width_text += output_path[index]
            index += 1
        width = int(width_text) if width_text else 1
        result += f"{frame:0{width}d}"
        changed = True
    return result if changed else None


def _output_path_candidates(
    output_path: str,
    *,
    frame_range: tuple[int, int] | None = None,
    hou_module: Any | None = None,
) -> list[Path]:
    candidates: list[Path] = []
    seen: set[str] = set()
    for candidate_text in (output_path, _frame_expanded_output_path(output_path, frame_range=frame_range)):
        if not candidate_text:
            continue
        candidate_path = _expanded_output_path(candidate_text, hou_module=hou_module)
        if candidate_path is None:
            continue
        key = str(candidate_path)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(candidate_path)
    return candidates


def _first_existing_output_path(
    output_path: str,
    *,
    frame_range: tuple[int, int] | None = None,
    hou_module: Any | None = None,
) -> Path | None:
    for candidate_path in _output_path_candidates(output_path, frame_range=frame_range, hou_module=hou_module):
        try:
            if candidate_path.exists() and candidate_path.stat().st_size > 0:
                return candidate_path
        except OSError:
            continue
    return None


def refresh_running_outputs(
    *,
    hou_module: Any | None = None,
    controller: RenderQueueController | None = None,
) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).refresh_running_outputs(hou_module=hou_module)


def run_next(
    *,
    hou_module: Any | None = None,
    execute: bool = True,
    foreground: bool = True,
    controller: RenderQueueController | None = None,
) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).run_next(hou_module=hou_module, execute=execute, foreground=foreground)


def run_all(
    *,
    hou_module: Any | None = None,
    execute: bool = True,
    foreground: bool = True,
    controller: RenderQueueController | None = None,
) -> QueueSnapshot:
    return (controller or _DEFAULT_CONTROLLER).run_all(hou_module=hou_module, execute=execute, foreground=foreground)


def format_queue_status(snapshot: QueueSnapshot) -> str:
    state = snapshot.as_dict()
    return (
        f"Cycles render queue\n"
        f"Queued: {state['queued_count']}  Running: {state['running_count']}  "
        f"Completed: {state['completed_count']}  Failed: {state['failed_count']}  "
        f"Cancelled: {state['cancelled_count']}\n"
        f"Paused: {state['paused']}\n"
        f"{state['last_message'] or 'Queue status refreshed.'}"
    )


def show_queue_status(snapshot: QueueSnapshot, *, hou_module: Any | None = None) -> QueueSnapshot:
    hou = hou_module
    if hou is None:
        try:
            import hou as hou  # type: ignore[no-redef]
        except ImportError:
            return snapshot
    ui = getattr(hou, "ui", None)
    display_message = getattr(ui, "displayMessage", None)
    if callable(display_message):
        display_message(format_queue_status(snapshot))
    return snapshot


def prompt_and_queue_current_scene_controls(*, hou_module: Any | None = None) -> QueueSnapshot:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    return show_queue_status(
        queue_scene_controls(hou_module=hou, label="Shelf queued Cycles render"),
        hou_module=hou,
    )


def prompt_and_show_queue_status(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(default_controller().snapshot(), hou_module=hou_module)


def prompt_and_queue_native_sop_gallery_demo(*, hou_module: Any | None = None) -> QueueSnapshot:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    return show_queue_status(
        queue_native_sop_gallery_demo(hou_module=hou, label="Shelf queued native SOP gallery"),
        hou_module=hou,
    )


def prompt_and_queue_native_sop_pighead_demo(*, hou_module: Any | None = None) -> QueueSnapshot:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    return show_queue_status(
        queue_native_sop_pighead_demo(hou_module=hou, label="Shelf queued native SOP pighead"),
        hou_module=hou,
    )


def prompt_and_queue_native_sop_demo_pack(*, hou_module: Any | None = None) -> QueueSnapshot:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    return show_queue_status(queue_native_sop_demo_pack(hou_module=hou), hou_module=hou)


def prompt_and_queue_alpha_demo_pack(*, hou_module: Any | None = None) -> QueueSnapshot:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    return show_queue_status(queue_alpha_demo_pack(hou_module=hou), hou_module=hou)


def prompt_and_run_next(
    *,
    hou_module: Any | None = None,
    execute: bool = True,
    foreground: bool = False,
) -> QueueSnapshot:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    return show_queue_status(run_next(hou_module=hou, execute=execute, foreground=foreground), hou_module=hou)


def prompt_and_run_all(
    *,
    hou_module: Any | None = None,
    execute: bool = True,
    foreground: bool = False,
) -> QueueSnapshot:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    return show_queue_status(run_all(hou_module=hou, execute=execute, foreground=foreground), hou_module=hou)


def prompt_and_pause_queue(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(pause_queue(), hou_module=hou_module)


def prompt_and_resume_queue(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(resume_queue(), hou_module=hou_module)


def prompt_and_cancel_pending(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(cancel_pending(), hou_module=hou_module)


def prompt_and_cancel_active(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(cancel_active(), hou_module=hou_module)


def prompt_and_restart_finished(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(restart_finished(), hou_module=hou_module)


def prompt_and_requeue_failed(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(requeue_failed(), hou_module=hou_module)


def prompt_and_clear_pending(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(clear_pending(), hou_module=hou_module)


def prompt_and_clear_completed(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(clear_completed(), hou_module=hou_module)


def prompt_and_clear_failed(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(clear_failed(), hou_module=hou_module)


def prompt_and_clear_finished(*, hou_module: Any | None = None) -> QueueSnapshot:
    return show_queue_status(clear_finished(), hou_module=hou_module)
