import json
import logging

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from backend.models import Video, VideoVisualizationExport
from backend.utils import media_path_to_video
from backend.utils.visualization_export import export_directory
from backend.utils.visualization_render import RenderCancelled, render_video
from backend.utils.visualization_preparation import PreparationFailed, prepare_snapshot


logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=None)
def prepare_visualization_export(self, job_id):
    try:
        with transaction.atomic():
            job = VideoVisualizationExport.objects.select_for_update(of=("self",)).select_related("video", "owner").get(id=job_id)
            if job.status != "queued" or job.cancel_requested or job.configuration.get("preparation", {}).get("ready"):
                return
            # Serialize preparation for this video so Preview and Export share work.
            Video.objects.select_for_update().get(id=job.video_id)
            if (timezone.now() - job.created_at).total_seconds() > 7200:
                raise PreparationFailed("Analysis took too long. Please try Preview or Export again.")
            snapshot = prepare_snapshot(job)
            job.save(update_fields=["configuration", "updated_at"])
            if snapshot is not None:
                directory = export_directory(job.id)
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "snapshot.json").write_text(json.dumps(snapshot, ensure_ascii=False, allow_nan=False), encoding="utf-8")
                transaction.on_commit(lambda: render_visualization_export.apply_async(args=[job.id.hex], task_id=f"render-{job.id.hex}"))
                return
    except VideoVisualizationExport.DoesNotExist:
        return
    except Exception as exc:
        logger.exception("Visualization preparation failed for %s", job_id)
        message = str(exc) if isinstance(exc, PreparationFailed) else "Could not prepare the analysis. Please try Preview or Export again."
        VideoVisualizationExport.objects.filter(id=job_id, status="queued", cancel_requested=False).update(
            status="error", error=message, updated_at=timezone.now())
        return
    # Release the worker while the normal plugin queue runs; never wait on a child task.
    raise self.retry(countdown=3)


@shared_task
def render_visualization_export(job_id):
    jobs = VideoVisualizationExport.objects.filter(id=job_id)
    # Also prevents a redelivery from running the same encoder twice.
    if not jobs.filter(status="queued", cancel_requested=False).update(status="running", updated_at=timezone.now()):
        return
    directory = export_directory(job_id)

    def cancelled():
        return not jobs.filter(status="running", cancel_requested=False).exists()

    def progress(value):
        jobs.filter(status="running").update(progress=value, updated_at=timezone.now())

    try:
        snapshot = json.loads((directory / "snapshot.json").read_text(encoding="utf-8"))
        source = media_path_to_video(snapshot["source_file"], snapshot["source_ext"])
        render_video(source, snapshot, directory, progress=progress, cancelled=cancelled,
                     ffmpeg=getattr(settings, "VISUALIZATION_FFMPEG", "ffmpeg"),
                     ffprobe=getattr(settings, "VISUALIZATION_FFPROBE", "ffprobe"))
        if not jobs.filter(status="running", cancel_requested=False).update(status="complete", progress=1, updated_at=timezone.now()):
            raise RenderCancelled()
    except RenderCancelled:
        (directory / "output.mp4").unlink(missing_ok=True)
        jobs.filter(status="running").update(status="cancelled", updated_at=timezone.now())
    except Exception:
        logger.exception("Visualization rendering failed for %s", job_id)
        if cancelled():
            jobs.filter(status="running").update(status="cancelled", updated_at=timezone.now())
        else:
            jobs.update(status="error", error="Rendering failed. Check the worker log and FFmpeg installation, then retry.", updated_at=timezone.now())
