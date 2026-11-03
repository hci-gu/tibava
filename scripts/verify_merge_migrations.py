"""Verify the upstream merge on disposable SQLite databases only.

Run with --upgrade to start at main's visualization migration, or
--upgrade-audio to start at the audio branch; omit for a fresh DB.
Requires the backend dependencies, but never connects to the application DB.
"""
import os
from pathlib import Path
import sys


root = Path(__file__).resolve().parents[1]
for source in (
    "backend/src/backend", "analyser/src", "inference_ray/src",
    "packages/tibava_data/src", "packages/tibava_interface/src", "packages/tibava_utils/src",
):
    sys.path.insert(0, str(root / source))
os.environ["DJANGO_SETTINGS_MODULE"] = "tibava.settings"
os.environ["DB_ENGINE"] = "django.db.backends.sqlite3"
os.environ["DB_NAME"] = ":memory:"

import django
django.setup()

from django.db import connection
from django.db.migrations.executor import MigrationExecutor

executor = MigrationExecutor(connection)
upgrade = "--upgrade" in sys.argv or "--upgrade-audio" in sys.argv
audio_branch = "--upgrade-audio" in sys.argv
if upgrade:
    fork = [("backend", "0031_restore_fork_user_defaults" if audio_branch else "0031_spatial_result_types")]
    executor.migrate(fork)
    apps = executor.loader.project_state(fork).apps
    user = apps.get_model("backend", "TibavaUser").objects.create(
        username="migration-check", allowance=27, max_video_size=123456789,
    )
    batch = apps.get_model("backend", "VideoBatch").objects.create(owner_id=user.pk, name="Preserved batch")
    user_id, batch_id = user.pk, batch.pk
    video = apps.get_model("backend", "Video").objects.create(owner_id=user_id, name="Preserved video", ext=".mp4")
    run = apps.get_model("backend", "PluginRun").objects.create(video_id=video.pk, type="face_clustering")
    codes = ["B", "K"] if audio_branch else ["BB", "KP", "SP"]
    results = [apps.get_model("backend", "PluginRunResult").objects.create(
        plugin_run_id=run.pk, name=code, type=code,
    ) for code in codes]
    result_ids = [result.pk for result in results]
    if not audio_branch:
        export = apps.get_model("backend", "VideoVisualizationExport").objects.create(
            owner_id=user_id, video_id=video.pk, configuration={"version": 2, "layers": []}, status="done",
        )
        export_id = export.pk

executor = MigrationExecutor(connection)
leaves = executor.loader.graph.leaf_nodes()
executor.migrate(leaves)
apps = executor.loader.project_state(leaves).apps
user_model = apps.get_model("backend", "TibavaUser")
if upgrade:
    user = user_model.objects.get(pk=user_id)
    assert (user.allowance, user.max_video_size) == (27, 123456789)
    assert user.max_plugin_runs == -1
    assert apps.get_model("backend", "VideoBatch").objects.get(pk=batch_id).name == "Preserved batch"
    result_model = apps.get_model("backend", "PluginRunResult")
    assert [result_model.objects.get(pk=identifier).type for identifier in result_ids] == codes
    if not audio_branch:
        export = apps.get_model("backend", "VideoVisualizationExport").objects.get(pk=export_id)
        assert export.status == "done" and export.configuration == {"version": 2, "layers": []}
else:
    user = user_model.objects.create(username="fresh-check")
    assert user.allowance == 10
    assert user.max_video_size == 10 * 1024**3
assert len(executor.loader.graph.leaf_nodes("backend")) == 1
print("Branch upgrade preserves records, result codes and quotas" if upgrade else "Fresh migration passes")
