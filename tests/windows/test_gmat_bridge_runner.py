#!/usr/bin/env python3
"""Regression tests for the Windows GMAT bridge command-line runner."""

from __future__ import annotations

import unittest
from cde2.gmat_bridge import __main__ as run_gmat_bridge


class GmatBridgeRunnerTests(unittest.TestCase):
    def test_invalid_source_digest_fails_before_runtime_initialization(self) -> None:
        with self.assertRaisesRegex(SystemExit, "--source-digest must be a 64-character"):
            run_gmat_bridge.main(
                [
                    "--source-revision",
                    "a" * 40,
                    "--source-digest",
                    "not-a-digest",
                ]
            )


if __name__ == "__main__":
    unittest.main()
