"""Process helper.

When Burnmeter runs windowless (system tray / pythonw — no console of its own),
any console child process it spawns (git, the build worker, taskkill, powershell)
would otherwise POP its own console window for the instant it runs. Across a
running session that shows up as cmd windows "flashing" every cache rebuild.
Passing CREATE_NO_WINDOW suppresses that window. On non-Windows it's 0 (no-op),
so call sites can pass `creationflags=NO_WINDOW` unconditionally.
"""
import sys

# CREATE_NO_WINDOW (0x08000000) on Windows; 0 elsewhere.
NO_WINDOW = 0x08000000 if sys.platform.startswith("win") else 0
# BELOW_NORMAL_PRIORITY_CLASS: a background refresh yields to whatever the user is doing.
LOW_PRIORITY = 0x00004000 if sys.platform.startswith("win") else 0


def pass_handles(handles) -> dict:
    """subprocess arguments that let a child use these open files (held_logs.handle_of):
    exactly these, under the same numbers, and nothing else this process has open."""
    handles = [int(h) for h in handles]
    if not handles:
        return {}
    if not sys.platform.startswith("win"):
        return {"pass_fds": tuple(handles)}
    import os
    import subprocess
    for h in handles:
        os.set_handle_inheritable(h, True)
    return {"startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})}
