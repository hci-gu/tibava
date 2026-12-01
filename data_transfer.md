# Transfer TIB-AV-A data from Windows to Ubuntu

Exclude the test account and its disposable data. If Windows has no accounts
or content you need to preserve, start fresh on Ubuntu and skip the transfer.
If you only need a few original videos, copy those files and upload them
through Ubuntu. A database transfer is needed if you want to preserve
existing accounts, annotations, timelines or other application history.

For a migration that preserves history, use the 1 TB drive to carry a
filtered PostgreSQL dump and only the files that the retained records need.
This procedure replaces the Ubuntu application dataset and keeps its
previous dataset for rollback. If both installations contain data that
must be combined, plan a separate merge before proceeding.

## What goes on the drive

| Windows source | What to transfer |
| --- | --- |
| PostgreSQL service (`tibava` database) | A custom-format dump of an isolated copy filtered to the accounts and data you want to keep. Preserve existing record IDs and relationships. |
| `data/media/` | Originals for retained videos. The path uses the 32-character `Video.file` UUID and `Video.ext`. Preserve the two sharding directories and the existing filename. |
| `data/predictions/` | For existing analyses, copy the ZIPs keyed by retained `PluginRunResult.data_id`, plus companion assets referenced by those results, including extracted thumbnails, cluster images and other result images. Keep a file if any retained record uses it. |
| `data/backend_cache/visualization_exports/` | For completed exports you want to keep, copy the retained export directories by export UUID so both the video and its manifest remain available. |
| `data/tmp/video_batches/` | Copy staged sources only for retained pending or failed batches you intend to resume. Follow the stored source paths on batch and batch-item records. |

Let Ubuntu download the models. Leave `data/models/`, the Docker Desktop
disk image, raw `data/db/`, Valkey data and ordinary caches on Windows. The
analyser can re-upload retained originals on demand. Clear
`Video.analyser_data_id`, `Video.analyser_data_file` and
`Video.analyser_data_ext` for retained videos in the database copy so future
analysis does not reuse IDs for files left in Windows `data/analyser/`.
Use the existing Ubuntu Compose configuration, secrets and Caddy volumes.

The examples assume the repository's `./data` bind mounts and the default
PostgreSQL database and user (`tibava` and `postgres`). On each machine, use
the same Compose files, project name and environment options as the deployed
stack. `docker compose config --services`, `docker compose ps`, and the running
containers' mounts in `docker inspect` can confirm the project and paths. If a
data subdirectory is itself a mount point or symlink, adapt the staging and
rollback moves to the actual storage layout before proceeding.
If `BATCH_UPLOAD_ROOT` is customized, use its actual bind mount and preserve
the container path so pending batch records can find their source files.

## 1. Prepare the 1 TB drive and drain jobs

- Use a drive that both Windows and Ubuntu can read, such as a drive already
  formatted as exFAT or NTFS. Check its actual free space. It needs room for
  the listed files and the dump. Ubuntu also needs enough free space for the
  incoming files and restored database while retaining its current dataset.
- Record the Windows application commit and compare it with the Ubuntu
  deployment. Use the same application revision or a tested upgrade path.
  Record a few representative videos, annotations, results and exports to
  compare after the move.
- Block new uploads and job submissions on both installations and let existing
  work finish. Check the batch UI and the Celery workers' active, reserved and
  scheduled jobs. With the default broker configuration, the following commands
  also check for the default queue and its priority variants. Expect a queue
  length of zero and no pending priority lists. A missing reply from a
  worker is a failed check. For custom queues, check those queues too.
  Resolve interrupted jobs before transfer or record which jobs need
  reconciliation after restore.

  ```text
  docker compose exec -T celery uv run --locked --package backend celery -A tibava inspect active
  docker compose exec -T celery uv run --locked --package backend celery -A tibava inspect reserved
  docker compose exec -T celery uv run --locked --package backend celery -A tibava inspect scheduled
  docker compose exec -T valkey valkey-cli -p 6380 LLEN celery
  docker compose exec -T valkey valkey-cli -p 6380 --scan --pattern 'celery*'
  ```

## 2. Filter the snapshot and pack the drive

1. Confirm the exact test username and list the accounts and videos to keep.
   Review videos with no owner and useful records attached to the test account.
   Deleting that account can cascade to its videos, batches, saved presets,
   annotations, annotation categories, shortcuts and exports. Check whether
   any of those records are used by retained data. Preserve or reassign
   anything you want to keep before pruning the account.
