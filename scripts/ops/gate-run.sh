#!/usr/bin/env bash
# Test gate, server side (plan ~/.claude-2/plans/since-we-have-a-steady-fountain.md, part 2 item 2). On the research server
# only, from ~/x1-calibration/tools/. A PRE-CHECK of one commit or tree of this repository: the stages of
# .github/workflows/ci.yml in containers. CI on a ready PR stays the merge gate (owner 2026-12-01).
#   taskset -c 0-5 gate-run.sh image <playwright version>      build the gate image once (below), then stop
#   taskset -c 0-5 gate-run.sh run <id, 40> <tar sha256, 64>   one gate run of the tar that gate-send.sh placed
# Started by the server lead only, on the research lead's written word, as smara (never root), under nohup setsid and
# `taskset -c 0-5` (gate-send.sh does all of that for run). It refuses unless its own CPU affinity is exactly 0-5, so the host
# side (tar, hashes, the copy, the removal of node_modules) stays off core 6 (other test runs) and core 7 (the recorders).
# What dockerd itself does (image pull, layer setup, docker commit) cannot be pinned from here.
#
# Image crypto-ops:gate-node20-pw<version>: Node 20 as in ci.yml, with Chromium and its system packages from that Playwright
# version. `image` makes it in a container from node:20-bookworm (pulled), pinned to cores 0 to 5 with a 4g cap, running
# `npx -y playwright@<version> install --with-deps chromium` as the image's root user, with NO host mount, then `docker commit`
# with the label gate.playwright=<version>. Not `docker build`: a BuildKit build cannot be pinned off core 7, the recorders' core.
# `run` refuses an export whose package-lock.json names another playwright-core version than the label.
#
# The export: ~/x1-calibration/gate/incoming/<id>.tar, `git archive --format=tar --mtime=@1797436224 <id>` of the whole
# repository (gate-send.sh). Its sha256 must equal <tar sha256>. Checked before extraction: regular files and folders only,
# no absolute name, no "..". Extracted once into gate/src/<id> (through a .part folder, moved in place only when complete) with
# a MANIFEST.sha256 beside it, checked again before every run, then copied into the run's work folder (the stages write
# node_modules and .next there, never into src).
#
# Containers of a run, both on cores 0 to 5 (gate-* names), removed at the end whatever the exit:
#   gate-mongo-<id8>  mongo:7, user 999:999, cap-drop ALL, no-new-privileges, 1g, NO host mount (data on tmpfs), only on the
#                     network gate-int-<id8> (internal: no route out). Both networks are created per run and removed after it.
#   gate-app-<id8>    the gate image, user of the caller, cap-drop ALL, no-new-privileges, read-only root, /tmp a 4g tmpfs,
#                     /dev/shm 1g (Chromium), 10g with swap equal, pids 4096. TWO mounts: the run's work folder at /work and
#                     gate/cache at /cache (npm and mongodb-memory-server downloads), both rw, nothing else: no data folder, no
#                     pull, no ~/sandbox/out, no research-p3c, nothing sealed. Networks: gate-ext-<id8> (user-defined, with a
#                     route out for npm, the Binance API of the E2E env and the mongod download of the unit tests) and
#                     gate-int-<id8>, where it reaches gate-mongo-<id8> by name.
# Stages inside gate-app (the script STAGES below, fixed here, not taken from the export), each to /work/out/<stage>.log:
#   install    npm ci --legacy-peer-deps                     (a failure ends the run, exit 11)
#   lint       npm run lint
#   typecheck  npm run typecheck, NODE_OPTIONS=--max-old-space-size=4096
#   unit       npm test
#   build      npm run build, NODE_OPTIONS=--max-old-space-size=4096, with the env of ci.yml's e2e job
#   assemble   cp -r public .next/standalone/ and cp -r .next/static .next/standalone/.next/
#   e2e        npm run test:e2e -- --reporter=list,html, the e2e job's env, MONGODB_URI on gate-mongo-<id8>
# build, assemble and e2e run only when lint, typecheck and unit passed (needs: in ci.yml). CI=true, NO_COLOR=1 and
# NEXT_TELEMETRY_DISABLED=1 throughout. The list and html reporters replace the github and html reporters of
# playwright.config.ts for readable lines, they change no pass or fail.
# Prechecks: not root, CPU affinity 0-5, a lock (gate/.lock, one run at a time), no container named gate-* exists, no container
# named horizon-* or lighter-* runs, no running container's cpuset meets cores 0 to 5 (and none has no cpuset), 80 GiB free (the
# recorders stop writing under 60 GiB), both recorders read a numeric lagMsP99, the memory rule (caps of the running containers
# + 10g + 1g + 2 GB within MemTotal, MemAvailable at least 10g + 1g + 2 GB). `image` takes the same prechecks with 4g.
# A watchdog stops gate-app with `docker stop -t 60` after GATE_MAX_SECONDS (default 7200) and the log says so. To stop a run,
# send TERM to the pid printed as GATE_PID (under nohup and `&`, HUP and INT are ignored from the start and cannot be trapped):
# the containers are stopped and removed at once (`docker stop -t 10`, the stages' bash ignores TERM as PID 1), signals are then
# ignored until the cleanup has ended, and GATE_EXIT 143 is printed. An abort by `set -e` (a failed tar, docker or cp the script
# does not check by name) also ends in GATE_EXIT, with that command's code and no REFUSED line before it.
# Output: gate/runs/<stamp>-<pid>/out/ (mode 700): stages.out (the stage lines), one log per stage, memory.log (peak every 10 s), the
# Playwright report and test results when e2e failed. Links and special files the stages leave in /work/out are dropped. The
# work folder (source copy, node_modules, .next) is removed after.
# Printed: prechecks, container and mount lines, GATE_START, the stage lines, GATE_WALL_SECONDS, oom, timed_out, GATE_PEAK_BYTES,
# GATE_UNIT and GATE_E2E summary lines, one GATE_FAILED <stage> <test> per failed test (for e2e also the flaky ones, which
# GATE_E2E counts apart), FILE <log> sha256 and bytes, the last 60 lines of the first failed stage between GATE_TAIL_BEGIN and
# GATE_TAIL_END, and on every path as the LAST line GATE_EXIT <code>: 0 every stage passed, 1 a stage failed (an OOM kill
# inside a stage shows here, read oom=), 11 install failed, 2 refused, 64 usage, 143 TERM, other codes from docker (137: the
# container was killed, by oom or the watchdog).
# Each run appends one line to gate/attempts.log before it starts.
set -euo pipefail
ROOT=${GATE_ROOT:-$HOME/x1-calibration}
REC=${GATE_RECORDERS:-$HOME/lighter-track/recorders/out}
MEMINFO=${GATE_MEMINFO:-/proc/meminfo}
PROC_STATUS=${GATE_PROC_STATUS:-/proc/self/status}
CPUS=0-5
APP_MEMORY=10g
MONGO_MEMORY=1g
IMAGE_MEMORY=4g
MIN_FREE_KB=83886080
HEADROOM_KB=2097152
BASE=node:20-bookworm
MONGO=mongo:7
MAX_SECONDS=${GATE_MAX_SECONDS:-7200}
G=$ROOT/gate
CLEAN=
IMG_CLEAN=
PART=
refuse() { echo "REFUSED: $*"; exit 2; }
usage() { sed -n '5,6p' "$0"; exit 64; }
# One exit path: signals ignored from here on, cleanup of whatever this script started, then GATE_EXIT as the last line.
on_exit() {
  local rc=$1
  trap - EXIT
  trap '' HUP INT TERM
  set +e
  [ -z "$CLEAN" ] || cleanup
  [ -z "$IMG_CLEAN" ] || docker rm -f gate-image-build > /dev/null 2>&1
  [ -z "$PART" ] || rm -rf "$PART"
  echo "GATE_EXIT $rc"
  exit "$rc"
}
trap 'on_exit $?' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
echo "server $(date -u +%FT%TZ) test gate"
echo "GATE_PID $$"
[ $# -ge 1 ] || usage
[ "$(id -u)" -ne 0 ] || refuse "run as smara, never as root"
aff=$(awk '/^Cpus_allowed_list:/ {print $2}' "$PROC_STATUS")
[ "$aff" = "$CPUS" ] || refuse "CPU affinity is '$aff', start it under taskset -c $CPUS"
[[ $MAX_SECONDS =~ ^[0-9]+$ ]] && [ "$MAX_SECONDS" -ge 600 ] && [ "$MAX_SECONDS" -le 14400 ] || refuse "GATE_MAX_SECONDS is 600 to 14400"
install -d -m 700 "$G" "$G/incoming" "$G/logs" "$G/src" "$G/runs" "$G/cache" "$G/cache/npm" "$G/cache/mongoms"
exec 9> "$G/.lock"
flock -n 9 || refuse "another gate run or image build holds $G/.lock"

to_kb() { echo $(( ${1%g} * 1048576 )); }
expand_cpus() {
  local part lo hi i
  for part in ${1//,/ }; do
    case "$part" in
      *-*) lo=${part%-*}; hi=${part#*-}; for ((i = lo; i <= hi; i++)); do echo "$i"; done ;;
      '') ;;
      *) echo "$part" ;;
    esac
  done
}
# prechecks <memory to start, kB>
prechecks() {
  local need=$1 c g other set_of m caps=0 r p total avail free_kb all running
  all=$(docker ps -a --format '{{.Names}}') || refuse "docker ps -a failed"
  running=$(docker ps --format '{{.Names}}') || refuse "docker ps failed"
  for c in $all; do case "$c" in gate-*) refuse "container $c exists";; esac; done
  for c in $running; do case "$c" in horizon-*|lighter-*) refuse "container $c runs";; esac; done
  for other in $running; do
    set_of=$(docker inspect -f '{{.HostConfig.CpusetCpus}}' "$other") || refuse "docker inspect $other failed (read again)"
    [ -n "$set_of" ] || refuse "container '$other' has no cpuset, it may use every core"
    for c in $(expand_cpus "$set_of"); do
      for g in $(expand_cpus "$CPUS"); do [ "$c" != "$g" ] || refuse "container '$other' runs on cpus '$set_of', which meet $CPUS"; done
    done
    m=$(docker inspect -f '{{.HostConfig.Memory}}' "$other") || refuse "docker inspect $other failed (read again)"
    [ "$m" -gt 0 ] || refuse "container '$other' has no memory cap"
    caps=$((caps + m / 1024))
    echo "running $other cpuset $set_of memory $m"
  done
  free_kb=$(df -Pk "$ROOT" | awk 'NR==2 {print $4}'); echo "free $free_kb KiB"
  [ "$free_kb" -ge "$MIN_FREE_KB" ] || refuse "under 80 GiB free (the recorders stop writing under 60 GiB)"
  for r in bybit-liquidation hyperliquid-trades; do
    [ -r "$REC/$r/heartbeat.json" ] || refuse "LAG_NULL $r (no heartbeat file)"
    p=$(tr ',' '\n' < "$REC/$r/heartbeat.json" | sed -n 's/^"lagMsP99":\(.*\)/\1/p')
    echo "lag $r p99=$p"; [[ $p =~ ^[0-9]+$ ]] || refuse "LAG_NULL $r (read again)"
  done
  total=$(awk '/^MemTotal:/ {print $2}' "$MEMINFO"); avail=$(awk '/^MemAvailable:/ {print $2}' "$MEMINFO")
  echo "MemAvailable $avail kB, running caps $caps kB, MemTotal $total kB, new caps $need kB"
  [ $((caps + need + HEADROOM_KB)) -le "$total" ] || refuse "memory rule: caps + $need kB + 2 GB above MemTotal"
  [ "$avail" -ge $((need + HEADROOM_KB)) ] || refuse "MemAvailable under $need kB + 2 GB"
}

