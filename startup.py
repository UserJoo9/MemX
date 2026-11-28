import ctypes
import os
import subprocess
import sys
import tempfile
from xml.sax.saxutils import escape

import details

TASK_NAME = details.applicationName
LEGACY_STARTUP_EXE = os.path.join(
    os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"),
    f"{details.applicationName}.exe",
)


def _get_current_user():
    """Return DOMAIN\\User in SAM-compatible form for Windows Task Scheduler."""
    try:
        secur32 = ctypes.windll.secur32
        size = ctypes.c_ulong(0)
        secur32.GetUserNameExW(2, None, ctypes.byref(size))
        if size.value > 0:
            buf = ctypes.create_unicode_buffer(size.value)
            if secur32.GetUserNameExW(2, buf, ctypes.byref(size)):
                if buf.value:
                    return buf.value
    except Exception:
        pass

    domain = os.environ.get("USERDOMAIN", "")
    username = os.environ.get("USERNAME", "")
    if domain and username:
        return f"{domain}\\{username}"
    return username


def _get_launch_target():
    """Return (command, arguments, working_dir) for the current executable or script."""
    exe_name = os.path.basename(sys.executable).lower()
    is_frozen = (
        getattr(sys, "frozen", False)
        or ("__compiled__" in globals())
        or exe_name not in ("python.exe", "pythonw.exe")
    )
    if is_frozen:
        exe_path = os.path.abspath(sys.executable)
        return exe_path, "--minimized", os.path.dirname(exe_path)

    python_dir = os.path.dirname(os.path.abspath(sys.executable))
    pythonw = os.path.join(python_dir, "pythonw.exe")
    runner = pythonw if os.path.exists(pythonw) else os.path.abspath(sys.executable)
    script_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "main.py"))
    return runner, f'"{script_path}" --minimized', os.path.dirname(script_path)


def _build_task_xml(command, arguments, working_dir, user_id):
    """Build a Task Scheduler v1.2 XML configured for elevated logon startup."""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{escape(details.applicationName)} automated memory optimizer (elevated startup)</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{escape(user_id)}</UserId>
      <Delay>PT3S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user_id)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>false</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(working_dir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _run_schtasks(args):
    return subprocess.run(
        ["schtasks", *args],
        capture_output=True,
        text=True,
        timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def _cleanup_legacy_startup_file():
    """Remove any legacy Start Menu Startup executable copy that blocks UAC elevation."""
    try:
        if os.path.exists(LEGACY_STARTUP_EXE):
            os.remove(LEGACY_STARTUP_EXE)
    except OSError:
        pass


def check_startup_exists():
    """Return True if the MemX elevated startup scheduled task exists."""
    try:
        result = _run_schtasks(["/query", "/tn", TASK_NAME])
        return result.returncode == 0
    except Exception:
        return False


def add_to_startup():
    """Register an elevated logon scheduled task for MemX. Returns (ok, error_message)."""
    _cleanup_legacy_startup_file()
    command, arguments, working_dir = _get_launch_target()
    user_id = _get_current_user()
    xml_content = _build_task_xml(command, arguments, working_dir, user_id)

    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-16",
            suffix=".xml",
            delete=False,
        ) as tmp:
            tmp.write(xml_content)
            temp_path = tmp.name

        result = _run_schtasks(["/create", "/tn", TASK_NAME, "/xml", temp_path, "/f"])
        if result.returncode == 0:
            return True, ""
        err = (result.stderr or result.stdout or "Failed to register startup task.").strip()
        return False, err
    except Exception as exc:
        return False, str(exc)
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def remove_startup():
    """Remove the MemX elevated startup scheduled task. Returns (ok, error_message)."""
    _cleanup_legacy_startup_file()
    try:
        result = _run_schtasks(["/delete", "/tn", TASK_NAME, "/f"])
        if result.returncode == 0 or not check_startup_exists():
            return True, ""
        err = (result.stderr or result.stdout or "Failed to remove startup task.").strip()
        return False, err
    except Exception as exc:
        return False, str(exc)


def sync_startup_path():
    """Ensure an existing startup task points to the current MemX executable path."""
    if not check_startup_exists():
        return
    try:
        result = _run_schtasks(["/query", "/tn", TASK_NAME, "/xml"])
        if result.returncode != 0:
            return
        command, _, _ = _get_launch_target()
        if f"<Command>{escape(command)}</Command>" not in result.stdout:
            add_to_startup()
    except Exception:
        pass
