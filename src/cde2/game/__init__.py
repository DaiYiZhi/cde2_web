"""Earth–Moon encounter for the native Godot client."""

import os
from pathlib import Path
import shutil


def godot_binary():
    override = os.environ.get("CDE2_GODOT")
    candidates = [override] if override else [shutil.which("godot"), Path.home() / ".local/bin/godot"]
    return next((str(p) for p in candidates if p and Path(p).is_file() and os.access(p, os.X_OK)), None)
