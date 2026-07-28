from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot
from PySide6.QtWidgets import QApplication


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


class BackgroundDispatchMixin:
    """Điều phối BackgroundTask dùng chung cho các cửa sổ chính.

    Lớp sử dụng gọi ``_init_background_dispatch`` trong ``__init__`` rồi dùng
    ``_start_background``; ghi đè ``_drop_background_results`` nếu cần chặn
    callback muộn (ví dụ cờ ``_closing`` của OCR Lab khi đóng cửa sổ).
    """

    def _init_background_dispatch(self) -> None:
        self._thread_pool = QThreadPool.globalInstance()
        self._background_tasks: dict[str, BackgroundTask] = {}
        self._background_callbacks: dict[
            str, tuple[Callable[[object], None], Callable[[str], None]]
        ] = {}

    def _drop_background_results(self) -> bool:
        return False

    def _start_background(
        self,
        work: Callable[[], object],
        succeeded: Callable[[object], None],
        failed: Callable[[str], None],
    ) -> None:
        task = BackgroundTask(work, QApplication.instance())
        self._background_tasks[task.task_id] = task
        self._background_callbacks[task.task_id] = (succeeded, failed)
        task.signals.succeeded.connect(self._background_succeeded)
        task.signals.failed.connect(self._background_failed)
        task.signals.finished.connect(self._background_finished)
        self._thread_pool.start(task)

    def _background_succeeded(self, task_id: str, result: object) -> None:
        if self._drop_background_results():
            return
        callbacks = self._background_callbacks.get(task_id)
        if callbacks is not None:
            callbacks[0](result)

    def _background_failed(self, task_id: str, message: str) -> None:
        if self._drop_background_results():
            return
        callbacks = self._background_callbacks.get(task_id)
        if callbacks is not None:
            callbacks[1](message)

    def _background_finished(self, task_id: str) -> None:
        self._background_callbacks.pop(task_id, None)
        task = self._background_tasks.pop(task_id, None)
        if task is not None:
            task.signals.deleteLater()
