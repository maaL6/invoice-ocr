from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

from PySide6.QtCore import QObject, QRunnable, Signal, Slot


class BackgroundTaskSignals(QObject):
    succeeded = Signal(str, object)
    failed = Signal(str, str)
    finished = Signal(str)


class BackgroundTask(QRunnable):
    """Chạy một hàm thuần dữ liệu ngoài luồng giao diện."""

    def __init__(
        self, work: Callable[[], object], signal_parent: QObject | None = None
    ) -> None:
        super().__init__()
        # PySide có thể thu hồi QObject chứa signal trước khi hàm Python phát
        # signal cuối cùng nếu QRunnable tự xóa. MainWindow giữ và giải phóng
        # task sau signal ``finished`` nên tắt cơ chế tự xóa ở đây.
        self.setAutoDelete(False)
        self.task_id = str(uuid4())
        self.work = work
        self.signals = BackgroundTaskSignals(signal_parent)

    @Slot()
    def run(self) -> None:
        try:
            result = self.work()
        except Exception as error:
            self.signals.failed.emit(self.task_id, str(error))
        else:
            self.signals.succeeded.emit(self.task_id, result)
        finally:
            self.signals.finished.emit(self.task_id)
