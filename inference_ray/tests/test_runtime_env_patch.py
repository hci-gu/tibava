import importlib.util
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location(
    "runtime_env_patch", Path(__file__).resolve().parents[1] / "patch-runtime-env-cache.py"
)
runtime_patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime_patch)


class RuntimeEnvironmentPatchTests(unittest.TestCase):
    def test_uv_command_targets_replica_python_and_patch_is_idempotent(self):
        source = '''def command(python, requirements_file):
        return [
            python, "-m", "uv", "pip",
            "install",
            "-r",
            requirements_file,
        ]
'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "uv.py"
            path.write_text(source)
            runtime_patch.patch_uv_installer(path)
            patched = path.read_text()
            runtime_patch.patch_uv_installer(path)
            self.assertEqual(path.read_text(), patched)
            namespace = {}
            exec(compile(patched, str(path), "exec"), namespace)
            command = namespace["command"]("/replica/bin/python", "/requirements.txt")
        self.assertEqual(command[command.index("--python") + 1], "/replica/bin/python")

    def test_unknown_ray_source_fails_instead_of_silently_skipping_fix(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "uv.py"
            path.write_text("changed upstream implementation")
            with self.assertRaises(RuntimeError):
                runtime_patch.patch_uv_installer(path)


if __name__ == "__main__":
    unittest.main()
