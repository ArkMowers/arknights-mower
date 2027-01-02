from contextvars import ContextVar
from datetime import datetime
from functools import wraps
from weakref import ref

# 仅记录本次 screencap 已取得的画面，不延长恢复探针帧的生命周期。
_received = ContextVar("received_capture_time", default=None)


class CaptureRequest:
    def __init__(
        self, requested_at: datetime | None = None, display_id: int | None = None
    ):
        self.requested_at = requested_at
        self.display_id = display_id

    def start(self):
        if _received.get() is not None:
            self.requested_at = datetime.now()
        return self

    def received(self, frame):
        if self.requested_at is not None and _received.get() is not None:
            _received.set((ref(frame), self))
        return frame

    @staticmethod
    def for_frame(frame):
        received = _received.get()
        if received is not None:
            rgb_ref, request = received
            if rgb_ref is not None and rgb_ref() is frame:
                return request
        return None


class CapturedFrame(tuple):
    """保留截图三元组及其 RGB 画面的采集请求时间。"""

    def __new__(cls, frame, requested_at=None):
        result = super().__new__(cls, frame)
        result.requested_at = requested_at
        return result


def with_capture_time(screencap):
    @wraps(screencap)
    def capture(*args, **kwargs):
        token = _received.set((None, None))
        try:
            frame = screencap(*args, **kwargs)
            request = CaptureRequest.for_frame(frame[1])
            return CapturedFrame(frame, request.requested_at if request else None)
        finally:
            _received.reset(token)

    return capture
