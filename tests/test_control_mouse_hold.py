"""Sustained mouse movement switches to user control; 30 s idle returns it."""

import ctypes
import threading
import time

import pytest
from fastmcp import Client, FastMCP

from windows_mcp.desktop import control
from windows_mcp.desktop.control import ControlBlocked
from windows_mcp.infrastructure.config import (
    ControlConfig,
    WindowsMCPConfig,
    load_config,
    write_config,
)
from windows_mcp.tools.control_notifications import ControlNotifier, ControlToolGate


def _owner(monkeypatch, clock, move=5.0, idle=30.0):
    monkeypatch.setattr(control.time, "monotonic", lambda: clock[0])
    owner = control.ControlCoordinator()
    owner.mouse_takeover_move_seconds = move
    owner.user_control_idle_seconds = idle
    owner._state = "ready"
    return owner


def _move(owner, clock, seconds=0.0):
    """Move the physical mouse continuously for *seconds* of fake time."""
    owner._last_physical_event = clock[0]
    owner._handle(("point", 10, 10, 0x200))
    end = clock[0] + seconds
    while clock[0] < end:
        clock[0] = min(end, clock[0] + 0.4)
        owner._last_physical_event = clock[0]
        owner._handle(("point", 11, 10, 0x200))


def test_defaults_are_five_and_thirty_seconds():
    owner = control.ControlCoordinator()
    assert owner.mouse_takeover_move_seconds == 5.0
    assert owner.user_control_idle_seconds == 30.0
    assert ControlConfig().mouse_takeover_move_seconds == 5.0
    assert ControlConfig().user_control_idle_seconds == 30.0
    cfg = load_config(None).control
    assert (cfg.mouse_takeover_move_seconds, cfg.user_control_idle_seconds) == (5.0, 30.0)


