import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from backend.models import PluginRun, PluginRunResult, Timeline, TimelineSegment, Video
from backend.views.video import VideoList
from backend.views.timeline import TimelineListAll


class VideoListTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create(username="library-owner")
        cls.other = get_user_model().objects.create(username="other-owner")
        cls.videos = Video.objects.bulk_create([
            Video(owner=cls.user, name=f"Clip {index:03d}", ext=".mp4", duration=index)
            for index in range(60)
        ])
        cls.foreign = Video.objects.create(owner=cls.other, name="Private video", ext=".mp4")

    def request(self, user=None, **params):
        request = RequestFactory().get("/video/list", params)
        request.user = user or self.user
        return VideoList.as_view()(request)

    def data(self, **params):
        response = self.request(**params)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)

    def test_default_is_bounded_and_does_not_serialize_hidden_videos(self):
        with self.assertNumQueries(4):
            data = self.data()
        self.assertEqual(len(data["entries"]), 12)
        self.assertEqual((data["total"], data["total_videos"], data["pages"]), (60, 60, 5))
        self.assertNotIn(self.foreign.id.hex, [video["id"] for video in data["entries"]])

    def test_pagination_is_stable_for_equal_sort_values(self):
        Video.objects.filter(owner=self.user).update(date=timezone.now(), name="Same name", duration=1)
        for sort in ("date", "-date", "name", "-name", "duration", "-duration"):
            with self.subTest(sort=sort):
                ids = []
                for page in range(1, 6):
                    ids.extend(video["id"] for video in self.data(sort=sort, page=page)["entries"])
                self.assertEqual(len(set(ids)), 60)
                self.assertEqual(ids, sorted(video.id.hex for video in self.videos))

    def test_search_is_case_insensitive_and_counts_only_owned_matches(self):
        Video.objects.create(owner=self.other, name="CLIP 00 secret", ext=".mp4")
        data = self.data(search="  cLiP 00  ", sort="name", page_size=5)
        self.assertEqual((data["total"], data["total_videos"], data["pages"]), (10, 60, 2))
        self.assertEqual([entry["name"] for entry in data["entries"]], [f"Clip {i:03d}" for i in range(5)])

    def test_search_accepts_video_ids_and_does_not_expose_other_owners(self):
        video = self.videos[10]
        for search in (str(video.id), video.id.hex, video.id.hex[:12]):
            with self.subTest(search=search):
                self.assertEqual([entry["id"] for entry in self.data(search=search)["entries"]], [video.id.hex])
        self.assertEqual(self.data(search=self.foreign.id.hex)["entries"], [])
        self.assertEqual(self.data(search="-")["entries"], [])

    def test_page_is_clamped_after_deletions_or_search(self):
        data = self.data(page=999, page_size=48)
        self.assertEqual((data["page"], len(data["entries"])), (2, 12))
        empty = self.data(page=999, search="no matching title")
        self.assertEqual((empty["page"], empty["pages"], empty["total"], empty["entries"]), (1, 1, 0, []))

    def test_invalid_pagination_and_sort_are_rejected(self):
        for params in ({"page": "x"}, {"page": 0}, {"page": -1}, {"page_size": 0},
                       {"page_size": 49}, {"page_size": "1.5"}, {"sort": "owner__username"},
                       {"search": "x" * 257}):
            with self.subTest(params=params):
                with self.assertNumQueries(0):
                    self.assertEqual(self.request(**params).status_code, 400)

    def test_anonymous_access_is_rejected(self):
        with self.assertNumQueries(0):
            self.assertEqual(self.request(user=AnonymousUser()).status_code, 403)

    def test_sort_order_and_unknown_durations(self):
        Video.objects.filter(owner=self.user).delete()
        videos = [Video.objects.create(owner=self.user, name=name, ext=".mp4", duration=duration)
                  for name, duration in [("beta", 20), ("Alpha", 10), ("gamma", None)]]
        now = timezone.now()
        for index, video in enumerate(videos):
            Video.objects.filter(pk=video.pk).update(date=now + timedelta(days=index))
        for sort, names in {
            "name": ["Alpha", "beta", "gamma"], "-name": ["gamma", "beta", "Alpha"],
            "duration": ["Alpha", "beta", "gamma"], "-duration": ["beta", "Alpha", "gamma"],
            "date": ["beta", "Alpha", "gamma"], "-date": ["gamma", "Alpha", "beta"],
        }.items():
            with self.subTest(sort=sort):
                self.assertEqual([entry["name"] for entry in self.data(sort=sort)["entries"]], names)

    def test_counts_and_progress_are_aggregated_only_for_the_page(self):
        first, hidden = self.videos[0], self.videos[-1]
        Timeline.objects.bulk_create([Timeline(video=first, name=f"Timeline {i}") for i in range(3)])
        Timeline.objects.bulk_create([Timeline(video=hidden, name=f"Hidden {i}") for i in range(100)])
        PluginRun.objects.bulk_create([
            PluginRun(video=first, type="thumbnail", status=status)
            for status in (PluginRun.STATUS_DONE, PluginRun.STATUS_ERROR, PluginRun.STATUS_UNKNOWN,
                           PluginRun.STATUS_QUEUED, PluginRun.STATUS_WAITING, PluginRun.STATUS_RUNNING)
        ] + [PluginRun(video=hidden, type="thumbnail", status=PluginRun.STATUS_RUNNING) for _ in range(100)])
        with CaptureQueriesContext(connection) as queries:
            data = self.data(sort="name", page_size=1)
        self.assertEqual(len(queries), 4)
        entry = data["entries"][0]
        self.assertEqual(entry["num_timelines"], 3)
        self.assertEqual(entry["progress"], {"total": 6, "completed": 3, "active": 3})
        for query in queries.captured_queries[-2:]:
            # Related-data queries must use the displayed ID, never the hidden one.
            sql = query["sql"].replace("-", "")
            self.assertIn(first.id.hex, sql)
            self.assertNotIn(hidden.id.hex, sql)
        no_runs = self.data(sort="name", page_size=1, page=2)["entries"][0]
        self.assertEqual(no_runs["progress"], {"total": 0, "completed": 0, "active": 0})

    def test_plugin_dialog_fetches_only_selected_owned_timeline_metadata(self):
        video = self.videos[0]
        run = PluginRun.objects.create(video=video, type="shotdetection")
        result = PluginRunResult.objects.create(plugin_run=run, name="shots", type=PluginRunResult.TYPE_SHOTS)
        parent = Timeline.objects.create(video=video, name="Parent")
        shots = Timeline.objects.create(video=video, name="Shots", plugin_run_result=result, parent=parent)
        TimelineSegment.objects.bulk_create([TimelineSegment(timeline=shots, start=i, end=i + 1) for i in range(50)])
        Timeline.objects.create(video=self.videos[1], name="Not selected")
        Timeline.objects.create(video=self.foreign, name="Private")
        request = RequestFactory().get("/timeline/list_all", {
            "video_ids": f"{video.id.hex},{self.foreign.id.hex}", "add_results_type": "true",
        })
        request.user = self.user
        with self.assertNumQueries(1):
            response = TimelineListAll.as_view()(request)
        entries = json.loads(response.content)["entries"]
        self.assertEqual({entry["name"] for entry in entries}, {"Parent", "Shots"})
        self.assertTrue(all("timeline_segment_ids" not in entry for entry in entries))
        entry = next(entry for entry in entries if entry["name"] == "Shots")
        self.assertEqual(entry["plugin"], {"type": "SHOTS"})
        self.assertEqual(entry["plugin_run_result_id"], result.id.hex)

    def test_plugin_dialog_rejects_invalid_or_unbounded_ids(self):
        for ids in ("", "not-a-uuid", ",".join([self.videos[0].id.hex] * 49)):
            request = RequestFactory().get("/timeline/list_all", {"video_ids": ids})
            request.user = self.user
            with self.subTest(ids=ids), self.assertNumQueries(0):
                self.assertEqual(TimelineListAll.as_view()(request).status_code, 400)
