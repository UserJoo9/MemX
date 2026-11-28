import os
import sys


def resource_path(relative_path):
    """Resolve bundled or local resource paths across dev, Nuitka onefile, and standalone builds."""
    candidate_bases = [
        os.path.dirname(os.path.abspath(__file__)),
        getattr(sys, "_MEIPASS", None),
        os.path.dirname(sys.executable),
    ]

    for base_path in candidate_bases:
        if not base_path:
            continue
        path = os.path.join(base_path, relative_path)
        if os.path.exists(path):
            return path

    import ctypes
    ctypes.windll.user32.MessageBoxW(0, f"File not found: {relative_path}", "Error", 0x10)
    sys.exit(1)


applicationName = "MemX"
CleanerFileName = resource_path("EmptyStandbyList.exe")
CleanupKeyword = "workingsets"
imgsPath = os.path.join(resource_path("imgs"), "")
discord_server = "https://beacons.ai/youssefalkhodary"
