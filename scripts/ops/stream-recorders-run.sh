#!/bin/bash
# shellcheck shell=bash
# Host runner of the long-lived stream recorders (scripts/research/bybit-liquidation-recorder.ts,
# hyperliquid-trades-recorder.ts) and their checks (stream-check.ts for Bybit,
# hyperliquid-trades-report.ts for Hyperliquid). Runs one long-lived container a recorder,
# pinned to a reserved CPU core, as the calling user.
#
#   stream-recorders-run.sh bybit-liquidation|hyperliquid-trades start|stop|status|check [check flags]
#
# Layout under RECORDERS_HOME (default $HOME/lighter-track/recorders):
#   app/       a copy of the repository's scripts/, src/ and tsconfig.json at one commit
#              (a symlink to app-<commit>), with the commit id in app/REVISION. Resolved via
#              pwd -P at start/check so the container stays pinned even if app is repointed.
#   out/       the recorders' output, one folder each (bybit-liquidation/, hyperliquid-trades/)
#
# The recorder runs as `node --import tsx`: the tsx command would relay SIGTERM through a second
# process and can kill a busy recorder before it has closed its files.
#
# Limits:
#   start: --cpuset-cpus STREAM_RECORDERS_CPUSET (default 7; only 7 or 6-7 are accepted unless
#          STREAM_RECORDERS_ANY_CPUSET=1), --memory STREAM_RECORDERS_MEMORY
#          (default 512m), --pids-limit 128, --read-only rootfs with 64m /tmp tmpfs,
#          --cap-drop ALL, --security-opt no-new-privileges, --restart unless-stopped,
#          --stop-timeout 30, rotating json-file logs (10m x 3).
#   check: --cpuset-cpus STREAM_CHECK_CPUSET (default 6, one core: the recorder has 7, cores 0 to 5
#          belong to registered research jobs; only 6, 7 or 6-7 are accepted unless
#          STREAM_CHECK_ANY_CPUSET=1), --memory 1g, --read-only rootfs, --network none, /out mounted
#          read-only. The check reads every hour file as a stream, so its memory does not grow with the hour.
#   Every recorder container carries the label stream-recorder=<name>. stop refuses a container of that
#   name that does not carry it (it is not this runner's).
#
# Security:
#   Nothing here reads a secret: no env file is passed, and the container gets no key.
#   The recorder uses the default bridge network only (no project network, no compose service);
#   the check runs with --network none.
#
# Disk:
#   start refuses to launch (exit 75) when free space on $out is below
#   STREAM_RECORDERS_MIN_FREE_GB (default 60).
#
# Exit codes:
#   0   success (for check: coverage OK)
#   2   for check: coverage NOT OK
#   64  bad argument, extra arguments on non-check command, missing layout, an output folder the
#       container user cannot write, an output path that is not a folder, a free-space floor that is not a
#       whole number, a recorder cpuset outside 7 or 6-7, a check cpuset outside 6-7, a container to stop that is missing or lacks the label,
#       or container exists
#   75  free space below STREAM_RECORDERS_MIN_FREE_GB
#   *   exit code from docker stop / rm / logs / run
set -u

usage() {
  echo "usage: $0 bybit-liquidation|hyperliquid-trades start|stop|status|check [check flags]" >&2
  exit 64
}

name="${1:-}"
cmd="${2:-}"

case "$name" in
  bybit-liquidation) check_script=scripts/research/stream-check.ts ;;
  hyperliquid-trades) check_script=scripts/research/hyperliquid-trades-report.ts ;;
  *) usage ;;
esac

case "$cmd" in
  start | stop | status | check) ;;
  *) usage ;;
esac

shift 2
if [ "$cmd" != "check" ] && [ "$#" -gt 0 ]; then
  usage
fi

root="${RECORDERS_HOME:-$HOME/lighter-track/recorders}"
image="${STREAM_RECORDERS_IMAGE:-crypto-ops:stream-recorders}"
cpus="${STREAM_RECORDERS_CPUSET:-7}"
check_cpus="${STREAM_CHECK_CPUSET:-6}"
memory="${STREAM_RECORDERS_MEMORY:-512m}"
min_free_gb="${STREAM_RECORDERS_MIN_FREE_GB:-60}"
out="$root/out"
container="stream-recorder-$name"

resolve_app() {
  app="$(cd "$root/app" 2>/dev/null && pwd -P)"
  if [ -z "$app" ] || [ ! -f "$app/scripts/research/$name-recorder.ts" ] || [ ! -d "$app/src" ] || [ ! -f "$app/tsconfig.json" ] || [ ! -d "$out" ]; then
    echo "$name: missing $root/app/scripts/research/$name-recorder.ts, src, tsconfig.json or $out" >&2
    exit 64
  fi
  rev=""
  if [ -f "$app/REVISION" ]; then
    rev="$(head -n 1 "$app/REVISION" | tr -cd 'a-f0-9')"
  fi
}

