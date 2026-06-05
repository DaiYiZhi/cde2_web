"""Tkinter GUI launcher for the CDE2 web dashboard and REBOUND streamer."""

from __future__ import annotations

import os
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox
import tkinter as tk
from tkinter import ttk

from runtime_timing import send_control_command


ROOT = Path(__file__).resolve().parent
PYTHON = Path(sys.executable).resolve()
DEFAULT_INPUT = ROOT / "temp" / "inputs" / "many_body_100.bin"
DEFAULT_STREAM_OUTPUT = ROOT / "temp" / "streams" / "rebound_jolt.jsonl"
DEFAULT_BSP = ROOT / "data" / "ephemeris" / "de440.bsp"
DEFAULT_TLS = ROOT / "data" / "ephemeris" / "naif0012.tls"
DEFAULT_BODY_CONFIG = ROOT / "data" / "ephemeris" / "body_constants.json"
DEFAULT_EPHEMERIS_JSON = ROOT / "temp" / "inputs" / "solar_system_de440.json"
DEFAULT_EPHEMERIS_REBOUND = ROOT / "temp" / "inputs" / "solar_system_de440.bin"
DEFAULT_EPHEMERIS_RAILS = ROOT / "temp" / "rails" / "solar_system_de440.trk"
DEFAULT_JOLT_RELEASE_EXE = ROOT / "temp" / "build" / "jolt-consumer" / "Release" / "JoltConsumer.exe"
DEFAULT_JOLT_DEBUG_EXE = ROOT / "temp" / "build" / "jolt-consumer" / "Debug" / "JoltConsumer.exe"
DEFAULT_JOLT_EXE = DEFAULT_JOLT_RELEASE_EXE if DEFAULT_JOLT_RELEASE_EXE.exists() else DEFAULT_JOLT_DEBUG_EXE
DEFAULT_GMAT_VERSION = "R2026a"
DEFAULT_GMAT_DIR = ROOT / "third_party" / "gmat" / DEFAULT_GMAT_VERSION
DEFAULT_GMAT_EXE = DEFAULT_GMAT_DIR / "bin" / "GMAT.exe"
DASHBOARD_CLIENT_VERSION = "vue-three-1"
DEFAULT_GMAT_CONSOLE = DEFAULT_GMAT_DIR / "bin" / "GmatConsole.exe"
DEFAULT_GMAT_BATCH_OUTPUT = ROOT / "temp" / "gmat-batch"
DEFAULT_GMAT_BATCH_WORKERS = max(1, min(4, (os.cpu_count() or 2) - 1))
DEFAULT_FUTURE_WORKERS = max(1, min(4, os.cpu_count() or 2))
DEFAULT_DASH_WEB_PORT = 8788
DEFAULT_STREAM_CONTROL_PORT = 7778
DEFAULT_JOLT_CONTROL_PORT = 7779
POWERSHELL = "powershell.exe" if os.name == "nt" else "pwsh"
LAUNCHER_MIN_CONTENT_WIDTH = 1080
KERNEL_BSP_FILES = {
    "de440": "de440.bsp",
    "de440s": "de440s.bsp",
    "mars_moons": "mar099s.bsp",
    "jupiter_moons": "jup365.bsp",
    "saturn_moons": "sat441.bsp",
    "pluto_moons": "plu060.bsp",
    "asteroids_300": "codes_300ast_20100725.bsp",
}
DEFAULT_EPHEMERIS_KERNEL_KEYS = (
    "de440",
    "naif0012",
    "mars_moons",
    "jupiter_moons",
    "saturn_moons",
    "asteroids_300",
    "pluto_moons",
)
DEFAULT_EPHEMERIS_BSP_KEYS = (
    "mars_moons",
    "jupiter_moons",
    "saturn_moons",
    "asteroids_300",
    "pluto_moons",
    "de440",
)
DEFAULT_EPHEMERIS_BSPS = ";".join(
    str(DEFAULT_BSP.parent / KERNEL_BSP_FILES[key]) for key in DEFAULT_EPHEMERIS_BSP_KEYS
)
DEFAULT_EPHEMERIS_KERNEL_KEY_TEXT = " ".join(DEFAULT_EPHEMERIS_KERNEL_KEYS)


def tcp_port_available(port: int, host: str = "0.0.0.0") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def next_available_tcp_port(preferred: int, host: str = "0.0.0.0", attempts: int = 100) -> int | None:
    for port in range(preferred, preferred + attempts):
        if 0 < port < 65536 and tcp_port_available(port, host):
            return port
    return None


