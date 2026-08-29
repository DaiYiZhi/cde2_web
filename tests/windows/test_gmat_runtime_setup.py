#!/usr/bin/env python3
"""Pure-Python checks for movable Windows GMAT worker runtime setup."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cde2.gmat_bridge.future import GMATFutureError, prepare_gmat_runtime


class GmatRuntimeSetupTests(unittest.TestCase):
    def make_runtime(self, root: Path) -> Path:
        gmat = root / "third_party/gmat/R2026a"
        bin_dir = gmat / "bin"
        pyd_dir = bin_dir / "gmatpy/_py311"
        api_dir = gmat / "api"
        pyd_dir.mkdir(parents=True)
        api_dir.mkdir(parents=True)
        for relative in (
            "GMAT.exe",
            "GmatConsole.exe",
            "gmat_startup_file.txt",
            "libGmatBase.dll",
            "libGmatUtil.dll",
        ):
            (bin_dir / relative).write_bytes(b"fixture")
        (pyd_dir / "_gmat_py.pyd").write_bytes(b"fixture")
        (bin_dir / "api_startup_file.txt").write_text(
            "ROOT_PATH = C:\\Users\\legacy\\old-checkout\\third_party\\gmat\\R2026a\\\n",
            encoding="utf-8",
        )
        (api_dir / "BuildApiStartupFile.py").write_text(
            "from pathlib import Path\n"
            "root = Path(__file__).resolve().parents[1]\n"
            "(root / 'bin/api_startup_file.txt').write_text(\n"
            "    'ROOT_PATH = ' + str(root) + '/\\n', encoding='utf-8'\n"
            ")\n",
            encoding="utf-8",
        )
        return gmat

    def test_stale_absolute_startup_file_is_regenerated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            gmat = self.make_runtime(Path(temporary))
            startup = prepare_gmat_runtime(gmat)
            text = startup.read_text(encoding="utf-8")
            self.assertIn(str(gmat.resolve()).replace("\\", "/"), text.replace("\\", "/"))
            self.assertNotIn("old-checkout", text)

    def test_python_311_binding_is_required(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            gmat = self.make_runtime(Path(temporary))
            (gmat / "bin/gmatpy/_py311/_gmat_py.pyd").unlink()
            with self.assertRaisesRegex(GMATFutureError, "_py311"):
                prepare_gmat_runtime(gmat)


if __name__ == "__main__":
    unittest.main()
