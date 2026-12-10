"""Send catalog-ordered encounter positions directly from the accepted FP64 buffer."""

import ctypes as ct
import errno
import math
import os
import socket

import numpy as np

from cde2.maneuvers.native import library


def send_positions(sock: socket.socket, positions: np.ndarray, state_line: bytes) -> None:
    if (positions.ndim != 2 or positions.shape[1] != 3 or positions.dtype != np.float64
            or not positions.flags.c_contiguous or not positions.flags.aligned):
        raise ValueError("Godot positions require a contiguous aligned native float64[N, 3] array")
    if not isinstance(state_line, bytes) or not state_line.endswith(b"\n"):
        raise ValueError("Godot positions must be followed by a UTF-8 JSON state line")
    timeout = sock.gettimeout()
    timeout_ms = -1 if timeout is None else math.ceil(timeout * 1000)
    error = library().cde2_fc_send_godot_positions(
        sock.fileno(), positions.ctypes.data_as(ct.POINTER(ct.c_double)), len(positions),
        state_line, len(state_line), timeout_ms)
    if error == errno.EDOM:
        raise ValueError("Non-finite Godot position")
    if error:
        raise OSError(error, os.strerror(error))
