import json
import logging
import uuid
from backend.plugin_manager import PluginManager

from backend.utils import (
    media_url_to_video,
)
from backend.utils.video_ingest import ingest_video_file

from django.views import View
from django.http import JsonResponse
from django.db.models import CharField, Count, F, Q, Value
from django.db.models.functions import Cast, Lower, Replace

# from django.core.exceptions import BadRequest

from backend.models import PluginRun, Timeline, Video


logger = logging.getLogger(__name__)


class VideoUpload(View):
    def submit_analyse(self, plugins, **kwargs):
        plugin_manager = PluginManager()
        for plugin in plugins:
            plugin_manager(plugin, **kwargs)

    def post(self, request):
        try:
            if not request.user.is_authenticated:
                logger.error("VideoUpload::not_authenticated")
                return JsonResponse(
                    {"status": "error", "type": "not_authenticated"}, status=500
                )

            if request.method != "POST":
                logger.error("VideoUpload::wrong_method")
                return JsonResponse(
                    {"status": "error", "type": "database_error"}, status=500
                )
            if "file" in request.FILES:
                ingest_result = ingest_video_file(
                    file=request.FILES["file"],
                    owner=request.user,
                    title=request.POST.get("title"),
                    max_size=request.user.max_video_size,
                    terms_accepted=True,
                )

                if ingest_result["status"] != "ok":
                    logger.error("VideoUpload::failed")
                    return JsonResponse(ingest_result, status=500)

                video_db = ingest_result["video"]
                analyers = request.POST.get("analyser", "").split(",")
                analyers = [x for x in analyers if x]
                self.submit_analyse(
                    plugins=["thumbnail"] + analyers, video=video_db, user=request.user
                )

                return JsonResponse(
                    {
                        "status": "ok",
                        "entries": [
                            {
                                "id": video_db.id.hex,
                                **ingest_result["entry"],
                            }
                        ],
                    }
                )

            return JsonResponse({"status": "error"}, status=500)

        except Exception:
            logger.exception("Video upload by user failed")
            return JsonResponse({"status": "error"}, status=500)


class VideoList(View):
    PAGE_SIZE = 12
    MAX_PAGE_SIZE = 48

    def get(self, request):
        try:
            if not request.user.is_authenticated:
                return JsonResponse(
                    {"status": "error", "type": "not_authenticated"}, status=403
                )
            try:
                page = int(request.GET.get("page", 1))
                page_size = int(request.GET.get("page_size", self.PAGE_SIZE))
                sort = request.GET.get("sort", "-date")
                search = request.GET.get("search", "").strip()
                if page < 1 or not 1 <= page_size <= self.MAX_PAGE_SIZE:
                    raise ValueError
                if sort not in {"date", "-date", "name", "-name", "duration", "-duration"}:
                    raise ValueError
                if len(search) > 256:
                    raise ValueError
            except (TypeError, ValueError):
                return JsonResponse({"status": "error", "type": "invalid_list_parameters"}, status=400)

            owned = Video.objects.filter(owner=request.user)
            total_videos = owned.count()
            filtered = owned
            if search:
                match = Q(name__icontains=search)
                compact_id = search.replace("-", "").lower()
                if compact_id and len(compact_id) <= 32 and all(char in "0123456789abcdef" for char in compact_id):
                    if len(compact_id) == 32:
                        match |= Q(id=uuid.UUID(hex=compact_id))
                    else:
                        # PostgreSQL renders UUIDs with hyphens; SQLite does not.
                        filtered = filtered.alias(search_id=Replace(Cast("id", CharField()), Value("-"), Value("")))
                        match |= Q(search_id__icontains=compact_id)
                filtered = filtered.filter(match)
            total = filtered.count() if search else total_videos
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, pages)
            field = sort.lstrip("-")
            order = Lower("name") if field == "name" else F(field)
            order = order.desc(nulls_last=True) if sort.startswith("-") else order.asc(nulls_last=True)
            offset = (page - 1) * page_size
            # Page before aggregating: never join all of the owner's timelines
            # or plugin runs just to display a small set of video cards.
            videos = list(filtered.order_by(order, "id")[offset:offset + page_size])
            ids = [video.id for video in videos]
            timeline_counts = dict(Timeline.objects.filter(video_id__in=ids).order_by().values(
                "video_id"
            ).annotate(total=Count("id")).values_list("video_id", "total"))
            progress = {
                entry["video_id"]: entry
                for entry in PluginRun.objects.filter(video_id__in=ids).order_by().values("video_id").annotate(
                    total=Count("id"),
                    completed=Count("id", filter=Q(status__in=[
                        PluginRun.STATUS_DONE, PluginRun.STATUS_ERROR, PluginRun.STATUS_UNKNOWN,
                    ])),
                    active=Count("id", filter=Q(status__in=[
                        PluginRun.STATUS_RUNNING, PluginRun.STATUS_QUEUED, PluginRun.STATUS_WAITING,
                    ])),
                )
            }
            entries = []
            for video in videos:
                summary = progress.get(video.id, {"total": 0, "completed": 0, "active": 0})
                entries.append({
                    **video.to_dict(timeline_count=timeline_counts.get(video.id, 0)),
                    "progress": {key: summary[key] for key in ("total", "completed", "active")},
                })
            return JsonResponse({
                "status": "ok", "entries": entries, "page": page, "page_size": page_size,
                "total": total, "total_videos": total_videos, "pages": pages,
            })
        except Exception as e:
            logger.exception("Error listing videos")
            return JsonResponse({"status": "error"}, status=500)


