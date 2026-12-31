"""Persist observed recruitment evidence without controlling game actions."""

import hashlib
import json
import math
from time import time
from uuid import uuid4

from arknights_mower import __version__
from arknights_mower.solvers import record
from arknights_mower.utils.log import logger

EVENT_KINDS = frozenset(
    {
        "slot_observed",
        "tags_observed",
        "refresh_requested",
        "refresh_confirmed",
        "start_requested",
        "start_confirmed",
        "start_observed",
        "rush_confirmed",
        "collection_requested",
        "result_observed",
        "result_reobserved",
        "recognition_failed",
        "decision",
    }
)
SLOT_STATES = frozenset({"available", "recruiting", "completed", "locked"})
MAX_RECRUIT_COUNTDOWN_SECONDS = 9 * 60 * 60
_COLUMNS = (
    "id,event_id,schema_version,kind,slot,run_id,tag_group_id,recruitment_id,"
    "occurred_at,payload_json,source,link_status,app_version,resource_version,"
    "data_fingerprint,account_uid,server"
)


def _integer(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label}无效")
    return value


def _timestamp(value, label):
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or not 0 <= value < 253402300800
    ):
        raise ValueError(f"{label}无效")
    return float(value)


def _decode_event(row):
    event = dict(zip(_COLUMNS.split(","), row))
    event["payload"] = json.loads(event.pop("payload_json"))
    return event


def query_events(
    after_id=0,
    limit=100,
    slot=None,
    kind=None,
    start=None,
    end=None,
    before_id=None,
):
    """Return bounded raw evidence paging either forward or backward."""
    _integer(after_id, 0, 2**63 - 1, "公招记录游标")
    _integer(limit, 1, 200, "公招记录数量")
    if before_id is not None:
        if after_id:
            raise ValueError("公招记录不能同时向前和向后翻页")
        before_id = _integer(before_id, 0, 2**63 - 1, "公招记录游标")
        clauses, parameters = ["id < ?"], [before_id]
    else:
        clauses, parameters = ["id > ?"], [after_id]
    if slot is not None:
        _integer(slot, 1, 4, "公招位")
        clauses.append("slot = ?")
        parameters.append(slot)
    if kind is not None:
        if not isinstance(kind, str) or kind not in EVENT_KINDS:
            raise ValueError("公招记录类型无效")
        clauses.append("kind = ?")
        parameters.append(kind)
    if start is not None:
        start = _timestamp(start, "公招记录起始时间")
        clauses.append("occurred_at >= ?")
        parameters.append(start)
    if end is not None:
        end = _timestamp(end, "公招记录结束时间")
        clauses.append("occurred_at < ?")
        parameters.append(end)
    if start is not None and end is not None and start >= end:
        raise ValueError("公招记录时间范围无效")
    parameters.append(limit + 1)
    with record._conn() as connection:
        if before_id is None:
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM recruitment_event "
                f"WHERE {' AND '.join(clauses)} ORDER BY id LIMIT ?",
                parameters,
            ).fetchall()
        else:
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM recruitment_event "
                f"WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
                parameters,
            ).fetchall()
    if before_id is None:
        events = [_decode_event(row) for row in rows[:limit]]
        return {
            "events": events,
            "next_cursor": events[-1]["id"] if events else after_id,
            "has_more": len(rows) > limit,
        }
    events = [_decode_event(row) for row in reversed(rows[:limit])]
    return {
        "events": events,
        "next_cursor": events[0]["id"] if events else before_id,
        "has_more": len(rows) > limit,
    }


