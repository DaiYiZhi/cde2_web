"""Local web operator backend for the CDE2 runtime."""

from cde2.operator.app import create_operator_app, run_operator, stop_operator

__all__ = ["create_operator_app", "run_operator", "stop_operator"]
