"""Physical mouse activity holds the desktop for mouse_takeover_hold_seconds."""

import threading
import time

import pytest
from fastmcp import Client, FastMCP

from windows_mcp.desktop import control
from windows_mcp.desktop.control import ControlBlocked
from windows_mcp.infrastructure.config import ControlConfig, load_config, write_config
from windows_mcp.tools.control_notifications import ControlNotifier, ControlToolGate


def _owner(monkeypatch, clock, hold=5.0):
    monkeypatch.setattr(control.time, "monotonic", lambda: clock[0])
    owner = control.ControlCoordinator()
    owner.mouse_takeover_hold_seconds = hold
    owner._state = "ready"
    return owner


def _move_mouse(owner, clock):
    owner._last_physical_event = clock[0]
    owner._handle(("point", 10, 10, 0x200))


def test_default_hold_is_five_seconds():
    assert control.ControlCoordinator().mouse_takeover_hold_seconds == 5.0
    assert ControlConfig().mouse_takeover_hold_seconds == 5.0
    assert load_config(None).control.mouse_takeover_hold_seconds == 5.0


def test_mouse_move_holds_desktop_for_five_seconds(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    _move_mouse(owner, clock)
    assert owner.status()["state"] == "user"
    assert owner.status()["wait_seconds"] == pytest.approx(5.0)
    clock[0] += 4.9
    with pytest.raises(ControlBlocked, match="USER_CONTROL"):
        owner.begin_call("Click")
    assert owner.status()["state"] == "user"
    clock[0] += 0.1  # Five seconds without mouse activity: direct retake.
    owner.end_call(owner.begin_call("Click"))
    assert owner.status()["state"] == "ai"


def test_continued_mouse_movement_extends_the_hold(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    _move_mouse(owner, clock)
    clock[0] += 4.0
    _move_mouse(owner, clock)  # Still using the mouse: hold restarts.
    clock[0] += 4.9
    with pytest.raises(ControlBlocked, match="USER_CONTROL"):
        owner.begin_call("Click")
    clock[0] += 0.1
    owner.end_call(owner.begin_call("Click"))
    assert owner.status()["state"] == "ai"


def test_hold_zero_restores_immediate_retake(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock, hold=0)
    _move_mouse(owner, clock)
    assert owner.status()["state"] == "user"
    owner.end_call(owner.begin_call("Click"))
    assert owner.status()["state"] == "ai"


def test_hotkey_takeover_still_retakes_without_mouse_hold(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    owner.end_call(owner.begin_call("Click"))
    owner._handle(("hotkey",))
    assert owner.status()["state"] == "user"
    owner.end_call(owner.begin_call("Click"))
    assert owner.status()["state"] == "ai"


def test_hold_config_round_trip_and_validation(tmp_path):
    from windows_mcp.infrastructure.config import WindowsMCPConfig

    config = WindowsMCPConfig()
    config.control.mouse_takeover_hold_seconds = 2.5
    path = tmp_path / "config.toml"
    write_config(config, path)
    assert load_config(path).control.mouse_takeover_hold_seconds == 2.5
    for value in ("true", '"5"', "-1", "61", "nan", "inf"):
        path.write_text(
            f"[control]\nmouse_takeover_hold_seconds = {value}\n", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="mouse_takeover_hold_seconds"):
            load_config(path)


def _gate_owner(hold):
    owner = control.ControlCoordinator()
    owner.mouse_takeover_hold_seconds = hold
    owner._state = "ready"
    owner._last_physical_event = control.time.monotonic()
    owner._handle(("point", 10, 10, 0x200))
    assert owner.status()["state"] == "user"
    return owner


@pytest.mark.asyncio
async def test_gate_waits_out_the_hold_then_takes_over():
    owner = _gate_owner(0.3)
    effects = []
    mcp = FastMCP("hold")
    mcp.add_middleware(ControlToolGate(owner, ControlNotifier(owner)))

    @mcp.tool(name="Click")
    def click():
        effects.append("clicked")

    started = time.monotonic()
    async with Client(mcp) as client:
        await client.call_tool("Click")
    assert effects == ["clicked"]
    assert time.monotonic() - started >= 0.25
    assert owner.status()["state"] == "ai"


@pytest.mark.asyncio
async def test_gate_hold_wait_is_bounded_while_mouse_keeps_moving():
    owner = _gate_owner(0.2)
    stop = threading.Event()

    def keep_moving():
        while not stop.is_set():
            owner._last_input_activity = control.time.monotonic()
            stop.wait(0.05)

    mover = threading.Thread(target=keep_moving, daemon=True)
    mover.start()
    mcp = FastMCP("hold-cap")
    mcp.add_middleware(ControlToolGate(owner, ControlNotifier(owner)))

    @mcp.tool(name="Click")
    def click():
        raise AssertionError("must not run while the user holds the desktop")

    started = time.monotonic()
    try:
        async with Client(mcp) as client:
            with pytest.raises(Exception, match="USER_CONTROL"):
                await client.call_tool("Click")
    finally:
        stop.set()
        mover.join(timeout=2)
    assert time.monotonic() - started < 5.0
    assert owner.status()["state"] == "user"


def test_physical_key_during_ai_control_is_forwarded_and_takes_over(monkeypatch):
    import ctypes

    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    token = owner.begin_call("Type")
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *args: 7)
    data = control._KeyHookData()
    data.vkCode = 0x41
    # Not swallowed: the key reaches the app (hook chain continues).
    assert owner._physical_key(0, 0x100, ctypes.addressof(data)) == 7
    owner._handle(owner._events.get_nowait())
    assert owner.status()["state"] == "user"
    with pytest.raises(ControlBlocked, match="CONTROL_PREEMPTED"):
        owner.checkpoint(token)
    owner.end_call(token)
    # Typing holds the desktop for five seconds after the last key.
    clock[0] += 4.9
    with pytest.raises(ControlBlocked, match="USER_CONTROL"):
        owner.begin_call("Click")
    clock[0] += 0.1
    owner._pressed.clear()
    owner.end_call(owner.begin_call("Click"))


def test_physical_click_during_ai_control_is_forwarded_and_takes_over(monkeypatch):
    import ctypes

    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    token = owner.begin_call("Click")
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *args: 7)
    data = control._MouseHookData()
    data.pt.x, data.pt.y = 50, 50
    assert owner._physical_mouse(0, 0x201, ctypes.addressof(data)) == 7
    owner._handle(owner._events.get_nowait())
    assert owner.status()["state"] == "user"
    with pytest.raises(ControlBlocked, match="CONTROL_PREEMPTED"):
        owner.checkpoint(token)
    owner.end_call(token)


def test_injected_input_never_triggers_the_hold(monkeypatch):
    import ctypes

    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    token = owner.begin_call("Type")
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *args: 7)
    key = control._KeyHookData()
    key.vkCode, key.flags = 0x41, 0x10  # LLKHF_INJECTED: AI SendInput.
    assert owner._physical_key(0, 0x100, ctypes.addressof(key)) == 7
    mouse = control._MouseHookData()
    mouse.flags = 1  # LLMHF_INJECTED.
    assert owner._physical_mouse(0, 0x201, ctypes.addressof(mouse)) == 7
    assert owner._events.empty()
    assert owner._last_input_activity == 0.0
    assert owner.status()["state"] == "ai"
    owner.checkpoint(token)
    owner.end_call(token)