class ManagedProcess:
    """Small process wrapper that streams child output into a queue."""

    def __init__(self, name: str, log_queue: queue.Queue[str]) -> None:
        self.name = name
        self.log_queue = log_queue
        self.proc: subprocess.Popen[str] | None = None

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, command: list[str], cwd: Path = ROOT, visible: bool = False) -> None:
        if self.is_running():
            raise RuntimeError(f"{self.name} is already running")

        startupinfo = None
        creationflags = 0
        if os.name == "nt" and not visible:
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP

        self.log(f"$ {format_command(command)}")
        self.proc = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            startupinfo=startupinfo,
            creationflags=creationflags,
        )
        threading.Thread(target=self._read_output, daemon=True).start()
        self.log(f"{self.name} started, pid={self.proc.pid}")

    def stop(self) -> None:
        if not self.is_running():
            return
        assert self.proc is not None
        self.log(f"Stopping {self.name}...")
        self.proc.terminate()
        threading.Thread(target=self._wait_or_kill, daemon=True).start()

    def _wait_or_kill(self) -> None:
        assert self.proc is not None
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.log(f"{self.name} did not exit; killing it")
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.log(f"{self.name} exited with code {self.proc.returncode}")

    def _read_output(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            self.log(line.rstrip())
        code = proc.wait()
        self.log(f"{self.name} exited with code {code}")

    def log(self, message: str) -> None:
        self.log_queue.put(f"[{self.name}] {message}")


class Launcher(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("CDE2 Web Launcher")
        self.geometry("980x720")
        self.minsize(620, 420)

        self.log_queue: queue.Queue[str] = queue.Queue()
        self.dashboard = ManagedProcess("dashboard", self.log_queue)
        self.streamer = ManagedProcess("streamer", self.log_queue)
        self.jolt = ManagedProcess("jolt", self.log_queue)
        self.ephemeris = ManagedProcess("ephemeris", self.log_queue)
        self.gmat = ManagedProcess("gmat", self.log_queue)
        self._syncing_timing = False
        self._last_positive_time_scale = 1.0
        self.log_visible = tk.BooleanVar(value=False)

        self.vars: dict[str, tk.Variable] = {}
        self._build_vars()
        self._build_ui()
        self._wire_var_traces()
        self.after(120, self._pump_logs)
        self.after(600, self._refresh_status)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_vars(self) -> None:
        runtime_time_scale = tk.StringVar(value="1.0")
        self.vars = {
            "runtime_time_scale": runtime_time_scale,
            "runtime_paused": tk.BooleanVar(value=False),
            "dash_source": tk.StringVar(value="listen"),
            "dash_listen_host": tk.StringVar(value="127.0.0.1"),
            "dash_listen_port": tk.StringVar(value="7777"),
            "dash_control_targets": tk.StringVar(
                value=f"127.0.0.1:{DEFAULT_STREAM_CONTROL_PORT};127.0.0.1:{DEFAULT_JOLT_CONTROL_PORT}"
            ),
            "dash_connect": tk.StringVar(value="127.0.0.1:7777"),
            "dash_replay": tk.StringVar(value=str(ROOT / "test_data.jsonl")),
            "dash_web_port": tk.StringVar(value=str(DEFAULT_DASH_WEB_PORT)),
            "dash_speed": tk.StringVar(value="1"),
            "dash_g": tk.StringVar(value="1.0"),
            "stream_source": tk.StringVar(value="rebound"),
            "stream_input": tk.StringVar(value=str(DEFAULT_INPUT)),
            "stream_rails_input": tk.StringVar(value=str(DEFAULT_EPHEMERIS_RAILS)),
            "stream_snapshot": tk.StringVar(value="-1"),
            "stream_integrator": tk.StringVar(value=""),
            "stream_dt": tk.StringVar(value=""),
            "stream_epoch_utcgregorian": tk.StringVar(value=""),
            "stream_t_end": tk.StringVar(value="3600"),
            "stream_dt_out": tk.StringVar(value="0.1"),
            "stream_future_horizon": tk.StringVar(value="3600"),
            "stream_future_samples": tk.StringVar(value="720"),
            "stream_future_every": tk.StringVar(value="60"),
            "stream_future_max_points": tk.StringVar(value="24000"),
            "stream_future_workers": tk.StringVar(value=str(DEFAULT_FUTURE_WORKERS)),
            "stream_future_backend": tk.StringVar(value="native"),
            "stream_future_gmat_central_body": tk.StringVar(value="Earth"),
            "stream_future_gmat_central_index": tk.StringVar(value="-1"),
            "stream_future_gmat_units": tk.StringVar(value="auto"),
            "stream_future_gmat_groups": tk.StringVar(value="ship,probe,debris"),
            "stream_dynamic_backend": tk.StringVar(value="rebound"),
            "stream_position_scale": tk.StringVar(value="1.0"),
            "stream_radius_scale": tk.StringVar(value="1.0"),
            "stream_default_radius": tk.StringVar(value="0.02"),
            "stream_object_layer": tk.StringVar(value="MOVING"),
            "stream_include_static": tk.BooleanVar(value=True),
            "stream_realtime": tk.BooleanVar(value=True),
            "stream_time_scale": runtime_time_scale,
            "stream_mode": tk.StringVar(value="tcp"),
            "stream_output": tk.StringVar(value=str(DEFAULT_STREAM_OUTPUT)),
            "stream_host": tk.StringVar(value="127.0.0.1"),
            "stream_port": tk.StringVar(value="7777"),
            "stream_control_host": tk.StringVar(value="127.0.0.1"),
            "stream_control_port": tk.StringVar(value=str(DEFAULT_STREAM_CONTROL_PORT)),
            "rail_preview_fps": tk.StringVar(value="30"),
            "jolt_exe": tk.StringVar(value=str(DEFAULT_JOLT_EXE)),
            "jolt_build_config": tk.StringVar(value="Release"),
            "jolt_mode": tk.StringVar(value="rails"),
            "jolt_rails_input": tk.StringVar(value=str(DEFAULT_EPHEMERIS_RAILS)),
            "jolt_stream_port": tk.StringVar(value="7777"),
            "jolt_stream_time_scale": tk.StringVar(value="1.0"),
            "jolt_control_port": tk.StringVar(value=str(DEFAULT_JOLT_CONTROL_PORT)),
            "jolt_duration": tk.StringVar(value="3600"),
            "jolt_physics_dt": tk.StringVar(value="0.0166667"),
            "jolt_time_scale": runtime_time_scale,
            "jolt_position_scale": tk.StringVar(value="1e-11"),
            "jolt_radius_scale": tk.StringVar(value="1e-11"),
            "jolt_origin_body": tk.StringVar(value="earth"),
            "jolt_threads": tk.StringVar(value=""),
            "jolt_collision_steps": tk.StringVar(value="1"),
            "jolt_realtime": tk.BooleanVar(value=True),
            "eph_bsp": tk.StringVar(value=DEFAULT_EPHEMERIS_BSPS),
            "eph_download_kernels": tk.StringVar(value=DEFAULT_EPHEMERIS_KERNEL_KEY_TEXT),
            "eph_tls": tk.StringVar(value=str(DEFAULT_TLS)),
            "eph_body_config": tk.StringVar(value=str(DEFAULT_BODY_CONFIG)),
            "eph_epoch": tk.StringVar(value="2026-05-21 00:00:00 UTC"),
            "eph_frame": tk.StringVar(value="ECLIPJ2000"),
            "eph_bodies": tk.StringVar(value=""),
            "eph_snapshot_json": tk.StringVar(value=str(DEFAULT_EPHEMERIS_JSON)),
            "eph_rebound_output": tk.StringVar(value=str(DEFAULT_EPHEMERIS_REBOUND)),
            "eph_write_rebound": tk.BooleanVar(value=True),
            "eph_rails_output": tk.StringVar(value=str(DEFAULT_EPHEMERIS_RAILS)),
            "eph_write_rails": tk.BooleanVar(value=True),
            "eph_duration_days": tk.StringVar(value="365"),
            "eph_sample_dt_hours": tk.StringVar(value="1"),
            "eph_rails_units": tk.StringVar(value="cm"),
            "eph_move_to_com": tk.BooleanVar(value=False),
            "gmat_dir": tk.StringVar(value=str(DEFAULT_GMAT_DIR)),
            "gmat_exe": tk.StringVar(value=str(DEFAULT_GMAT_EXE)),
            "gmat_console": tk.StringVar(value=str(DEFAULT_GMAT_CONSOLE)),
            "gmat_script": tk.StringVar(value=""),
            "gmat_version": tk.StringVar(value=DEFAULT_GMAT_VERSION),
            "gmat_batch_scripts": tk.StringVar(value=""),
            "gmat_batch_list": tk.StringVar(value=""),
            "gmat_batch_workers": tk.StringVar(value=str(DEFAULT_GMAT_BATCH_WORKERS)),
            "gmat_batch_output": tk.StringVar(value=str(DEFAULT_GMAT_BATCH_OUTPUT)),
            "gmat_batch_timeout": tk.StringVar(value="0"),
        }

    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        self.scroll_canvas = tk.Canvas(self, highlightthickness=0)
        self.scroll_canvas.grid(row=0, column=0, sticky="nsew")
        self.scroll_y = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.scroll_canvas.yview)
        self.scroll_y.grid(row=0, column=1, sticky="ns")
        self.scroll_x = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=self.scroll_canvas.xview)
        self.scroll_x.grid(row=1, column=0, sticky="ew")
        self.scroll_canvas.configure(xscrollcommand=self.scroll_x.set, yscrollcommand=self.scroll_y.set)

        self.content = ttk.Frame(self.scroll_canvas)
        self.content_window = self.scroll_canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.content.bind("<Configure>", self._on_content_configure)
        self.scroll_canvas.bind("<Configure>", self._on_canvas_configure)
        self.bind_all("<MouseWheel>", self._on_launcher_mousewheel, add="+")
        self.bind_all("<Shift-MouseWheel>", self._on_launcher_shift_mousewheel, add="+")

        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(2, weight=1)

        toolbar = ttk.Frame(self.content, padding=(10, 8, 10, 4))
        toolbar.grid(row=0, column=0, sticky="ew")
        toolbar.columnconfigure(10, weight=1)
        ttk.Button(toolbar, text="启动实时组合", command=self.start_realtime_combo).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(toolbar, text="启动 Dashboard", command=self.start_dashboard).grid(row=0, column=1, padx=6)
        ttk.Button(toolbar, text="停止 Dashboard", command=self.stop_dashboard).grid(row=0, column=2, padx=6)
        ttk.Button(toolbar, text="启动 Streamer", command=self.start_streamer).grid(row=0, column=3, padx=6)
        ttk.Button(toolbar, text="停止 Streamer", command=self.stop_streamer).grid(row=0, column=4, padx=6)
        ttk.Button(toolbar, text="启动 Jolt", command=self.start_jolt).grid(row=0, column=5, padx=6)
        ttk.Button(toolbar, text="停止 Jolt", command=self.stop_jolt).grid(row=0, column=6, padx=6)
        ttk.Button(toolbar, text="打开网页", command=self.open_dashboard).grid(row=0, column=7, padx=6)
        ttk.Button(toolbar, text="停止全部", command=self.stop_all).grid(row=0, column=8, padx=6)
        self.log_toggle_button = ttk.Button(toolbar, text="Show Log", command=self.toggle_log)
        self.log_toggle_button.grid(row=0, column=9, padx=6)
        self.status_label = ttk.Label(toolbar, text="Dashboard: stopped | Streamer: stopped | Jolt: stopped")
        self.status_label.grid(row=0, column=10, sticky="e")

        timing = ttk.Frame(self.content, padding=(10, 0, 10, 6))
        timing.grid(row=1, column=0, sticky="ew")
        timing.columnconfigure(6, weight=1)
        labeled_entry(timing, 0, 0, "Runtime time-scale", self.vars["runtime_time_scale"], width=12)
        labeled_entry(timing, 0, 2, "Output FPS", self.vars["rail_preview_fps"], width=8)
        ttk.Checkbutton(timing, text="Paused", variable=self.vars["runtime_paused"]).grid(row=0, column=4, sticky="w", padx=(0, 8))
        ttk.Button(timing, text="Apply Runtime", command=self.apply_runtime_timing).grid(row=0, column=5, sticky="w", padx=(0, 12))
        ttk.Label(timing, text="sim seconds per wall-clock second").grid(row=0, column=6, sticky="w", padx=(0, 14))

        config_frame = ttk.Frame(self.content)
        config_frame.grid(row=2, column=0, sticky="nsew", padx=10, pady=(0, 10))
        config_frame.columnconfigure(0, weight=1)

        notebook = ttk.Notebook(config_frame)
        notebook.grid(row=0, column=0, sticky="nsew")
        config_frame.rowconfigure(0, weight=1)

        dash_tab = ttk.Frame(notebook, padding=10)
        stream_tab = ttk.Frame(notebook, padding=10)
        jolt_tab = ttk.Frame(notebook, padding=10)
        ephemeris_tab = ttk.Frame(notebook, padding=10)
        gmat_tab = ttk.Frame(notebook, padding=10)
        notebook.add(dash_tab, text="Dashboard")
        notebook.add(stream_tab, text="REBOUND Streamer")
        notebook.add(jolt_tab, text="JoltConsumer")
        notebook.add(ephemeris_tab, text="Ephemeris Import")
        notebook.add(gmat_tab, text="GMAT")
        self._build_dashboard_tab(dash_tab)
        self._build_streamer_tab(stream_tab)
        self._build_jolt_tab(jolt_tab)
        self._build_ephemeris_tab(ephemeris_tab)
        self._build_gmat_tab(gmat_tab)

        self.log_frame = ttk.Frame(self.content, padding=(10, 0, 10, 10))
        self.log_frame.grid(row=3, column=0, sticky="nsew")
        self.log_frame.columnconfigure(0, weight=1)
        self.log_frame.rowconfigure(1, weight=1)
        log_header = ttk.Frame(self.log_frame)
        log_header.grid(row=0, column=0, sticky="ew", padx=0, pady=(0, 4))
        log_header.columnconfigure(0, weight=1)
        ttk.Label(log_header, text="Log").grid(row=0, column=0, sticky="w")
        ttk.Button(log_header, text="Clear", command=self.clear_log).grid(row=0, column=1, sticky="e")
        ttk.Button(log_header, text="Hide", command=self.toggle_log).grid(row=0, column=2, sticky="e", padx=(6, 0))
        self.log_text = tk.Text(self.log_frame, height=10, wrap="word", font=("Cascadia Code", 10))
        self.log_text.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(self.log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_frame.grid_remove()

    def _on_content_configure(self, _event: tk.Event) -> None:
        self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all"))

    def _on_canvas_configure(self, event: tk.Event) -> None:
        width = max(int(event.width), self.content.winfo_reqwidth(), LAUNCHER_MIN_CONTENT_WIDTH)
        height = max(int(event.height), self.content.winfo_reqheight())
        self.scroll_canvas.itemconfigure(self.content_window, width=width, height=height)
        self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all"))

    def _on_launcher_mousewheel(self, event: tk.Event) -> None:
        if isinstance(event.widget, tk.Text):
            return
        units = -1 if event.delta > 0 else 1
        self.scroll_canvas.yview_scroll(units * 3, "units")

    def _on_launcher_shift_mousewheel(self, event: tk.Event) -> None:
        if isinstance(event.widget, tk.Text):
            return
        units = -1 if event.delta > 0 else 1
        self.scroll_canvas.xview_scroll(units * 3, "units")

    def _wire_var_traces(self) -> None:
        self.vars["runtime_time_scale"].trace_add("write", lambda *_: self._sync_dt_out_from_fps())
        self.vars["rail_preview_fps"].trace_add("write", lambda *_: self._sync_dt_out_from_fps())
        self.vars["stream_source"].trace_add("write", lambda *_: self._sync_dt_out_from_fps())
        self.vars["stream_dt_out"].trace_add("write", lambda *_: self._sync_fps_from_dt_out())
        self.vars["stream_future_horizon"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_future_samples"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_future_every"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_future_max_points"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_future_workers"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_future_backend"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_future_gmat_central_body"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_future_gmat_central_index"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_future_gmat_units"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_future_gmat_groups"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_dynamic_backend"].trace_add("write", lambda *_: self._safe_refresh_command_preview())
        self.vars["stream_epoch_utcgregorian"].trace_add("write", lambda *_: self._safe_refresh_command_preview())

    def _sync_dt_out_from_fps(self) -> None:
        if self._syncing_timing:
            self._safe_refresh_command_preview()
            return
        time_scale = self._float_var("runtime_time_scale", 0.0)
        fps = self._float_var("rail_preview_fps", 0.0)
        if time_scale <= 0.0 or fps <= 0.0:
            self._safe_refresh_command_preview()
            return
        self._syncing_timing = True
        try:
            self.vars["stream_dt_out"].set(format_number(max(1.0e-6, time_scale / fps)))
        finally:
            self._syncing_timing = False
        self._safe_refresh_command_preview()

    def _sync_fps_from_dt_out(self) -> None:
        if self._syncing_timing:
            self._safe_refresh_command_preview()
            return
        time_scale = self._float_var("runtime_time_scale", 0.0)
        dt_out = self._float_var("stream_dt_out", 0.0)
        if time_scale <= 0.0 or dt_out <= 0.0:
            self._safe_refresh_command_preview()
            return
        self._syncing_timing = True
        try:
            self.vars["rail_preview_fps"].set(format_number(time_scale / dt_out))
        finally:
            self._syncing_timing = False
        self._safe_refresh_command_preview()

    def _safe_refresh_command_preview(self) -> None:
        if hasattr(self, "dashboard_cmd"):
            self.refresh_command_preview()

    def _build_dashboard_tab(self, tab: ttk.Frame) -> None:
        tab.columnconfigure(1, weight=1)
        source_box = ttk.LabelFrame(tab, text="数据源", padding=10)
        source_box.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 10))
        source_box.columnconfigure(2, weight=1)
        ttk.Radiobutton(source_box, text="监听 TCP", variable=self.vars["dash_source"], value="listen").grid(row=0, column=0, sticky="w")
        labeled_entry(source_box, 0, 1, "Host", self.vars["dash_listen_host"], width=18)
        labeled_entry(source_box, 0, 3, "Port", self.vars["dash_listen_port"], width=10)
        ttk.Radiobutton(source_box, text="连接 TCP", variable=self.vars["dash_source"], value="connect").grid(row=1, column=0, sticky="w", pady=4)
        labeled_entry(source_box, 1, 1, "Endpoint", self.vars["dash_connect"], width=28)
        ttk.Radiobutton(source_box, text="回放 JSONL", variable=self.vars["dash_source"], value="replay").grid(row=2, column=0, sticky="w")
        labeled_entry(source_box, 2, 1, "File", self.vars["dash_replay"], width=50)
        ttk.Button(source_box, text="浏览", command=lambda: self.pick_file("dash_replay", [("JSONL", "*.jsonl"), ("All files", "*.*")])).grid(row=2, column=4, padx=6)

        options = ttk.LabelFrame(tab, text="Dashboard 参数", padding=10)
        options.grid(row=1, column=0, columnspan=3, sticky="ew")
        labeled_entry(options, 0, 0, "Web port", self.vars["dash_web_port"], width=12)
        labeled_entry(options, 0, 2, "Replay speed", self.vars["dash_speed"], width=12)
        labeled_entry(options, 0, 4, "Gravity G", self.vars["dash_g"], width=12)
        labeled_entry(options, 1, 0, "Control targets", self.vars["dash_control_targets"], width=48)

        preview = ttk.LabelFrame(tab, text="命令预览", padding=10)
        preview.grid(row=2, column=0, columnspan=3, sticky="nsew", pady=(10, 0))
        preview.columnconfigure(0, weight=1)
        self.dashboard_cmd = tk.Text(preview, height=4, wrap="word", font=("Cascadia Code", 9))
        self.dashboard_cmd.grid(row=0, column=0, sticky="ew")
        ttk.Button(preview, text="刷新预览", command=self.refresh_command_preview).grid(row=0, column=1, padx=(8, 0), sticky="n")

    def _build_streamer_tab(self, tab: ttk.Frame) -> None:
        for column in range(6):
            tab.columnconfigure(column, weight=1 if column in (1, 3, 5) else 0)

        input_box = ttk.LabelFrame(tab, text="输入与积分", padding=10)
        input_box.grid(row=0, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        input_box.columnconfigure(1, weight=1)
        ttk.Radiobutton(input_box, text="REBOUND input", variable=self.vars["stream_source"], value="rebound").grid(row=0, column=0, sticky="w")
        ttk.Entry(input_box, textvariable=self.vars["stream_input"], width=64).grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=4)
        ttk.Button(input_box, text="浏览", command=lambda: self.pick_file("stream_input", [("REBOUND input", "*.bin"), ("All files", "*.*")])).grid(row=0, column=2, padx=6)
        ttk.Radiobutton(input_box, text="Rail cache", variable=self.vars["stream_source"], value="rails").grid(row=1, column=0, sticky="w")
        ttk.Entry(input_box, textvariable=self.vars["stream_rails_input"], width=64).grid(row=1, column=1, sticky="ew", padx=(0, 12), pady=4)
        ttk.Button(input_box, text="Browse", command=lambda: self.pick_file("stream_rails_input", [("CDE2 rails", "*.trk"), ("All files", "*.*")])).grid(row=1, column=2, padx=6)
        labeled_entry(input_box, 2, 0, "Snapshot", self.vars["stream_snapshot"], width=10)
        labeled_entry(input_box, 2, 2, "Integrator", self.vars["stream_integrator"], width=14)
        labeled_entry(input_box, 2, 4, "Internal dt", self.vars["stream_dt"], width=12)

        sim_box = ttk.LabelFrame(tab, text="时间与缩放", padding=10)
        sim_box.grid(row=1, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        labeled_entry(sim_box, 0, 0, "t-end", self.vars["stream_t_end"], width=12)
        labeled_entry(sim_box, 0, 2, "dt-out", self.vars["stream_dt_out"], width=12)
        ttk.Checkbutton(sim_box, text="realtime", variable=self.vars["stream_realtime"]).grid(row=0, column=4, padx=8, sticky="w")
        labeled_entry(sim_box, 1, 0, "position-scale", self.vars["stream_position_scale"], width=12)
        labeled_entry(sim_box, 1, 2, "radius-scale", self.vars["stream_radius_scale"], width=12)
        labeled_entry(sim_box, 1, 4, "default-radius", self.vars["stream_default_radius"], width=12)
        labeled_entry(sim_box, 2, 0, "object-layer", self.vars["stream_object_layer"], width=14)
        ttk.Checkbutton(sim_box, text="include-static-source", variable=self.vars["stream_include_static"]).grid(row=2, column=2, columnspan=2, padx=8, sticky="w")
        labeled_entry(sim_box, 3, 0, "future-horizon", self.vars["stream_future_horizon"], width=12)
        labeled_entry(sim_box, 3, 2, "future-samples", self.vars["stream_future_samples"], width=12)
        labeled_entry(sim_box, 3, 4, "future-every", self.vars["stream_future_every"], width=12)
        labeled_entry(sim_box, 4, 0, "future-max-points", self.vars["stream_future_max_points"], width=12)
        ttk.Label(sim_box, text="future-backend").grid(row=4, column=2, sticky="w", padx=(0, 6), pady=4)
        ttk.Combobox(sim_box, textvariable=self.vars["stream_future_backend"], values=("native", "gmat", "auto"), width=10, state="readonly").grid(row=4, column=3, sticky="w", padx=(0, 12), pady=4)
        ttk.Label(sim_box, text="GMAT units").grid(row=4, column=4, sticky="w", padx=(0, 6), pady=4)
        ttk.Combobox(sim_box, textvariable=self.vars["stream_future_gmat_units"], values=("auto", "cm", "m", "km"), width=8, state="readonly").grid(row=4, column=5, sticky="w", padx=(0, 12), pady=4)
        labeled_entry(sim_box, 5, 0, "GMAT central", self.vars["stream_future_gmat_central_body"], width=12)
        labeled_entry(sim_box, 5, 2, "central-index", self.vars["stream_future_gmat_central_index"], width=12)
        labeled_entry(sim_box, 5, 4, "GMAT groups", self.vars["stream_future_gmat_groups"], width=18)
        labeled_entry(sim_box, 6, 0, "future-workers", self.vars["stream_future_workers"], width=12)
        ttk.Label(sim_box, text="dynamic-backend").grid(row=6, column=2, sticky="w", padx=(0, 6), pady=4)
        ttk.Combobox(sim_box, textvariable=self.vars["stream_dynamic_backend"], values=("rebound", "rk4", "constant"), width=10, state="readonly").grid(row=6, column=3, sticky="w", padx=(0, 12), pady=4)
        labeled_entry(sim_box, 7, 0, "epoch UTCGregorian", self.vars["stream_epoch_utcgregorian"], width=24)

        output_box = ttk.LabelFrame(tab, text="输出", padding=10)
        output_box.grid(row=2, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        ttk.Label(output_box, text="Mode").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Combobox(output_box, textvariable=self.vars["stream_mode"], values=("stdout", "file", "tcp", "udp"), width=10, state="readonly").grid(row=0, column=1, sticky="w")
        labeled_entry(output_box, 0, 2, "Host", self.vars["stream_host"], width=18)
        labeled_entry(output_box, 0, 4, "Port", self.vars["stream_port"], width=10)
        labeled_entry(output_box, 1, 0, "Output", self.vars["stream_output"], width=56)
        ttk.Button(output_box, text="浏览", command=lambda: self.pick_save_file("stream_output", ".jsonl")).grid(row=1, column=2, padx=6)

        preview = ttk.LabelFrame(tab, text="命令预览", padding=10)
        preview.grid(row=3, column=0, columnspan=6, sticky="nsew")
        preview.columnconfigure(0, weight=1)
        labeled_entry(output_box, 2, 0, "Control host", self.vars["stream_control_host"], width=18)
        labeled_entry(output_box, 2, 2, "Control port", self.vars["stream_control_port"], width=10)

        self.streamer_cmd = tk.Text(preview, height=5, wrap="word", font=("Cascadia Code", 9))
        self.streamer_cmd.grid(row=0, column=0, sticky="ew")
        ttk.Button(preview, text="刷新预览", command=self.refresh_command_preview).grid(row=0, column=1, padx=(8, 0), sticky="n")

    def _build_jolt_tab(self, tab: ttk.Frame) -> None:
        for column in range(6):
            tab.columnconfigure(column, weight=1 if column in (1, 3, 5) else 0)

        runtime = ttk.LabelFrame(tab, text="C++ 运行时", padding=10)
        runtime.grid(row=0, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        runtime.columnconfigure(1, weight=1)
        labeled_entry(runtime, 0, 0, "JoltConsumer.exe", self.vars["jolt_exe"], width=58)
        ttk.Button(runtime, text="浏览", command=lambda: self.pick_file("jolt_exe", [("Executable", "*.exe"), ("All files", "*.*")])).grid(row=0, column=2, padx=6)
        ttk.Label(runtime, text="Build").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=4)
        ttk.Combobox(runtime, textvariable=self.vars["jolt_build_config"], values=("Debug", "Release", "Distribution"), width=14, state="readonly").grid(row=1, column=1, sticky="w", pady=4)
        ttk.Button(runtime, text="构建 JoltConsumer", command=self.build_jolt_consumer).grid(row=1, column=2, padx=6, sticky="w")

        mode_box = ttk.LabelFrame(tab, text="模式", padding=10)
        mode_box.grid(row=1, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        mode_box.columnconfigure(1, weight=1)
        ttk.Radiobutton(mode_box, text="Rail cache 直读", variable=self.vars["jolt_mode"], value="rails").grid(row=0, column=0, sticky="w")
        ttk.Entry(mode_box, textvariable=self.vars["jolt_rails_input"], width=58).grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=4)
        ttk.Button(mode_box, text="浏览", command=lambda: self.pick_file("jolt_rails_input", [("CDE2 rails", "*.trk"), ("All files", "*.*")])).grid(row=0, column=2, padx=6)
        ttk.Radiobutton(mode_box, text="Binary stream 监听", variable=self.vars["jolt_mode"], value="stream").grid(row=1, column=0, sticky="w")
        labeled_entry(mode_box, 1, 1, "Port", self.vars["jolt_stream_port"], width=12)

        rail_box = ttk.LabelFrame(tab, text="Rail 时间与坐标", padding=10)
        rail_box.grid(row=2, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        labeled_entry(rail_box, 0, 0, "Duration", self.vars["jolt_duration"], width=12)
        labeled_entry(rail_box, 0, 2, "Origin body", self.vars["jolt_origin_body"], width=14)
        labeled_entry(rail_box, 0, 4, "Control port", self.vars["jolt_control_port"], width=10)
        labeled_entry(rail_box, 1, 0, "Position scale", self.vars["jolt_position_scale"], width=12)
        labeled_entry(rail_box, 1, 2, "Radius scale", self.vars["jolt_radius_scale"], width=12)
        ttk.Checkbutton(rail_box, text="realtime", variable=self.vars["jolt_realtime"]).grid(row=1, column=4, columnspan=2, sticky="w", padx=8)

        physics_box = ttk.LabelFrame(tab, text="Jolt 物理步进", padding=10)
        physics_box.grid(row=3, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        labeled_entry(physics_box, 0, 0, "physics-dt", self.vars["jolt_physics_dt"], width=12)
        labeled_entry(physics_box, 0, 2, "threads", self.vars["jolt_threads"], width=12)
        labeled_entry(physics_box, 0, 4, "collision-steps", self.vars["jolt_collision_steps"], width=12)

        actions = ttk.Frame(tab)
        actions.grid(row=4, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        ttk.Button(actions, text="启动 JoltConsumer", command=self.start_jolt).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(actions, text="停止 JoltConsumer", command=self.stop_jolt).grid(row=0, column=1, padx=8)

        preview = ttk.LabelFrame(tab, text="命令预览", padding=10)
        preview.grid(row=5, column=0, columnspan=6, sticky="nsew")
        preview.columnconfigure(0, weight=1)
        self.jolt_cmd = tk.Text(preview, height=5, wrap="word", font=("Cascadia Code", 9))
        self.jolt_cmd.grid(row=0, column=0, sticky="ew")
        ttk.Button(preview, text="刷新预览", command=self.refresh_command_preview).grid(row=0, column=1, padx=(8, 0), sticky="n")

    def _build_ephemeris_tab(self, tab: ttk.Frame) -> None:
        for column in range(6):
            tab.columnconfigure(column, weight=1 if column in (1, 3, 5) else 0)

        kernels = ttk.LabelFrame(tab, text="Local SPICE kernels", padding=10)
        kernels.grid(row=0, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        kernels.columnconfigure(1, weight=1)
        labeled_entry(kernels, 0, 0, "BSPs", self.vars["eph_bsp"], width=56)
        ttk.Button(kernels, text="Browse", command=lambda: self.pick_files("eph_bsp", [("SPK/BSP", "*.bsp"), ("All files", "*.*")])).grid(row=0, column=2, padx=6)
        labeled_entry(kernels, 1, 0, "TLS", self.vars["eph_tls"], width=56)
        ttk.Button(kernels, text="Browse", command=lambda: self.pick_file("eph_tls", [("Leap seconds", "*.tls"), ("All files", "*.*")])).grid(row=1, column=2, padx=6)
        labeled_entry(kernels, 2, 0, "Body config", self.vars["eph_body_config"], width=56)
        ttk.Button(kernels, text="Browse", command=lambda: self.pick_file("eph_body_config", [("JSON", "*.json"), ("All files", "*.*")])).grid(row=2, column=2, padx=6)
        labeled_entry(kernels, 3, 0, "Kernel keys", self.vars["eph_download_kernels"], width=56)
        ttk.Button(kernels, text="Download kernels", command=self.download_spice_kernels).grid(row=3, column=2, padx=6)
        ttk.Button(kernels, text="List keys", command=self.list_spice_kernels).grid(row=3, column=3, padx=6)
        ttk.Button(kernels, text="Use keys as BSPs", command=self.use_download_keys_as_bsps).grid(row=3, column=4, padx=6)

        sampling = ttk.LabelFrame(tab, text="Sampling", padding=10)
        sampling.grid(row=1, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        labeled_entry(sampling, 0, 0, "Epoch", self.vars["eph_epoch"], width=28)
        labeled_entry(sampling, 0, 2, "Bodies", self.vars["eph_bodies"], width=38)
        ttk.Label(sampling, text="blank = all; space separated body ids").grid(row=0, column=4, columnspan=2, sticky="w")
        labeled_entry(sampling, 1, 0, "Frame", self.vars["eph_frame"], width=14)
        labeled_entry(sampling, 1, 2, "Duration days", self.vars["eph_duration_days"], width=12)
        labeled_entry(sampling, 1, 4, "Sample dt hours", self.vars["eph_sample_dt_hours"], width=12)
        ttk.Label(sampling, text="Rail units").grid(row=2, column=0, sticky="w", padx=(0, 6), pady=4)
        ttk.Combobox(sampling, textvariable=self.vars["eph_rails_units"], values=("cm", "m", "km"), width=8, state="readonly").grid(row=2, column=1, sticky="w", pady=4)
        ttk.Checkbutton(sampling, text="move REBOUND snapshot to COM", variable=self.vars["eph_move_to_com"]).grid(row=2, column=2, columnspan=3, sticky="w", pady=4)

        outputs = ttk.LabelFrame(tab, text="Outputs", padding=10)
        outputs.grid(row=2, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        outputs.columnconfigure(1, weight=1)
        labeled_entry(outputs, 0, 0, "Snapshot JSON", self.vars["eph_snapshot_json"], width=56)
        ttk.Button(outputs, text="Browse", command=lambda: self.pick_save_file("eph_snapshot_json", ".json")).grid(row=0, column=2, padx=6)
        ttk.Checkbutton(outputs, text="Write REBOUND input", variable=self.vars["eph_write_rebound"]).grid(row=1, column=0, sticky="w", pady=4)
        labeled_entry(outputs, 1, 1, "Path", self.vars["eph_rebound_output"], width=48)
        ttk.Button(outputs, text="Browse", command=lambda: self.pick_save_file("eph_rebound_output", ".bin")).grid(row=1, column=3, padx=6)
        ttk.Checkbutton(outputs, text="Write CDE2TRK1 rails", variable=self.vars["eph_write_rails"]).grid(row=2, column=0, sticky="w", pady=4)
        labeled_entry(outputs, 2, 1, "Path", self.vars["eph_rails_output"], width=48)
        ttk.Button(outputs, text="Browse", command=lambda: self.pick_save_file("eph_rails_output", ".trk")).grid(row=2, column=3, padx=6)

        actions = ttk.Frame(tab)
        actions.grid(row=3, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        ttk.Button(actions, text="Convert ephemeris", command=self.convert_ephemeris).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(actions, text="Stop import", command=self.stop_ephemeris).grid(row=0, column=1, padx=8)
        ttk.Button(actions, text="Use generated REBOUND input", command=self.use_ephemeris_rebound_input).grid(row=0, column=2, padx=8)
        ttk.Button(actions, text="Use generated rail cache", command=self.use_ephemeris_rails_input).grid(row=0, column=3, padx=8)

        preview = ttk.LabelFrame(tab, text="Command preview", padding=10)
        preview.grid(row=4, column=0, columnspan=6, sticky="nsew")
        preview.columnconfigure(0, weight=1)
        self.ephemeris_cmd = tk.Text(preview, height=5, wrap="word", font=("Cascadia Code", 9))
        self.ephemeris_cmd.grid(row=0, column=0, sticky="ew")
        ttk.Button(preview, text="Refresh preview", command=self.refresh_command_preview).grid(row=0, column=1, padx=(8, 0), sticky="n")

    def _build_gmat_tab(self, tab: ttk.Frame) -> None:
        for column in range(6):
            tab.columnconfigure(column, weight=1 if column in (1, 3, 5) else 0)

        runtime = ttk.LabelFrame(tab, text="Required NASA GMAT runtime", padding=10)
        runtime.grid(row=0, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        runtime.columnconfigure(1, weight=1)
        labeled_entry(runtime, 0, 0, "GMAT root", self.vars["gmat_dir"], width=58)
        ttk.Button(runtime, text="Browse", command=lambda: self.pick_directory("gmat_dir")).grid(row=0, column=2, padx=6, sticky="w")
        labeled_entry(runtime, 1, 0, "GMAT version", self.vars["gmat_version"], width=18)
        labeled_entry(runtime, 2, 0, "GMAT.exe", self.vars["gmat_exe"], width=58)
        ttk.Button(runtime, text="Browse", command=lambda: self.pick_file("gmat_exe", [("Executable", "*.exe"), ("All files", "*.*")])).grid(row=2, column=2, padx=6, sticky="w")
        labeled_entry(runtime, 3, 0, "GmatConsole.exe", self.vars["gmat_console"], width=58)
        ttk.Button(runtime, text="Browse", command=lambda: self.pick_file("gmat_console", [("Executable", "*.exe"), ("All files", "*.*")])).grid(row=3, column=2, padx=6, sticky="w")
        labeled_entry(runtime, 4, 0, "Console script", self.vars["gmat_script"], width=58)
        ttk.Button(runtime, text="Browse", command=lambda: self.pick_file("gmat_script", [("GMAT script", "*.script"), ("All files", "*.*")])).grid(row=4, column=2, padx=6, sticky="w")

        batch = ttk.LabelFrame(tab, text="Parallel GMAT batch", padding=10)
        batch.grid(row=1, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        batch.columnconfigure(1, weight=1)
        labeled_entry(batch, 0, 0, "Scripts", self.vars["gmat_batch_scripts"], width=58)
        ttk.Button(batch, text="Browse", command=lambda: self.pick_files("gmat_batch_scripts", [("GMAT script", "*.script"), ("All files", "*.*")])).grid(row=0, column=2, padx=6, sticky="w")
        labeled_entry(batch, 1, 0, "Script list", self.vars["gmat_batch_list"], width=58)
        ttk.Button(batch, text="Browse", command=lambda: self.pick_file("gmat_batch_list", [("Text file", "*.txt"), ("All files", "*.*")])).grid(row=1, column=2, padx=6, sticky="w")
        labeled_entry(batch, 2, 0, "Workers", self.vars["gmat_batch_workers"], width=8)
        labeled_entry(batch, 2, 2, "Timeout sec", self.vars["gmat_batch_timeout"], width=10)
        labeled_entry(batch, 3, 0, "Output dir", self.vars["gmat_batch_output"], width=58)
        ttk.Button(batch, text="Browse", command=lambda: self.pick_directory("gmat_batch_output")).grid(row=3, column=2, padx=6, sticky="w")

        actions = ttk.Frame(tab)
        actions.grid(row=2, column=0, columnspan=6, sticky="ew", pady=(0, 10))
        ttk.Button(actions, text="Validate GMAT", command=self.validate_gmat).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(actions, text="Download/Install GMAT", command=self.download_gmat).grid(row=0, column=1, padx=8)
        ttk.Button(actions, text="Launch GMAT GUI", command=self.start_gmat_gui).grid(row=0, column=2, padx=8)
        ttk.Button(actions, text="Run GmatConsole", command=self.start_gmat_console).grid(row=0, column=3, padx=8)
        ttk.Button(actions, text="Run parallel batch", command=self.start_gmat_batch).grid(row=1, column=0, padx=(0, 8), pady=(8, 0))
        ttk.Button(actions, text="Stop GMAT", command=self.stop_gmat).grid(row=1, column=1, padx=8, pady=(8, 0))
        ttk.Button(actions, text="Open GMAT folder", command=self.open_gmat_folder).grid(row=1, column=2, padx=8, pady=(8, 0))
        ttk.Button(actions, text="Open batch output", command=self.open_gmat_batch_output).grid(row=1, column=3, padx=8, pady=(8, 0))

        preview = ttk.LabelFrame(tab, text="Command preview", padding=10)
        preview.grid(row=3, column=0, columnspan=6, sticky="nsew")
        preview.columnconfigure(0, weight=1)
        self.gmat_cmd = tk.Text(preview, height=5, wrap="word", font=("Cascadia Code", 9))
        self.gmat_cmd.grid(row=0, column=0, sticky="ew")
        ttk.Button(preview, text="Refresh preview", command=self.refresh_command_preview).grid(row=0, column=1, padx=(8, 0), sticky="n")

    def build_dashboard_command(self) -> list[str]:
        command = [str(PYTHON), "dashboard.py"]
        source = self.get("dash_source")
        if source == "listen":
            command += ["--listen", f"{self.get('dash_listen_host')}:{self.get('dash_listen_port')}"]
        elif source == "connect":
            command += ["--connect", self.get("dash_connect")]
        else:
            command += ["--replay", self.get("dash_replay"), "--speed", self.get("dash_speed")]
        command += ["--port", self.get("dash_web_port")]
        if self.get("dash_g"):
            command += ["--gravity-constant", self.get("dash_g")]
        for target in split_path_list(self.get("dash_control_targets")):
            command += ["--control-target", target]
        return command

    def _append_stream_future_args(self, command: list[str], include_backend: bool = False) -> None:
        if self.get("stream_future_horizon"):
            command += ["--future-horizon", self.get("stream_future_horizon")]
        if self.get("stream_future_samples"):
            command += ["--future-samples", self.get("stream_future_samples")]
        if self.get("stream_future_every"):
            command += ["--future-every", self.get("stream_future_every")]
        if self.get("stream_future_max_points"):
            command += ["--future-max-points", self.get("stream_future_max_points")]
        if self.get("stream_future_workers"):
            try:
                future_workers = max(1, int(float(self.get("stream_future_workers"))))
            except ValueError:
                future_workers = 1
            command += ["--future-workers", str(future_workers)]
        if include_backend:
            command += [
                "--future-backend",
                self.get("stream_future_backend") or "native",
                "--future-gmat-dir",
                self.get("gmat_dir") or str(DEFAULT_GMAT_DIR),
                "--future-gmat-central-body",
                self.get("stream_future_gmat_central_body") or "Earth",
                "--future-gmat-central-index",
                self.get("stream_future_gmat_central_index") or "-1",
                "--future-gmat-units",
                self.get("stream_future_gmat_units") or "auto",
                "--future-gmat-groups",
                self.get("stream_future_gmat_groups") or "ship,probe,debris",
            ]

    def build_streamer_command(self) -> list[str]:
        if self.get("stream_source") == "rails":
            command = [str(PYTHON), "rails_to_jolt.py"]
            if self.get("stream_rails_input"):
                command += ["--input", self.get("stream_rails_input")]
            command += [
                "--t-end", self.get("stream_t_end"),
                "--dt-out", self.get("stream_dt_out"),
                "--position-scale", self.get("stream_position_scale"),
                "--radius-scale", self.get("stream_radius_scale"),
                "--default-radius", self.get("stream_default_radius"),
                "--object-layer", self.get("stream_object_layer"),
                "--dynamic-backend", self.get("stream_dynamic_backend") or "rebound",
                "--time-scale", self.get("stream_time_scale"),
                "--control-host", self.get("stream_control_host"),
                "--control-port", self.get("stream_control_port"),
                "--mode", self.get("stream_mode"),
            ]
            self._append_stream_future_args(command)
            if bool(self.vars["stream_realtime"].get()):
                command.append("--realtime")
            if self.get("stream_mode") == "file":
                command += ["--output", self.get("stream_output")]
            if self.get("stream_mode") in ("tcp", "udp"):
                command += ["--host", self.get("stream_host"), "--port", self.get("stream_port")]
            if self.get("stream_epoch_utcgregorian"):
                command += ["--epoch-utcgregorian", self.get("stream_epoch_utcgregorian")]
            return command

        command = [str(PYTHON), "rebound_to_jolt.py"]
        if self.get("stream_input"):
            command += ["--input", self.get("stream_input")]
        if self.get("stream_snapshot"):
            command += ["--snapshot", self.get("stream_snapshot")]
        if self.get("stream_integrator"):
            command += ["--integrator", self.get("stream_integrator")]
        if self.get("stream_dt"):
            command += ["--dt", self.get("stream_dt")]
        command += [
            "--t-end", self.get("stream_t_end"),
            "--dt-out", self.get("stream_dt_out"),
            "--position-scale", self.get("stream_position_scale"),
            "--radius-scale", self.get("stream_radius_scale"),
            "--default-radius", self.get("stream_default_radius"),
            "--object-layer", self.get("stream_object_layer"),
            "--time-scale", self.get("stream_time_scale"),
            "--control-host", self.get("stream_control_host"),
            "--control-port", self.get("stream_control_port"),
            "--mode", self.get("stream_mode"),
        ]
        self._append_stream_future_args(command, include_backend=True)
        if bool(self.vars["stream_include_static"].get()):
            command.append("--include-static-source")
        if bool(self.vars["stream_realtime"].get()):
            command.append("--realtime")
        if self.get("stream_mode") == "file":
            command += ["--output", self.get("stream_output")]
        if self.get("stream_mode") in ("tcp", "udp"):
            command += ["--host", self.get("stream_host"), "--port", self.get("stream_port")]
        if self.get("stream_epoch_utcgregorian"):
            command += ["--epoch-utcgregorian", self.get("stream_epoch_utcgregorian")]
        return command

    def build_jolt_command(self) -> list[str]:
        exe = self.get("jolt_exe") or str(DEFAULT_JOLT_EXE)
        command = [exe]
        if self.get("jolt_mode") == "rails":
            if self.get("jolt_rails_input"):
                command += ["--rails", self.get("jolt_rails_input")]
            if self.get("jolt_duration"):
                command += ["--duration", self.get("jolt_duration")]
            if self.get("jolt_time_scale"):
                command += ["--time-scale", self.get("jolt_time_scale")]
            if self.get("jolt_position_scale"):
                command += ["--position-scale", self.get("jolt_position_scale")]
            if self.get("jolt_radius_scale"):
                command += ["--radius-scale", self.get("jolt_radius_scale")]
            if self.get("jolt_origin_body"):
                command += ["--origin-body", self.get("jolt_origin_body")]
            if self.get("jolt_control_port"):
                command += ["--control-port", self.get("jolt_control_port")]
            if not bool(self.vars["jolt_realtime"].get()):
                command.append("--no-realtime")
        else:
            command += ["--port", self.get("jolt_stream_port")]
            stream_scale = self.get("jolt_stream_time_scale")
            if stream_scale and stream_scale != "1.0":
                command += ["--time-scale", stream_scale]

        if self.get("jolt_physics_dt"):
            command += ["--physics-dt", self.get("jolt_physics_dt")]
        if self.get("jolt_threads"):
            command += ["--threads", self.get("jolt_threads")]
        if self.get("jolt_collision_steps"):
            command += ["--collision-steps", self.get("jolt_collision_steps")]
        return command

    def build_jolt_build_command(self) -> list[str]:
        return [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "build_jolt_consumer.ps1"),
            "-Config",
            self.get("jolt_build_config") or "Release",
        ]

    def build_download_kernels_command(self) -> list[str]:
        command = [str(PYTHON), "scripts/download_spice_kernels.py"]
        for key in self.get("eph_download_kernels").split():
            command += ["--kernel", key]
        return command

    def build_list_kernels_command(self) -> list[str]:
        return [str(PYTHON), "scripts/download_spice_kernels.py", "--list"]

    def build_ephemeris_command(self) -> list[str]:
        command = [
            str(PYTHON),
            "scripts/create_solar_system_from_spice.py",
            "--tls", self.get("eph_tls"),
            "--body-config", self.get("eph_body_config"),
            "--epoch", self.get("eph_epoch"),
            "--frame", self.get("eph_frame"),
            "--snapshot-json", self.get("eph_snapshot_json"),
            "--duration-days", self.get("eph_duration_days"),
            "--sample-dt-hours", self.get("eph_sample_dt_hours"),
            "--rails-units", self.get("eph_rails_units"),
        ]
        for bsp in split_path_list(self.get("eph_bsp")):
            command += ["--bsp", bsp]
        bodies = self.get("eph_bodies").split()
        if bodies:
            command.append("--bodies")
            command.extend(bodies)
        if bool(self.vars["eph_write_rebound"].get()):
            command += ["--rebound-output", self.get("eph_rebound_output")]
        else:
            command += ["--rebound-output", ""]
        if bool(self.vars["eph_write_rails"].get()):
            command += ["--rails-output", self.get("eph_rails_output")]
        if bool(self.vars["eph_move_to_com"].get()):
            command.append("--move-to-com")
        return command

    def build_gmat_gui_command(self) -> list[str]:
        return [self.get("gmat_exe") or str(DEFAULT_GMAT_EXE)]

    def build_gmat_console_command(self) -> list[str]:
        command = [self.get("gmat_console") or str(DEFAULT_GMAT_CONSOLE)]
        if self.get("gmat_script"):
            command.append(self.get("gmat_script"))
        return command

    def build_download_gmat_command(self) -> list[str]:
        return [
            str(PYTHON),
            "scripts/download_gmat.py",
            "--version",
            self.get("gmat_version") or DEFAULT_GMAT_VERSION,
            "--root",
            str(Path(self.get("gmat_dir") or str(DEFAULT_GMAT_DIR)).parent),
            "--install-dir",
            self.get("gmat_dir") or str(DEFAULT_GMAT_DIR),
        ]

    def build_gmat_batch_command(self) -> list[str]:
        command = [
            str(PYTHON),
            "scripts/run_gmat_batch.py",
            "--gmat-console",
            self.get("gmat_console") or str(DEFAULT_GMAT_CONSOLE),
            "--jobs",
            self.get("gmat_batch_workers") or str(DEFAULT_GMAT_BATCH_WORKERS),
            "--output-dir",
            self.get("gmat_batch_output") or str(DEFAULT_GMAT_BATCH_OUTPUT),
        ]
        if self.get("gmat_batch_timeout"):
            command += ["--timeout", self.get("gmat_batch_timeout")]
        for script in split_path_list(self.get("gmat_batch_scripts")):
            command += ["--script", script]
        for script_list in split_path_list(self.get("gmat_batch_list")):
            command += ["--script-list", script_list]
        return command

    def start_realtime_combo(self) -> None:
        self.vars["dash_source"].set("listen")
        self.vars["stream_mode"].set("tcp")
        self.vars["stream_host"].set(self.get("dash_listen_host"))
        self.vars["stream_port"].set(self.get("dash_listen_port"))
        self.vars["dash_control_targets"].set(
            f"{self.get('stream_control_host')}:{self.get('stream_control_port')};127.0.0.1:{self.get('jolt_control_port')}"
        )
        self.vars["stream_realtime"].set(True)
        self.refresh_command_preview()
        self.start_dashboard()
        self.after(900, self.start_streamer)
        self.after(1300, self.open_dashboard)

    def start_dashboard(self) -> None:
        try:
            if not self.ensure_dashboard_web_port():
                return
            self.dashboard.start(self.build_dashboard_command())
        except Exception as exc:
            messagebox.showerror("Dashboard 启动失败", str(exc))

    def ensure_dashboard_web_port(self) -> bool:
        try:
            port = int(self.get("dash_web_port"))
        except ValueError:
            messagebox.showerror("Dashboard 启动失败", f"Web port 不是有效数字: {self.get('dash_web_port')}")
            return False
        if not (0 < port < 65536):
            messagebox.showerror("Dashboard 启动失败", f"Web port 超出范围: {port}")
            return False
        if tcp_port_available(port):
            return True
        replacement = next_available_tcp_port(max(port + 1, DEFAULT_DASH_WEB_PORT))
        if replacement is None:
            messagebox.showerror("Dashboard 启动失败", f"Web port {port} 已被占用，并且没有找到可用替代端口。")
            return False
        self.vars["dash_web_port"].set(str(replacement))
        self.refresh_command_preview()
        self.log_queue.put(
            f"[launcher] Web port {port} is occupied; switched dashboard web port to {replacement}"
        )
        return True

    def stop_dashboard(self) -> None:
        self.dashboard.stop()

    def start_streamer(self) -> None:
        try:
            self.streamer.start(self.build_streamer_command())
        except Exception as exc:
            messagebox.showerror("Streamer 启动失败", str(exc))

    def stop_streamer(self) -> None:
        self.streamer.stop()

    def start_jolt(self) -> None:
        try:
            self.jolt.start(self.build_jolt_command())
        except Exception as exc:
            messagebox.showerror("JoltConsumer 启动失败", str(exc))

    def stop_jolt(self) -> None:
        self.jolt.stop()

    def build_jolt_consumer(self) -> None:
        config = self.get("jolt_build_config") or "Release"
        self.vars["jolt_exe"].set(str(ROOT / "temp" / "build" / "jolt-consumer" / config / "JoltConsumer.exe"))
        self.refresh_command_preview()
        try:
            self.jolt.start(self.build_jolt_build_command())
        except Exception as exc:
            messagebox.showerror("JoltConsumer 构建失败", str(exc))

    def download_spice_kernels(self) -> None:
        try:
            self.ephemeris.start(self.build_download_kernels_command())
        except Exception as exc:
            messagebox.showerror("SPICE download failed", str(exc))

    def list_spice_kernels(self) -> None:
        try:
            self.ephemeris.start(self.build_list_kernels_command())
        except Exception as exc:
            messagebox.showerror("SPICE kernel list failed", str(exc))

    def use_download_keys_as_bsps(self) -> None:
        paths: list[str] = []
        unknown: list[str] = []
        for key in self.get("eph_download_kernels").split():
            filename = KERNEL_BSP_FILES.get(key)
            if filename is None:
                if key != "naif0012":
                    unknown.append(key)
                continue
            paths.append(str(DEFAULT_BSP.parent / filename))
        if paths:
            unique_paths = list(dict.fromkeys(paths))
            unique_paths.sort(key=bsp_load_sort_key)
            self.vars["eph_bsp"].set(";".join(unique_paths))
            self.refresh_command_preview()
        if unknown:
            messagebox.showwarning("Unknown kernel keys", "No BSP filename mapping for: " + ", ".join(unknown))

    def convert_ephemeris(self) -> None:
        try:
            self.ephemeris.start(self.build_ephemeris_command())
        except Exception as exc:
            messagebox.showerror("Ephemeris conversion failed", str(exc))

    def stop_ephemeris(self) -> None:
        self.ephemeris.stop()

    def validate_gmat(self) -> bool:
        missing = [
            path
            for path in (Path(self.get("gmat_exe")), Path(self.get("gmat_console")))
            if not path.exists()
        ]
        if missing:
            messagebox.showerror("GMAT not found", "Missing required GMAT files:\n" + "\n".join(str(path) for path in missing))
            return False
        messagebox.showinfo("GMAT ready", f"GMAT runtime is available:\n{self.get('gmat_dir')}")
        return True

    def download_gmat(self) -> None:
        try:
            self.gmat.start(self.build_download_gmat_command())
        except Exception as exc:
            messagebox.showerror("GMAT download failed", str(exc))

    def start_gmat_gui(self) -> None:
        exe = Path(self.get("gmat_exe") or str(DEFAULT_GMAT_EXE))
        if not exe.exists():
            messagebox.showerror("GMAT not found", f"GMAT.exe does not exist:\n{exe}")
            return
        try:
            self.gmat.start([str(exe)], cwd=exe.parent, visible=True)
        except Exception as exc:
            messagebox.showerror("GMAT launch failed", str(exc))

    def start_gmat_console(self) -> None:
        exe = Path(self.get("gmat_console") or str(DEFAULT_GMAT_CONSOLE))
        if not exe.exists():
            messagebox.showerror("GMAT not found", f"GmatConsole.exe does not exist:\n{exe}")
            return
        try:
            self.gmat.start(self.build_gmat_console_command(), cwd=exe.parent)
        except Exception as exc:
            messagebox.showerror("GmatConsole launch failed", str(exc))

    def start_gmat_batch(self) -> None:
        exe = Path(self.get("gmat_console") or str(DEFAULT_GMAT_CONSOLE))
        if not exe.exists():
            messagebox.showerror("GMAT not found", f"GmatConsole.exe does not exist:\n{exe}")
            return
        if not split_path_list(self.get("gmat_batch_scripts")) and not split_path_list(self.get("gmat_batch_list")):
            messagebox.showerror("No GMAT batch input", "Choose at least one GMAT script or script-list file.")
            return
        try:
            self.gmat.start(self.build_gmat_batch_command())
        except Exception as exc:
            messagebox.showerror("GMAT batch failed", str(exc))

    def stop_gmat(self) -> None:
        self.gmat.stop()

    def open_gmat_folder(self) -> None:
        path = Path(self.get("gmat_dir") or str(DEFAULT_GMAT_DIR))
        if not path.exists():
            messagebox.showerror("GMAT folder not found", str(path))
            return
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            webbrowser.open(path.as_uri())

    def open_gmat_batch_output(self) -> None:
        path = Path(self.get("gmat_batch_output") or str(DEFAULT_GMAT_BATCH_OUTPUT))
        path.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            webbrowser.open(path.as_uri())

    def use_ephemeris_rebound_input(self) -> None:
        path = self.get("eph_rebound_output")
        self.vars["stream_input"].set(path)
        self.vars["stream_source"].set("rebound")
        self.vars["stream_snapshot"].set("-1")
        self.vars["stream_integrator"].set("whfast")
        self.vars["stream_dt"].set("86400")
        self._apply_ephemeris_timing_preset(smooth_rail_stream=False)
        self.refresh_command_preview()
        if not Path(path).exists():
            messagebox.showwarning("Input not found", f"REBOUND input does not exist yet:\n{path}")

    def use_ephemeris_rails_input(self) -> None:
        path = self.get("eph_rails_output")
        self.vars["stream_rails_input"].set(path)
        self.vars["stream_source"].set("rails")
        self.vars["jolt_rails_input"].set(path)
        self.vars["jolt_mode"].set("rails")
        self._apply_ephemeris_timing_preset(smooth_rail_stream=True)
        scale_by_unit = {"cm": "1e-11", "m": "1e-9", "km": "1e-6"}
        scale = scale_by_unit.get(self.get("eph_rails_units"), "")
        if scale:
            self.vars["jolt_position_scale"].set(scale)
            self.vars["jolt_radius_scale"].set(scale)
        self.refresh_command_preview()
        if not Path(path).exists():
            messagebox.showwarning("Input not found", f"Rail cache does not exist yet:\n{path}")

    def _apply_ephemeris_timing_preset(self, smooth_rail_stream: bool) -> None:
        duration_seconds = max(0.0, self._float_var("eph_duration_days", 365.0) * 86400.0)
        sample_seconds = max(1.0, self._float_var("eph_sample_dt_hours", 1.0) * 3600.0)
        fps = max(1.0, self._float_var("rail_preview_fps", 30.0))
        stream_dt_out = max(1.0, sample_seconds / fps)
        if smooth_rail_stream:
            future_horizon = min(duration_seconds, 30.0 * 86400.0)
        else:
            future_horizon = min(duration_seconds, max(sample_seconds * 24.0, stream_dt_out * 8.0))
        future_every = max(stream_dt_out, min(sample_seconds, 3600.0))
        self._syncing_timing = True
        try:
            self.vars["stream_t_end"].set(format_number(duration_seconds))
            self.vars["stream_dt_out"].set(format_number(stream_dt_out))
            self.vars["stream_future_horizon"].set(format_number(future_horizon))
            self.vars["stream_future_samples"].set("720")
            self.vars["stream_future_every"].set(format_number(future_every))
            self.vars["stream_future_max_points"].set("24000")
            self.vars["stream_future_workers"].set(str(DEFAULT_FUTURE_WORKERS))
            self.vars["jolt_duration"].set(format_number(duration_seconds))
            self.vars["runtime_time_scale"].set(format_number(sample_seconds))
        finally:
            self._syncing_timing = False

    def _float_var(self, var_name: str, fallback: float) -> float:
        try:
            return float(self.get(var_name))
        except ValueError:
            return fallback

    def runtime_timing_packet(self) -> dict[str, object]:
        requested_scale = self._float_var("runtime_time_scale", self._last_positive_time_scale)
        paused = bool(self.vars["runtime_paused"].get()) or requested_scale <= 0.0
        if requested_scale > 0.0:
            self._last_positive_time_scale = requested_scale
            scale = requested_scale
        else:
            scale = self._last_positive_time_scale
        fps = max(0.001, self._float_var("rail_preview_fps", 30.0))
        return {
            "type": "command",
            "target": "runtime",
            "command": "runtime_timing",
            "time_scale": scale,
            "output_fps": fps,
            "paused": paused,
        }

    def runtime_control_targets(self) -> list[tuple[str, int]]:
        targets: list[tuple[str, int]] = []
        try:
            stream_port = int(float(self.get("stream_control_port")))
            if 0 < stream_port < 65536:
                targets.append((self.get("stream_control_host") or "127.0.0.1", stream_port))
        except ValueError:
            pass
        if self.get("jolt_mode") == "rails":
            try:
                jolt_port = int(float(self.get("jolt_control_port")))
                if 0 < jolt_port < 65536:
                    targets.append(("127.0.0.1", jolt_port))
            except ValueError:
                pass
        return targets

    def apply_runtime_timing(self) -> None:
        packet = self.runtime_timing_packet()
        targets = self.runtime_control_targets()
        if not targets:
            messagebox.showwarning("Runtime timing", "No valid runtime control targets are configured.")
            return
        threading.Thread(target=self._send_runtime_timing, args=(packet, targets), daemon=True).start()

    def _send_runtime_timing(self, packet: dict[str, object], targets: list[tuple[str, int]]) -> None:
        for host, port in targets:
            try:
                response = send_control_command(host, port, packet, timeout=1.0)
            except Exception as exc:
                self.log_queue.put(f"[launcher] runtime timing {host}:{port} failed: {exc}")
                continue
            status = "ok" if response.get("ok") else "failed"
            detail = (
                f"scale={response.get('time_scale')} "
                f"fps={response.get('output_fps')} "
                f"dt={response.get('dt_out')} "
                f"paused={response.get('paused')}"
            )
            if response.get("error"):
                detail += f" error={response.get('error')}"
            self.log_queue.put(f"[launcher] runtime timing {host}:{port} {status}: {detail}")

    def stop_all(self) -> None:
        self.stop_gmat()
        self.stop_ephemeris()
        self.stop_jolt()
        self.stop_streamer()
        self.stop_dashboard()

    def open_dashboard(self) -> None:
        url = f"http://localhost:{self.get('dash_web_port')}"
        if not self.dashboard_url_reachable(url):
            if not self.dashboard.is_running():
                self.log_queue.put("[launcher] Dashboard web server is not reachable; starting Dashboard before opening the page")
                self.start_dashboard()
                self.after(1500, self.open_dashboard)
                return
            messagebox.showwarning("Dashboard 未响应", f"Dashboard 进程正在运行，但网页暂时无法访问：\n{url}")
            return
        cache_bust = f"{DASHBOARD_CLIENT_VERSION}-{int(time.time())}"
        webbrowser.open(f"{url}/?v={cache_bust}")

    def dashboard_url_reachable(self, url: str) -> bool:
        try:
            with urllib.request.urlopen(url, timeout=0.6) as response:
                return 200 <= int(response.status) < 500
        except Exception:
            return False

    def refresh_command_preview(self) -> None:
        self._set_text(self.dashboard_cmd, format_command(self.build_dashboard_command()))
        self._set_text(self.streamer_cmd, format_command(self.build_streamer_command()))
        self._set_text(self.jolt_cmd, format_command(self.build_jolt_command()))
        self._set_text(self.ephemeris_cmd, format_command(self.build_ephemeris_command()))
        self._set_text(
            self.gmat_cmd,
            format_command(self.build_download_gmat_command())
            + "\n"
            + format_command(self.build_gmat_gui_command())
            + "\n"
            + format_command(self.build_gmat_console_command())
            + "\n"
            + format_command(self.build_gmat_batch_command()),
        )

    def pick_file(self, var_name: str, filetypes: list[tuple[str, str]]) -> None:
        path = filedialog.askopenfilename(initialdir=ROOT, filetypes=filetypes)
        if path:
            self.vars[var_name].set(path)
            self.refresh_command_preview()

    def pick_files(self, var_name: str, filetypes: list[tuple[str, str]]) -> None:
        paths = filedialog.askopenfilenames(initialdir=ROOT, filetypes=filetypes)
        if paths:
            self.vars[var_name].set(";".join(paths))
            self.refresh_command_preview()

    def pick_save_file(self, var_name: str, suffix: str) -> None:
        path = filedialog.asksaveasfilename(initialdir=ROOT, defaultextension=suffix)
        if path:
            self.vars[var_name].set(path)
            self.refresh_command_preview()

    def pick_directory(self, var_name: str) -> None:
        path = filedialog.askdirectory(initialdir=ROOT)
        if path:
            self.vars[var_name].set(path)
            gmat_exe = Path(path) / "bin" / "GMAT.exe"
            gmat_console = Path(path) / "bin" / "GmatConsole.exe"
            if var_name == "gmat_dir":
                self.vars["gmat_exe"].set(str(gmat_exe))
                self.vars["gmat_console"].set(str(gmat_console))
            self.refresh_command_preview()

    def get(self, var_name: str) -> str:
        return str(self.vars[var_name].get()).strip()

    def clear_log(self) -> None:
        self.log_text.delete("1.0", tk.END)

    def toggle_log(self) -> None:
        if bool(self.log_visible.get()):
            self.log_frame.grid_remove()
            self.log_visible.set(False)
            self.log_toggle_button.configure(text="Show Log")
        else:
            self.log_frame.grid(row=3, column=0, sticky="nsew")
            self.log_visible.set(True)
            self.log_toggle_button.configure(text="Hide Log")
            self.log_text.see(tk.END)
        self.after_idle(self._refresh_scroll_region)

    def _refresh_scroll_region(self) -> None:
        self.content.update_idletasks()
        width = max(self.scroll_canvas.winfo_width(), self.content.winfo_reqwidth(), LAUNCHER_MIN_CONTENT_WIDTH)
        height = max(self.scroll_canvas.winfo_height(), self.content.winfo_reqheight())
        self.scroll_canvas.itemconfigure(self.content_window, width=width, height=height)
        self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all"))

    def _pump_logs(self) -> None:
        while True:
            try:
                line = self.log_queue.get_nowait()
            except queue.Empty:
                break
            self.log_text.insert(tk.END, timestamp() + " " + line + "\n")
            self.log_text.see(tk.END)
        self.after(120, self._pump_logs)

    def _refresh_status(self) -> None:
        dash = "running" if self.dashboard.is_running() else "stopped"
        stream = "running" if self.streamer.is_running() else "stopped"
        jolt = "running" if self.jolt.is_running() else "stopped"
        eph = "running" if self.ephemeris.is_running() else "stopped"
        gmat_ready = Path(self.get("gmat_exe")).exists() and Path(self.get("gmat_console")).exists()
        gmat = "running" if self.gmat.is_running() else ("ready" if gmat_ready else "missing")
        self.status_label.configure(text=f"Dashboard: {dash} | Streamer: {stream} | Jolt: {jolt} | Ephemeris: {eph} | GMAT: {gmat}")
        self.after(600, self._refresh_status)

    def _set_text(self, widget: tk.Text, value: str) -> None:
        widget.delete("1.0", tk.END)
        widget.insert("1.0", value)

    def _on_close(self) -> None:
        if self.dashboard.is_running() or self.streamer.is_running() or self.jolt.is_running() or self.ephemeris.is_running() or self.gmat.is_running():
            if not messagebox.askyesno("退出启动器", "有进程仍在运行，是否停止它们并退出？"):
                return
        self.stop_all()
        self.after(250, self.destroy)


def labeled_entry(parent: ttk.Frame, row: int, column: int, label: str, variable: tk.Variable, width: int = 16) -> ttk.Entry:
    ttk.Label(parent, text=label).grid(row=row, column=column, sticky="w", padx=(0, 6), pady=4)
    entry = ttk.Entry(parent, textvariable=variable, width=width)
    entry.grid(row=row, column=column + 1, sticky="ew", padx=(0, 12), pady=4)
    return entry


def format_command(command: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(command)
    return " ".join(shell_quote(part) for part in command)


def shell_quote(value: str) -> str:
    if not value or any(ch.isspace() or ch in "'\"$`" for ch in value):
        return "'" + value.replace("'", "'\\''") + "'"
    return value


def split_path_list(value: str) -> list[str]:
    return [part.strip() for part in value.replace("\n", ";").split(";") if part.strip()]


def bsp_load_sort_key(value: str) -> tuple[int, str]:
    name = Path(value).name.lower()
    if name.startswith("de") and name.endswith("s.bsp"):
        return (1, name)
    if name.startswith("de") and name.endswith(".bsp"):
        return (2, name)
    return (0, name)


def format_number(value: float) -> str:
    if value == int(value):
        return str(int(value))
    return f"{value:g}"


def timestamp() -> str:
    return time.strftime("%H:%M:%S")


def main() -> None:
    app = Launcher()
    app.refresh_command_preview()
    app.mainloop()


if __name__ == "__main__":
    main()
