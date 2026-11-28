"""Opt-in, ordered maneuver status updates on a Dashboard display connection."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .service import ManeuverService


STATE_PROTOCOL = "cde2.maneuver-state-delta.v1"


class ManeuverStateStream:
    def __init__(self, service: ManeuverService, sink):
        self.service = service
        self.sink = sink
        self.subscribed = False
        self.revision = 0
        self._flight = None
        self._rows = {}
        self._watched = set()
        self._context = None

    def reconnect_state(self):
        # A replacement TCP peer negotiates its own capabilities.
        self.subscribed = False
        self._rows.clear()
        self._watched.clear()
        self._flight = None
        self.service.event_state_update = None
        return self.service.state_packet()

    def write_result(self, command, response, *, from_peer):
        self.sink.write(response)
        if (from_peer and getattr(self.sink, "display", False) and response.get("ok")
                and command.get("command") == "maneuver.status" and command.get("state_protocol") == STATE_PROTOCOL):
            self.subscribed = True
            self.service.event_state_update = self._packet
            self.baseline_after_cut()

    def write_topology(self, create):
        self.sink.write({**create, **self.service.capabilities()})
        self.baseline_after_cut()

    def baseline_after_cut(self):
        if self.subscribed:
            self.sink.write(self._packet(baseline=True))

    def publish(self):
        packet = self._packet()
        if packet is not None:
            self.sink.write(packet)

    def _packet(self, *, baseline=False):
        if not self.subscribed:
            return self.service.state_packet()
        service = self.service
        flight = service.get_flight()
        context = (service.context_revision, service.event_sequence)
        watched = {body for body, execution in flight.executions.items()
                   if execution.status in ("scheduled", "running")} if flight else set()
        if baseline or flight is not self._flight:
            packet = service.state_packet()
            self._rows = {row["body_id"]: row for row in packet["crafts"]}
            self._flight = flight
        else:
            # Include the last active sample and events that completed within one
            # control window. Unscheduled coasting craft require no status reads.
            candidates = self._watched.union(watched)
            if flight:
                candidates.update(event["body_id"] for event in flight.events)
            rows = flight.status(sorted(candidates)) if candidates and flight else []
            changed = [row for row in rows if row != self._rows.get(row["body_id"])]
            if not changed and context == self._context:
                self._watched = watched
                return None
            self._rows.update((row["body_id"], row) for row in changed)
            packet = {"type": "maneuver_state_delta", "schema": STATE_PROTOCOL,
                      "stream_instance_id": service.instance_id, "context_revision": context[0],
                      "event_sequence": context[1], "base_state_revision": self.revision,
                      "time_s": float(flight.sim.t) if flight else service.now, "crafts": changed}
        self._context = context
        self._watched = watched
        self.revision += 1
        return {**packet, "state_revision": self.revision}


class ManeuverStateCache:
    """Materialize full rows only at subscription, resync or a legacy consumer."""
    def __init__(self, baseline):
        self.header = {key: value for key, value in baseline.items() if key != "crafts"}
        self.rows = {row["body_id"]: row for row in baseline["crafts"]}

    def apply(self, delta):
        revision = self.header["state_revision"]
        if (delta.get("schema") != STATE_PROTOCOL or delta.get("stream_instance_id") != self.header["stream_instance_id"]
                or delta.get("base_state_revision") != revision or delta.get("state_revision") != revision + 1
                or delta["context_revision"] < self.header["context_revision"]
                or delta["event_sequence"] < self.header["event_sequence"]):
            raise ValueError("Maneuver state delta does not match the current baseline")
        changes = {row["body_id"]: row for row in delta["crafts"]}
        if len(changes) != len(delta["crafts"]) or any(body not in self.rows for body in changes):
            raise ValueError("Maneuver state delta refers to an invalid craft")
        header = {key: delta[key] for key in ("state_revision", "context_revision", "event_sequence", "time_s")}
        self.rows.update(changes)
        self.header.update(header)

    def snapshot(self):
        return {**self.header, "crafts": list(self.rows.values())}
