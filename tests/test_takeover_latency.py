"""Takeover actions must not pay fixed half-second sleeps.

The uia helpers default to OPERATION_WAIT_TIME (0.5 s) after every action.
Desktop.click/type/scroll/multi_select/drag used to inherit that (plus their
own 0.5 s sleeps), so each tool call slept ~0.5-1.0 s on the single UIA
worker and delayed whatever was queued behind it. These tests pin the short
settle actually passed to the helpers.
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import control_overlay, screenshot, service
from windows_mcp.desktop.control_ledger import InputLedger
from windows_mcp.desktop.service import Desktop
from windows_mcp.tools import snapshot as snapshot_module


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Mock:
    owner = Mock()
    owner.input_ledger = InputLedger()
    owner.physical_key_down.return_value = False
    owner.physical_mouse_down.return_value = False
    monkeypatch.setattr(service, "get_controller", lambda: owner)
    monkeypatch.setattr(Desktop, "_validate_screen_point", staticmethod(lambda x, y: None))
    monkeypatch.setattr(Desktop, "_refuse_if_blocked", lambda self, x, y, action="typed": None)
    monkeypatch.setattr(Desktop, "_modal_dialog_warning", staticmethod(lambda x, y: ""))
    monkeypatch.setattr(service.control_overlay, "ripple", lambda x, y: None)
    return owner


def _record(monkeypatch: pytest.MonkeyPatch, *names: str) -> list[tuple[str, tuple, dict]]:
    calls: list[tuple[str, tuple, dict]] = []
    for name in names:

        def record(*args: object, _name: str = name, **kwargs: object) -> None:
            calls.append((_name, args, kwargs))

        monkeypatch.setattr(service.uia, name, record)
    return calls


@pytest.mark.parametrize(
    ("button", "helper"),
    [("left", "Click"), ("right", "RightClick"), ("middle", "MiddleClick")],
)
def test_click_uses_short_settle_not_operation_wait(
    monkeypatch: pytest.MonkeyPatch, owner: Mock, button: str, helper: str
) -> None:
    calls = _record(monkeypatch, "Click", "RightClick", "MiddleClick")

    Desktop.__new__(Desktop).click((10, 20), button=button)

    assert calls == [(helper, (10, 20), {"waitTime": service._ACTION_SETTLE_SECONDS})]
    assert service._ACTION_SETTLE_SECONDS <= 0.05


def test_double_click_gap_is_capped(monkeypatch: pytest.MonkeyPatch, owner: Mock) -> None:
    calls = _record(monkeypatch, "Click")
    monkeypatch.setattr(service.uia, "GetDoubleClickTime", lambda: 500)

    Desktop.__new__(Desktop).click((10, 20), clicks=2)

    waits = [kwargs["waitTime"] for _, _, kwargs in calls]
    assert waits == [0.08, service._ACTION_SETTLE_SECONDS]


def test_multi_select_has_no_half_second_per_point(
    monkeypatch: pytest.MonkeyPatch, owner: Mock
) -> None:
    calls = _record(monkeypatch, "Click")
    sleeps: list[float] = []
    monkeypatch.setattr(service, "sleep", sleeps.append)

    Desktop.__new__(Desktop).multi_select(
        press_ctrl=False, locs=[(1, 2), (3, 4), (5, 6)]
    )

    assert [kwargs["waitTime"] for _, _, kwargs in calls] == [
        service._ACTION_SETTLE_SECONDS
    ] * 3
    # One short gap between points, none after the last.
    assert sleeps == [service._ACTION_SETTLE_SECONDS] * 2


def test_drag_does_not_sleep_before_pressing(
    monkeypatch: pytest.MonkeyPatch, owner: Mock
) -> None:
    _record(monkeypatch, "PressMouse", "ReleaseMouse", "SetCursorPos")
    sleeps: list[float] = []
    monkeypatch.setattr(service, "sleep", sleeps.append)

    Desktop.__new__(Desktop).drag([200, 200], from_loc=[0, 0])

    assert sleeps and max(sleeps) <= 0.01
    assert sum(sleeps) < 0.1


def test_move_is_quick(monkeypatch: pytest.MonkeyPatch, owner: Mock) -> None:
    _record(monkeypatch, "SetCursorPos")
    monkeypatch.setattr(service.uia, "GetCursorPos", lambda: (0, 0))
    sleeps: list[float] = []
    monkeypatch.setattr(service, "sleep", sleeps.append)

    Desktop.__new__(Desktop).move((1920, 1080))

    assert sum(sleeps) < 0.05


def test_overlay_follows_cursor_at_frame_cadence() -> None:
    assert control_overlay._REFRESH_SECONDS <= 0.02
    assert control_overlay._OPACITY_SECONDS >= control_overlay._REFRESH_SECONDS


def test_dxcam_new_frame_wait_is_bounded() -> None:
    assert screenshot._NEW_FRAME_WAIT_SECONDS <= 0.06


def test_reusable_ocr_image_needs_clean_full_resolution() -> None:
    image = object()
    state = SimpleNamespace(
        screenshot_scale=1.0,
        screenshot_region=None,
        available_displays=[],
    )
    capture = {"screenshot_image": image, "desktop_state": state}

    assert snapshot_module._reusable_ocr_image(capture, annotated=False) == (
        image,
        (0, 0),
    )
    assert snapshot_module._reusable_ocr_image(capture, annotated=True) is None
    state.screenshot_scale = 0.5
    assert snapshot_module._reusable_ocr_image(capture, annotated=False) is None
    assert snapshot_module._reusable_ocr_image({}, annotated=False) is None