cmd_image() {
  [ $# -eq 1 ] || usage
  local ver=$1 tag base_id code=0
  [[ $ver =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || refuse "the Playwright version is x.y.z"
  tag=crypto-ops:gate-node20-pw$ver
  ! docker image inspect "$tag" > /dev/null 2>&1 || refuse "image $tag exists"
  prechecks "$(to_kb $IMAGE_MEMORY)"
  docker pull -q "$BASE" > /dev/null || refuse "docker pull $BASE failed"
  base_id=$(docker image inspect -f '{{.Id}}' "$BASE")
  echo "base $BASE $base_id"
  echo "GATE_IMAGE_START $(date -u +%FT%TZ) playwright $ver cpuset $CPUS memory $IMAGE_MEMORY"
  IMG_CLEAN=1
  # In the background and waited for, so TERM is handled at once (the EXIT trap removes the build container).
  { c=0; docker run --name gate-image-build --cpuset-cpus "$CPUS" --cpu-shares 256 --memory "$IMAGE_MEMORY" \
    --memory-swap "$IMAGE_MEMORY" --pids-limit 1024 -e PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    -e npm_config_update_notifier=false "$base_id" bash -c \
    "npx -y playwright@$ver install --with-deps chromium && chmod -R a+rX /ms-playwright && rm -rf /root/.npm /var/lib/apt/lists/*" \
    > "$G/logs/image-$ver.log" 2>&1 || c=$?; echo "$c" > "$G/logs/image-$ver.exit"; } &
  wait $!
  code=$(cat "$G/logs/image-$ver.exit")
  echo "GATE_IMAGE_RUN_EXIT $code (log gate/logs/image-$ver.log)"
  if [ "$code" -eq 0 ]; then
    docker commit --change 'ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright' --change "LABEL gate.playwright=$ver" \
      --change "LABEL gate.base=$base_id" --change 'CMD ["bash"]' gate-image-build "$tag" > /dev/null || code=$?
  fi
  docker rm -f gate-image-build > /dev/null 2>&1 || true
  IMG_CLEAN=
  [ "$code" -ne 0 ] || echo "GATE_IMAGE $tag $(docker image inspect -f '{{.Id}}' "$tag")"
  exit "$code"
}

# The stages, run by bash inside gate-app. Exit 0 all passed, 1 a stage failed, 11 install failed.
STAGES=$(cat <<'EOS'
set -u
out=/work/out
mkdir -p "$HOME"
st() {
  local n=$1 s=$SECONDS c=0; shift
  echo "GATE_STAGE_BEGIN $n $(date -u +%FT%TZ)"
  "$@" > "$out/$n.log" 2>&1 || c=$?
  echo "GATE_STAGE $n exit=$c seconds=$((SECONDS - s))"
  return "$c"
}
echo "node $(node --version) npm $(npm --version)"
st install npm ci --legacy-peer-deps || exit 11
fail=0
st lint npm run lint || fail=1
st typecheck env NODE_OPTIONS=--max-old-space-size=4096 npm run typecheck || fail=1
st unit npm test || fail=1
if [ "$fail" -ne 0 ]; then
  for s in build assemble e2e; do echo "GATE_STAGE $s skipped (lint, typecheck or unit failed)"; done
  exit 1
fi
export MONGODB_URI="mongodb://$GATE_MONGO:27017/cryptowithalgo-e2e" NEXTAUTH_SECRET=ci-test-secret-key-for-e2e \
  NEXTAUTH_URL=http://localhost:3000 BINANCE_API_URL=https://api.binance.com/api/v3 CRON_SECRET=ci-cron-secret \
  ADMIN_EMAIL=ci-admin@example.invalid NEXT_PUBLIC_TURNSTILE_SITE_KEY=1x00000000000000000000AA PLAYWRIGHT_HTML_OPEN=never
st build env NODE_OPTIONS=--max-old-space-size=4096 npm run build || exit 1
st assemble sh -c 'cp -r public .next/standalone/ && cp -r .next/static .next/standalone/.next/' || exit 1
if ! st e2e npm run test:e2e -- --reporter=list,html; then
  cp -r playwright-report test-results "$out/" 2> /dev/null
  exit 1
fi
exit 0
EOS
)

# Never fails: every step is guarded, signals are ignored while it runs, and CLEAN is cleared only at its end.
cleanup() {
  trap '' HUP INT TERM
  [ -z "${sampler:-}" ] || kill "$sampler" 2> /dev/null || true
  [ -z "${watchdog:-}" ] || kill "$watchdog" 2> /dev/null || true
  docker stop -t 10 "$aname" "$mname" > /dev/null 2>&1 || true
  docker rm -f -v "$aname" "$mname" > /dev/null 2>&1 || true
  docker network rm "$net" "$ext" > /dev/null 2>&1 || true
  [ -z "${pipe:-}" ] || wait "$pipe" 2> /dev/null || true
  if [ -d "$RUN/work" ]; then
    if [ -d "$RUN/work/out" ]; then
      find "$RUN/work/out" ! -type f ! -type d -delete 2> /dev/null || true
      cp -a "$RUN/work/out/." "$OUT/" 2> /dev/null || true
    fi
    chmod -R u+w "$RUN/work" 2> /dev/null || true
    rm -rf "$RUN/work" 2> /dev/null || echo "WARN: $RUN/work not removed"
  fi
  CLEAN=
}

cmd_run() {
  [ $# -eq 2 ] || usage
  local id=$1 tarsha=$2
  [[ $id =~ ^[0-9a-f]{40}$ ]] || refuse "the commit or tree must be the full 40 character id"
  [[ $tarsha =~ ^[0-9a-f]{64}$ ]] || refuse "the tar sha256 must be 64 hex characters"
  local TAR=$G/incoming/$id.tar SB=$G/src/$id SRC=$G/src/$id/app bad
  manifest_of() { (cd "$1" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum); }
  if [ ! -d "$SB" ]; then
    [ -f "$TAR" ] || refuse "no tar at $TAR"
    [ "$(sha256sum < "$TAR" | cut -c1-64)" = "$tarsha" ] || refuse "the tar's sha256 is not $tarsha"
    PART=$G/src/$id.part.$$
    install -d -m 700 "$PART" "$PART/app"
    tar -tvf "$TAR" > "$PART/list-v"
    tar -tf "$TAR" > "$PART/list"
    bad=$(awk '$1 !~ /^[-d]/' "$PART/list-v")
    [ -z "$bad" ] || refuse "the tar holds an entry that is not a regular file or folder: $(echo "$bad" | sed -n '1,3p')"
    ! grep -Eq '^/|(^|/)\.\.(/|$)' "$PART/list" || refuse "the tar holds an absolute name or '..'"
    rm -f "$PART/list-v" "$PART/list"
    tar -xf "$TAR" -C "$PART/app" --no-same-owner --no-same-permissions || refuse "tar -xf failed"
    [ -z "$(find "$PART/app" ! -type f ! -type d | sed -n 1p)" ] || refuse "the export holds a link or special file after extraction"
    chmod -R go-rwx "$PART/app"
    (umask 077; manifest_of "$PART/app" > "$PART/MANIFEST.sha256"; echo "$id $tarsha" > "$PART/SOURCE")
    mv "$PART" "$SB"
    PART=
    echo "export extracted: $(wc -l < "$SB/MANIFEST.sha256") files, MANIFEST $(sha256sum < "$SB/MANIFEST.sha256" | cut -c1-64)"
  else
    [ "$(cat "$SB/SOURCE")" = "$id $tarsha" ] || refuse "$SB was extracted from another tar"
  fi
  [ "$(manifest_of "$SRC")" = "$(cat "$SB/MANIFEST.sha256")" ] || refuse "the export differs from its MANIFEST.sha256"
  echo "export ${id:0:12} equal to its manifest $(sha256sum < "$SB/MANIFEST.sha256" | cut -c1-64)"
  [ -f "$SRC/package.json" ] && [ -f "$SRC/package-lock.json" ] || refuse "the export has no package.json or package-lock.json"
  local pw tag image_id label mongo_id
  pw=$(awk '/"node_modules\/playwright-core": \{/ {f = 1; next} f && /"version":/ {gsub(/[",]/, "", $2); print $2; exit}' "$SRC/package-lock.json")
  [[ $pw =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || refuse "no playwright-core version in package-lock.json"
  tag=crypto-ops:gate-node20-pw$pw
  image_id=$(docker image inspect -f '{{.Id}}' "$tag" 2> /dev/null) || refuse "no image $tag (gate-run.sh image $pw first)"
  label=$(docker image inspect -f '{{index .Config.Labels "gate.playwright"}}' "$tag")
  [ "$label" = "$pw" ] || refuse "image $tag carries gate.playwright '$label', not $pw"
  mongo_id=$(docker image inspect -f '{{.Id}}' "$MONGO" 2> /dev/null) || refuse "no image $MONGO"
  echo "image $tag $image_id, mongo $mongo_id"
  prechecks $(( $(to_kb $APP_MEMORY) + $(to_kb $MONGO_MEMORY) ))

  local stamp code s0 peak first nmounts
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  RUN=$G/runs/$stamp-$$; OUT=$RUN/out; MEM=$OUT/memory.log
  [ ! -e "$RUN" ] || refuse "$RUN exists"
  net=gate-int-${id:0:8}; ext=gate-ext-${id:0:8}; mname=gate-mongo-${id:0:8}; aname=gate-app-${id:0:8}
  sampler=; watchdog=; cid=; pipe=
  install -d -m 700 "$RUN" "$OUT" "$RUN/work" "$RUN/work/app" "$RUN/work/home" "$RUN/work/out"
  CLEAN=1
  cp -a "$SRC/." "$RUN/work/app/" || refuse "the copy into the work folder failed"
  echo "$(date -u +%FT%TZ) id $id, tar $tarsha, image $image_id, run $stamp" >> "$G/attempts.log"
  docker network create --internal "$net" > /dev/null || refuse "docker network create $net failed"
  docker network create "$ext" > /dev/null || refuse "docker network create $ext failed"
  docker run -d --name "$mname" --network "$net" --user 999:999 --cpuset-cpus "$CPUS" --cpu-shares 256 \
    --memory "$MONGO_MEMORY" --memory-swap "$MONGO_MEMORY" --pids-limit 512 --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /data/db:rw,size=2g,uid=999,gid=999 --tmpfs /data/configdb:rw,size=64m,uid=999,gid=999 \
    --tmpfs /tmp:rw,size=256m,uid=999,gid=999 "$mongo_id" --wiredTigerCacheSizeGB 0.25 --bind_ip_all > /dev/null \
    || refuse "docker run $mname failed"
  nmounts=$(docker inspect -f '{{len .Mounts}}' "$mname") || refuse "docker inspect $mname failed"
  [ "$nmounts" = 0 ] || refuse "$mname has a mount"
  cid=$(docker create --name "$aname" --network "$ext" --user "$(id -u):$(id -g)" --cpuset-cpus "$CPUS" --cpu-shares 256 \
    --memory "$APP_MEMORY" --memory-swap "$APP_MEMORY" --pids-limit 4096 --cap-drop ALL --security-opt no-new-privileges \
    --read-only --tmpfs /tmp:rw,exec,size=4g --shm-size 1g \
    -e HOME=/work/home -e CI=true -e NO_COLOR=1 -e NEXT_TELEMETRY_DISABLED=1 -e npm_config_cache=/cache/npm \
    -e npm_config_update_notifier=false -e MONGOMS_DOWNLOAD_DIR=/cache/mongoms -e GATE_MONGO="$mname" \
    -v "$RUN/work:/work" -v "$G/cache:/cache" -w /work/app --entrypoint bash "$image_id" -c "$STAGES") \
    || refuse "docker create $aname failed"
  docker network connect "$net" "$cid" || refuse "docker network connect failed"
  docker inspect -f "container $aname user={{.Config.User}} memory={{.HostConfig.Memory}} cpuset={{.HostConfig.CpusetCpus}} readonly={{.HostConfig.ReadonlyRootfs}}" "$cid" \
    || refuse "docker inspect $aname failed"
  docker inspect -f '{{range .Mounts}}mount {{.Source}} -> {{.Destination}} rw={{.RW}}{{"\n"}}{{end}}' "$cid" || refuse "docker inspect $aname failed"
  nmounts=$(docker inspect -f '{{len .Mounts}}' "$cid") || refuse "docker inspect $aname failed"
  [ "$nmounts" = 2 ] || refuse "$aname has other than two mounts"
  : > "$MEM"
  (
    exec 9>&-
    while true; do
      f=/sys/fs/cgroup/system.slice/docker-$cid.scope/memory.peak
      [ -r "$f" ] && echo "$(date -u +%FT%TZ) peak_bytes $(cat "$f")" >> "$MEM"
      sleep 10
    done
  ) > /dev/null 2>&1 &
  sampler=$!
  (
    exec 9>&-
    trap 'kill "${w:-}" 2> /dev/null; exit 0' TERM
    sleep "$MAX_SECONDS" & w=$!
    wait "$w"
    echo "$(date -u +%FT%TZ) watchdog: $MAX_SECONDS s reached, docker stop -t 60" > "$OUT/timed_out"
    docker stop -t 60 "$cid" > /dev/null 2>&1 || true
  ) > /dev/null 2>&1 &
  watchdog=$!
  echo "GATE_START $(date -u +%FT%TZ) id $id cpuset $CPUS memory $APP_MEMORY + $MONGO_MEMORY run $stamp"
  s0=$SECONDS
  # In the background and waited for, so a signal to this script is handled at once (the EXIT trap stops the containers).
  { c=0; docker start --attach "$cid" 2>&1 || c=$?; echo "$c" > "$OUT/exit"; } | tee "$OUT/stages.out" &
  pipe=$!
  wait "$pipe"
  pipe=
  code=$(cat "$OUT/exit")
  kill "$watchdog" 2> /dev/null || true; watchdog=
  echo "GATE_WALL_SECONDS $((SECONDS - s0)) oom=$(docker inspect -f '{{.State.OOMKilled}}' "$cid" || echo unknown) timed_out=$([ -e "$OUT/timed_out" ] && echo yes || echo no)"
  cleanup
  echo "work folder removed, containers and networks removed"
  peak=$({ grep -o 'peak_bytes [0-9]*' "$MEM" || true; } | awk '{print $2}' | sort -n | tail -1)
  echo "GATE_PEAK_BYTES ${peak:-none (no memory.peak in cgroup v2 at the sampled path)}"
  [ ! -f "$OUT/unit.log" ] || { grep -E '^ *(Test Files|Tests) ' "$OUT/unit.log" || true; } | sed 's/^ */GATE_UNIT /'
  [ ! -f "$OUT/e2e.log" ] || { grep -E '^ +[0-9]+ (passed|failed|flaky|skipped|did not run|interrupted)' "$OUT/e2e.log" || true; } | sed 's/^ */GATE_E2E /'
  [ ! -f "$OUT/unit.log" ] || { grep -E '^ *FAIL ' "$OUT/unit.log" || true; } | sed -E 's/^ *FAIL +//' | LC_ALL=C sort -u | sed 's/^/GATE_FAILED unit /'
  [ ! -f "$OUT/e2e.log" ] || { grep -E '^ +[0-9]+\) \[' "$OUT/e2e.log" || true; } | sed -E 's/^ +[0-9]+\) +//' | LC_ALL=C sort -u | sed 's/^/GATE_FAILED e2e /'
  for s in install lint typecheck unit build assemble e2e; do
    [ ! -f "$OUT/$s.log" ] || echo "FILE $s.log $(sha256sum < "$OUT/$s.log" | cut -c1-64) bytes $(wc -c < "$OUT/$s.log")"
  done
  first=$(sed -n 's/^GATE_STAGE \([a-z0-9]*\) exit=[1-9][0-9]* .*/\1/p' "$OUT/stages.out" | sed -n 1p)
  if [ -n "$first" ] && [ -f "$OUT/$first.log" ]; then
    echo "GATE_TAIL_BEGIN $first"
    tail -n 60 "$OUT/$first.log" | cut -c1-300
    echo "GATE_TAIL_END"
  fi
  exit "$code"
}

mode=$1; shift
case "$mode" in
  image) cmd_image "$@" ;;
  run) cmd_run "$@" ;;
  *) usage ;;
esac
