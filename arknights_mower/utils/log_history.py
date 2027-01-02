"""Bound source history by explicit operation ownership, independently of rendering."""

import json
import re
from collections import OrderedDict, deque

ID_ONLY_LOG_PARENT_TYPES = (
    "depot-scan",
    "facility-observation",
    "mood-calculation",
    "production-switch",
    "order-read",
)
_LIFECYCLES = {
    *ID_ONLY_LOG_PARENT_TYPES,
    "facility-arrangement",
    "rescue-staffing",
    "recruitment-slot",
}
_SCENE = re.compile(r"Scene:?\s+(-?)([0-9]+):\s*.*$")
_WAIT_SCENES = {"9", "9997", "9998", "-1"}


def record_text(record):
    """Render the unchanged source line for the legacy text representation."""
    msg, stamp, level = (
        record.get("msg", ""),
        record.get("t", ""),
        record.get("level", ""),
    )
    if stamp and level:
        return f"{stamp} {level} {msg}"
    return f"{stamp} {msg}" if stamp else msg


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 128


def _parent_reference(record):
    parent = record.get("parent")
    if not isinstance(parent, dict) or not _text(parent.get("id")):
        return None
    kind, identifier = parent.get("type"), parent["id"]
    if kind in ID_ONLY_LOG_PARENT_TYPES:
        return kind, identifier
    if kind == "facility-arrangement":
        room = parent.get("room")
        if _text(room) and record.get("room", room) == room:
            return kind, identifier, room
    elif kind == "recruitment-slot":
        slot = parent.get("slot")
        if type(slot) is int and 1 <= slot <= 4:
            return kind, identifier, slot
    elif kind == "rescue-staffing":
        room, attempt = parent.get("room"), parent.get("attempt")
        if "room" not in parent and "attempt" not in parent:
            return kind, identifier, None, None
        if _text(room) and _text(attempt):
            return kind, identifier, room, attempt
    return None


def _semantic_evidence(record, scene):
    return (
        any(
            key in record
            for key in ("event", "task", "recruitment", "backups", "inventory")
        )
        or record.get("level") not in (None, "INFO")
        or isinstance(record.get("parent"), dict)
        and record["parent"].get("type") == "recruitment-slot"
        or scene is not None
    )


def _event_spec(record):
    event = record.get("event")
    if (
        not isinstance(event, dict)
        or not isinstance(event.get("type"), str)
        or event["type"] not in _LIFECYCLES
    ):
        return None
    kind, identifier = event["type"], event.get("id")
    if not _text(identifier):
        return None
    phase, parent = event.get("phase"), record.get("parent")
    context = None
    if kind == "recruitment-slot":
        slot = event.get("slot")
        if (
            type(slot) is not int
            or not 1 <= slot <= 4
            or phase not in (None, "started", "completed", "failed", "stopped")
            or not isinstance(parent, dict)
            or any(parent.get(key) != event.get(key) for key in ("type", "id", "slot"))
        ):
            return None
        return (kind, identifier), (slot,), phase in (None, "started")
    start = "queued" if kind == "rescue-staffing" else "started"
    if kind in ID_ONLY_LOG_PARENT_TYPES and (
        isinstance(parent, dict)
        and parent.get("type") == kind
        and parent.get("id") != identifier
    ):
        return None
    if kind == "depot-scan":
        if (
            phase not in ("started", "updated", "completed", "failed", "stopped")
            or type(event.get("anchor")) is not bool
            or event["anchor"] != (phase == start)
        ):
            return None
        return (kind, identifier), (), event["anchor"]
    if (
        phase not in (start, "started", "updated", "waiting", "completed", "failed")
        or type(event.get("anchor")) is not bool
        or event["anchor"] != (phase == start)
    ):
        return None
    if kind == "mood-calculation":
        if not _text(event.get("label")) or phase == "waiting":
            return None
        return (kind, identifier), (event["label"],), event["anchor"]
    if kind == "facility-observation" and phase not in (
        "started",
        "completed",
        "failed",
    ):
        return None
    if kind in ("facility-arrangement", "facility-observation", "production-switch"):
        if not all(_text(event.get(key)) for key in ("room", "label")):
            return None
        signature = (event["room"], event["label"])
        if kind == "production-switch":
            signature += (event.get("facility"), event.get("product"))
        elif isinstance(parent, dict):
            if parent.get("type") == "rescue-staffing":
                context = tuple(parent.get(key) for key in ("id", "room", "attempt"))
            elif (
                kind == "facility-arrangement"
                and parent.get("type") == kind
                and (
                    parent.get("id") != identifier
                    or parent.get("room") != event["room"]
                )
            ):
                return None
        signature += (context,)
    else:
        rooms = event.get("rooms")
        if not isinstance(rooms, list) or not rooms:
            return None
        if not all(
            isinstance(room, dict)
            and all(_text(room.get(key)) for key in ("room", "label"))
            for room in rooms
        ):
            return None
        signature = tuple(
            (room["room"], room["label"], room.get("agents"))
            if kind == "rescue-staffing"
            else (room["room"], room["label"])
            for room in rooms
        )
        if kind == "order-read":
            signature += (event.get("after_switch"),)
    return (kind, identifier), signature, event["anchor"]


