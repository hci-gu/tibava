import importlib.util
from pathlib import Path
import unittest
import yaml
import tempfile
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("prepare_cuda_deploy", Path(__file__).resolve().parents[1] / "prepare-cuda-deploy.py")
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


class CudaRuntimeIsolationTests(unittest.TestCase):
    def test_transitive_torch_plugins_select_the_matching_cuda_libraries(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "runtime.yml"
            prepare.main(root / "deploy.cuda.yml", output)
            apps = {a["name"]: a for a in yaml.safe_load(output.read_text())["applications"]}
        for name in ("text_ner", "text_pos", "nano_ocr_video"):
            with self.subTest(plugin=name):
                app = apps[name]
                runtime = app["deployments"][0]["ray_actor_options"].get("runtime_env", app.get("runtime_env"))
                self.assertIn("torch==2.11.0", runtime["pip"])
                self.assertEqual(runtime["env_vars"]["LD_LIBRARY_PATH"], prepare.TORCH_CUDA_LIBRARIES)

    def test_all_cuda_plugins_use_shared_handler_and_safe_scaling_intervals(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "runtime.yml"
            prepare.main(root / "deploy.cuda.yml", output)
            applications = yaml.safe_load(output.read_text())["applications"]
        self.assertTrue(applications)
        for application in applications:
            with self.subTest(plugin=application["name"]):
                self.assertEqual(application["import_path"], "inference_ray.main:app_builder")
                for deployment in application["deployments"]:
                    scaling = deployment["autoscaling_config"]
                    self.assertGreaterEqual(scaling["downscale_delay_s"], 2 * scaling["metrics_interval_s"])
                    self.assertGreaterEqual(scaling["downscale_delay_s"], 60)

    def test_scale_down_waits_for_fresh_metrics_and_preserves_configured_delay(self):
        for interval, delay, expected in ((1, 60, 60), (10, 5, 20)):
            with self.subTest(interval=interval), tempfile.TemporaryDirectory() as directory:
                source, output = Path(directory) / "source.yml", Path(directory) / "output.yml"
                source.write_text(yaml.safe_dump({"applications": [{
                    "name": "detector", "deployments": [{"name": "Deployment", "autoscaling_config": {
                        "min_replicas": 0, "max_replicas": 4,
                        "metrics_interval_s": interval, "downscale_delay_s": delay,
                    }}],
                }]}))
                prepare.main(source, output)
                scaling = yaml.safe_load(output.read_text())["applications"][0]["deployments"][0]["autoscaling_config"]
                self.assertEqual(scaling["downscale_delay_s"], expected)
                self.assertEqual(scaling["metrics_interval_s"], interval)

    def test_ollama_endpoint_and_model_can_be_configured(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(prepare.os.environ, {
            "TIBAVA_OLLAMA_URL": "http://host.docker.internal:11434",
            "TIBAVA_OLLAMA_MODEL": "gemma4:e4b",
        }):
            source, output = Path(directory) / "source.yml", Path(directory) / "output.yml"
            source.write_text(yaml.safe_dump({"applications": [
                {"name": "vllm_ollama", "args": {"model": "vllm_ollama"}},
                {"name": "other", "args": {"params": {"model": "unchanged"}}},
            ]}))
            prepare.main(source, output)
            apps = yaml.safe_load(output.read_text())["applications"]
        self.assertEqual(apps[0]["args"]["params"], {
            "ollama_url": "http://host.docker.internal:11434", "model": "gemma4:e4b",
        })
        self.assertEqual(apps[1]["args"]["params"], {"model": "unchanged"})

    def test_deployment_files_keep_eat_isolated_and_upstream_apps_present(self):
        root = Path(__file__).resolve().parents[1]
        for filename in ("deploy.yml", "deploy.cuda.yml"):
            with self.subTest(filename=filename):
                config = yaml.safe_load((root / filename).read_text())
                apps = {application["name"]: application for application in config["applications"]}
                self.assertEqual(len(apps), len(config["applications"]))
                eat = apps["audio_classification"]["deployments"][0]["ray_actor_options"]["runtime_env"]
                version = "2.11.0" if filename == "deploy.cuda.yml" else "2.6.0"
                self.assertIn(f"torch=={version}", eat["pip"])
                self.assertIn(f"torchaudio=={version}", eat["pip"])
                self.assertIn("timm==0.9.2", eat["pip"])
                if filename == "deploy.cuda.yml":
                    self.assertIn("torchvision==0.26.0", eat["pip"])
                    prepare.prepare_runtime_env(eat)
                    self.assertEqual(eat["env_vars"]["LD_LIBRARY_PATH"], prepare.TORCH_CUDA_LIBRARIES)
                for name in ("movie_pattern_intensify", "movie_pattern_shot_reverse_shot", "movie_pattern_opposition", "movie_pattern_frameshare", "vllm_ollama"):
                    self.assertEqual(apps[name]["args"]["model"], name)

    def test_eat_does_not_inherit_torch_211_library_override(self):
        runtime = {"pip": ["torch==2.6.0", "torchaudio==2.6.0", "timm==0.9.2"]}
        prepare.prepare_runtime_env(runtime)
        self.assertNotIn("LD_LIBRARY_PATH", runtime.get("env_vars", {}))

    def test_speechbrain_audio_libraries_match_torch(self):
        config = yaml.safe_load((Path(__file__).resolve().parents[1] / "deploy.cuda.yml").read_text())
        for app in config["applications"]:
            if app["name"] in ("audio_emotion", "audio_gender"):
                with self.subTest(plugin=app["name"]):
                    packages = app["deployments"][0]["ray_actor_options"]["runtime_env"]["pip"]
                    self.assertIn("torch==2.11.0", packages)
                    self.assertIn("torchaudio==2.11.0", packages)

    def test_image_torch_keeps_its_cuda_libraries(self):
        runtime = {"pip": ["torch==2.11.0"]}
        prepare.prepare_runtime_env(runtime)
        self.assertEqual(runtime["env_vars"]["LD_LIBRARY_PATH"], prepare.TORCH_CUDA_LIBRARIES)

    def test_onnx_keeps_image_cuda12_path(self):
        runtime = {"pip": ["torch==2.11.0", "onnxruntime-gpu==1.21.1"]}
        prepare.prepare_runtime_env(runtime)
        self.assertNotIn("LD_LIBRARY_PATH", runtime.get("env_vars", {}))