def test_brief_mouse_move_does_not_switch_to_user_control(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    _move(owner, clock, 4.8)
    assert owner.status()["state"] == "ready"
    clock[0] += 0.6  # Pause over the 0.5 s tolerance ends the run.
    owner.end_call(owner.begin_call("Click"))
    assert owner.status()["state"] == "ai"


def test_pause_over_tolerance_restarts_accumulation(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    _move(owner, clock, 4.0)
    clock[0] += 0.6
    _move(owner, clock, 4.0)
    assert owner.status()["state"] == "ready"
    _move(owner, clock, 1.2)
    assert owner.status()["state"] == "user"


def test_five_seconds_of_movement_switches_and_thirty_idle_returns(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    _move(owner, clock, 5.2)
    assert owner.status()["state"] == "user"
    assert owner.status()["wait_seconds"] == pytest.approx(30.0, abs=0.5)
    clock[0] += 29.0
    with pytest.raises(ControlBlocked, match="USER_CONTROL"):
        owner.begin_call("Click")
    # Activity at 29 s restarts the 30 s idle timer.
    owner._last_physical_event = clock[0]
    owner._handle(("key",))
    clock[0] += 29.0
    with pytest.raises(ControlBlocked, match="USER_CONTROL"):
        owner.begin_call("Click")
    clock[0] += 1.1  # Thirty seconds with no physical input: MCP retakes.
    owner.end_call(owner.begin_call("Click"))
    assert owner.status()["state"] == "ai"


def test_zero_settings_restore_immediate_behavior(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock, move=0, idle=0)
    _move(owner, clock, 0.4)
    owner.end_call(owner.begin_call("Click"))
    assert owner.status()["state"] == "ai"


def test_hotkey_takeover_still_retakes_without_hold(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    owner.end_call(owner.begin_call("Click"))
    owner._handle(("hotkey",))
    assert owner.status()["state"] == "user"
    owner.end_call(owner.begin_call("Click"))
    assert owner.status()["state"] == "ai"


def test_config_round_trip_and_validation(tmp_path):
    config = WindowsMCPConfig()
    config.control.mouse_takeover_move_seconds = 2.5
    config.control.user_control_idle_seconds = 45.0
    path = tmp_path / "config.toml"
    write_config(config, path)
    loaded = load_config(path).control
    assert loaded.mouse_takeover_move_seconds == 2.5
    assert loaded.user_control_idle_seconds == 45.0
    for key, value in [
        ("mouse_takeover_move_seconds", "61"),
        ("mouse_takeover_move_seconds", '"5"'),
        ("user_control_idle_seconds", "-1"),
        ("user_control_idle_seconds", "nan"),
    ]:
        path.write_text(f"[control]\n{key} = {value}\n", encoding="utf-8")
        with pytest.raises(ValueError, match=key):
            load_config(path)


def test_physical_key_during_ai_control_is_forwarded_and_takes_over(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    token = owner.begin_call("Type")
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *args: 7)
    data = control._KeyHookData()
    data.vkCode = 0x41
    assert owner._physical_key(0, 0x100, ctypes.addressof(data)) == 7
    assert owner._physical_key(0, 0x101, ctypes.addressof(data)) == 7
    while not owner._events.empty():
        owner._handle(owner._events.get_nowait())
    assert owner.status()["state"] == "user"
    with pytest.raises(ControlBlocked, match="CONTROL_PREEMPTED"):
        owner.checkpoint(token)
    owner.end_call(token)
    clock[0] += 29.0
    with pytest.raises(ControlBlocked, match="USER_CONTROL"):
        owner.begin_call("Click")
    clock[0] += 1.1
    owner.end_call(owner.begin_call("Click"))


def test_physical_click_during_ai_control_is_forwarded_and_takes_over(monkeypatch):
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


def test_movement_during_ai_control_yields_without_fighting(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    token = owner.begin_call("Move")
    _move(owner, clock, 0.4)
    # The synthetic sequence yields while the person is moving the mouse,
    # even before the five-second switch completes.
    with pytest.raises(ControlBlocked, match="CONTROL_PREEMPTED"):
        owner.checkpoint(token)
    owner.end_call(token)
    _move(owner, clock, 5.0)
    assert owner.status()["state"] == "user"


def test_injected_input_never_triggers_user_control(monkeypatch):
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


def _gate_owner(move=0.6, idle=30.0):
    owner = control.ControlCoordinator()
    owner.mouse_takeover_move_seconds = move
    owner.user_control_idle_seconds = idle
    owner._state = "ready"
    return owner


def _keep_moving(owner, stop, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not stop.is_set():
        owner._last_physical_event = control.time.monotonic()
        owner._handle(("point", 10, 10, 0x200))
        stop.wait(0.05)


@pytest.mark.asyncio
async def test_gate_waits_during_accumulation_then_fails_user_control():
    owner = _gate_owner()
    stop = threading.Event()
    mover = threading.Thread(target=_keep_moving, args=(owner, stop, 2.0), daemon=True)
    mover.start()
    time.sleep(0.1)  # Accumulation is under way when the call arrives.
    mcp = FastMCP("accumulating")
    mcp.add_middleware(ControlToolGate(owner, ControlNotifier(owner)))

    @mcp.tool(name="Click")
    def click():
        raise AssertionError("must not run while the user takes control")

    started = time.monotonic()
    try:
        async with Client(mcp) as client:
            with pytest.raises(Exception, match="USER_CONTROL"):
                await client.call_tool("Click")
    finally:
        stop.set()
        mover.join(timeout=2)
    # Waited for the move window to resolve, not the whole 30 s idle period.
    assert 0.4 <= time.monotonic() - started < 5.0
    assert owner.status()["state"] == "user"


@pytest.mark.asyncio
async def test_gate_proceeds_when_movement_stops_short():
    owner = _gate_owner(move=5.0)
    owner._last_physical_event = control.time.monotonic()
    owner._handle(("point", 10, 10, 0x200))
    effects = []
    mcp = FastMCP("brief-move")
    mcp.add_middleware(ControlToolGate(owner, ControlNotifier(owner)))

    @mcp.tool(name="Click")
    def click():
        effects.append("clicked")

    started = time.monotonic()
    async with Client(mcp) as client:
        await client.call_tool("Click")
    assert effects == ["clicked"]
    assert time.monotonic() - started >= 0.4  # Waited out the 0.5 s gap.
    assert owner.status()["state"] == "ai"


def test_no_task_no_control_releases_after_debounce(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    states = []
    owner.subscribe(lambda status: states.append(status["state"]))
    token = owner.begin_call("Click")
    assert owner.status()["state"] == "ai"
    owner.end_call(token)
    clock[0] += 0.5  # Inside the 0.8 s debounce: frame stays, no flicker.
    assert owner.status()["state"] == "ai"
    clock[0] += 0.4  # Past it: control released, overlay state off.
    assert owner.status()["state"] == "ready"
    assert not owner._suppress
    assert states[-1] == "ready"


def test_next_task_retakes_directly_outside_hold(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    owner.end_call(owner.begin_call("Click"))
    clock[0] += 5.0
    assert owner.status()["state"] == "ready"
    token = owner.begin_call("Type")  # Direct retake, no dialog.
    assert owner.status()["state"] == "ai"
    owner.end_call(token)


def test_no_task_physical_input_is_not_gated(monkeypatch):
    clock = [100.0]
    owner = _owner(monkeypatch, clock)
    owner.end_call(owner.begin_call("Click"))
    clock[0] += 5.0
    assert owner.status()["state"] == "ready"
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *args: 7)
    data = control._KeyHookData()
    data.vkCode = 0x41
    assert owner._physical_key(0, 0x100, ctypes.addressof(data)) == 7
    assert owner._physical_key(0, 0x101, ctypes.addressof(data)) == 7
    while not owner._events.empty():
        owner._handle(owner._events.get_nowait())
    # Typing with no task running switches to user control; the next task
    # must wait out the 30 s idle hold instead of grabbing the desktop.
    assert owner.status()["state"] == "user"
    clock[0] += 29.0
    with pytest.raises(ControlBlocked, match="USER_CONTROL"):
        owner.begin_call("Click")
    clock[0] += 1.1
    owner.end_call(owner.begin_call("Click"))
