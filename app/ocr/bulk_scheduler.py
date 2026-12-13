"""Lập lịch nhận diện hàng loạt: chọn nhóm ảnh, key và model cho từng request.

Module thuần Python (không phụ thuộc Qt, cơ sở dữ liệu hay ảnh) để test được.
Cửa sổ chính chỉ lo phần vào/ra (đọc ảnh, gọi API ở luồng nền, lưu kết quả,
cập nhật giao diện) và hỏi bộ lập lịch "gửi gì, bằng key/model nào, lỗi thì làm
gì".
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from app.ocr.api_client import is_key_rejected_error
from app.ocr.router import FailureKind, OcrModelRouter

T = TypeVar("T")

# Số lần liên tiếp một key gặp lỗi tạm thời (timeout, 5xx, mất mạng) trước khi
# bị bỏ qua trong lượt nhận diện.
KEY_STRIKE_LIMIT = 2


@dataclass(slots=True)
class BulkEntry(Generic[T]):
    item: T
    # Cặp (model, key) đã thử cho mục này: đổi model thì được dùng lại key cũ.
    attempted: set[tuple[str, str]] = field(default_factory=set)
    # Đã bị tách khỏi nhóm vì lỗi nội dung ảnh: chỉ được gửi riêng một mình.
    solo: bool = False


@dataclass(frozen=True, slots=True)
class BulkAssignment(Generic[T]):
    entries: list[BulkEntry[T]]
    api_key: str
    model: str


@dataclass(frozen=True, slots=True)
class GroupFailure:
    kind: FailureKind
    # True khi key vừa bị API từ chối thật: người gọi nên ghi "* " vào cấu hình.
    reject_key: bool = False
    # True khi không đáng thử lại (ảnh đơn lẻ bị lỗi nội dung): báo lỗi luôn.
    final: bool = False


def first_untried_pair(
    models: Iterable[str],
    keys: Iterable[str],
    attempted: set[tuple[str, str]],
) -> tuple[str, str] | None:
    """Cặp (model, key) đầu tiên chưa thử, ưu tiên model theo thứ tự."""
    key_list = tuple(keys)
    for model in models:
        for key in key_list:
            if (model, key) not in attempted:
                return model, key
    return None


class BulkOcrScheduler(Generic[T]):
    def __init__(
        self,
        router: OcrModelRouter,
        *,
        keys: Iterable[str],
        reserve_keys: Iterable[str] = (),
        batch_size: int = 1,
        parallelism: int = 1,
    ) -> None:
        self.router = router
        self.keys: tuple[str, ...] = tuple(keys)
        self.batch_size = max(1, batch_size)
        self.parallelism = max(1, parallelism)
        self.queue: deque[BulkEntry[T]] = deque()
        self.busy: set[str] = set()
        self.disabled: set[str] = set()
        self._reserve: deque[str] = deque(reserve_keys)
        self._strikes: dict[str, int] = {}
        self._cursor = 0

    # ---- hàng đợi -------------------------------------------------------
    def add(self, item: T) -> BulkEntry[T]:
        entry: BulkEntry[T] = BulkEntry(item)
        self.queue.append(entry)
        return entry

    def requeue(self, entry: BulkEntry[T]) -> None:
        self.queue.append(entry)

    def group_count(self) -> int:
        return math.ceil(len(self.queue) / self.batch_size)

    def group_size(self, queued: int) -> int:
        """Chia đều hàng đợi thành các nhóm không quá batch_size ảnh.

        9 ảnh với batch 4 chia 3+3+3 thay vì 4+4+1: nhóm đều nhau chạy xong
        cùng lúc và tránh một request đơn lẻ.
        """
        groups = math.ceil(queued / self.batch_size)
        return math.ceil(queued / groups) if groups else 1

    # ---- trạng thái ------------------------------------------------------
    @property
    def active_keys(self) -> tuple[str, ...]:
        return tuple(key for key in self.keys if key not in self.disabled)

    def can_start(self) -> bool:
        return bool(self.queue) and len(self.busy) < self.parallelism

    def is_idle(self) -> bool:
        return not self.queue and not self.busy

    def clear(self) -> None:
        self.queue.clear()
        self._reserve.clear()
        self.busy.clear()

    # ---- chọn việc tiếp theo ---------------------------------------------
    def next_assignment(self) -> BulkAssignment[T] | None:
        """Lấy nhóm ảnh kế tiếp cùng key và model; đánh dấu key đang bận."""
        models = self.router.available_models()
        size = self.group_size(len(self.queue))
        for _ in range(len(self.queue)):
            entry = self.queue.popleft()
            choice: tuple[str, str] | None = None
            for model in models:
                key = self._next_key(entry.attempted, model)
                if key is not None:
                    choice = (model, key)
                    break
            if choice is None:
                self.queue.append(entry)
                continue
            entry.attempted.add(choice)
            group = [entry]
            skipped: list[BulkEntry[T]] = []
            while not entry.solo and self.queue and len(group) < size:
                other = self.queue.popleft()
                if other.solo or choice in other.attempted:
                    skipped.append(other)
                else:
                    other.attempted.add(choice)
                    group.append(other)
            self.queue.extendleft(reversed(skipped))
            self.busy.add(choice[1])
            return BulkAssignment(group, choice[1], choice[0])
        return None

    def _next_key(self, attempted: set[tuple[str, str]], model: str) -> str | None:
        if not self.keys:
            return None
        for _ in range(len(self.keys)):
            key = self.keys[self._cursor % len(self.keys)]
            self._cursor += 1
            if (
                key not in self.busy
                and key not in self.disabled
                and (model, key) not in attempted
            ):
                return key
        return None

    def can_retry(self, entry: BulkEntry[T]) -> bool:
        models = self.router.available_models()
        return any(
            key not in self.disabled and (model, key) not in entry.attempted
            for model in models
            for key in self.keys
        )

    def take_unassignable(self) -> list[BulkEntry[T]]:
        """Mục còn lại khi không còn việc nào đang chạy mà vẫn không giao được."""
        if not self.queue or self.busy:
            return []
        entries = list(self.queue)
        self.queue.clear()
        return entries

    # ---- kết quả của một request ---------------------------------------------
    def release(self, api_key: str) -> None:
        self.busy.discard(api_key)

    def record_success(self, model: str, api_key: str) -> None:
        self.router.report_success(model)
        self._strikes.pop(api_key, None)

    def record_failure(
        self,
        entries: list[BulkEntry[T]],
        api_key: str,
        model: str,
        message: str,
    ) -> GroupFailure:
        """Cả nhóm lỗi: ghi nhận nguyên nhân và quyết định cách xử lý tiếp.

        - 503/404: lỗi của model, key giữ nguyên, router đổi model, thử lại cả nhóm.
        - 429: chỉ tính theo (model, key).
        - Timeout, 5xx: model nghỉ; key chỉ bị loại sau vài lần liên tiếp.
        - Mất mạng: key chỉ bị loại sau vài lần liên tiếp, model giữ nguyên.
        - 400/413/422 (nội dung ảnh): không đổ lỗi cho key; nhóm nhiều ảnh được
          tách ra gửi riêng để cô lập ảnh hỏng, ảnh đơn lẻ báo lỗi luôn vì thử
          key/model khác cũng lỗi y như vậy.
        - Chỉ key bị từ chối hoặc lỗi không rõ nguyên nhân mới bị loại ngay.
        """
        kind = self.router.report(model, api_key, message, self.active_keys)
        reject_key = False
        if kind in (FailureKind.KEY_REJECTED, FailureKind.OTHER):
            newly_disabled = self.disable_key(api_key)
            reject_key = newly_disabled and is_key_rejected_error(message)
        elif kind in (FailureKind.SERVER_ERROR, FailureKind.NETWORK):
            self.strike_key(api_key)
        final = False
        if kind is FailureKind.BAD_REQUEST:
            if len(entries) > 1:
                for entry in entries:
                    entry.solo = True
                    # Gửi riêng là một request khác: được dùng lại cặp này.
                    entry.attempted.discard((model, api_key))
            else:
                final = True
        return GroupFailure(kind, reject_key=reject_key, final=final)

    def strike_key(self, api_key: str) -> bool:
        """Tính một lần lỗi tạm thời; trả về True khi key vừa bị bỏ qua."""
        strikes = self._strikes.get(api_key, 0) + 1
        self._strikes[api_key] = strikes
        if strikes >= KEY_STRIKE_LIMIT:
            return self.disable_key(api_key)
        return False

    def disable_key(self, api_key: str) -> bool:
        """Bỏ key khỏi lượt chạy và đưa key dự phòng vào; True nếu mới bỏ."""
        if api_key in self.disabled:
            return False
        self.disabled.add(api_key)
        self._promote_reserve_key()
        return True

    def _promote_reserve_key(self) -> None:
        while self._reserve:
            key = self._reserve.popleft()
            if key in self.disabled:
                continue
            self.keys = (*self.keys, key)
            return