case "$cmd" in
  start)
    resolve_app
    # A value the recorder would refuse, found here instead of after a detached start and a restart loop.
    case "$min_free_gb" in
      '' | *[!0-9]*)
        echo "$name: STREAM_RECORDERS_MIN_FREE_GB must be a whole number of GB, got '$min_free_gb'" >&2
        exit 64
        ;;
    esac
    # Cores 0 to 5 belong to registered research jobs and core 6 to the checker: the recorder has core 7.
    if [ "${STREAM_RECORDERS_ANY_CPUSET:-0}" != "1" ]; then
      case "$cpus" in
        7 | 6-7) ;;
        *)
          echo "$name: STREAM_RECORDERS_CPUSET must be 7 or 6-7 (set STREAM_RECORDERS_ANY_CPUSET=1 to override), got '$cpus'" >&2
          exit 64
          ;;
      esac
    fi
    # A file (or anything else) where the recorder's folder belongs passes -w and fails in the container.
    if [ -e "$out/$name" ] && [ ! -d "$out/$name" ]; then
      echo "$name: $out/$name exists and is not a directory" >&2
      exit 64
    fi
    # A folder the container user cannot write (left by an earlier run as another user, or mounted
    # read-only) would leave a recorder that is "Up" and writes nothing.
    if [ ! -w "$out" ]; then
      echo "$name: $out is not writable by $(id -u)" >&2
      exit 64
    fi
    if [ -e "$out/$name" ] && [ ! -w "$out/$name" ]; then
      echo "$name: $out/$name is not writable by $(id -u)" >&2
      exit 64
    fi
    if docker container inspect "$container" >/dev/null 2>&1; then
      echo "$name: container $container already exists, stop it first" >&2
      exit 64
    fi

    free_kb="$(df -Pk "$out" | awk 'NR==2 {print $4}')"
    case "$free_kb" in
      '' | *[!0-9]*)
        echo "$name: cannot read the free disk space of $out" >&2
        exit 64
        ;;
    esac
    if [ "$free_kb" -lt $((min_free_gb * 1024 * 1024)) ]; then
      echo "$name: skipped, less than ${min_free_gb} GB free" >&2
      exit 75
    fi

    exec docker run -d --name "$container" --restart unless-stopped \
      --label "stream-recorder=$name" \
      --cpuset-cpus "$cpus" --memory "$memory" --user "$(id -u):$(id -g)" \
      --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m,mode=1777 \
      --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 \
      --init --stop-timeout 30 --log-opt max-size=10m --log-opt max-file=3 \
      -e HOME=/tmp -e TMPDIR=/tmp -e XDG_CACHE_HOME=/tmp -e "RECORDER_REV=$rev" \
      -v "$app/scripts:/app/scripts:ro" -v "$app/src:/app/src:ro" -v "$app/tsconfig.json:/app/tsconfig.json:ro" \
      -v "$out:/out" \
      "$image" node --import tsx "scripts/research/$name-recorder.ts" --out /out --min-free-gb "$min_free_gb"
    ;;

  stop)
    # The name is exact and the container must be one this runner started (it carries the label).
    found="$(docker container inspect --format '{{.Name}}|{{ index .Config.Labels "stream-recorder" }}' "$container" 2>/dev/null)"
    if [ "$found" != "/$container|$name" ]; then
      echo "$name: no container named exactly $container with the label stream-recorder=$name, nothing stopped" >&2
      exit 64
    fi
    docker stop -t 30 "$container" || exit $?
    docker rm "$container" || exit $?
    ;;

  status)
    docker ps -a --filter "name=^/$container\$" --format '{{.Names}} | {{.Status}} | {{.Image}}'
    docker logs --tail 5 "$container"
    ;;

  check)
    resolve_app
    # One core outside the registered research jobs: the recorder has 7, cores 0 to 5 are theirs.
    if [ "${STREAM_CHECK_ANY_CPUSET:-0}" != "1" ]; then
      case "$check_cpus" in
        6 | 7 | 6-7) ;;
        *)
          echo "$name: STREAM_CHECK_CPUSET must be 6, 7 or 6-7 (set STREAM_CHECK_ANY_CPUSET=1 to override), got '$check_cpus'" >&2
          exit 64
          ;;
      esac
    fi
    exec docker run --rm --name "stream-check-$name-$$" \
      --cpuset-cpus "$check_cpus" --memory 1g --user "$(id -u):$(id -g)" \
      --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m,mode=1777 \
      --cap-drop ALL --security-opt no-new-privileges --network none \
      -e HOME=/tmp -e TMPDIR=/tmp -e XDG_CACHE_HOME=/tmp \
      -v "$app/scripts:/app/scripts:ro" -v "$app/src:/app/src:ro" -v "$app/tsconfig.json:/app/tsconfig.json:ro" \
      -v "$out:/out:ro" \
      "$image" node --import tsx "$check_script" --dir "/out/$name" ${@+"$@"}
    ;;
esac
