#!/usr/bin/env bash
# A stand-in for docker in scripts/ops/gate-run.test.ts. State lives in $GATE_STUB: `running` and `stopped` (container names),
# c/<name>.cpuset and c/<name>.memory, images/<tag> (the id) and labels/<tag> (gate.playwright), with ':' and '/' of a tag
# as '_'. `start` runs $GATE_STUB/start-script with WORK set to the host folder mounted at /work and exits with its code;
# the image build container exits with the code in $GATE_STUB/image-exit (0 when absent), `network connect` with the code in
# $GATE_STUB/connect-exit (0 when absent). Every call is appended to
# $GATE_STUB/docker.log, arguments ended by \037 and calls by \036.
set -u
S=$GATE_STUB
{ for a in "$@"; do printf '%s\037' "$a"; done; printf '\036'; } >> "$S/docker.log"
safe() { printf '%s' "$1" | tr '/:' '__'; }
# save_mounts <name>: the -v values of this call, one per line, under mounts/<name> and mounts/cid-<name>
save_mounts() {
  local name=$1 prev= a
  mkdir -p "$S/mounts"
  : > "$S/mounts/$name"
  for a in "${ARGS[@]}"; do
    [ "$prev" != -v ] || echo "$a" >> "$S/mounts/$name"
    prev=$a
  done
  cp "$S/mounts/$name" "$S/mounts/cid-$name"
}
name_of() {
  local prev= a
  for a in "${ARGS[@]}"; do
    [ "$prev" != --name ] || { echo "$a"; return; }
    prev=$a
  done
}
ARGS=("$@")
case "$1" in
  ps)
    if [ "${2:-}" = -a ]; then cat "$S/running" "$S/stopped" 2> /dev/null; else cat "$S/running" 2> /dev/null; fi
    exit 0 ;;
  image)
    tag=${*: -1}
    [ -f "$S/images/$(safe "$tag")" ] || exit 1
    case "$*" in
      *gate.playwright*) cat "$S/labels/$(safe "$tag")" 2> /dev/null; echo ;;
      *'{{.Id}}'*) cat "$S/images/$(safe "$tag")" ;;
    esac
    exit 0 ;;
  inspect)
    fmt=$3; who=$4
    case "$fmt" in
      '{{.HostConfig.CpusetCpus}}') cat "$S/c/$who.cpuset" ;;
      '{{.HostConfig.Memory}}') cat "$S/c/$who.memory" ;;
      '{{len .Mounts}}') if [ -s "$S/mounts/$who" ]; then wc -l < "$S/mounts/$who" | tr -d ' '; else echo 0; fi ;;
      '{{.State.OOMKilled}}') echo false ;;
      *) echo "inspect $who" ;;
    esac
    exit 0 ;;
  run)
    name=$(name_of); save_mounts "$name"
    if [ "$name" = gate-image-build ]; then exit "$(cat "$S/image-exit" 2> /dev/null || echo 0)"; fi
    echo "cid-$name"; exit 0 ;;
  create)
    name=$(name_of); save_mounts "$name"
    sed -n 's#:/work$##p' "$S/mounts/$name" > "$S/work-src"
    echo "cid-$name"; exit 0 ;;
  start)
    [ -f "$S/start-script" ] || exit 0
    WORK=$(cat "$S/work-src") bash "$S/start-script"
    exit $? ;;
  commit)
    tag=${*: -1}; mkdir -p "$S/images" "$S/labels"
    echo "sha256:committed" > "$S/images/$(safe "$tag")"
    for a in "$@"; do case "$a" in 'LABEL gate.playwright='*) printf '%s' "${a#LABEL gate.playwright=}" > "$S/labels/$(safe "$tag")";; esac; done
    exit 0 ;;
  network)
    if [ "${2:-}" = connect ] && [ -f "$S/connect-exit" ]; then exit "$(cat "$S/connect-exit")"; fi
    exit 0 ;;
  *) exit 0 ;;
esac
