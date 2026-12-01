"""Export chiaoitseng's Windows TIB-AV-A library to ~/Downloads/chiaoitseng."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import ZipFile


USERNAME = "chiaoitseng"
SOURCE_DB = "tibava"
CLONE_PREFIX = "tibava_chiao_"
COMPOSE = ["docker", "compose", "-f", "docker-compose.cuda.yml"]
REPO = Path(__file__).resolve().parents[1]
DATA_ID = re.compile(r"[0-9a-f]{32,64}")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}


def postgres(*args):
    return [*COMPOSE, "exec", "-T", "postgres", *args]


def run(command, **kwargs):
    return subprocess.run(command, cwd=REPO, check=True, **kwargs)


def filter_clone(clone):
    # This branch runs inside the existing backend container.
    if not re.fullmatch(CLONE_PREFIX + r"[0-9a-f]{16}", clone):
        raise ValueError("A generated migration database name is required")
    os.environ["DB_NAME"] = clone
    os.environ["DJANGO_SETTINGS_MODULE"] = "tibava.settings"
    sys.path.insert(0, "/app/backend/src/backend")
    # BackendConfig skips worker status reconciliation for management commands.
    sys.argv[0] = "/app/backend/src/backend/manage.py"

    import django

    django.setup()

    from backend import models as app
    from django.contrib.admin.models import LogEntry
    from django.contrib.sessions.models import Session
    from django.db import connection, transaction
    from django.db.models import Q
    from django.db.models.signals import post_delete

    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        if cursor.fetchone()[0] != clone:
            raise RuntimeError("Django is not connected to the migration copy")

    # These receivers operate on live bind-mounted files even on another DB.
    file_receivers = (
        (app.delete_video_file, app.Video),
        (app.delete_pluginresult_data, app.PluginRunResult),
        (app.delete_visualization_export_files, app.VideoVisualizationExport),
    )
    for receiver, sender in file_receivers:
        if not post_delete.disconnect(receiver, sender=sender):
            raise RuntimeError(f"Could not disable the {sender.__name__} file deletion hook")

    with transaction.atomic():
        owner = app.TibavaUser.objects.get(username=USERNAME)
        videos = app.Video.objects.filter(owner=owner)
        if not videos.exists():
            raise RuntimeError(f"No videos found for {USERNAME}")
        timelines = app.Timeline.objects.filter(video__in=videos)
        results = app.PluginRunResult.objects.filter(plugin_run__video__in=videos)
        links = app.TimelineSegmentAnnotation.objects.filter(
            timeline_segment__timeline__in=timelines
        )
        annotations = app.Annotation.objects.filter(Q(owner=owner) | Q(video__in=videos))
        batches = app.VideoBatch.objects.filter(owner=owner)
        batch_items = app.VideoBatchItem.objects.filter(batch__in=batches)
        batch_steps = app.VideoBatchPluginRun.objects.filter(batch__in=batches)
        clusters = app.ClusterItem.objects.filter(plugin_run_result__in=results)
        exports = app.VideoVisualizationExport.objects.filter(video__in=videos, owner=owner)
        retained = {
            "videos": videos,
            "annotations": annotations,
            "annotation_links": links,
            "timelines": timelines,
            "results": results,
            "clusters": clusters,
            "batches": batches,
            "batch_items": batch_items,
            "batch_steps": batch_steps,
            "exports": exports,
        }
        counts = {name: rows.count() for name, rows in retained.items()}

        # Historical log text can contain data from the excluded accounts.
        LogEntry.objects.all().delete()
        Session.objects.all().delete()
        app.TibavaUser.objects.exclude(pk=owner.pk).delete()
        app.Video.objects.filter(owner__isnull=True).delete()
        videos.update(analyser_data_id=None, analyser_data_file=None, analyser_data_ext=None)
        if any(rows.count() != counts[name] for name, rows in retained.items()):
            raise RuntimeError("Filtering removed records linked to the retained library")
        if app.TibavaUser.objects.count() != 1 or app.Video.objects.count() != counts["videos"]:
            raise RuntimeError("The filtered database contains unexpected accounts or videos")

        inventory = {
            "username": USERNAME,
            "counts": counts,
            "videos": [
                {"id": video_id.hex, "file": file_id.hex, "extension": extension}
                for video_id, file_id, extension in videos.values_list("id", "file", "ext")
            ],
            "result_ids": sorted(set(results.exclude(data_id__isnull=True)
                                     .exclude(data_id="").values_list("data_id", flat=True))),
            "cluster_images": sorted(set(clusters.exclude(image_path__isnull=True)
                                         .exclude(image_path="").values_list("image_path", flat=True))),
            "completed_exports": sorted(
                export_id.hex for export_id in exports.filter(status="complete")
                .values_list("id", flat=True)
            ),
            "batch_sources": sorted(
                {
                    path
                    for rows in (batches, batch_items)
                    for path in rows.values_list("source_path", flat=True)
                    if path
                }
            ),
        }
    print(json.dumps(inventory))


def clone_database(clone):
    with subprocess.Popen(
        postgres("pg_dump", "-U", "postgres", "-Fc", SOURCE_DB),
        cwd=REPO,
        stdout=subprocess.PIPE,
    ) as dump:
        try:
            run(postgres("pg_restore", "-U", "postgres", "--single-transaction", "-d", clone),
                stdin=dump.stdout)
        finally:
            dump.stdout.close()
        if dump.wait():
            raise RuntimeError("Dumping the source database failed")


def create_database_export(bundle):
    clone = CLONE_PREFIX + uuid4().hex[:16]
    run(postgres("createdb", "-U", "postgres", "-T", "template0", clone))
    try:
        clone_database(clone)
        filtered = run(
            [*COMPOSE, "exec", "-T", "backend", "/app/.venv/bin/python", "-", "--filter", clone],
            input=Path(__file__).read_bytes(),
            stdout=subprocess.PIPE,
        )
        inventory = json.loads(filtered.stdout)
        dump_path = bundle / "tibava.dump"
        with dump_path.open("wb") as stream:
            run(postgres("pg_dump", "-U", "postgres", "-Fc", clone), stdout=stream)
        with dump_path.open("rb") as stream:
            run(postgres("pg_restore", "--list"), stdin=stream, stdout=subprocess.DEVNULL)
        return inventory
    finally:
        run(postgres("dropdb", "-U", "postgres", "--if-exists", clone))


def sharded_path(data_id, extension):
    if not DATA_ID.fullmatch(data_id) or not re.fullmatch(r"\.[a-zA-Z0-9]+", extension):
        raise ValueError(f"Unexpected data filename: {data_id}{extension}")
    return Path(data_id[:2], data_id[2:4], data_id + extension)


def copy_files(bundle, inventory):
    source = REPO / "data"
    missing = set()
    recovered_packages = []
    assets = set()

    def copy_file(relative, source_path=None, *, required=False):
        original = source_path or source / relative
        target = bundle / relative
        if target.is_file():
            return
        if not original.is_file():
            if required:
                raise FileNotFoundError(original)
            missing.add(relative.as_posix())
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, target)
        if target.stat().st_size != original.stat().st_size:
            raise IOError(f"File size changed during copy: {original}")

    for video in inventory["videos"]:
        copy_file(Path("media") / sharded_path(video["file"], video["extension"]), required=True)

    for data_id in inventory["result_ids"]:
        path = sharded_path(data_id, ".zip")
        target = Path("predictions") / path
        original = source / target
        fallback = source / "analyser" / path
        if not original.is_file() and fallback.is_file():
            original = fallback
            recovered_packages.append(data_id)
        copy_file(target, original)
        if not (bundle / target).is_file():
            continue

        with ZipFile(bundle / target) as archive:
            for entry in archive.infolist():
                member = PurePosixPath(entry.filename)
                if DATA_ID.fullmatch(member.stem) and member.suffix.lower() in IMAGE_EXTENSIONS:
                    image = Path("predictions") / sharded_path(member.stem, member.suffix)
                    if not (bundle / image).is_file():
                        if (source / image).is_file():
                            copy_file(image)
                        else:
                            (bundle / image).parent.mkdir(parents=True, exist_ok=True)
                            with archive.open(entry) as reader, (bundle / image).open("wb") as writer:
                                shutil.copyfileobj(reader, writer)
                if member.name == "meta.yml" and DATA_ID.fullmatch(member.parent.name):
                    child = Path("predictions") / sharded_path(member.parent.name, ".zip")
                    if (source / child).is_file():
                        copy_file(child)

    for image_path in inventory["cluster_images"]:
        image = PurePosixPath(urlsplit(image_path.replace("\\", "/")).path)
        assets.add(Path("predictions") / sharded_path(image.stem, image.suffix))
    for asset in sorted(assets):
        copy_file(asset)

    for export_id in inventory["completed_exports"]:
        export = Path("backend_cache", "visualization_exports", export_id)
        copy_file(export / "output.mp4")
        copy_file(export / "snapshot.json")

    for batch_source in inventory["batch_sources"]:
        relative = PurePosixPath(batch_source).relative_to("/tmp/video_batches")
        if not relative.parts or any(
            part == ".." or "\\" in part or ":" in part for part in relative.parts
        ):
            raise ValueError(f"Unexpected batch source: {batch_source}")
        copy_file(Path("tmp", "video_batches", *relative.parts), required=True)

    inventory["recovered_result_ids"] = recovered_packages
    inventory["missing_files"] = sorted(missing)
    (bundle / "manifest.json").write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8")


def export_library():
    destination = Path.home() / "Downloads" / USERNAME
    if destination.exists():
        raise FileExistsError(f"Destination already exists: {destination}")
    if not destination.parent.is_dir():
        raise FileNotFoundError(destination.parent)

    with tempfile.TemporaryDirectory(prefix=f".{USERNAME}-", dir=destination.parent) as temp:
        bundle = Path(temp) / USERNAME
        bundle.mkdir()
        print("Creating and filtering an isolated PostgreSQL copy…", flush=True)
        inventory = create_database_export(bundle)
        print(f"Copying files for {inventory['counts']['videos']} videos…", flush=True)
        copy_files(bundle, inventory)
        with (bundle / "tibava.dump").open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        (bundle / "SHA256SUMS").write_bytes(f"{checksum}  tibava.dump\n".encode("ascii"))
        bundle.rename(destination)

    print(f"Exported to {destination}")
    print(f"Missing files listed in manifest.json: {len(inventory['missing_files'])}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--filter":
        filter_clone(sys.argv[2])
    elif len(sys.argv) == 1:
        export_library()
    else:
        sys.exit("Usage: python scripts/copy_chiaoitseng_data.py")
