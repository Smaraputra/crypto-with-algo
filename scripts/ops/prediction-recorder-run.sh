#!/bin/bash
# shellcheck shell=bash
# Host runner of the hourly prediction-market recorder (scripts/research/prediction-recorder.ts).
# One call runs the recorder once, in a short-lived container, as the calling user.
#
#   prediction-recorder-run.sh
#
# It is meant for the host crontab (times in UTC):
#
#   17 * * * *  <root>/prediction-run.sh >> <root>/logs/prediction.log 2>&1
#
# Minute 17 keeps clear of the hour change of the tape files (0) and the other scheduled jobs.
#
# ONE RUN AT A TIME. This script holds a kernel file lock (flock) on <root>/locks/prediction.lock
# for the whole run, so a run that is still going makes the next one exit 75 at once, and a killed
# run leaves no stale lock behind.
#
# Layout under RECORDERS_HOME (default $HOME/lighter-track/recorders):
#   app/       a copy of the repository's scripts/, src/ and tsconfig.json at one commit (a symlink
#              to app-<commit>), with the commit id in app/REVISION. Resolved via pwd -P so the
#              container mounts the pinned folder even if app is repointed.
#   out/       the recorder's output
#   logs/      one log file, one line per run
#   locks/     the lock files
#
# Nothing here reads a secret: no env file is passed, and the container gets no key. It uses the
# default bridge network only (no --network flag, no compose service).
#
# CPU: one named core (6, shared only with the stream checker). Cores 0 to 5 belong to registered
# research jobs, core 7 to the stream recorders. PREDICTION_RECORDER_CPUSET must be 6, 7 or 6-7,
# or PREDICTION_RECORDER_ANY_CPUSET=1 must be set.
#
# Disk: a run is skipped (exit 75) while the output disk has less than
# PREDICTION_RECORDER_MIN_FREE_GB free (default 60).
#
# Exit codes of the recorder: 0 every call ok, 2 some calls failed, 1 none ok. This script adds
# 64 (bad argument, missing layout, an unopenable lock file or unreadable disk space) and 75 (lock held or disk floor).
set -u

if [ "$#" -gt 0 ]; then
  echo "usage: $0" >&2
  exit 64
fi

root="${RECORDERS_HOME:-$HOME/lighter-track/recorders}"
image="${PREDICTION_RECORDER_IMAGE:-crypto-ops:stream-recorders}"
cpus="${PREDICTION_RECORDER_CPUSET:-6}"
min_free_gb="${PREDICTION_RECORDER_MIN_FREE_GB:-60}"
out="$root/out"
stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

app="$(cd "$root/app" 2>/dev/null && pwd -P)"
if [ -z "$app" ] || [ ! -f "$app/scripts/research/prediction-recorder.ts" ] || [ ! -d "$app/src" ] || [ ! -f "$app/tsconfig.json" ] || [ ! -d "$out" ] || [ ! -d "$root/locks" ]; then
  echo "$stamp prediction: missing app, scripts/research/prediction-recorder.ts, src, tsconfig.json, out or locks under $root" >&2
  exit 64
fi

# One core outside the registered research jobs: cores 0 to 5 are theirs.
if [ "${PREDICTION_RECORDER_ANY_CPUSET:-0}" != "1" ]; then
  case "$cpus" in
    6 | 7 | 6-7) ;;
    *)
      echo "$stamp prediction: PREDICTION_RECORDER_CPUSET must be 6, 7 or 6-7 (set PREDICTION_RECORDER_ANY_CPUSET=1 to override), got '$cpus'" >&2
      exit 64
      ;;
  esac
fi

# A folder the container user cannot write would leave a run that fails inside the container, every hour.
if [ ! -w "$out" ]; then
  echo "$stamp prediction: $out is not writable by $(id -u)" >&2
  exit 64
fi
# The recorder writes to out/prediction-snapshots. A file there, or a folder the container user cannot write
# (left by an earlier run as another user), passes the check above and fails inside the container every hour.
# An absent folder is fine: the container creates it, because out is writable.
if [ -e "$out/prediction-snapshots" ] && [ ! -d "$out/prediction-snapshots" ]; then
  echo "$stamp prediction: $out/prediction-snapshots exists and is not a directory" >&2
  exit 64
fi
if [ -e "$out/prediction-snapshots" ] && [ ! -w "$out/prediction-snapshots" ]; then
  echo "$stamp prediction: $out/prediction-snapshots is not writable by $(id -u)" >&2
  exit 64
fi

# The lock stays held by this process and by the container client it becomes (exec keeps descriptor 9 open).
# A lock file that cannot be opened is not "the previous run holds the lock": say what is wrong, or the
# hourly cron line would hide it behind exit 75.
exec 9> "$root/locks/prediction.lock" || {
  echo "$stamp prediction: cannot open $root/locks/prediction.lock" >&2
  exit 64
}
if ! flock -n 9; then
  echo "$stamp prediction: skipped, the previous run still holds the lock" >&2
  exit 75
fi

free_kb="$(df -Pk "$out" | awk 'NR==2 {print $4}')"
case "$free_kb" in
  '' | *[!0-9]*)
    echo "$stamp prediction: cannot read the free disk space of $out" >&2
    exit 64
    ;;
esac
if [ "$free_kb" -lt $((min_free_gb * 1024 * 1024)) ]; then
  echo "$stamp prediction: skipped, less than ${min_free_gb} GB free" >&2
  exit 75
fi

rev=""
if [ -f "$app/REVISION" ]; then
  rev="$(head -n 1 "$app/REVISION" | tr -cd 'a-f0-9')"
fi

exec docker run --rm --name "prediction-recorder-$$" \
  --cpuset-cpus "$cpus" --memory 512m --cpu-shares 128 \
  --user "$(id -u):$(id -g)" \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m,mode=1777 \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 --init \
  -e HOME=/tmp -e TMPDIR=/tmp -e XDG_CACHE_HOME=/tmp -e "RECORDER_REV=$rev" \
  -v "$app/scripts:/app/scripts:ro" -v "$app/src:/app/src:ro" -v "$app/tsconfig.json:/app/tsconfig.json:ro" \
  -v "$root/out:/out" \
  "$image" node --import tsx scripts/research/prediction-recorder.ts --out /out
