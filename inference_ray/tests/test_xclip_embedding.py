import io
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from tibava_data import ImageEmbeddings, VideoData, VideoTemporalEmbeddings
from inference_ray.plugins.xclip_embedding import XClipVideoEmbedding


class XClipWindowTests(unittest.TestCase):
    def test_short_full_and_partial_windows(self):
        for count in (1, 8, 9):
            with self.subTest(frames=count):
                video = VideoData(ext="mp4")
                video.open_video = Mock(return_value=io.BytesIO())
                plugin = XClipVideoEmbedding()
                plugin.model = object()
                plugin.input_name = "image"
                plugin.output_names = ["video", "image"]
                plugin.session = Mock()
                plugin.session.run.return_value = [np.zeros((1, 8, 4)), np.zeros((1, 4))]
                plugin.preprocess = lambda image, *_: image
                plugin.update_callbacks = Mock()
                frames = [{"frame": np.full((3, 2, 2), i), "time": i / 2,
                           "index": i, "ref_id": str(i)} for i in range(count)]
                decoder = Mock()
                decoder._fps, decoder._duration = 2, count / 2
                decoder.__iter__ = Mock(return_value=iter(frames))
                manager = Mock()
                manager.create_data.side_effect = [ImageEmbeddings(), VideoTemporalEmbeddings()]
                with patch.dict(sys.modules, {"onnx": SimpleNamespace(), "onnxruntime": SimpleNamespace()}), patch(
                    "inference_ray.plugins.xclip_embedding.VideoDecoder", return_value=decoder
                ):
                    result = plugin.call({"video": video}, manager,
                                         {"fps": 2, "batch_size": 8, "crop_size": [2, 2]})
                calls = plugin.session.run.call_args_list
                self.assertEqual(len(calls), (count + 7) // 8)
                for call in calls:
                    self.assertEqual(call.args[1]["image"].shape, (1, 8, 3, 2, 2))
                last_window = calls[-1].args[1]["image"][0]
                self.assertTrue(np.all(last_window[-1] == count - 1))
                embeddings = result["video_features"].embeddings
                self.assertEqual(embeddings[-1].delta_time, ((count - 1) % 8 + 1) / 2)
                self.assertTrue(all(0 <= c.kwargs["progress"] <= 1
                                    for c in plugin.update_callbacks.call_args_list))


if __name__ == "__main__":
    unittest.main()
