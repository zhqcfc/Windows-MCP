"""Read-only MCP control ownership status tool."""

from mcp.types import ToolAnnotations

from windows_mcp.desktop.control import get_controller
from windows_mcp.infrastructure.thread_affinity import uia_worker_status


def register(mcp, *, get_desktop, get_analytics):
    @mcp.tool(
        name="ControlStatus",
        description='Get the desktop control owner (state), enabled, policy, idle_timeout_seconds and wait_seconds. state="disabled" (enabled=false) means control coordination is turned off, not that AI may not act: every listed tool (including Click, Type and Shortcut when enabled) still works, just without ownership gating, the consent prompt or user-takeover detection, and there is nothing to take or release. AI controls the desktop only while a task is executing: when the last gated call ends, control is released after a 0.8 second debounce (so back-to-back calls do not flicker the blue frame) and state returns to ready with no frame and no input interception; release=true hands it back immediately. By default a gated call takes control directly with no consent dialog; the exception is the person operating the computer: sustained physical mouse movement for mouse_takeover_move_seconds (5 by default) or any physical key/click switches to user control, which then lasts until user_control_idle_seconds (30 by default, wait_seconds counts it down) pass with no physical input, after which AI retakes directly with no idle_timeout_seconds wait. Physical input during AI control is never swallowed. idle_timeout_seconds applies when the consent prompt is re-enabled with a positive countdown, and then AI may take it again only once the user has been idle that many seconds. These settings are read when the server starts and cannot be changed at runtime: set them in the [control] table of ~/.windows-mcp/config.toml (enabled, policy, idle_timeout_seconds), with the serve options --control/--no-control, --control-policy and --control-idle-timeout, or with WINDOWS_MCP_CONTROL, WINDOWS_MCP_CONTROL_POLICY and WINDOWS_MCP_CONTROL_IDLE_TIMEOUT, then restart the server.',
        annotations=ToolAnnotations(
            title="ControlStatus",
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def control_status_tool(release: bool = False) -> dict:
        controller = get_controller()
        status = controller.release() if release else controller.status()
        worker = uia_worker_status()
        return {
            **status,
            "ui_busy": worker["busy"],
            "uia_worker": worker,
        }
