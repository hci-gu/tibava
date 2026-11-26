from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase

from backend.management.commands.audit_plugins import Command, PLUGIN_ORDER
from backend.models import ClusterTimelineItem, PluginRun, PluginRunResult, Timeline, TimelineSegment, Video
from backend.plugin_manager import PluginManager


class PluginAuditTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create(username="plugin-audit")
        self.video = Video.objects.create(owner=user, name="Audit", ext=".mp4", duration=2)
        run = PluginRun.objects.create(video=self.video, type="shotdetection")
        self.shots = Timeline.objects.create(video=self.video, name="Shots")
        TimelineSegment.objects.create(timeline=self.shots, start=0, end=2)
        scalar = PluginRunResult.objects.create(
            plugin_run=run, name="scalar", type=PluginRunResult.TYPE_SCALAR,
            data_id="test-scalar",
        )
        Timeline.objects.create(video=self.video, name="Scalar", type=Timeline.TYPE_PLUGIN_RESULT,
                                plugin_run_result=scalar)
        ClusterTimelineItem.objects.create(video=self.video, plugin_run=run, name="Cluster")

    def parameters(self, plugin):
        return Command().parameters_for(plugin, self.video, Path("query.jpg"), Path("concepts.csv"))

    def test_all_registered_plugins_have_valid_audit_parameters(self):
        manager = PluginManager()
        self.assertEqual(set(PLUGIN_ORDER), set(manager._plugins))
        self.assertEqual(len(PLUGIN_ORDER), len(set(PLUGIN_ORDER)))
        for name, parser in manager._parser.items():
            with self.subTest(plugin=name):
                self.assertIsNotNone(parser()(self.parameters(name)))

    def test_audio_classification_uses_shot_timeline(self):
        parameters = {item["name"]: item["value"] for item in self.parameters("audio_classification")}
        self.assertEqual(parameters["shot_timeline_id"], self.shots.id.hex)
        self.assertNotIn("segment_type", parameters)

    def test_missing_shots_do_not_crash_scalar_parameter_preparation(self):
        self.shots.delete()
        self.assertNotIn("shot_timeline_id", {
            item["name"] for item in self.parameters("shot_scalar_annotation")
        })
