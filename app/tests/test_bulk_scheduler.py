from __future__ import annotations

import unittest

from app.ocr.bulk_scheduler import (
    KEY_STRIKE_LIMIT,
    BulkOcrScheduler,
    first_untried_pair,
)
from app.ocr.router import FailureKind, OcrModelRouter

OVERLOAD = 'API trả HTTP 503: {"error":{"message":"high demand"}}'
TIMEOUT = "API không phản hồi trong 90 giây."
BAD_IMAGE = 'API trả HTTP 400: {"error":{"message":"Unable to process input image."}}'
KEY_BAD = "API trả HTTP 401: unauthorized"


def make(
    items: int = 0,
    *,
    keys=("k1", "k2"),
    reserve=(),
    batch=1,
    parallelism=2,
    models=("m-8", "m-7"),
) -> BulkOcrScheduler[str]:
    scheduler: BulkOcrScheduler[str] = BulkOcrScheduler(
        OcrModelRouter(models),
        keys=keys,
        reserve_keys=reserve,
        batch_size=batch,
        parallelism=parallelism,
    )
    for index in range(items):
        scheduler.add(f"img{index}")
    return scheduler


def names(entries) -> list[str]:
    return [entry.item for entry in entries]


class GroupingTests(unittest.TestCase):
    def test_groups_are_even_and_never_exceed_batch_size(self) -> None:
        scheduler = make(9, keys=("k1", "k2", "k3"), batch=4, parallelism=3)
        sizes = []
        while scheduler.can_start():
            assignment = scheduler.next_assignment()
            assert assignment is not None
            sizes.append(len(assignment.entries))
        self.assertEqual([3, 3, 3], sizes)

    def test_five_images_split_three_and_two(self) -> None:
        scheduler = make(5, batch=4, parallelism=2)
        first = scheduler.next_assignment()
        second = scheduler.next_assignment()
        assert first is not None and second is not None
        self.assertEqual([3, 2], [len(first.entries), len(second.entries)])

    def test_assignment_marks_key_busy_and_respects_parallelism(self) -> None:
        scheduler = make(5, batch=1, parallelism=2)
        one = scheduler.next_assignment()
        two = scheduler.next_assignment()
        assert one is not None and two is not None
        self.assertNotEqual(one.api_key, two.api_key)
        self.assertEqual({one.api_key, two.api_key}, scheduler.busy)
        self.assertFalse(scheduler.can_start())
        scheduler.release(one.api_key)
        self.assertTrue(scheduler.can_start())

    def test_group_count(self) -> None:
        self.assertEqual(2, make(5, batch=4).group_count())
        self.assertEqual(0, make(0, batch=4).group_count())


