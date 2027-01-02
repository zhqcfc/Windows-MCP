"""`windows-mcp install` must not leave a visible console window open at logon.

A scheduled task whose action executes a .cmd directly gets a visible console
(a Windows Terminal window on Windows 11) for the lifetime of the server. The task
action must go through ``conhost.exe --headless`` instead.
"""

import subprocess

import windows_mcp.__main__ as cli


def test_task_action_uses_headless_conhost(monkeypatch):
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    script = r"C:\Users\me\.windows-mcp\start-server.cmd"
    cli._register_task_powershell("Windows-MCP", script)

    ps = captured["args"][-1]
    assert "-Execute 'conhost.exe'" in ps
    assert f'--headless cmd.exe /c "{script}"' in ps
    assert f"-Execute '{script}'" not in ps, "a directly executed .cmd shows a console window"


def test_task_action_escapes_an_apostrophe_in_the_profile_folder(monkeypatch):
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    cli._register_task_powershell("Windows-MCP", r"C:\Users\O'Brien\.windows-mcp\start-server.cmd")

    expected = (
        r"""-Argument '--headless cmd.exe /c "C:\Users\O''Brien\.windows-mcp\start-server.cmd"';"""
    )
    assert expected in captured["args"][-1]


def test_headless_argument_quotes_paths_with_spaces():
    arg = cli._headless_task_argument(r"C:\Users\John Doe\.windows-mcp\start-server.cmd")
    assert arg == r'--headless cmd.exe /c "C:\Users\John Doe\.windows-mcp\start-server.cmd"'


def test_resolve_program_prefers_pythonw(monkeypatch, tmp_path):
    """pythonw.exe has no console subsystem, so no cmd window can appear at logon."""
    (tmp_path / "python.exe").touch()
    (tmp_path / "pythonw.exe").touch()
    monkeypatch.setattr(cli.sys, "executable", str(tmp_path / "python.exe"))
    assert cli._resolve_program() == [str(tmp_path / "pythonw.exe"), "-m", "windows_mcp"]


def test_resolve_program_without_pythonw(monkeypatch, tmp_path):
    (tmp_path / "python.exe").touch()
    monkeypatch.setattr(cli.sys, "executable", str(tmp_path / "python.exe"))
    assert cli._resolve_program() == [str(tmp_path / "python.exe"), "-m", "windows_mcp"]


def test_task_runs_hidden_detects_old_visible_task(monkeypatch):
    def fake_schtasks(*args):
        assert args[-1] == "/XML"
        return subprocess.CompletedProcess(args, 0, "<Exec><Command>cmd.exe</Command></Exec>", "")

    monkeypatch.setattr(cli, "_schtasks", fake_schtasks)
    assert cli._task_runs_hidden() is False


def test_task_runs_hidden_detects_headless_task(monkeypatch):
    xml = "<Exec><Command>conhost.exe</Command><Arguments>--headless cmd.exe /c x</Arguments></Exec>"
    monkeypatch.setattr(
        cli, "_schtasks", lambda *a: subprocess.CompletedProcess(a, 0, xml, "")
    )
    assert cli._task_runs_hidden() is True
