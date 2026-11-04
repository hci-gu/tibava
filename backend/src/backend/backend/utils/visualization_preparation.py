"""Prepare missing overlay data through the normal, rate-limited plugin queue."""

from backend.models import PluginRun, PluginRunResult, Timeline
from backend.plugin_manager import PluginManager
from backend.utils.batch_plugin_catalog import BATCH_PLUGIN_CATALOG
from backend.utils.visualization_export import available_sources, build_snapshot
from backend.utils.visualization_plugins import AUTOMATIC_OVERLAYS, plugin_choices, plugin_configuration


class PreparationFailed(Exception):
    pass


def prepare_snapshot(job):
    """Advance one preparation step. The caller holds the video's row lock.

    Return None while analysis runs. Each plugin is attempted at most once per
    export; simultaneous exports share an already queued or running analysis.
    """
    state = job.configuration["preparation"]
    runs = state["runs"]
    catalog = {entry["plugin"]: entry for group in BATCH_PLUGIN_CATALOG for entry in group["children"]}
    sources = available_sources(job.video)

    def ensure_run(key, extra=None):
        name = catalog[key]["name"]
        if key in runs:
            run = PluginRun.objects.filter(id=runs[key], video=job.video, type=key).first()
            if run is None or run.status in (PluginRun.STATUS_ERROR, PluginRun.STATUS_UNKNOWN):
                raise PreparationFailed(f"{name} could not finish. Please try Preview or Export again.")
            if run.status == PluginRun.STATUS_DONE:
                return run
        else:
            run = PluginRun.objects.filter(video=job.video, type=key, status__in=[
                PluginRun.STATUS_QUEUED, PluginRun.STATUS_WAITING, PluginRun.STATUS_RUNNING,
            ]).order_by("-date").first()
            if run is None:
                parameters = [{"name": parameter["name"], "value": parameter["value"]}
                              for parameter in catalog[key].get("parameters", []) + catalog[key].get("optional_parameters", [])]
                for parameter in parameters:
                    if parameter["name"] in (extra or {}):
                        parameter["value"] = extra[parameter["name"]]
                result = PluginManager()(key, video=job.video, user=job.owner, parameters=parameters, defer_until_commit=True)
                if not result.get("status"):
                    raise PreparationFailed(f"{name} is unavailable. Please try again after the analysis service is ready.")
                run = PluginRun.objects.get(id=result["plugin_run"])
            runs[key] = run.id.hex
        state["message"] = f"Preparing overlays: running {name}. Your video will render automatically when it finishes."
        return None

    for key in job.configuration["plugins"]:
        if key not in AUTOMATIC_OVERLAYS:
            continue
        if key in runs:
            run = ensure_run(key)
            if run is None:
                return None
            # A refresh must use its new results, never fall back to stale geometry.
            sources = [source for source in sources if source.get("plugin") != key or source.get("run_id") == run.id.hex]
        choice = next((choice for choice in plugin_choices(sources) if choice["id"] == key), None)
        usable = False
        if choice and choice["has_boxes"]:
            try:
                build_snapshot(job.video, plugin_configuration(job.video, [key], sources), job.preview)
                usable = True
            except (ValueError, OSError, TypeError, AttributeError):
                # Data files can be missing even though their database rows exist.
                pass
        if usable:
            continue
        if key in runs:
            raise PreparationFailed(f"{catalog[key]['name']} finished but did not produce usable overlay data. Please retry or choose another plugin.")
        extra = {}
        if key in ("deepface_emotion", "active_speaker_detection"):
            shots = Timeline.objects.filter(video=job.video, plugin_run_result__type=PluginRunResult.TYPE_SHOTS,
                                            plugin_run_result__plugin_run__status=PluginRun.STATUS_DONE).order_by("-plugin_run_result__plugin_run__date").first()
            if shots is None:
                if ensure_run("shotdetection") is None:
                    return None
                raise PreparationFailed("Shot detection finished without a shot timeline. Please try again.")
            extra["shot_timeline_id"] = shots.id.hex
        ensure_run(key, extra)
        return None

    configuration = plugin_configuration(job.video, job.configuration["plugins"], sources)
    snapshot = build_snapshot(job.video, configuration, job.preview)
    configuration["notices"] = [f"{layer['label']}: no detections in this video."
                                for layer in snapshot["layers"] if "records" in layer and not layer["records"]]
    state["ready"] = True
    state["message"] = "Analysis ready. Waiting to render."
    configuration["preparation"] = state
    job.configuration = configuration
    snapshot["notices"] = configuration["notices"]
    snapshot["preparation"] = state
    return snapshot
