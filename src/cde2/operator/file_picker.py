"""Serialized native file dialogs; Tk is only a short-lived dialog bridge."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Mapping


class NativeFilePicker:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._lock = asyncio.Lock()

    async def pick(self, request: Mapping[str, Any]) -> dict[str, Any]:
        kind = request.get("kind")
        if kind not in ("open", "openMultiple", "save", "directory"):
            raise ValueError("kind must be open, openMultiple, save, or directory")
        async with self._lock:
            paths = await asyncio.to_thread(self._pick_sync, kind, request)
        return {"cancelled": not paths, "paths": paths}

    def _pick_sync(self, kind: str, request: Mapping[str, Any]) -> list[str]:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except tk.TclError:
            pass
        try:
            initial = request.get("initialPath")
            initial_path = Path(str(initial)).expanduser() if initial else self.root
            if not initial_path.is_absolute():
                initial_path = self.root / initial_path
            initial_dir = initial_path if initial_path.is_dir() else initial_path.parent
            options: dict[str, Any] = {
                "parent": root,
                "initialdir": str(initial_dir),
            }
            title = request.get("title")
            if isinstance(title, str) and title:
                options["title"] = title
            filters = request.get("filters")
            if isinstance(filters, list):
                filetypes: list[tuple[str, str]] = []
                for item in filters:
                    if not isinstance(item, Mapping):
                        continue
                    name = item.get("name")
                    patterns = item.get("patterns")
                    if isinstance(name, str) and isinstance(patterns, list):
                        clean = [pattern for pattern in patterns if isinstance(pattern, str) and pattern]
                        if clean:
                            filetypes.append((name, " ".join(clean)))
                if filetypes:
                    options["filetypes"] = filetypes
            extension = request.get("defaultExtension")
            if isinstance(extension, str) and extension:
                options["defaultextension"] = extension

            if kind == "open":
                selected: Any = filedialog.askopenfilename(**options)
                paths = [selected] if selected else []
            elif kind == "openMultiple":
                selected = filedialog.askopenfilenames(**options)
                paths = list(selected) if selected else []
            elif kind == "save":
                selected = filedialog.asksaveasfilename(**options)
                paths = [selected] if selected else []
            else:
                options.pop("filetypes", None)
                options.pop("defaultextension", None)
                selected = filedialog.askdirectory(**options)
                paths = [selected] if selected else []
            return [str(Path(path).resolve(strict=False)) for path in paths]
        finally:
            root.destroy()