2. With the Windows application and workers stopped, take a local PostgreSQL
   dump and restore it to a disposable database. Use an isolated Django
   environment pointed at that copy, with separate media, predictions and
   export directories. Django deletion hooks can remove files in those
   locations. Apply the account exclusion and clear the analyser cache
   fields in the copy, then verify the retained counts and relationships.
   Keep the original database and files available during the move.
3. Use the retained database records to build a file list and copy only those
   files to a new `tibava-transfer` directory on the 1 TB drive. Preserve
   paths relative to `data/`. Inspect the result packages and stored asset
   paths when building the prediction list. A result ZIP can have companion
   files with different IDs. If a batch source or result cannot be located,
   decide whether it can be regenerated before transferring its database
   record. Compare the copy against the file list and review any omissions
   before ejecting the drive.
4. Dump the **filtered database** as a PostgreSQL custom archive named
   `tibava.dump` and put it in the same transfer directory. The example
   below assumes the filtered database is already restored and pruned under
   the name `tibava_transfer` in the Compose PostgreSQL service. Adapt the
   command to the instance hosting the copy. Writing inside the container
   and using Compose to copy the archive preserves its binary contents
   across PowerShell versions.
[Docker Compose cp reference](https://docs.docker.com/reference/cli/docker/compose/cp/)
[PostgreSQL 14 pg_dump](https://www.postgresql.org/docs/14/app-pgdump.html)

```powershell
$composeOptions = @('-f', 'docker-compose.yml')
$transferRoot = 'E:\tibava-transfer'

docker compose @composeOptions exec -T postgres pg_dump -U postgres -d tibava_transfer -Fc -f /tmp/tibava-transfer.dump
if ($LASTEXITCODE -ne 0) { throw 'Filtered PostgreSQL dump failed' }
docker compose @composeOptions exec -T postgres pg_restore --list /tmp/tibava-transfer.dump | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL archive check failed' }
docker compose @composeOptions cp postgres:/tmp/tibava-transfer.dump (Join-Path $transferRoot 'tibava.dump')
if ($LASTEXITCODE -ne 0) { throw 'Copying the PostgreSQL dump failed' }
docker compose @composeOptions exec -T postgres rm /tmp/tibava-transfer.dump

$dumpHash = (Get-FileHash -LiteralPath (Join-Path $transferRoot 'tibava.dump') -Algorithm SHA256 -ErrorAction Stop).Hash
"$($dumpHash.ToLowerInvariant())  tibava.dump" |
    Set-Content -LiteralPath (Join-Path $transferRoot 'SHA256SUMS') -Encoding ascii
```

Safely eject the drive and keep the Windows application services stopped
until the Ubuntu cutover is accepted.

## 3. Stage the files on Ubuntu

Find the transfer drive using `lsblk -o NAME,SIZE,FSTYPE,LABEL,MOUNTPOINTS`.
Use its existing mount or mount the identified partition read-only, for
example `sudo mount -o ro /dev/sdX1 /mnt/tibava-transfer` after creating the
mount point. Substitute the actual device and mount point. From the Ubuntu
Compose directory, run the following in Bash. Keep this shell open so the
paths and Compose options are available for the cutover.

```bash
transfer=/mnt/tibava-transfer/tibava-transfer
incoming="$PWD/data/.transfer-incoming"
previous="$PWD/data/.transfer-before-windows"
dc=(docker compose -f docker-compose.cuda.yml)

(set -eu
  (cd "$transfer" && tr -d '\r' < SHA256SUMS | sha256sum --check)
  sudo mkdir "$incoming"
  sudo mkdir -p "$incoming"/{media,predictions,analyser,backend_cache,cache,tmp}
  for directory in media predictions backend_cache/visualization_exports tmp/video_batches; do
    if [ ! -d "$transfer/$directory" ]; then continue; fi
    sudo rsync -rt -- "$transfer/$directory/" "$incoming/$directory/"
    differences=$(sudo rsync -rcni --delete -- "$transfer/$directory/" "$incoming/$directory/")
    if [ -n "$differences" ]; then
      printf '%s\n' "$differences"
      exit 1
    fi
  done
)
```

The checksum pass reads the files on both drives and can take time. Continue
after the dump hash passes and the file comparison reports no differences.
Check that the staged paths are readable and writable by the Ubuntu service
users, using the existing Ubuntu data directories as the reference for
ownership and permissions. If the Ubuntu batch scheduler was intentionally
paused, preserve that operational setting in the staged `backend_cache` by
copying its `batch-processing.paused` marker.

## 4. Cut over the Ubuntu deployment

Confirm the Ubuntu queues are drained and keep access blocked during cutover.
Stop the stack and move the existing directories into a rollback directory.
The directory moves below assume all paths are on the same filesystem and
`data/db` is the project's PostgreSQL bind mount. Read through the block
first. If a command fails, stop and inspect which directories already moved
before resuming or rolling back. If the source uses additional PostgreSQL
roles, extensions or tablespaces, provision them on the new cluster after
initialization and before running `pg_restore`.

```bash
(set -eu
  directories=(db media predictions analyser backend_cache cache tmp)
  for directory in "${directories[@]}"; do
    test ! -L "data/$directory"
    if mountpoint -q "data/$directory"; then exit 1; fi
  done
  sudo mkdir "$previous"
  "${dc[@]}" stop -t 120
  for directory in "${directories[@]}"; do
    if [ -d "data/$directory" ]; then
      sudo mv -T -- "data/$directory" "$previous/$directory"
    fi
    if [ "$directory" != db ]; then
      sudo mv -T -- "$incoming/$directory" "data/$directory"
    fi
  done

  # Compose creates data/db and PostgreSQL initializes a clean cluster.
  "${dc[@]}" up -d --wait --force-recreate postgres
  "${dc[@]}" exec -T postgres pg_isready -h 127.0.0.1 -U postgres -d tibava
  "${dc[@]}" exec -T postgres pg_restore -U postgres -d tibava --single-transaction \
    < "$transfer/tibava.dump"
  "${dc[@]}" run --rm --no-deps backend uv run --locked --package backend \
    python3 /app/backend/src/backend/manage.py migrate
)
```

If the TCP readiness check fails during initialization, wait until it passes
and resume at the restore command. The restore uses one transaction and stops
on errors.
[PostgreSQL 14 pg_restore](https://www.postgresql.org/docs/14/app-pgrestore.html)

For the repository's default Valkey setup, DB 0 is the drained Celery broker
and DB 1 is the rebuildable analyser cache. Clear the old **Ubuntu analyser
cache only** before starting the application, after confirming the deployed
configuration uses DB 1 exclusively for that cache.

```bash
"${dc[@]}" up -d valkey &&
  "${dc[@]}" exec -T valkey valkey-cli -p 6380 -n 1 FLUSHDB
```

Confirm the cache command returned `OK`, then bring up the stack and inspect
its status. A cold CUDA inference startup can take several minutes.

```bash
"${dc[@]}" up -d
"${dc[@]}" ps
"${dc[@]}" logs --tail=80 postgres backend celery analyser inference_ray
```

## 5. Verify and reopen access

- Confirm the test account and its discarded records are absent. Sign in
  with a retained account and compare the library and batch history with
  the inventory. Play representative videos and inspect annotations,
  thumbnails, analysis results and any retained visualization exports.
- Upload and analyse one small test video to check writes and the worker path.
  Check for interrupted jobs before allowing scheduling to resume. Retry
  individual jobs as needed.
- Reopen access once the restored data and processing checks pass. Keep the
  transfer drive and previous Ubuntu data until the migration is accepted and
  the Ubuntu deployment has its own verified backup.

## Roll back on Ubuntu

If verification fails, block access and stop the stack. For each directory
already moved in step 4, move the imported copy out of the way, then return
its original directory from `data/.transfer-before-windows/` if one existed.
For example, to switch the database back after a complete cutover, first
create an empty holding directory with `sudo mkdir data/.transfer-failed`,
then move `data/db` to `data/.transfer-failed/db` and move
`data/.transfer-before-windows/db` back to `data/db`. Repeat for the other
directories and restore any model files changed during cutover. If rolling
back after the test job, drain or reconcile any new broker work before
restarting against the previous database. Clear the rebuildable analyser
cache again using the Valkey command in step 4. Recreate the containers with
`"${dc[@]}" up -d --force-recreate` and check the original dataset before
reopening access. If Windows will serve users again, restart its application
services with the original Compose options and direct users to that instance.
