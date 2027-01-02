"""Snapshot and Screenshot tools — desktop state capture."""

import asyncio
import logging

from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from windows_mcp.desktop.utils import as_bool as _as_bool
from windows_mcp.desktop.utils import as_int_list as _as_int_list
from windows_mcp.desktop.utils import remove_private_use_chars, repair_surrogates
from windows_mcp.infrastructure import run_uia_affine, with_analytics
from fastmcp import Context

from windows_mcp.ocr.service import OcrError, format_result, recognize
from windows_mcp.tools._snapshot_helpers import (
    _as_region,
    _image_origin,
    capture_desktop_state,
    build_snapshot_response,
    encode_screenshot_png,
)
from windows_mcp.desktop.screenshot_file import save_screenshot

import windows_mcp.uia as uia

logger = logging.getLogger(__name__)

# Populated by register(); exposed for backward-compatible test imports.
state_tool = None
screenshot_tool = None


def _as_tree_budget(value: int | str | None) -> int | None:
    """Coerce Snapshot's max_tree_elements; None keeps the configured limit."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, (bool, float)):
        raise ToolError("max_tree_elements must be a positive integer")
    try:
        budget = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError("max_tree_elements must be a positive integer") from exc
    if budget < 1:
        raise ToolError("max_tree_elements must be at least 1")
    return budget


def _capture_snapshot_ocr_image(
    desktop,
    capture_result: dict[str, object],
    *,
    region: list[int] | None,
    display: list[int] | None,
):
    """Capture a clean full-resolution image of the snapshot area, for OCR.

    Snapshot's returned image may be annotated or downscaled, so OCR uses a
    separate capture of the same display or region.
    """
    desktop_state = capture_result["desktop_state"]
    region_box = getattr(desktop_state, "screenshot_region", None)
    rect = None
    if region_box is not None:
        rect = uia.Rect(region_box.left, region_box.top, region_box.right, region_box.bottom)
    image = desktop.get_screenshot(capture_rect=rect)
    if region_box is not None:
        origin = (int(region_box.left), int(region_box.top))
    else:
        screen = desktop.get_screen_box()
        origin = (int(screen.left), int(screen.top))
    return image, origin, _ocr_source(desktop_state, region=region, display=display)


def _ocr_source(desktop_state, *, region, display) -> str:
    region_box = getattr(desktop_state, "screenshot_region", None)
    if region is not None:
        if region_box is not None:
            return (
                f"region [{int(region_box.left)}, {int(region_box.top)}, "
                f"{int(region_box.right)}, {int(region_box.bottom)}]"
            )
        return f"region {list(region)}"
    if display:
        return f"display {[int(index) for index in display]}"
    return "the whole screen"


def _reusable_ocr_image(capture_result, *, annotated: bool):
    """The snapshot's own image when OCR can read it as-is, else None.

    Reuse needs a clean (unannotated, no grid) full-resolution image; a
    downscaled or annotated one still needs the separate OCR capture. Reuse
    skips a whole second capture: overlay hide/show acknowledgement, the
    backend's new-frame wait, and the pixel read.
    """
    if annotated:
        return None
    image = capture_result.get("screenshot_image")
    desktop_state = capture_result.get("desktop_state")
    if image is None or desktop_state is None:
        return None
    if getattr(desktop_state, "screenshot_scale", None) != 1.0:
        return None
    return image, _image_origin(desktop_state)


def _recognize_snapshot_ocr(
    image,
    origin: tuple[int, int],
    source: str,
    language: str,
    include_boxes: bool,
) -> str:
    result = recognize(image, language)
    text = format_result(
        result,
        source=source,
        origin=origin,
        include_boxes=include_boxes,
    )
    return repair_surrogates(remove_private_use_chars(text))


def _read_snapshot_ocr(
    desktop,
    capture_result: dict[str, object],
    *,
    region: list[int] | None,
    display: list[int] | None,
    language: str,
    include_boxes: bool,
) -> str:
    """Run the capture and OCR synchronously, for callers outside the tool loop."""
    image, origin, source = _capture_snapshot_ocr_image(
        desktop, capture_result, region=region, display=display
    )
    return _recognize_snapshot_ocr(image, origin, source, language, include_boxes)


def register(mcp, *, get_desktop, get_analytics):
    global state_tool, screenshot_tool

    @mcp.tool(
        name="Snapshot",
        description='Screenshot plus the window list and interactive elements with labels and coordinates. Keywords: screenshot, screen capture, see screen, observe, inspect, UI elements. use_vision=True adds the image with annotation boxes (use_annotation=False leaves them out); use_ui_tree=False skips element extraction for speed; window (a handle, process ID, process name or title, for example window="vlc") captures only that window with its open menus, also when it is covered, leaves out elements that a click cannot reach, and cannot be combined with display, region or ocr; a minimized window stays minimized and may return no image; display counts from zero; region=[left, top, right, bottom] narrows the capture and takes precedence over display (an invalid or out-of-bounds region raises an error); with display or region, a browser window is read only when it is the topmost app window there (or with use_dom=True), and other browser windows are only listed; width_reference_line and height_reference_line overlay a grid for spatial reasoning; use_dom=True returns browser page text instead of browser UI; save_path (absolute path, or a directory for a timestamped name) also writes a PNG, turns on use_vision and never overwrites an existing file; max_tree_elements sets the UI-tree element limit for this capture only (capped at 2,000, or the configured WINDOWS_MCP_MAX_TREE_ELEMENTS when higher; the next Snapshot uses the configured limit again); ocr=True also runs Windows OCR on the captured area and includes the recognized text (needs the ocr extra and an OCR language pack; text is capped at 20,000 characters, and a smaller region shows the rest when it is cut), ocr_language picks a BCP-47 tag, and ocr_boxes=True adds per-line and per-word screen coordinates. Use Screenshot when the image alone is enough.',
        annotations=ToolAnnotations(
            title="Snapshot",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
        # A UI tree can pass 50,000 characters, where Claude Code saves a tool result
        # to a file instead of showing it. Element ids are only useful inline. 100,000
        # characters stays near Claude Code's default 25,000-token output cap.
        meta={"anthropic/maxResultSizeChars": 100_000},
    )
    @with_analytics(get_analytics(), "State-Tool", run_sync_in_thread=False)
    async def _state_tool(
        use_vision: bool | str = False,
        use_dom: bool | str = False,
        use_annotation: bool | str = True,
        use_ui_tree: bool | str = True,
        width_reference_line: int | None = None,
        height_reference_line: int | None = None,
        display: list[int] | str | None = None,
        region: list[int] | str | None = None,
        window: int | str | None = None,
        save_path: str | None = None,
        max_tree_elements: int | str | None = None,
        ocr: bool | str = False,
        ocr_language: str = "",
        ocr_boxes: bool | str = False,
        ctx: Context = None,
    ):
        tree_budget = _as_tree_budget(max_tree_elements)
        try:
            display_indices = _as_int_list(display, "display")
            region_selection = _as_region(region)
            ocr_enabled = _as_bool(ocr, "ocr")
            ocr_boxes_enabled = _as_bool(ocr_boxes, "ocr_boxes")
            if not ocr_enabled and (ocr_boxes_enabled or ocr_language):
                return ["Error: ocr_boxes and ocr_language require ocr=True."]
            if ocr_enabled and window not in (None, ""):
                # OCR reads the screen, where other windows can cover this one.
                return [
                    "Error: ocr=True cannot be combined with window. Bring the window to the front "
                    'with App mode="switch" and use region instead.'
                ]
            desktop = get_desktop()
            annotation_enabled = _as_bool(use_annotation, "use_annotation")
            grid_drawn = bool(width_reference_line and height_reference_line)
            capture_result = await run_uia_affine(
                capture_desktop_state,
                desktop,
                use_vision=_as_bool(use_vision, "use_vision") or bool(save_path),
                use_dom=_as_bool(use_dom, "use_dom"),
                use_annotation=annotation_enabled,
                use_ui_tree=_as_bool(use_ui_tree, "use_ui_tree"),
                width_reference_line=width_reference_line,
                height_reference_line=height_reference_line,
                display=display_indices,
                region=region_selection,
                tool_name="Snapshot tool",
                max_tree_elements=tree_budget,
                # PNG encoding runs in a worker thread below, in parallel
                # with OCR, instead of serially on the single UIA worker
                # where it also delays the next queued input tool.
                encode_screenshot=False,
                keep_screenshot_image=ocr_enabled,
                window=window,
            )
        except Exception as e:
            logger.warning(
                "Snapshot failed with display=%s region=%s use_vision=%s use_dom=%s",
                display,
                region,
                use_vision if "use_vision" in locals() else None,
                use_dom if "use_dom" in locals() else None,
                exc_info=True,
            )
            return [f"Error capturing desktop state: {str(e).rstrip('.')}. Please try again."]

        # Encode (and save) off the UIA worker, overlapping the OCR capture
        # and recognition below instead of adding to them serially.
        screenshot_image = capture_result.get("screenshot_image")

        def encode_and_save():
            data = capture_result.get("screenshot_bytes")
            if data is None and screenshot_image is not None:
                data = encode_screenshot_png(screenshot_image)
            saved = save_screenshot(data, save_path) if save_path else None
            return data, saved

        encode_task = asyncio.create_task(asyncio.to_thread(encode_and_save))
        saved_path = None
        ocr_text = None
        ocr_error: Exception | None = None
        try:
            if ocr_enabled:
                reusable = _reusable_ocr_image(
                    capture_result, annotated=annotation_enabled or grid_drawn
                )
                if reusable is not None:
                    image, origin = reusable
                    source = _ocr_source(
                        capture_result["desktop_state"],
                        region=region_selection,
                        display=display_indices,
                    )
                else:
                    image, origin, source = await run_uia_affine(
                        _capture_snapshot_ocr_image,
                        desktop,
                        capture_result,
                        region=region_selection,
                        display=display_indices,
                    )
                ocr_text = await asyncio.to_thread(
                    _recognize_snapshot_ocr,
                    image,
                    origin,
                    source,
                    ocr_language,
                    ocr_boxes_enabled,
                )
        except asyncio.CancelledError:
            encode_task.cancel()
            raise
        except Exception as e:  # noqa: BLE001 - reported below, after the save settles
            ocr_error = e
        finally:
            capture_result["screenshot_image"] = None
        try:
            capture_result["screenshot_bytes"], saved_path = await encode_task
        except (OSError, ValueError) as e:
            return [f"Error saving screenshot: {e}"]
        if ocr_error is not None:
            if not isinstance(ocr_error, OcrError):
                logger.warning("Snapshot OCR failed", exc_info=ocr_error)
            return [f"Error reading text with OCR: {ocr_error}"]

        response = await asyncio.to_thread(
            build_snapshot_response,
            capture_result,
            include_ui_details=True,
            saved_path=saved_path,
        )
        if ocr_text is not None:
            response[0] = f"{response[0]}\n\nOCR:\n{ocr_text}"
        return response

    @mcp.tool(
        name="Screenshot",
        description='Fast screenshot with cursor position and window summary, without UI tree extraction. Keywords: screenshot, screen capture, see screen, observe. window (a handle, process ID, process name or title, for example window="vlc") captures only that window with its open menus, also when it is covered, and cannot be combined with display or region; a minimized window stays minimized and may return no image. display counts from zero, region is [left, top, right, bottom] and takes precedence over display, and save_path works as in Snapshot. The returned image may be downscaled and starts at the captured area\'s top-left corner, so scale image coordinates before clicking.',
        annotations=ToolAnnotations(
            title="Screenshot",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    @with_analytics(get_analytics(), "Screenshot-Tool")
    def _screenshot_tool(
        use_annotation: bool | str = False,
        width_reference_line: int | None = None,
        height_reference_line: int | None = None,
        display: list[int] | str | None = None,
        region: list[int] | str | None = None,
        window: int | str | None = None,
        save_path: str | None = None,
        ctx: Context = None,
    ):
        try:
            capture_result = capture_desktop_state(
                get_desktop(),
                use_vision=True,
                use_dom=False,
                use_annotation=_as_bool(use_annotation, "use_annotation"),
                use_ui_tree=False,
                width_reference_line=width_reference_line,
                height_reference_line=height_reference_line,
                display=_as_int_list(display, "display"),
                region=_as_region(region),
                tool_name="Screenshot tool",
                window=window,
            )
        except Exception as e:
            logger.warning(
                "Screenshot failed with display=%s region=%s",
                display,
                region,
                exc_info=True,
            )
            return [f"Error capturing screenshot: {str(e).rstrip('.')}. Please try again."]

        saved_path = None
        if save_path:
            try:
                saved_path = save_screenshot(capture_result["screenshot_bytes"], save_path)
            except (OSError, ValueError) as e:
                return [f"Error saving screenshot: {e}"]

        return build_snapshot_response(
            capture_result,
            include_ui_details=False,
            saved_path=saved_path,
            ui_detail_note="UI Tree: Skipped for fast screenshot-only capture. Call Snapshot when you need interactive or scrollable elements.",
        )

    state_tool = _state_tool
    screenshot_tool = _screenshot_tool