def _latest_event(
    connection, slot, kinds, *, group_id=None, recruitment_id=None, binding=None
):
    clauses = ["slot = ?", f"kind IN ({','.join('?' for _ in kinds)})"]
    parameters = [slot, *kinds]
    if binding:
        clauses.extend(
            (
                "account_uid = ?",
                "server = ?",
                "json_extract(payload_json, '$.account_binding_id') = ?",
            )
        )
        parameters.extend(
            (binding["account_uid"], binding["channel_id"], binding["binding_id"])
        )
    else:
        clauses.extend(
            (
                "account_uid IS NULL",
                "server IS NULL",
                "json_extract(payload_json, '$.account_binding_id') IS NULL",
            )
        )
    if group_id is not None:
        clauses.append("tag_group_id = ?")
        parameters.append(group_id)
    if recruitment_id is not None:
        clauses.append("recruitment_id = ?")
        parameters.append(recruitment_id)
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM recruitment_event "
        f"WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT 1",
        parameters,
    ).fetchone()
    return _decode_event(row) if row else None


def _matches_forecast(connection, snapshot, confirmed, finish):
    """跨次运行的预测要求结束时间吻合，且中间没有换轮迹象。"""
    if not confirmed["occurred_at"] <= snapshot["countdown_observed_at"] <= finish:
        return False
    if abs(snapshot["observed_finish_at"] - finish) > 30:
        return False
    interrupted = connection.execute(
        "SELECT 1 FROM recruitment_event WHERE slot = ? AND id > ? "
        "AND (kind IN ('result_observed', 'result_reobserved', 'tags_observed', "
        "'start_requested') OR (kind = 'slot_observed' AND "
        "json_extract(payload_json, '$.state') != 'recruiting')) LIMIT 1",
        (snapshot["slot"], confirmed["id"]),
    ).fetchone()
    return interrupted is None


def _slot_overview(connection, slot, checkpoint, binding=None):
    if checkpoint.get("account_binding_id") != (
        binding["binding_id"] if binding else None
    ):
        checkpoint = {}
    status = _latest_event(
        connection,
        slot,
        (
            "slot_observed",
            "tags_observed",
            "refresh_confirmed",
            "start_confirmed",
            "start_observed",
            "result_observed",
            "result_reobserved",
        ),
        binding=binding,
    )
    result = _latest_event(
        connection,
        slot,
        ("result_observed", "result_reobserved"),
        binding=binding,
    )
    snapshot = {
        "slot": slot,
        "state": "unknown",
        "observed_at": None,
        "tags": None,
        "tag_group_id": None,
        "tag_observed_at": None,
        "selected_tags": None,
        "duration_minutes": None,
        "started_at": None,
        "expected_finish_at": None,
        "observed_finish_at": None,
        "countdown_observed_at": None,
        "last_result": None,
        "link_status": "unpaired",
    }
    if result:
        payload = result["payload"]
        snapshot["last_result"] = {
            "char_id": payload["char_id"],
            "name": payload["name"],
            "stars": payload["stars"],
            "observed_at": result["occurred_at"],
            "quality": payload.get("quality"),
        }
    if not status:
        return snapshot
    state = {
        "tags_observed": "available",
        "refresh_confirmed": "available",
        "start_confirmed": "recruiting",
        "start_observed": "recruiting",
        "result_observed": "completed",
        "result_reobserved": "completed",
    }.get(status["kind"], status["payload"].get("state", "unknown"))
    snapshot.update(
        version=status["event_id"],
        collected=status["kind"] in ("result_observed", "result_reobserved"),
        state=state if state in SLOT_STATES else "unknown",
        observed_at=status["occurred_at"],
        link_status=status["link_status"],
    )
    remaining_seconds = status["payload"].get("remaining_seconds")
    if state == "recruiting" and remaining_seconds is not None:
        countdown_at = status["payload"].get("countdown_observed_at")
        if countdown_at is None:
            countdown_at = status["occurred_at"]
        snapshot.update(
            observed_finish_at=countdown_at + remaining_seconds,
            countdown_observed_at=countdown_at,
        )
    group_id = checkpoint.get("tag_group_id")
    tags = (
        _latest_event(
            connection, slot, ("tags_observed",), group_id=group_id, binding=binding
        )
        if group_id
        else None
    )
    recruitment_id = status["recruitment_id"]
    # 跨次运行只恢复头像预测。不能据此确认已选标签、招募起点或允许操作。
    candidate = status["payload"].get("candidate_recruitment_id")
    predict = (
        state == "recruiting"
        and status["link_status"] == "recovered_unverified"
        and snapshot["observed_finish_at"] is not None
        and candidate is not None
        and candidate == checkpoint.get("recruitment_id")
        and tags is not None
    )
    lookup_id = candidate if predict else recruitment_id
    confirmed = (
        _latest_event(
            connection,
            slot,
            ("start_confirmed",),
            recruitment_id=lookup_id,
            binding=binding,
        )
        if lookup_id
        else None
    )
    # A fresh empty-slot observation invalidates the previous screen's tag display.
    tags_current = (
        tags
        and state != "locked"
        and (
            status["kind"] == "tags_observed"
            or (
                confirmed
                and confirmed["tag_group_id"] == group_id
                and confirmed["run_id"] == status["run_id"]
                and status["link_status"] == "same_run"
                and state in {"recruiting", "completed"}
            )
        )
    )
    if tags_current:
        snapshot.update(
            tags=tags["payload"]["tags"],
            tag_group_id=group_id,
            tag_observed_at=tags["occurred_at"],
        )
    if (
        confirmed
        and confirmed["tag_group_id"] == group_id
        and (predict or (tags_current and confirmed["run_id"] == status["run_id"]))
    ):
        request_row = connection.execute(
            f"SELECT {_COLUMNS} FROM recruitment_event WHERE event_id = ? "
            "AND kind = 'start_requested' AND slot = ?",
            (confirmed["payload"].get("request_event_id"), slot),
        ).fetchone()
        request = _decode_event(request_row) if request_row else None
        if (
            request
            and request["recruitment_id"] == lookup_id
            and request["tag_group_id"] == group_id
            and request["run_id"] == confirmed["run_id"]
        ):
            duration = request["payload"]["duration_minutes"]
            finish = confirmed["occurred_at"] + duration * 60
            if predict:
                if _matches_forecast(connection, snapshot, confirmed, finish):
                    snapshot["forecast"] = {
                        "selected_tags": request["payload"]["selected_tags"],
                        "duration_minutes": duration,
                    }
                return snapshot
            snapshot.update(
                selected_tags=request["payload"]["selected_tags"],
                duration_minutes=duration,
                started_at=confirmed["occurred_at"],
                expected_finish_at=finish if state == "recruiting" else None,
            )
    return snapshot


