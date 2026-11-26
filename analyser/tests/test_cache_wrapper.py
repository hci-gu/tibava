import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from analyser.server import AnalyserCacheWrapper


class AnalyserCacheWrapperTests(unittest.TestCase):
    def test_disabled_cache_runs_inference(self):
        plugin = Mock(return_value={"output": "result-id"})
        wrapper = AnalyserCacheWrapper(plugin, None)
        inputs = {"video": SimpleNamespace(id="video-id")}
        manager = Mock()

        result = wrapper("example", inputs, {}, manager, None)

        self.assertEqual(result, {"output": "result-id"})
        plugin.assert_called_once_with(
            plugin="example", inputs=inputs, data_manager=manager,
            parameters={}, callbacks=None,
        )

    def test_disabled_cache_rejects_failed_inference(self):
        wrapper = AnalyserCacheWrapper(Mock(return_value=None), None)
        self.assertIsNone(wrapper("example", {}, {}, Mock(), None))


if __name__ == "__main__":
    unittest.main()