class _Group:
    __slots__ = ("weights", "details", "operations")

    def __init__(self):
        self.weights = {}
        self.details = None
        self.operations = []


class LogHistory:
    def __init__(self, limit, detail_limit, source_limit, byte_limit, envelope_bytes):
        self.limit = max(0, limit)
        self.detail_limit = max(0, detail_limit)
        self.source_limit = max(0, source_limit)
        self.byte_limit = max(envelope_bytes, byte_limit)
        self.envelope_bytes = envelope_bytes
        self.records = {}
        self.groups = OrderedDict()
        self.operations = {}
        self.pending = {}
        # Ordinary details expire in arrival order, both globally and per group.
        self.details = OrderedDict()
        self.weight = 0
        self.open_waits = {}
        # Index waits in both directions so either endpoint can expire first.
        self.closed_waits = {}
        self.wait_ends = {}
        self.wait_scene = None

    def _parent_owner(self, record, reference):
        parent = record.get("parent")
        if reference is None:
            return None
        operation = self.operations.get(reference[:2])
        if operation is None:
            return self.pending.get(reference)
        group, _, event = operation
        kind = parent.get("type")
        if kind in ID_ONLY_LOG_PARENT_TYPES:
            return group
        if kind == "facility-arrangement":
            if (
                parent.get("room") != event["room"]
                or record.get("room", parent["room"]) != parent["room"]
            ):
                return None
        elif kind == "recruitment-slot":
            if type(parent.get("slot")) is not int or parent["slot"] != event["slot"]:
                return None
        elif kind == "rescue-staffing":
            if "room" in parent or "attempt" in parent:
                if (
                    not _text(parent.get("attempt"))
                    or not _text(parent.get("room"))
                    or parent["room"] not in {room["room"] for room in event["rooms"]}
                ):
                    return None
        else:
            return None
        return group

    def _pending_anchor_owner(self, spec, event):
        key, signature, anchor = spec
        if not anchor or (
            key[0] == "facility-arrangement" and signature[-1] is not None
        ):
            return None
        if key[0] in ID_ONLY_LOG_PARENT_TYPES:
            return self.pending.get(key)
        for reference, group in self.pending.items():
            if reference[:2] != key:
                continue
            if key[0] == "facility-arrangement" and reference[2] == event["room"]:
                return group
            if key[0] == "recruitment-slot" and reference[2] == event["slot"]:
                return group
            if key[0] == "rescue-staffing" and (
                reference[2] is None
                or reference[2] in {room["room"] for room in event["rooms"]}
            ):
                return group
        return None

    def append(self, record):
        seq = record["seq"]
        spec = _event_spec(record)
        reference = _parent_reference(record)
        group = self._parent_owner(record, reference)
        event = record.get("event")
        if (
            isinstance(event, dict)
            and isinstance(event.get("type"), str)
            and event.get("type") in _LIFECYCLES
            and spec is None
        ):
            group, reference = None, None
        if spec is not None:
            key, signature, anchor = spec
            operation = self.operations.get(key)
            if operation is not None:
                if operation[1] == signature and not (
                    key[0] == "recruitment-slot" and anchor
                ):
                    group = operation[0]
                else:
                    # Conflicting identities remain literal source entries.
                    group, spec, reference = None, None, None
            elif group is None:
                group = self._pending_anchor_owner(spec, event)
        text = record_text(record)
        scene = _SCENE.search(text)
        # Default JSON escapes non-ASCII characters, so lengths are byte counts.
        weight = len(json.dumps(record)) + len(json.dumps(text)) - 2
        if group is None:
            group = seq
            self.groups[group] = _Group()
        entry = self.groups[group]
        self.records[seq] = record
        entry.weights[seq] = weight
        self.weight += weight
        if spec is not None and spec[2] and spec[0] not in self.operations:
            self.operations[spec[0]] = (group, spec[1], event)
            entry.operations.append(spec[0])
            if self.pending:
                self.pending = {
                    ref: owner
                    for ref, owner in self.pending.items()
                    if owner != group or ref[:2] != spec[0]
                }
        if reference is not None and reference[:2] not in self.operations:
            # Context is bound before actual entry. Reserve its quota without
            # inventing an anchor or changing how these sources are displayed.
            self.pending[reference] = group

        # An early detail already has a reference even before its anchor arrives.
        if (seq != group or reference is not None) and not _semantic_evidence(
            record, scene
        ):
            if entry.details is None:
                entry.details = deque()
            entry.details.append(seq)
            self.details[seq] = group
        if scene:
            number = scene[1] + scene[2].lstrip("0")
            wait_scene = number if number in _WAIT_SCENES else None
            if wait_scene != self.wait_scene:
                if self.open_waits:
                    # Rebuild from live starts because earlier groups may have expired.
                    starts = {}
                    for start, owner in self.open_waits.items():
                        starts[start] = owner
                        self.wait_ends[start] = seq
                    self.closed_waits[seq] = starts
                    self.open_waits = {}
                self.wait_scene = wait_scene
            if wait_scene is not None:
                self.open_waits[seq] = group

        return self._trim(group)

    def _drop(self, group, seq, evicted):
        entry = self.groups[group]
        del self.records[seq]
        self.weight -= entry.weights.pop(seq)
        evicted.append(seq)
        if seq in self.details:
            del self.details[seq]
            # Both budgets and whole-group removal drop details oldest first.
            entry.details.popleft()
        self.open_waits.pop(seq, None)
        end = self.wait_ends.pop(seq, None)
        if end in self.closed_waits:
            starts = self.closed_waits[end]
            del starts[seq]
            if not starts:
                del self.closed_waits[end]
            elif len(starts).bit_count() == 1:
                # Closed sets only shrink. Compact at powers of two so a few
                # surviving starts cannot retain a whole burst's hash table.
                self.closed_waits[end] = dict(starts.items())
        if not entry.weights:
            del self.groups[group]
            for key in entry.operations:
                del self.operations[key]
            if self.pending:
                self.pending = {
                    key: owner for key, owner in self.pending.items() if owner != group
                }

    def _drop_group(self, group, evicted):
        for seq in list(self.groups[group].weights):
            self._drop(group, seq, evicted)

    def _over_budget(self):
        # Each extra record adds ', ' in records and escaped '\n' in data.
        size = self.envelope_bytes + self.weight + 4 * max(0, len(self.records) - 1)
        return len(self.records) > self.source_limit or size > self.byte_limit

    def _trim(self, group):
        evicted = []
        if len(self.groups) > self.limit:
            self._drop_group(next(iter(self.groups)), evicted)
        if group in self.groups:
            details = self.groups[group].details
            if details and len(details) > self.detail_limit:
                self._drop(group, details[0], evicted)
        while self._over_budget():
            if self.details:
                seq = next(iter(self.details))
                self._drop(self.details[seq], seq, evicted)
            else:
                self._drop_group(next(iter(self.groups)), evicted)

        # Only after applying all budgets, follow removed scene transitions.
        # Further evictions extend this queue, including waits in other groups.
        for end in evicted:
            waits = self.closed_waits.pop(end, None)
            if not waits:
                continue
            for start, owner in waits.items():
                if start not in self.records:
                    continue
                spec = _event_spec(self.records[start])
                if spec is not None and spec[2]:
                    self._drop_group(owner, evicted)
                else:
                    self._drop(owner, start, evicted)
        evicted.sort()
        return evicted
