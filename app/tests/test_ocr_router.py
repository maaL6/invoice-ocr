from __future__ import annotations

import unittest

from app.ocr.router import FailureKind, OcrModelRouter, classify_failure

OVERLOAD = (
    'API trả HTTP 503: {"error":{"message":"gemini-3.8-flash is currently '
    'experiencing high demand","code":"service_unavailable"}}'
)
GONE = (
    'API trả HTTP 404: {"error":{"message":"This model models/gemini-2.5-flash '
    'is no longer available to new users."}}'
)
NO_QUOTA = (
    'API trả HTTP 429: {"error":{"message":"Rate limit exceeded for model '
    'gemini-3.1-pro (limit: 0 input tokens per minute on Free Tier)."}}'
)
RATE = "API trả HTTP 429: RESOURCE_EXHAUSTED"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class ClassifyFailureTests(unittest.TestCase):
    def test_classification(self) -> None:
        cases = {
            "API trả HTTP 401: unauthorized": FailureKind.KEY_REJECTED,
            "API trả HTTP 400: API key not valid": FailureKind.KEY_REJECTED,
            OVERLOAD: FailureKind.MODEL_OVERLOADED,
            GONE: FailureKind.MODEL_UNAVAILABLE,
            NO_QUOTA: FailureKind.MODEL_UNAVAILABLE,
            RATE: FailureKind.RATE_LIMITED,
            "Kết quả API không hợp lệ.": FailureKind.BAD_RESPONSE,
            "API trả thiếu ảnh số 3 trong nhóm 4 ảnh.": FailureKind.BAD_RESPONSE,
            "API trả HTTP 500": FailureKind.SERVER_ERROR,
            "API trả HTTP 502: bad gateway": FailureKind.SERVER_ERROR,
            "API không phản hồi trong 90 giây.": FailureKind.SERVER_ERROR,
            'API trả HTTP 400: {"error":{"message":"Unable to process input image."}}': (
                FailureKind.BAD_REQUEST
            ),
            "API trả HTTP 413: payload too large": FailureKind.BAD_REQUEST,
            "Không thể kết nối endpoint: [Errno 8] nodename nor servname": (
                FailureKind.NETWORK
            ),
            "Lỗi không rõ": FailureKind.OTHER,
            "": FailureKind.OTHER,
        }
        for message, expected in cases.items():
            with self.subTest(message=message[:60]):
                self.assertEqual(expected, classify_failure(message))

    def test_wrong_endpoint_404_is_not_a_model_problem(self) -> None:
        self.assertEqual(
            FailureKind.OTHER, classify_failure("API trả HTTP 404: Not Found")
        )


class OcrModelRouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _Clock()
        self.router = OcrModelRouter(
            ("m-8", "m-7", "m-6"), cooldown_seconds=300, clock=self.clock
        )

    def test_starts_on_primary_model(self) -> None:
        self.assertEqual("m-8", self.router.current_model())
        self.assertFalse(self.router.is_fallback("m-8"))
        self.assertTrue(self.router.is_fallback("m-7"))

    def test_overload_switches_to_next_model_then_returns_after_cooldown(self) -> None:
        kind = self.router.report("m-8", "k1", OVERLOAD, ("k1", "k2"))
        self.assertEqual(FailureKind.MODEL_OVERLOADED, kind)
        self.assertEqual("m-7", self.router.current_model())
        self.clock.now += 299
        self.assertEqual("m-7", self.router.current_model())
        self.clock.now += 2
        self.assertEqual("m-8", self.router.current_model())

    def test_repeated_reports_from_parallel_requests_switch_only_once(self) -> None:
        for key in ("k1", "k2", "k3"):
            self.router.report("m-8", key, OVERLOAD, ("k1", "k2", "k3"))
        self.assertEqual("m-7", self.router.current_model())
        self.router.report("m-7", "k1", OVERLOAD, ("k1", "k2", "k3"))
        self.assertEqual("m-6", self.router.current_model())

    def test_unavailable_model_is_dropped_for_the_session(self) -> None:
        self.router.report("m-8", "k1", GONE, ("k1",))
        self.clock.now += 10_000
        self.assertEqual("m-7", self.router.current_model())

    def test_generic_429_only_switches_when_every_key_is_limited(self) -> None:
        keys = ("k1", "k2")
        self.router.report("m-8", "k1", RATE, keys)
        self.assertEqual("m-8", self.router.current_model())
        self.router.report("m-8", "k2", RATE, keys)
        self.assertEqual("m-7", self.router.current_model())

    def test_success_clears_cooldown_and_rate_limit_marks(self) -> None:
        self.router.report("m-8", "k1", RATE, ("k1", "k2"))
        self.router.report_success("m-8")
        self.router.report("m-8", "k2", RATE, ("k1", "k2"))
        self.assertEqual("m-8", self.router.current_model())
        self.router.report("m-8", "k1", OVERLOAD, ("k1", "k2"))
        self.router.report_success("m-8")
        self.assertEqual("m-8", self.router.current_model())

    def test_key_network_bad_request_and_other_errors_never_move_the_model(self) -> None:
        for message in (
            "API trả HTTP 401: x",
            "API trả HTTP 400: Unable to process input image",
            "Không thể kết nối endpoint: dns",
            "Lỗi không rõ",
        ):
            self.router.report("m-8", "k1", message, ("k1",))
        self.assertEqual("m-8", self.router.current_model())

    def test_timeout_and_server_errors_cool_the_model_like_overload(self) -> None:
        for message in ("API không phản hồi trong 90 giây.", "API trả HTTP 500"):
            router = OcrModelRouter(("m-8", "m-7"), clock=self.clock)
            kind = router.report("m-8", "k1", message, ("k1", "k2"))
            self.assertEqual(FailureKind.SERVER_ERROR, kind)
            self.assertEqual("m-7", router.current_model())

    def test_when_everything_is_cooling_returns_the_one_recovering_first(self) -> None:
        self.router.report("m-8", "k", OVERLOAD, ("k",))
        self.clock.now += 50
        self.router.report("m-7", "k", OVERLOAD, ("k",))
        self.clock.now += 50
        self.router.report("m-6", "k", OVERLOAD, ("k",))
        self.assertEqual("m-8", self.router.current_model())

    def test_all_unavailable_falls_back_to_primary(self) -> None:
        for model in ("m-8", "m-7", "m-6"):
            self.router.report(model, "k", GONE, ("k",))
        self.assertEqual("m-8", self.router.current_model())

    def test_available_models_skip_cooling_and_unavailable_ones(self) -> None:
        self.assertEqual(["m-8", "m-7", "m-6"], self.router.available_models())
        self.router.report("m-8", "k", OVERLOAD, ("k",))
        self.router.report("m-7", "k", GONE, ("k",))
        self.assertEqual(["m-6"], self.router.available_models())
        self.clock.now += 301
        self.assertEqual(["m-8", "m-6"], self.router.available_models())

    def test_available_models_never_empty_while_something_is_usable(self) -> None:
        for model in ("m-8", "m-7", "m-6"):
            self.router.report(model, "k", OVERLOAD, ("k",))
        self.assertEqual(["m-8"], self.router.available_models())

    def test_chain_is_deduplicated_and_never_empty(self) -> None:
        router = OcrModelRouter(("a", "", "a", "b"), clock=self.clock)
        self.assertEqual(("a", "b"), router.models)
        self.assertEqual("", OcrModelRouter((), clock=self.clock).current_model())


if __name__ == "__main__":
    unittest.main()
