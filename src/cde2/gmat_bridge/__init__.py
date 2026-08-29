"""CDE2 cross-platform client and isolated Windows GMAT worker bridge."""

from cde2.gmat_bridge.backend import BackendExecutionError, DirectGmatBackend, GmatBackend
from cde2.gmat_bridge.client import BridgeClientError, GmatBridgeClient
from cde2.gmat_bridge.protocol import (
    API_PREFIX,
    AUTH_HEADER,
    BridgeHealth,
    BridgeVersion,
    FutureBodyPrediction,
    FuturePredictionRequest,
    FuturePredictionResult,
    ProtocolError,
)

__all__ = [
    "API_PREFIX",
    "AUTH_HEADER",
    "BackendExecutionError",
    "BridgeClientError",
    "BridgeHealth",
    "BridgeVersion",
    "DirectGmatBackend",
    "FutureBodyPrediction",
    "FuturePredictionRequest",
    "FuturePredictionResult",
    "GmatBackend",
    "GmatBridgeClient",
    "ProtocolError",
]

__version__ = "1.0.0"