class FailureHandlingTests(unittest.TestCase):
    def test_overload_cools_model_keeps_key_and_retries_whole_group(self) -> None:
        scheduler = make(3, batch=4)
        assignment = scheduler.next_assignment()
        assert assignment is not None
        failure = scheduler.record_failure(
            assignment.entries, assignment.api_key, assignment.model, OVERLOAD
        )
        self.assertIs(FailureKind.MODEL_OVERLOADED, failure.kind)
        self.assertFalse(failure.reject_key or failure.final)
        self.assertEqual(set(), scheduler.disabled)
        self.assertTrue(all(scheduler.can_retry(e) for e in assignment.entries))
        self.assertEqual(["m-7"], scheduler.router.available_models())

    def test_rejected_key_is_disabled_and_flagged_for_saving_once(self) -> None:
        scheduler = make(1, keys=("k1",), reserve=("k2",))
        assignment = scheduler.next_assignment()
        assert assignment is not None
        failure = scheduler.record_failure(assignment.entries, "k1", "m-8", KEY_BAD)
        self.assertTrue(failure.reject_key)
        self.assertEqual({"k1"}, scheduler.disabled)
        # Key dự phòng được đưa vào thay chỗ.
        self.assertEqual(("k1", "k2"), scheduler.keys)
        again = scheduler.record_failure(assignment.entries, "k1", "m-8", KEY_BAD)
        self.assertFalse(again.reject_key)

    def test_timeout_cools_model_and_key_survives_one_strike(self) -> None:
        scheduler = make(1)
        assignment = scheduler.next_assignment()
        assert assignment is not None
        failure = scheduler.record_failure(
            assignment.entries, assignment.api_key, "m-8", TIMEOUT
        )
        self.assertIs(FailureKind.SERVER_ERROR, failure.kind)
        self.assertEqual(set(), scheduler.disabled)
        self.assertEqual(["m-7"], scheduler.router.available_models())

    def test_key_is_dropped_only_after_consecutive_transient_failures(self) -> None:
        scheduler = make(0, keys=("k1", "k2"))
        for _ in range(KEY_STRIKE_LIMIT - 1):
            self.assertFalse(scheduler.strike_key("k1"))
        self.assertNotIn("k1", scheduler.disabled)
        self.assertTrue(scheduler.strike_key("k1"))
        self.assertIn("k1", scheduler.disabled)
        # Chưa từng bị ghi vào cấu hình: strike không bao giờ đánh dấu reject.

    def test_success_resets_the_strike_count(self) -> None:
        scheduler = make(0)
        scheduler.strike_key("k1")
        scheduler.record_success("m-8", "k1")
        self.assertFalse(scheduler.strike_key("k1"))
        self.assertNotIn("k1", scheduler.disabled)

    def test_bad_image_in_group_splits_into_solo_entries(self) -> None:
        scheduler = make(3, batch=4)
        assignment = scheduler.next_assignment()
        assert assignment is not None
        failure = scheduler.record_failure(
            assignment.entries, assignment.api_key, assignment.model, BAD_IMAGE
        )
        self.assertIs(FailureKind.BAD_REQUEST, failure.kind)
        self.assertFalse(failure.final)
        self.assertEqual(set(), scheduler.disabled)
        self.assertTrue(all(e.solo for e in assignment.entries))
        for entry in assignment.entries:
            scheduler.requeue(entry)
        scheduler.release(assignment.api_key)
        sizes = []
        while scheduler.queue:
            nxt = scheduler.next_assignment()
            assert nxt is not None
            sizes.append(len(nxt.entries))
            scheduler.release(nxt.api_key)
        self.assertEqual([1, 1, 1], sizes)

    def test_bad_single_image_is_final_and_does_not_burn_keys(self) -> None:
        scheduler = make(1)
        assignment = scheduler.next_assignment()
        assert assignment is not None
        failure = scheduler.record_failure(
            assignment.entries, assignment.api_key, assignment.model, BAD_IMAGE
        )
        self.assertTrue(failure.final)
        self.assertEqual(set(), scheduler.disabled)


class QueueEdgeTests(unittest.TestCase):
    def test_entries_without_any_untried_pair_are_returned_when_idle(self) -> None:
        scheduler = make(1, keys=("k1",), models=("m-8",))
        assignment = scheduler.next_assignment()
        assert assignment is not None
        scheduler.release(assignment.api_key)
        for entry in assignment.entries:
            self.assertFalse(scheduler.can_retry(entry))
            scheduler.requeue(entry)
        self.assertIsNone(scheduler.next_assignment())
        self.assertEqual(["img0"], names(scheduler.take_unassignable()))
        self.assertTrue(scheduler.is_idle())

    def test_nothing_is_taken_while_a_request_is_still_running(self) -> None:
        scheduler = make(2, keys=("k1",), batch=1, parallelism=1)
        assignment = scheduler.next_assignment()
        assert assignment is not None
        self.assertEqual([], scheduler.take_unassignable())
        self.assertFalse(scheduler.is_idle())

    def test_disabled_keys_are_never_chosen(self) -> None:
        scheduler = make(3, keys=("bad", "good"), batch=1, parallelism=2)
        scheduler.disable_key("bad")
        assignment = scheduler.next_assignment()
        assert assignment is not None
        self.assertEqual("good", assignment.api_key)
        self.assertEqual(("good",), scheduler.active_keys)

    def test_clear_empties_queue_and_busy(self) -> None:
        scheduler = make(3)
        scheduler.next_assignment()
        scheduler.clear()
        self.assertTrue(scheduler.is_idle())


class FirstUntriedPairTests(unittest.TestCase):
    def test_prefers_model_order_then_keys(self) -> None:
        attempted = {("m-8", "k1")}
        self.assertEqual(
            ("m-8", "k2"), first_untried_pair(["m-8", "m-7"], ["k1", "k2"], attempted)
        )
        attempted.add(("m-8", "k2"))
        self.assertEqual(
            ("m-7", "k1"), first_untried_pair(["m-8", "m-7"], ["k1", "k2"], attempted)
        )

    def test_none_when_everything_was_tried(self) -> None:
        attempted = {("m", "k")}
        self.assertIsNone(first_untried_pair(["m"], ["k"], attempted))


if __name__ == "__main__":
    unittest.main()
