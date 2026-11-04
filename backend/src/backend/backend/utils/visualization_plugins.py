"""Whole-video visualization choices, resolved from existing analysis results."""

from collections import defaultdict
import math

from backend.utils.visualization_spatial import normalize_spatial_options


AUTOMATIC_OVERLAYS = {
    "face_clustering": "Face boxes and facial landmarks.",
    "body_pose": "Person bounding boxes and body skeletons.",
    "deepface_emotion": "Face boxes with expression scores.",
    "active_speaker_detection": "Face boxes showing who is speaking.",
    "ocr_video_detector_onnx": "Text bounding boxes.",
}


def visualization_choices(sources):
    from backend.plugin_manager import PluginManager
    from backend.utils.batch_plugin_catalog import BATCH_PLUGIN_CATALOG

    choices = {choice["id"]: choice for choice in plugin_choices(sources)}
    catalog = {entry["plugin"]: entry for group in BATCH_PLUGIN_CATALOG for entry in group["children"]}
    for key, description in AUTOMATIC_OVERLAYS.items():
        if key not in PluginManager().plugins():
            continue
        choice = choices.setdefault(key, {"id": key, "name": catalog[key]["name"], "has_boxes": False, "sources": []})
        choice["needs_analysis"] = not choice["has_boxes"]
        choice["description"] = description + (" Analysis will run automatically when you preview or export." if choice["needs_analysis"] else "")
    return sorted(choices.values(), key=lambda choice: choice["name"].casefold())


def spatial_priority(source):
    modes = source.get("modes", [])
    if any(mode != "cluster_cards" for mode in modes):
        return 2
    return 1 if modes else 0


def overlay_description(key, sources):
    modes = {mode for source in sources for mode in source.get("modes", [])}
    if "face_boxes" in modes:
        return "Face boxes and facial landmarks." if any(source.get("landmarks_available") for source in sources) else "Face bounding boxes."
    for mode, text in {
        "body_pose": "Person bounding boxes and body skeletons.",
        "face_expressions": "Face boxes with expression scores.",
        "speaker_tracks": "Face boxes showing who is speaking.",
        "ocr_boxes": "Text bounding boxes.",
    }.items():
        if mode in modes:
            return text
    if key == "face_clustering":
        return "Face cards only. Run Face clustering again to add bounding boxes."
    if key == "deepface_emotion":
        return "Scores only. Run Face emotion again to add face boxes."
    if key == "ocr_video_detector_onnx":
        return "Text labels only. Run OCR again to add text boxes."
    return ""


def plugin_choices(sources):
    # Import locally: the catalog also imports plugin registration code.
    from backend.utils.batch_plugin_catalog import BATCH_PLUGIN_CATALOG

    catalog = {entry["plugin"]: entry for group in BATCH_PLUGIN_CATALOG for entry in group["children"]}
    timeline_names = defaultdict(set)
    for key, entry in catalog.items():
        for parameter in entry.get("parameters", []) + entry.get("optional_parameters", []):
            if parameter.get("name", "").startswith("timeline") and isinstance(parameter.get("value"), str):
                timeline_names[parameter["value"].casefold()].add(key)
    groups = defaultdict(list)
    for source in sources:
        key = source.get("plugin")
        if not key:
            # Older annotation/transcript outputs have no result FK. Recognize
            # only unambiguous catalog names; never ask users to choose a timeline.
            candidates = timeline_names.get(source["name"].split(" / ")[0].casefold(), set())
            key = next(iter(candidates)) if len(candidates) == 1 else (
                "transcript" if source["kind"] == "caption" else "annotations"
            )
        groups[key].append(source)
    choices = []
    for key, entries in groups.items():
        latest_date = max((source.get("date") or "" for source in entries), default="")
        # Prefer saved geometry before choosing a run. A newer score-only or
        # cards-only run must not hide boxes that are already available.
        best_spatial = max(map(spatial_priority, entries))
        if best_spatial:
            entries = [source for source in entries if spatial_priority(source) == best_spatial]
        dated = [source for source in entries if source.get("run_id")]
        if dated:
            newest = max(dated, key=lambda source: (source.get("date") or "", source["run_id"]))["run_id"]
            entries = [source for source in entries if source.get("run_id") == newest]
        # Spatial results replace their aggregate metrics; otherwise retain all
        # classes in one compact panel instead of exposing dozens of checkboxes.
        spatial = [source for source in entries if source.get("modes")]
        captions = [source for source in entries if source["kind"] == "caption"]
        # Prefer diarized transcripts over a duplicate undivided transcript.
        speaker_captions = [source for source in captions if " / SPEAKER_" in source["name"]]
        captions = speaker_captions or captions
        scalars = [source for source in entries if source["kind"] == "scalar"]
        entries = spatial or captions or scalars or entries
        name = catalog.get(key, {}).get("name") or {
            "transcript": "Speech transcript", "annotations": "Annotations",
        }.get(key, key.replace("_", " ").capitalize())
        description = overlay_description(key, entries)
        if best_spatial and max((source.get("date") or "" for source in entries), default="") < latest_date:
            description += " Uses the most recent analysis with saved overlays."
        choices.append({"id": key, "name": name, "description": description,
                        "has_boxes": best_spatial == 2, "sources": sorted(entries, key=lambda source: source["id"])})
    return sorted(choices, key=lambda choice: choice["name"].casefold())


