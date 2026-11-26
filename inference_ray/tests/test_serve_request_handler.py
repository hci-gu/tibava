import asyncio
import importlib.util
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


# Exercise the request handler itself, without starting a Ray cluster.
with patch("ray.serve.deployment", side_effect=lambda cls: cls):
    spec = importlib.util.spec_from_file_location(
        "serve_request_handler", Path(__file__).resolve().parents[1] / "src/inference_ray/main.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


def request():
    return SimpleNamespace(json=AsyncMock(return_value={
        "inputs": {"video": "input-id"}, "parameters": {"fps": 25},
    }))


class ServeRequestHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_and_data_loading_leave_event_loop_responsive(self):
        release = threading.Event()
        thread_ids = []

        def infer(*args, **kwargs):
            thread_ids.append(threading.get_ident())
            release.wait(2)
            return {"faces": SimpleNamespace(id="result-id")}

        manager = Mock()
        manager.load.side_effect = lambda value: thread_ids.append(threading.get_ident()) or value
        handler = module.Deployment(Mock(side_effect=infer), manager)
        pending = asyncio.create_task(handler(request()))
        try:
            await asyncio.sleep(0.05)
            self.assertFalse(pending.done(), "Inference blocked the event loop instead of yielding")
        finally:
            release.set()
        self.assertEqual(await pending, {"faces": "result-id"})
        self.assertTrue(thread_ids)
        self.assertNotIn(threading.get_ident(), thread_ids)

    async def test_requests_do_not_use_the_same_model_concurrently(self):
        active = 0
        peak = 0

        def infer(*args, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            time.sleep(0.03)
            active -= 1
            return {}

        handler = module.Deployment(Mock(side_effect=infer), Mock())
        await asyncio.gather(*(handler(request()) for _ in range(3)))
        self.assertEqual(peak, 1)

    async def test_cancelled_request_does_not_release_a_running_model(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def infer(*args, **kwargs):
            calls.append(True)
            started.set()
            release.wait(2)
            return {}

        handler = module.Deployment(Mock(side_effect=infer), Mock())
        first = asyncio.create_task(handler(request()))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            first.cancel()
            second = asyncio.create_task(handler(request()))
            await asyncio.sleep(0.05)
            self.assertEqual(len(calls), 1)
            self.assertFalse(first.done())
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertEqual(await second, {})
        self.assertEqual(len(calls), 2)

    async def test_model_errors_propagate_and_next_request_can_run(self):
        plugin = Mock(side_effect=[ValueError("invalid input"), {}])
        handler = module.Deployment(plugin, Mock())
        with self.assertRaisesRegex(ValueError, "invalid input"):
            await handler(request())
        self.assertEqual(await handler(request()), {})
