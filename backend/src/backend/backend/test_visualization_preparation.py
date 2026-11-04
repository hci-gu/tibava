import json
import tempfile
from unittest.mock import patch

from celery.exceptions import Retry
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from backend.models import ClusterTimelineItem, PluginRun, PluginRunResult, Timeline, Video, VideoVisualizationExport
from backend.tasks.video_visualization import prepare_visualization_export
from backend.utils.spatial_results import save_spatial_result
from backend.utils.visualization_export import export_directory
from tibava_data import DataManager


class VisualizationPreparationTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        override = override_settings(DATA_OUTPUT_PATH=self.directory.name, DATA_CACHE_ROOT=self.directory.name)
        override.enable()
        self.addCleanup(override.disable)
        self.user = get_user_model().objects.create(username="auto-overlay-owner")
        self.video = Video.objects.create(owner=self.user, name="Demo", duration=10, ext=".mp4")
        self.client.force_login(self.user)

    def job(self, plugins=None):
        return VideoVisualizationExport.objects.create(video=self.video, owner=self.user, configuration={
            "plugins": plugins or ["body_pose"], "preparation": {"runs": {}, "message": "Checking analysis results"},
        })

    def advance(self, job, waiting=False):
        with patch("backend.plugin_manager.run_plugin.apply_async") as plugins, patch(
            "backend.tasks.video_visualization.render_visualization_export.apply_async"
        ) as render, self.captureOnCommitCallbacks(execute=True):
            if waiting:
                with self.assertRaises(Retry):
                    prepare_visualization_export(job.id.hex)
            else:
                prepare_visualization_export(job.id.hex)
        job.refresh_from_db()
        return plugins, render

    def pose(self, run, empty=False):
        save_spatial_result(run, "body_pose", [] if empty else [{
            "time": 1, "delta_time": 0.5, "bbox": [0.1, 0.1, 0.3, 0.8], "keypoints": [[0.2, 0.2, 1]] * 17,
        }])
        run.status = PluginRun.STATUS_DONE
        run.save()

    @patch("backend.views.video_visualization.prepare_visualization_export.apply_async")
    def test_missing_pose_is_selectable_and_create_queues_preparation(self, enqueue):
        response = self.client.post("/video/visualization/create", json.dumps({
            "video_id": self.video.id.hex, "plugins": ["body_pose"], "preview": True,
        }), content_type="application/json")
        self.assertEqual(response.status_code, 202, response.content)
        job = VideoVisualizationExport.objects.get(id=response.json()["entry"]["id"])
        self.assertIn("Checking", job.configuration["preparation"]["message"])
        enqueue.assert_called_once()
        self.assertFalse((export_directory(job.id) / "snapshot.json").exists())

    def test_missing_analysis_runs_once_then_renders_whole_video(self):
        job = self.job()
        plugins, render = self.advance(job, waiting=True)
        plugins.assert_called_once()
        render.assert_not_called()
        self.assertIn("Body pose", job.configuration["preparation"]["message"])
        plugins, _ = self.advance(job, waiting=True)
        plugins.assert_not_called()
        self.pose(PluginRun.objects.get(video=self.video))
        plugins, render = self.advance(job)
        plugins.assert_not_called()
        render.assert_called_once()
        snapshot = json.loads((export_directory(job.id) / "snapshot.json").read_text())
        self.assertEqual(snapshot["render_end"], 10)
        self.assertEqual(len(snapshot["layers"][0]["records"]), 1)
        _, render = self.advance(job)
        render.assert_not_called()

    def test_existing_geometry_is_reused_without_running_analysis(self):
        run = PluginRun.objects.create(video=self.video, type="body_pose")
        self.pose(run)
        plugins, render = self.advance(self.job())
        plugins.assert_not_called()
        render.assert_called_once()

    def test_simultaneous_exports_share_pending_analysis(self):
        self.advance(self.job(), waiting=True)
        second = self.job()
        plugins, _ = self.advance(second, waiting=True)
        plugins.assert_not_called()
        self.assertEqual(PluginRun.objects.filter(video=self.video).count(), 1)

    def test_failure_is_reported_and_does_not_loop(self):
        job = self.job()
        self.advance(job, waiting=True)
        PluginRun.objects.filter(video=self.video).update(status=PluginRun.STATUS_ERROR)
        plugins, render = self.advance(job)
        self.assertEqual(job.status, "error")
        self.assertIn("Body pose", job.error)
        plugins.assert_not_called()
        render.assert_not_called()

    def test_successful_empty_detections_are_rendered_and_explained(self):
        run = PluginRun.objects.create(video=self.video, type="body_pose")
        self.pose(run, empty=True)
        job = self.job()
        plugins, render = self.advance(job)
        plugins.assert_not_called()
        render.assert_called_once()
        self.assertIn("no detections", job.configuration["notices"][0])

    def test_empty_face_geometry_is_reused(self):
        run = PluginRun.objects.create(video=self.video, type="face_clustering", status=PluginRun.STATUS_DONE)
        manager = DataManager(self.directory.name)
        for kind, code in [("ImageEmbeddings", PluginRunResult.TYPE_IMAGE_EMBEDDINGS), ("BboxesData", PluginRunResult.TYPE_BBOXES)]:
            with manager.create_data(kind) as data:
                pass
            PluginRunResult.objects.create(plugin_run=run, name=kind, type=code, data_id=data.id)
        job = self.job(["face_clustering"])
        plugins, render = self.advance(job)
        plugins.assert_not_called()
        render.assert_called_once()
        self.assertIn("no detections", job.configuration["notices"][0])

    def test_unreadable_geometry_triggers_one_refresh(self):
        run = PluginRun.objects.create(video=self.video, type="body_pose", status=PluginRun.STATUS_DONE)
        PluginRunResult.objects.create(plugin_run=run, name="body_pose", type=PluginRunResult.TYPE_SPATIAL, data_id="a" * 32)
        job = self.job()
        plugins, _ = self.advance(job, waiting=True)
        plugins.assert_called_once()
        new = PluginRun.objects.get(id=job.configuration["preparation"]["runs"]["body_pose"])
        self.assertNotEqual(new.id, run.id)
        self.pose(new)
        _, render = self.advance(job)
        render.assert_called_once()

    def test_old_face_cards_are_preserved_while_geometry_is_regenerated(self):
        old = PluginRun.objects.create(video=self.video, type="face_clustering", status=PluginRun.STATUS_DONE)
        cluster = ClusterTimelineItem.objects.create(video=self.video, plugin_run=old, name="My edited person")
        job = self.job(["face_clustering"])
        plugins, _ = self.advance(job, waiting=True)
        plugins.assert_called_once()
        cluster.refresh_from_db()
        self.assertEqual(cluster.name, "My edited person")
        self.assertNotEqual(job.configuration["preparation"]["runs"]["face_clustering"], old.id.hex)

    def test_success_without_geometry_reports_error_instead_of_looping(self):
        job = self.job()
        self.advance(job, waiting=True)
        PluginRun.objects.filter(video=self.video).update(status=PluginRun.STATUS_DONE)
        plugins, render = self.advance(job)
        self.assertEqual(job.status, "error")
        self.assertIn("did not produce usable overlay data", job.error)
        plugins.assert_not_called()
        render.assert_not_called()

    @override_settings(PLUGIN_BLACKLIST=["body_pose"])
    def test_disabled_missing_plugin_cannot_be_requested(self):
        response = self.client.post("/video/visualization/create", json.dumps({
            "video_id": self.video.id.hex, "plugins": ["body_pose"],
        }), content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(VideoVisualizationExport.objects.exists())

    def test_shots_are_generated_before_speaker_analysis(self):
        job = self.job(["active_speaker_detection"])
        self.advance(job, waiting=True)
        shot_run = PluginRun.objects.get(video=self.video, type="shotdetection")
        result = PluginRunResult.objects.create(plugin_run=shot_run, name="Shots", type=PluginRunResult.TYPE_SHOTS)
        shots = Timeline.objects.create(video=self.video, name="Shots", plugin_run_result=result)
        shot_run.status = PluginRun.STATUS_DONE
        shot_run.save()
        plugins, _ = self.advance(job, waiting=True)
        parameters = plugins.call_args.args[0][0]["parameters"]
        self.assertEqual(parameters["shot_timeline_id"], shots.id.hex)
        self.assertEqual(parameters["fps"], 25)

    def test_cancel_during_analysis_prevents_render_and_more_plugins(self):
        job = self.job(["body_pose", "face_clustering"])
        self.advance(job, waiting=True)
        self.client.post("/video/visualization/cancel", json.dumps({"id": job.id.hex}), content_type="application/json")
        self.pose(PluginRun.objects.get(video=self.video))
        plugins, render = self.advance(job)
        self.assertEqual(job.status, "cancelled")
        plugins.assert_not_called()
        render.assert_not_called()
