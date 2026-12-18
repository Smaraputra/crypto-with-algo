#!/bin/bash
# shellcheck shell=bash
# Host runner of the keyless forward data recorders (scripts/research/deribit-recorder.ts, news-recorder.ts,
# okx-recorder.ts). One call runs one recorder once, in a short-lived container, as the calling user.
#
#   data-recorders-run.sh deribit|news|okx
#
# It is meant for the host crontab (times in UTC):
#
#   52 * * * *     <root>/run.sh deribit >> <root>/logs/deribit.log 2>&1
#   37 * * * *     <root>/run.sh okx     >> <root>/logs/okx.log 2>&1
#   4-59/5 * * * * <root>/run.sh news    >> <root>/logs/news.log 2>&1
#
# The minutes keep clear of the hour change of the tape files (0), the lab jobs (3, 8, 20) and the venue recorder (7).
#
# ONE RUN AT A TIME. This script holds a kernel file lock (flock) on <root>/locks/<name>.lock for the whole run, so a
# run that is still going makes the next one exit 75 at once, and a killed run leaves no stale lock behind. The news
# recorder keeps a state file and relies on this lock: always start it through this script, never by hand against the
# live output folder.
#
# Layout under RECORDERS_HOME (default $HOME/lighter-track/recorders):
#   app/       a copy of the repository's scripts/, src/ and tsconfig.json at one commit (a symlink to app-<commit>),
#              with the commit id in app/REVISION. The recorders write that id into every manifest (`rev`)
#   out/       the recorders' output, one folder each (deribit-snapshots/, okx-snapshots/, news-items/)
#   logs/      one log per recorder, one line per run
#   locks/     the lock files
#
# Nothing here reads a secret: no env file is passed, and the container gets no key and no project network. It is not
# a compose service, so a deploy never touches it and it never restarts the tape.
#
# Disk: a run is skipped (exit 75) while the output disk has less than RECORDERS_MIN_FREE_GB free (default 12). The
# tape recorder refuses rows below 10 GB, so these recorders stop first and can never be what fills the disk.
#
# Exit codes of a recorder: 0 every call ok, 2 some calls failed, 1 none ok. This script adds 64 (bad argument or
# layout) and 75 (lock held, or disk floor).
set -u

name="${1:-}"
case "$name" in
  deribit | news | okx) ;;
  *)
    echo "usage: $0 deribit|news|okx" >&2
    exit 64
    ;;
esac

root="${RECORDERS_HOME:-$HOME/lighter-track/recorders}"
image="${RECORDERS_IMAGE:-crypto-ops:data-recorders}"
min_free_gb="${RECORDERS_MIN_FREE_GB:-12}"
app="$root/app"
out="$root/out"
stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

if [ ! -f "$app/scripts/research/$name-recorder.ts" ] || [ ! -d "$out" ] || [ ! -d "$root/locks" ]; then
  echo "$stamp $name: missing $app/scripts/research/$name-recorder.ts, $out or $root/locks" >&2
  exit 64
fi

# The lock stays held by this process and by the container client it becomes (exec keeps descriptor 9 open).
exec 9> "$root/locks/$name.lock"
if ! flock -n 9; then
  echo "$stamp $name: skipped, the previous run still holds the lock" >&2
  exit 75
fi

free_kb="$(df -Pk "$out" | awk 'NR==2 {print $4}')"
case "$free_kb" in
  '' | *[!0-9]*)
    echo "$stamp $name: cannot read the free disk space of $out" >&2
    exit 64
    ;;
esac
if [ "$free_kb" -lt $((min_free_gb * 1024 * 1024)) ]; then
  echo "$stamp $name: skipped, less than ${min_free_gb} GB free" >&2
  exit 75
fi

rev=""
if [ -f "$app/REVISION" ]; then
  rev="$(head -n 1 "$app/REVISION" | tr -cd 'a-f0-9')"
fi

exec docker run --rm --name "data-recorder-$name-$$" --user "$(id -u):$(id -g)" \
  -e HOME=/tmp -e NPM_CONFIG_UPDATE_NOTIFIER=false -e "RECORDER_REV=$rev" \
  --cpu-shares 128 --memory 512m \
  -v "$app/scripts:/app/scripts:ro" -v "$app/src:/app/src:ro" -v "$app/tsconfig.json:/app/tsconfig.json:ro" \
  -v "$out:/out" \
  "$image" npx --yes tsx "scripts/research/$name-recorder.ts" --out /out
