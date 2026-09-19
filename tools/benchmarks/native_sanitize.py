"""Managed WSL diagnostic: separate ASan/UBSan build, no runtime installation changes."""
from __future__ import annotations
import os
from pathlib import Path
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parents[2]
    build = root/"temp/build/linux/flight-core-sanitize"
    subprocess.run(["cmake", "-S", str(root/"src/native/jolt_consumer/flight_core"), "-B", str(build),
                    "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Debug", "-DCDE2_FLIGHT_SANITIZE=ON"], check=True)
    subprocess.run(["cmake", "--build", str(build)], check=True)
    cache = (build/"CMakeCache.txt").read_text()
    compiler = next(line.split("=",1)[1] for line in cache.splitlines() if line.startswith("CMAKE_CXX_COMPILER:FILEPATH="))
    asan = subprocess.check_output([compiler, "-print-file-name=libasan.so"], text=True).strip()
    if not Path(asan).is_file():
        raise RuntimeError("Compiler ASan runtime was not found")
    env = {**os.environ, "LD_PRELOAD": asan, "CDE2_FLIGHT_CORE": str(build/"libcde2_flight_core.so"),
           "CDE2_FLIGHT_BACKEND": "native", "PYTHONPATH": str(root/"src"),
           "ASAN_OPTIONS": "detect_leaks=0:halt_on_error=1", "UBSAN_OPTIONS": "halt_on_error=1:print_stacktrace=1"}
    # CPython/NumPy own process-lifetime allocations. Leak detection is covered
    # by explicit context lifecycle counters; this run checks access and UB.
    subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/native/test_flight_core.py",
                    "tests/native/test_dashboard_numeric.py"], cwd=root, env=env, check=True)


if __name__ == "__main__":
    main()