def plugin_configuration(video, selected, sources, allow_pending=False):
    if not isinstance(selected, list) or not 1 <= len(selected) <= 6 or any(not isinstance(key, str) for key in selected):
        raise ValueError("Choose between one and six plugins.")
    if len(set(selected)) != len(selected):
        raise ValueError("A plugin is selected twice.")
    choices = {choice["id"]: choice for choice in (visualization_choices(sources) if allow_pending else plugin_choices(sources))}
    if any(key not in choices for key in selected):
        raise ValueError("Some selected plugins no longer have results for this video. Refresh and select again.")
    duration = float(video.duration or 0)
    if not math.isfinite(duration) or duration < 0.1:
        raise ValueError("The video has no valid duration.")
    layers = []
    caption_used = False
    for key in selected:
        choice = choices[key]
        entries = choice["sources"]
        if not entries and allow_pending:
            continue
        if entries[0].get("modes"):
            for source in entries:
                mode = "face_boxes" if "face_boxes" in source["modes"] else source["modes"][0]
                layer = {"source_id": source["id"], "label": choice["name"][:80], "mode": mode, "color": "#FFFFFF"}
                layer.update(normalize_spatial_options({**layer, "show_legend": mode == "cluster_cards",
                                                       "show_landmarks": mode == "face_boxes" and bool(source.get("landmarks_available")),
                                                       "min_confidence": 0, "smooth": False}, source, max_clusters=None))
                layers.append(layer)
        else:
            caption = entries[0]["kind"] == "caption" and not caption_used
            caption_used = caption_used or caption
            layers.append({"source_id": f"plugin:{key}", "label": choice["name"][:80],
                           "mode": "caption" if caption else "label", "color": "#FFFFFF",
                           "sources": [{"source_id": source["id"], "label": source["name"][:80],
                                        "mode": source["kind"], "color": "#FFFFFF"} for source in entries]})
    return {"start": 0, "end": duration, "layers": layers, "plugins": selected,
            "whole_video": True, "audio": True, "max_dimension": 1280, "font_scale": 1, "opacity": 0.65}


def summarize_scores(layers, duration):
    """Show the strongest classes per output group without bridging missing samples."""
    if len(layers) == 1:
        return layers[0]["intervals"]
    events = defaultdict(list)
    for index, layer in enumerate(layers):
        for start, end, value in layer["intervals"]:
            events[start].append((index, float(value)))
            events[end].append((index, None))
    events.setdefault(0, [])
    events.setdefault(duration, [])
    active, output = {}, []
    previous = 0
    for timestamp in sorted(events):
        if timestamp > previous and active:
            groups = defaultdict(list)
            for index, value in active.items():
                label = layers[index]["label"]
                parent, separator, name = label.rpartition(" / ")
                groups[parent if separator else ""].append((value, name if separator else label))
            labels = []
            for parent, values in sorted(groups.items()):
                top = sorted(values, key=lambda pair: (-pair[0], pair[1]))[:3]
                text = ", ".join(f"{name}: {value:.3g}" for value, name in top)
                labels.append(f"{parent}: {text}" if parent else text)
            text = " · ".join(labels)
            if output and output[-1][1] == previous and output[-1][2] == text:
                output[-1][1] = timestamp
            else:
                output.append([previous, timestamp, text])
        # End events precede starts at shared sample boundaries.
        for index, value in sorted(events[timestamp], key=lambda event: event[1] is not None):
            if value is None:
                active.pop(index, None)
            else:
                active[index] = value
        previous = timestamp
    return output
