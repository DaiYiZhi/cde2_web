"""Backend boundary shared by direct GMAT and remote bridge callers."""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from cde2.gmat_bridge.maneuver import GmatFiniteBurnRequest, GmatFiniteBurnResult

from cde2.gmat_bridge.protocol import (
    CAPABILITIES,
    PROTOCOL_VERSION,
    BridgeHealth,
    BridgeVersion,
    FuturePredictionRequest,
    FuturePredictionResult,
    future_result_from_legacy,
    validate_finite_burn_request,
    validate_future_request,
)


class BackendExecutionError(RuntimeError):
    """A normalized backend failure safe to pass to the supervisor."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@runtime_checkable
class GmatBackend(Protocol):
    def health(self) -> BridgeHealth:
        ...

    def version(self) -> BridgeVersion:
        ...

    def predict_future(self, request: FuturePredictionRequest) -> FuturePredictionResult:
        ...

    def plan_finite_burn(
        self,
        request: GmatFiniteBurnRequest,
        *,
        state_token: str = "",
    ) -> GmatFiniteBurnResult:
        ...


@dataclass
class DirectGmatBackend:
    """Direct backend used only inside the isolated Windows engine process.

    Importing this module does not import ``gmatpy``.  GMAT setup is deferred
    until ``health`` or a calculation method is called.
    """

    gmat_dir: str | Path
    gmat_release: str = "R2026a"
    worker_version: str = "1"
    source_revision: str = ""
    source_digest: str = "0" * 64

    def health(self) -> BridgeHealth:
        try:
            from cde2.gmat_bridge.future import _clear_gmat, _load_gmat

            gmat = _load_gmat(self.gmat_dir)
            _clear_gmat(gmat)
        except Exception as exc:
            raise BackendExecutionError("gmat_initialization_failed", _safe_error(exc)) from exc
        return BridgeHealth(
            ready=True,
            state="ready",
            generation=0,
            queue_depth=0,
            active_operation=None,
            capabilities=CAPABILITIES,
        )

    def version(self) -> BridgeVersion:
        return BridgeVersion(
            protocol_version=PROTOCOL_VERSION,
            worker_version=self.worker_version,
            gmat_release=self.gmat_release,
            source_commit=self.source_revision,
            source_digest=self.source_digest,
            python_version=platform.python_version(),
            platform=f"{sys.platform}-{platform.machine()}",
            capabilities=CAPABILITIES,
        )

    def predict_future(self, request: FuturePredictionRequest) -> FuturePredictionResult:
        validate_future_request(request)
        try:
            from cde2.gmat_bridge.future import (
                default_coordinate_system,
                normalize_gmat_body_name,
                predict_point_mass_relative,
            )

            central_body = normalize_gmat_body_name(request.central_body)
            coordinate_system = request.coordinate_system.strip() or default_coordinate_system(central_body)
            points = predict_point_mass_relative(
                list(request.states),
                request.horizon_s,
                request.samples,
                gmat_dir=self.gmat_dir,
                central_body=central_body,
                coordinate_system=coordinate_system,
                epoch=request.epoch_utcgregorian,
                initial_step=request.initial_step_s,
                accuracy=request.accuracy,
            )
            return future_result_from_legacy(
                request,
                points,
                central_body=central_body,
                coordinate_system=coordinate_system,
            )
        except BackendExecutionError:
            raise
        except Exception as exc:
            raise BackendExecutionError("gmat_future_failed", _safe_error(exc)) from exc

    def plan_finite_burn(
        self,
        request: GmatFiniteBurnRequest,
        *,
        state_token: str = "",
    ) -> GmatFiniteBurnResult:
        # The token is protocol concurrency metadata, not a GMAT physics input.
        del state_token
        validate_finite_burn_request(request)
        try:
            from cde2.gmat_bridge.maneuver import plan_finite_burn

            return plan_finite_burn(request, gmat_dir=self.gmat_dir)
        except BackendExecutionError:
            raise
        except Exception as exc:
            raise BackendExecutionError("gmat_finite_burn_failed", _safe_error(exc)) from exc


def _safe_error(exc: Exception) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[-2_000:]