def current_slots(connection, binding):
    checkpoints = {
        slot: json.loads(saved)
        for slot, saved in connection.execute(
            "SELECT slot,state_json FROM recruitment_slot_state WHERE slot BETWEEN 1 AND 4"
        )
    }
    return [
        _slot_overview(connection, slot, checkpoints.get(slot, {}), binding)
        for slot in range(1, 5)
    ]


def query_overview():
    """Read four last-observed slots and a bounded recent-event window."""
    from arknights_mower.utils.recruitment_snapshot import get_account_binding

    with record._conn() as connection:
        connection.execute("BEGIN")
        binding = get_account_binding(connection)
        slots = current_slots(connection, binding)
        recent = connection.execute(
            f"SELECT {_COLUMNS} FROM recruitment_event ORDER BY id DESC LIMIT 50"
        ).fetchall()
    return {
        "generated_at": time(),
        "slots": slots,
        "recent_events": [_decode_event(row) for row in recent],
    }


class RecruitmentRecorder:
    """Checkpoint observations; a write failure never retries a game operation."""

    def __init__(
        self,
        run_id=None,
        *,
        clock=time,
        app_version=None,
        resource_version=None,
        data_fingerprint=None,
    ):
        self.run_id = run_id or uuid4().hex
        self.clock = clock
        self.app_version = app_version or __version__
        self.resource_version = resource_version
        self.data_fingerprint = data_fingerprint
        self._warned = False

    def _update(self, slot, operation):
        try:
            from arknights_mower.utils.recruitment_snapshot import (
                get_account_binding,
                latest_snapshot_before,
            )

            _integer(slot, 1, 4, "公招位")
            observed_at = _timestamp(self.clock(), "公招观察时间")
            with record._conn() as connection:
                connection.execute("BEGIN IMMEDIATE")
                binding = get_account_binding(connection)
                if binding and binding["bound_at"] > observed_at:
                    binding = None
                binding_id = binding["binding_id"] if binding else None
                row = connection.execute(
                    "SELECT state_json FROM recruitment_slot_state WHERE slot = ?",
                    (slot,),
                ).fetchone()
                state = json.loads(row[0]) if row else {}
                if state.get("account_binding_id") != binding_id:
                    state = {}
                state["account_binding_id"] = binding_id

                def emit(kind, payload, *, group_id=None, recruitment_id=None):
                    event_id = uuid4().hex
                    if binding:
                        payload = {
                            **payload,
                            "account_provenance": "user_bound",
                            "account_binding_id": binding_id,
                        }
                    if kind == "result_observed":
                        baseline = (
                            latest_snapshot_before(
                                binding["account_uid"],
                                binding["channel_id"],
                                observed_at,
                                connection,
                            )
                            if binding
                            else None
                        )
                        payload = {
                            **payload,
                            "potential_snapshot_id": baseline["snapshot_id"]
                            if baseline
                            else None,
                        }
                    connection.execute(
                        "INSERT INTO recruitment_event "
                        "(event_id,schema_version,kind,slot,run_id,tag_group_id,"
                        "recruitment_id,occurred_at,payload_json,source,link_status,"
                        "app_version,resource_version,data_fingerprint,account_uid,server) "
                        "VALUES (?,1,?,?,?,?,?,?,?,'mower',?,?,?,?,?,?)",
                        (
                            event_id,
                            kind,
                            slot,
                            self.run_id,
                            group_id,
                            recruitment_id,
                            observed_at,
                            json.dumps(payload, ensure_ascii=False, allow_nan=False),
                            payload.get("continuity", "unpaired"),
                            self.app_version,
                            self.resource_version,
                            self.data_fingerprint,
                            binding["account_uid"] if binding else None,
                            binding["channel_id"] if binding else None,
                        ),
                    )
                    return event_id

                result = operation(state, emit)
                connection.execute(
                    "INSERT INTO recruitment_slot_state(slot,state_json) VALUES (?,?) "
                    "ON CONFLICT(slot) DO UPDATE SET state_json=excluded.state_json",
                    (slot, json.dumps(state, ensure_ascii=False, allow_nan=False)),
                )
                connection.commit()
                return result
        except Exception as exc:
            if not self._warned:
                logger.warning("公招原始记录保存失败，本次游戏操作继续：%s", exc)
                self._warned = True
            return None

    def _association(self, state):
        if state.get("recruitment_run_id") == self.run_id:
            return state.get("recruitment_id"), "same_run"
        return None, (
            "recovered_unverified" if state.get("recruitment_id") else "unpaired"
        )

    def observe_slot(
        self,
        slot,
        state,
        permit_count=None,
        *,
        remaining_seconds=None,
        countdown_observed_at=None,
    ):
        countdown = {}
        if state == "recruiting" and remaining_seconds is not None:
            try:
                countdown = {
                    "remaining_seconds": _integer(
                        remaining_seconds,
                        0,
                        MAX_RECRUIT_COUNTDOWN_SECONDS,
                        "公招剩余时间",
                    ),
                    "countdown_observed_at": (
                        _timestamp(countdown_observed_at, "公招倒计时观察时间")
                        if countdown_observed_at is not None
                        else None
                    ),
                }
            except (ValueError, OverflowError):
                logger.warning("%s号招募位剩余时间记录无效，跳过本次读数", slot)

        def update(saved, emit):
            if state not in SLOT_STATES:
                raise ValueError("公招位状态无效")
            pending = saved.get("pending_start")
            if pending and (
                pending["group_id"] != saved.get("tag_group_id")
                or state in {"completed", "locked"}
            ):
                saved.pop("pending_start", None)
                pending = None
            if state == "recruiting" and pending:
                same_run = pending["run_id"] == self.run_id
                emit(
                    "start_confirmed" if same_run else "start_observed",
                    {
                        "request_event_id": pending["event_id"],
                        "continuity": "same_run"
                        if same_run
                        else "recovered_unverified",
                        "candidate_recruitment_id": pending["recruitment_id"],
                    },
                    group_id=pending["group_id"] if same_run else None,
                    recruitment_id=pending["recruitment_id"] if same_run else None,
                )
                saved["recruitment_id"] = pending["recruitment_id"]
                saved["recruitment_run_id"] = pending["run_id"]
                saved.pop("pending_start", None)
            if (
                countdown
                or saved.get("last_state") != state
                or saved.get("state_run_id") != self.run_id
                or saved.get("permit_count") != permit_count
            ):
                recruitment_id, continuity = self._association(saved)
                emit(
                    "slot_observed",
                    {
                        "state": state,
                        "permit_count": permit_count,
                        "continuity": continuity,
                        "candidate_recruitment_id": saved.get("recruitment_id"),
                        **countdown,
                    },
                    recruitment_id=recruitment_id,
                )
            if state == "available" and saved.get("last_result"):
                result = saved["last_result"]
                saved["next_tags_source"] = {
                    "source": "after_collection",
                    "run_id": result["run_id"],
                }
                for key in (
                    "last_result",
                    "pending_collection",
                    "recruitment_id",
                    "recruitment_run_id",
                    "tag_group_id",
                    "tag_fingerprint",
                    "tags_run_id",
                    "pending_start",
                    "pending_refresh",
                    "confirmed_refresh",
                ):
                    saved.pop(key, None)
            saved.update(
                last_state=state, state_run_id=self.run_id, permit_count=permit_count
            )

        return self._update(slot, update)

    def observe_tags(self, slot, tags, permit_count=None):
        def update(saved, emit):
            if isinstance(tags, dict):
                values = [
                    {"tag": tag, "x": position[0], "y": position[1], "score": None}
                    for tag, position in tags.items()
                ]
            elif isinstance(tags, list):
                values = [dict(item) for item in tags]
            else:
                raise ValueError("公招tag观察无效")
            if not values or len(values) > 5:
                raise ValueError("公招tag数量无效")
            for item in values:
                if not isinstance(item.get("tag"), str) or not item["tag"]:
                    raise ValueError("公招tag名称无效")
                for key in ("x", "y"):
                    if item.get(key) is not None:
                        _integer(item[key], 0, 1920 if key == "x" else 1080, "tag位置")
                score = item.get("score")
                if score is not None and (
                    type(score) not in (int, float) or not math.isfinite(score)
                ):
                    raise ValueError("公招tag匹配分数无效")
            fingerprint = hashlib.sha256(
                json.dumps(
                    [item["tag"] for item in values], ensure_ascii=False
                ).encode()
            ).hexdigest()
            refreshed = saved.pop("confirmed_refresh", None)
            confirmed_here = refreshed and refreshed["run_id"] == self.run_id
            recovered_refresh = refreshed and not confirmed_here
            group_id = saved.get("tag_group_id")
            same_group = group_id and saved.get("tag_fingerprint") == fingerprint
            if confirmed_here:
                group_id = uuid4().hex
                source, continuity = "after_refresh", "same_run"
            elif same_group:
                source = saved.get("tag_source", "unknown")
                continuity = (
                    "same_run"
                    if saved.get("tags_run_id") == self.run_id
                    else "recovered_unverified"
                )
                if (
                    saved.get("tags_observed_run_id") == self.run_id
                    and not recovered_refresh
                ):
                    return group_id
            else:
                next_source = saved.pop("next_tags_source", None)
                if next_source and next_source["run_id"] == self.run_id:
                    source, continuity = next_source["source"], "same_run"
                elif next_source:
                    source, continuity = "unknown", "recovered_unverified"
                else:
                    source = "first_seen" if not group_id else "unknown"
                    continuity = "unpaired"
                group_id = uuid4().hex
            if recovered_refresh:
                source, continuity = "unknown", "recovered_unverified"
            payload = {
                "tags": values,
                "complete": len(values) == 5 and len({v["tag"] for v in values}) == 5,
                "source": source,
                "continuity": continuity,
                "permit_count": permit_count,
                "refresh_event_id": refreshed["event_id"] if confirmed_here else None,
            }
            if recovered_refresh:
                payload["candidate_refresh_event_id"] = refreshed["event_id"]
            if group_id != saved.get("tag_group_id"):
                for key in ("pending_start", "pending_refresh"):
                    pending = saved.get(key)
                    if pending and pending["group_id"] != group_id:
                        saved.pop(key, None)
            emit("tags_observed", payload, group_id=group_id)
            saved.update(
                tag_group_id=group_id,
                tag_fingerprint=fingerprint,
                tags_run_id=self.run_id
                if not same_group or confirmed_here
                else saved.get("tags_run_id"),
                tags_observed_run_id=self.run_id,
                tag_source=source,
                last_tags=values,
            )
            return group_id

        return self._update(slot, update)

    def request_refresh(self, slot):
        def update(saved, emit):
            pending = saved.get("pending_refresh")
            if (
                pending
                and pending["run_id"] == self.run_id
                and pending["group_id"] == saved.get("tag_group_id")
            ):
                return pending["event_id"]
            event_id = emit("refresh_requested", {}, group_id=saved.get("tag_group_id"))
            saved["pending_refresh"] = {
                "event_id": event_id,
                "run_id": self.run_id,
                "group_id": saved.get("tag_group_id"),
            }
            return event_id

        return self._update(slot, update)

    def confirm_refresh(self, slot):
        def update(saved, emit):
            pending = saved.get("pending_refresh")
            if not pending or saved.get("confirmed_refresh"):
                return
            if pending["group_id"] != saved.get("tag_group_id"):
                saved.pop("pending_refresh", None)
                return
            event_id = emit(
                "refresh_confirmed",
                {
                    "request_event_id": pending["event_id"],
                    "continuity": "same_run"
                    if pending["run_id"] == self.run_id
                    else "recovered_unverified",
                },
                group_id=pending["group_id"],
            )
            saved["confirmed_refresh"] = {
                "event_id": event_id,
                "run_id": pending["run_id"],
            }
            saved.pop("pending_refresh", None)

        return self._update(slot, update)

    def request_start(
        self,
        slot,
        selected_tags,
        duration_minutes,
        expected_star=None,
        candidates=None,
        permit_count=None,
        *,
        automatic=False,
    ):
        def update(saved, emit):
            _integer(duration_minutes, 60, 540, "公招时长")
            selected = list(selected_tags)
            if len(selected) > 3 or any(
                not isinstance(tag, str) or not tag for tag in selected
            ):
                raise ValueError("已选公招tag无效")
            if expected_star is not None:
                _integer(expected_star, 1, 6, "公招预计星级")
            pending = saved.get("pending_start")
            signature = [
                saved.get("tag_group_id"),
                sorted(selected),
                duration_minutes,
                expected_star,
            ]
            if (
                pending
                and pending["run_id"] == self.run_id
                and pending.get("signature") == signature
            ):
                return pending["event_id"]
            recruitment_id = uuid4().hex
            group_id = saved.get("tag_group_id")
            event_id = emit(
                "start_requested",
                {
                    "selected_tags": selected,
                    "duration_minutes": duration_minutes,
                    "expected_star": expected_star,
                    "candidates": candidates,
                    "permit_count": permit_count,
                    **({"automatic": True} if automatic else {}),
                    "supersedes_request_event_id": pending["event_id"]
                    if pending
                    else None,
                },
                group_id=group_id,
                recruitment_id=recruitment_id,
            )
            saved["pending_start"] = {
                "event_id": event_id,
                "run_id": self.run_id,
                "group_id": group_id,
                "recruitment_id": recruitment_id,
                "signature": signature,
            }
            return event_id

        return self._update(slot, update)

    def confirm_rush(self, slot):
        def update(saved, emit):
            recruitment_id, continuity = self._association(saved)
            return emit(
                "rush_confirmed",
                {"continuity": continuity},
                recruitment_id=recruitment_id,
            )

        return self._update(slot, update)

    def request_collection(self, slot):
        def update(saved, emit):
            pending = saved.get("pending_collection")
            if pending and pending["run_id"] == self.run_id:
                return pending["event_id"]
            recruitment_id, continuity = self._association(saved)
            event_id = emit(
                "collection_requested",
                {
                    "continuity": continuity,
                    "candidate_recruitment_id": saved.get("recruitment_id"),
                },
                recruitment_id=recruitment_id,
            )
            saved["pending_collection"] = {"event_id": event_id, "run_id": self.run_id}
            return event_id

        return self._update(slot, update)

    def observe_result(self, slot, char_id, name, stars, score, operator_tags=None):
        def update(saved, emit):
            if (
                not isinstance(char_id, str)
                or not char_id
                or not isinstance(name, str)
                or not name
            ):
                raise ValueError("公招干员识别结果无效")
            _integer(stars, 1, 6, "公招干员星级")
            if type(score) not in (int, float) or not math.isfinite(score):
                raise ValueError("公招干员匹配分数无效")
            if operator_tags is not None and (
                not isinstance(operator_tags, list)
                or len(operator_tags) > 32
                or any(not isinstance(tag, str) or not tag for tag in operator_tags)
            ):
                raise ValueError("公招干员tag快照无效")
            previous = saved.get("last_result")
            if previous and previous["run_id"] == self.run_id:
                return previous["event_id"]
            recruitment_id, continuity = self._association(saved)
            payload = {
                "char_id": char_id,
                "name": name,
                "stars": stars,
                "score": score,
                "operator_tags": list(operator_tags)
                if operator_tags is not None
                else None,
                "quality": "template_match_unvalidated",
                "continuity": continuity,
                "candidate_recruitment_id": saved.get("recruitment_id"),
                "collection_request_event_id": (
                    saved.get("pending_collection") or {}
                ).get("event_id"),
            }
            if previous and previous["char_id"] == char_id:
                payload["candidate_duplicate_event_id"] = previous["event_id"]
                payload["continuity"] = "recovered_unverified"
                kind = "result_reobserved"
            else:
                kind = "result_observed"
            event_id = emit(kind, payload, recruitment_id=recruitment_id)
            saved["last_result"] = {
                "event_id": event_id,
                "run_id": self.run_id,
                "char_id": char_id,
            }
            return event_id

        return self._update(slot, update)

    def recognition_failed(self, slot, stage, reason):
        def update(saved, emit):
            key = [self.run_id, stage, reason]
            if saved.get("last_failure") == key:
                return
            emit("recognition_failed", {"stage": stage, "reason": reason})
            saved["last_failure"] = key

        return self._update(slot, update)

    def record_decision(
        self, slot, reason, expected_star=None, selected_tags=None, combinations=None
    ):
        def update(saved, emit):
            if combinations is not None and (
                not isinstance(combinations, list) or len(combinations) > 25
            ):
                raise ValueError("公招保底组合数量无效")
            payload = {
                "reason": reason,
                "expected_star": expected_star,
                "selected_tags": selected_tags,
                "combinations": combinations,
            }
            identity = [self.run_id, saved.get("tag_group_id"), payload]
            if saved.get("last_decision") == identity:
                return
            emit("decision", payload, group_id=saved.get("tag_group_id"))
            saved["last_decision"] = identity

        return self._update(slot, update)
