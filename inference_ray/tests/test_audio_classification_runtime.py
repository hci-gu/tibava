"""Opt-in EAT smoke test; run inside the deployed audio runtime environment."""

import os
from pathlib import Path
import tempfile
import unittest

import numpy as np

from inference_ray.plugins.audio_classification import AudioClassification, AUDIO_CLASSIFICATION_VOCAB


@unittest.skipUnless(os.environ.get("TIBAVA_TEST_EAT_RUNTIME") == "1", "requires the EAT model and runtime")
class AudioClassificationRuntimeTests(unittest.TestCase):
    def test_real_model_executes_on_selected_device(self):
        import soundfile as sf
        import torch

        plugin = AudioClassification()
        plugin.preload()
        self.assertEqual(plugin.device, "cuda:0" if torch.cuda.is_available() else "cpu")
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "tone.wav"
            samples = np.sin(2 * np.pi * 440 * np.arange(32000) / 16000) * 0.1
            sf.write(audio, samples, 16000)
            labels = plugin.classify_segment(audio, {"top_k": 3, "threshold": 0})
        self.assertEqual(len(labels), 3)
        self.assertTrue(set(labels).issubset(set(AUDIO_CLASSIFICATION_VOCAB.values())))


if __name__ == "__main__":
    unittest.main()
