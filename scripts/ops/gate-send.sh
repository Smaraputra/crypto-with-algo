#!/usr/bin/env bash
# Test gate, Mac side (plan ~/.claude-2/plans/since-we-have-a-steady-fountain.md, part 2 item 2). By the server lead only, on
# the research lead's written word: export one commit or tree of this repository and start gate-run.sh on the research server,
# detached. The server holds no GitHub credential, so the code travels as a tar over ssh.
#   gate-send.sh <repository folder> <commit or tree id, 40>
# The tar is `git archive --format=tar --mtime=@1797436224 <id>` (the whole repository at that id, read-only git; a tree has no
# commit time, so the time is fixed and one id gives one tar hash).
# ONE ssh call: it places the tar at ~/x1-calibration/gate/incoming/<id>.tar (or, when one is placed already, discards this one
# and checks that the placed tar equals this export), recomputes the sha256 of the tar and of the server copy of gate-run.sh
# against the values below, and starts `taskset -c 0-5 bash gate-run.sh run <id> <tar sha256>` under nohup setsid with its log
# under gate/logs/, the remote side in bash whatever smara's login shell is. It
# prints the log after 30 seconds (the prechecks and GATE_START, or REFUSED). Never the production alias: the research server's
# address. HELPER_SHA256 is the sha256 of scripts/ops/gate-run.sh in the same commit (gate-run.test.ts checks it).
set -euo pipefail
HELPER_SHA256=8f0a7d5fbb496c1c47149ec338f657ce4a09feb61f992df04192bffd34a8b014
HOST=smara@77.216.158.84
KEY=$HOME/.ssh/id_rsa_contabo
refuse() { echo "REFUSED: $*"; exit 2; }
[ $# -eq 2 ] || { sed -n '5p' "$0"; exit 64; }
repo=$1; id=$2
[[ $id =~ ^[0-9a-f]{40}$ ]] || refuse "the id must be the full 40 character commit or tree id"
[[ $HELPER_SHA256 =~ ^[0-9a-f]{64}$ ]] || refuse "HELPER_SHA256 is not filled"
kind=$(git -C "$repo" cat-file -t "$id" 2> /dev/null) || refuse "$id is not in $repo"
case "$kind" in commit|tree) ;; *) refuse "$id is a $kind, not a commit or tree";; esac
links=$(git -C "$repo" ls-tree -r "$id" | awk '$1 != "100644" && $1 != "100755"' | head -3)
[ -z "$links" ] || refuse "the $kind holds entries other than regular files: $links"
tmp=$(mktemp -d "${TMPDIR:-/tmp}/gate-send.XXXXXX")
tar=$tmp/$id.tar
trap 'rm -f "$tar"; rmdir "$tmp" 2> /dev/null || true' EXIT
git -C "$repo" archive --format=tar --mtime=@1797436224 "$id" > "$tar"
tarsha=$(shasum -a 256 < "$tar" | cut -c1-64)
echo "mac $(date -u +%FT%TZ) $kind $id tar $tarsha bytes $(wc -c < "$tar" | tr -d ' ')"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
log="\$HOME/x1-calibration/gate/logs/${id:0:12}-$stamp.log"
remote="set -euo pipefail
G=\$HOME/x1-calibration/gate; H=\$HOME/x1-calibration/tools/gate-run.sh
install -d -m 700 \$G \$G/incoming \$G/logs
[ \"\$(sha256sum < \$H | cut -c1-64)\" = $HELPER_SHA256 ] || { echo 'REFUSED: server helper hash'; exit 2; }
echo \"helper equal ${HELPER_SHA256:0:8}...${HELPER_SHA256:56:8}\"
if [ -e \$G/incoming/$id.tar ]; then
  cat > /dev/null
  [ \"\$(sha256sum < \$G/incoming/$id.tar | cut -c1-64)\" = $tarsha ] || { echo 'REFUSED: a placed tar differs from this export'; exit 2; }
  echo 'placed tar equal to this export ${tarsha:0:8}...${tarsha:56:8}'
else
  (umask 077; cat > \$G/incoming/$id.tar.part)
  [ \"\$(sha256sum < \$G/incoming/$id.tar.part | cut -c1-64)\" = $tarsha ] || { rm -f \$G/incoming/$id.tar.part; echo 'REFUSED: tar hash on the server'; exit 2; }
  mv \$G/incoming/$id.tar.part \$G/incoming/$id.tar
  echo 'tar equal ${tarsha:0:8}...${tarsha:56:8}'
fi
nohup setsid taskset -c 0-5 bash \$H run $id $tarsha > $log 2>&1 < /dev/null &
sleep 30
echo \"--- $log after 30 s\"; cat $log"
code=0
ssh -i "$KEY" -o BatchMode=yes -o ConnectTimeout=20 "$HOST" "bash -c $(printf %q "$remote")" < "$tar" || code=$?
exit "$code"
