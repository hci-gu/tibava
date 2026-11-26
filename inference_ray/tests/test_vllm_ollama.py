import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from tibava_data import AnnotationData, ImageData, ImagesData, Shot, ShotsData
from inference_ray.plugins.vllm_ollama import VLLMOllama


class OllamaConfigurationTests(unittest.TestCase):
    def test_installed_configured_model_is_reused_without_pulling(self):
        client = Mock()
        client.chat.return_value = {"message": {"content": "A person talking"}}
        client_factory = Mock(return_value=client)
        images = ImagesData(images=[ImageData(time=0.5)])
        images.load_image = Mock(return_value=np.zeros((4, 4, 3), dtype=np.uint8))
        manager = Mock()
        manager.create_data.return_value = AnnotationData()
        with patch.dict(sys.modules, {"ollama": SimpleNamespace(Client=client_factory, ResponseError=RuntimeError)}), patch.dict(
            VLLMOllama._default_config
        ):
            plugin = VLLMOllama({"ollama_url": "http://test-ollama:11434", "model": "gemma4:e4b"})
            result = plugin.call({"input": images, "shots": ShotsData(shots=[Shot(start=0, end=1)])},
                                 manager, {"query_term": "Describe the scene"})
        client_factory.assert_called_once_with(host="http://test-ollama:11434")
        client.show.assert_called_once_with("gemma4:e4b")
        client.pull.assert_not_called()
        self.assertEqual(client.chat.call_args.kwargs["model"], "gemma4:e4b")
        self.assertEqual(result["annotations"].annotations[0].labels, ["A person talking"])

    def test_missing_model_is_pulled_but_other_service_errors_propagate(self):
        class ResponseError(Exception):
            def __init__(self, status_code):
                self.status_code = status_code

        for status in (404, 503):
            with self.subTest(status=status):
                client = Mock()
                client.show.side_effect = ResponseError(status)
                manager = Mock()
                manager.create_data.return_value = AnnotationData()
                with patch.dict(sys.modules, {"ollama": SimpleNamespace(
                    Client=Mock(return_value=client), ResponseError=ResponseError,
                )}), patch.dict(VLLMOllama._default_config):
                    plugin = VLLMOllama({"model": "gemma4:e4b"})
                    inputs = {"input": ImagesData(), "shots": ShotsData()}
                    if status == 404:
                        plugin.call(inputs, manager, {"query_term": "Describe the scene"})
                        client.pull.assert_called_once_with("gemma4:e4b")
                    else:
                        with self.assertRaises(ResponseError):
                            plugin.call(inputs, manager, {"query_term": "Describe the scene"})
                        client.pull.assert_not_called()
                        self.assertIsNone(plugin.ollama_client)


if __name__ == "__main__":
    unittest.main()