class VideoGet(View):
    def get(self, request):
        try:
            if not request.user.is_authenticated:
                return JsonResponse({"status": "error"}, status=500)

            entries = []
            for video in Video.objects.filter(
                id=request.GET.get("id"), owner=request.user
            ):
                video_id_hex = video.id.hex if not video.file else video.file.hex
                entries.append(
                    {
                        **video.to_dict(),
                        "url": media_url_to_video(video_id_hex, video.ext),
                    }
                )
            if len(entries) != 1:
                return JsonResponse({"status": "error"}, status=500)
            return JsonResponse({"status": "ok", "entry": entries[0]})
        except Exception:
            logger.exception("Failed to get video")
            return JsonResponse({"status": "error"}, status=500)


class VideoAcceptTerms(View):
    def post(self, request):
        try:
            if not request.user.is_authenticated:
                return JsonResponse({"status": "error"}, status=500)
            try:
                body = request.body.decode("utf-8")
            except (UnicodeDecodeError, AttributeError):
                body = request.body

            try:
                data = json.loads(body)
            except Exception as e:
                return JsonResponse({"status": "error"}, status=500)

            if "id" not in data:
                return JsonResponse(
                    {"status": "error", "type": "missing_values"}, status=500
                )

            try:
                video_db = Video.objects.get(id=data.get("id"), owner=request.user)
            except Video.DoesNotExist:
                return JsonResponse(
                    {"status": "error", "type": "not_exist"}, status=500
                )

            video_db.terms_accepted = True
            video_db.save()
            return JsonResponse({"status": "ok", "entry": video_db.to_dict()})
        except Exception:
            logger.exception("Failed to accept terms for video")
            return JsonResponse({"status": "error"}, status=500)


class VideoRename(View):
    def post(self, request):
        try:
            if not request.user.is_authenticated:
                return JsonResponse({"status": "error"}, status=500)
            try:
                body = request.body.decode("utf-8")
            except (UnicodeDecodeError, AttributeError):
                body = request.body

            try:
                data = json.loads(body)
            except Exception as e:
                return JsonResponse({"status": "error"}, status=500)

            if "id" not in data:
                return JsonResponse(
                    {"status": "error", "type": "missing_values"}, status=500
                )
            if "name" not in data:
                return JsonResponse(
                    {"status": "error", "type": "missing_values"}, status=500
                )
            if not isinstance(data.get("name"), str):
                return JsonResponse(
                    {"status": "error", "type": "wrong_request_body"}, status=500
                )

            try:
                video_db = Video.objects.get(id=data.get("id"))
            except Video.DoesNotExist:
                return JsonResponse(
                    {"status": "error", "type": "not_exist"}, status=500
                )

            video_db.name = data.get("name")
            video_db.save()
            return JsonResponse({"status": "ok", "entry": video_db.to_dict()})
        except Exception:
            logger.exception("Failed to rename video")
            return JsonResponse({"status": "error"}, status=500)


class VideoDelete(View):
    def post(self, request):
        try:
            if not request.user.is_authenticated:
                return JsonResponse({"status": "error"}, status=500)
            try:
                body = request.body.decode("utf-8")
            except (UnicodeDecodeError, AttributeError):
                body = request.body

            try:
                data = json.loads(body)
            except Exception as e:
                return JsonResponse({"status": "error"}, status=500)
            count, _ = Video.objects.filter(
                id=data.get("id"), owner=request.user
            ).delete()
            if count:
                return JsonResponse({"status": "ok"})
            return JsonResponse({"status": "error"}, status=500)
        except Exception:
            logger.exception("Failed to delete video")
            return JsonResponse({"status": "error"}, status=500)
