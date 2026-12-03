#!/usr/bin/env bash
# Resumable downloader and offline verifier for the public Lighter daily trade archive.
#
# Usage: nice -n 19 ionice -c3 lighter-archive-pull.sh pull|verify|head <dest-dir>
#   (the X1 calibration and the E2 power table use all 8 cores of the research server, so a pull
#    runs at the lowest CPU and disk priority; the script itself does not call nice)
#
#   pull    downloads the 530 daily files (2025-01-17 to 2026-06-30, 86,579,660,244 bytes, 80.6 GiB),
#           one at a time, resumable, and ends with the full check of "verify".
#   verify  checks the folder offline against the day list and SHA256SUMS (no network, no writes).
#   head    asks the source for the size of every day with one HEAD request each (no body, no data
#           file is ever written), compares it with the day list and records the response headers in
#           SOURCE-HEADERS.tsv. Exit 0 only if every day is equal.
#
# Integrity: sizes are checked against the production fold manifest of 2026-11-11 PLUS our own
# sha256 of the received bytes (SHA256SUMS). It is NOT a hash against the source. As extra and
# partial evidence the ETag of each response is kept in SOURCE-HEADERS.tsv, and where the ETag is a
# plain MD5 (a single-part upload, no "-N" suffix) the received bytes are compared with it. A
# single-part day whose ETag is not a plain 32-hex MD5 is recorded as n/a-etag-not-md5 and not
# checked: the operator must read the ETag column of "head" before a pull.
#
# SOURCE-HEADERS.tsv, one line per day, tab separated: date, content_length, etag, last_modified,
# md5_check. md5_check is one of: match, MISMATCH (the day is refused and kept as .bad),
# n/a-multipart (ETag with a "-N" suffix), n/a-etag-not-md5 (any other ETag, or none),
# n/a-no-md5-tool, n/a-preexisting (a file that was already in the folder at the right size, or an
# exactly sized .part, accepted without a response of this run: hashed and kept, no network check),
# n/a-head-only (written by "head"; a line of a pull is never replaced by "head").
# The evidence files of a day (.part.etag, .part.hdr) are removed only after its sums line and its
# sidecar line are written, so an interrupted run can still record the ETag on the next run. When a
# day has such evidence its sidecar line is always rewritten, whatever line it had (n/a-head-only, MISMATCH).
#
# MISMATCH-LOG.tsv (append only, mode 600): one line per MD5 mismatch, tab separated: UTC time, date,
# expected bytes, got bytes, ETag, md5 of the received bytes. A later match for the day does not remove
# it. The refused file is kept as date=...parquet.bad (a numeric suffix if the name exists) and the
# tool never deletes it: "verify" reports kept .bad files as a NOTE, not as a problem.
#
# Destination: an absolute path, normally $HOME/lighter-archive/e1-2025-01-17_2026-06-30. The tool
# creates it with mode 700 (and the agreed parent $HOME/lighter-archive with mode 700; the mode of any
# other existing folder, such as an overridden parent, is left alone), accepted files get mode 400.
# The files lie inside a span sealed for the research sandbox, so the real path (symlinks resolved)
# must NOT be $HOME, "/", a folder that contains one of the refused folders, or equal to or under
# $HOME/sandbox, $HOME/x1-calibration, $HOME/horizon-v1, $HOME/lighter-track. These checks apply to
# $HOME and also to the home folder of the account from the passwd entry (when it is another folder
# a line says so). The real path is checked again after the folders are created and after the lock
# is taken, and the run refuses (exit 2) if it moved.
# Environment (all optional):
#   LIGHTER_ARCHIVE_REFUSE      colon separated absolute paths added to the refused list
#   LIGHTER_ARCHIVE_PARENT      the agreed parent (default $HOME/lighter-archive); a destination must
#                               lie inside it
#   LIGHTER_ARCHIVE_ALLOW_DEST  an absolute path that is allowed although it lies outside the agreed
#                               parent (it must equal the real destination; it never lifts a refusal)
#   LIGHTER_ARCHIVE_LOCK        "mkdir" forces the mkdir lock even where flock exists
#   MIN_FREE_GB                 free-space floor in GiB (default 60, whole number of at most 4
#                               digits, base 10)
#   LIMIT_RATE                  passed to curl --limit-rate
#   DAYS_FILE                   the day list (default: lighter-archive-days.tsv next to this script)
#
# The summaries of pull, verify and head end with days_sha256=<hex>, the sha256 of the day list.
# pull and verify end with SUMS_SHA256 <hex>, the sha256 of the raw SHA256SUMS file (the one name
# for that hash; "sha256sum SHA256SUMS" gives the same value).

set -euo pipefail
export LC_ALL=C
umask 077

readonly BASE_URL="https://aws-public-blockchain.s3.amazonaws.com/v1.1/lighter/core/mainnet/trades"
readonly FIRST_DATE="2025-01-17"
readonly LAST_DATE="2026-06-30"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DAYS_FILE="${DAYS_FILE:-${SCRIPT_DIR}/lighter-archive-days.tsv}"
MIN_FREE_GB="${MIN_FREE_GB:-60}"
LIMIT_RATE="${LIMIT_RATE:-}"

usage() {
  echo "Usage: lighter-archive-pull.sh pull|verify|head <dest-dir>" >&2
}

if [[ $# -ne 2 ]] || [[ -z "$2" ]] || [[ "$1" != "pull" && "$1" != "verify" && "$1" != "head" ]]; then
  usage
  exit 2
fi

MODE="$1"
DEST_ARG="$2"
DEST=""
LOCK_DIR=""
LOCK_FILE=""
LOCK_HELD=0
PRINT_SUMS_SHA=0
SUMS_FILE=""
SUMS_TMP=""
HEADERS_FILE=""
HEADERS_TMP=""
MISMATCH_FILE=""

cleanup() {
  local rc=$?
  if [[ "$LOCK_HELD" -eq 1 ]]; then
    rm -f "$LOCK_DIR/pid" 2>/dev/null || true
    rmdir "$LOCK_DIR" 2>/dev/null || true
  fi
  if [[ -n "$SUMS_TMP" && -f "$SUMS_TMP" ]]; then
    rm -f "$SUMS_TMP" 2>/dev/null || true
  fi
  if [[ -n "$HEADERS_TMP" && -f "$HEADERS_TMP" ]]; then
    rm -f "$HEADERS_TMP" 2>/dev/null || true
  fi
  if [[ "$MODE" == "pull" ]]; then
    if [[ "$PRINT_SUMS_SHA" -eq 1 && -f "$SUMS_FILE" ]]; then
      echo "SUMS_SHA256 $(compute_sha256 "$SUMS_FILE")"
    fi
    echo "PULL_EXIT $rc"
  elif [[ "$MODE" == "head" ]]; then
    echo "HEAD_EXIT $rc"
  fi
}

trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
trap cleanup EXIT

case "$MIN_FREE_GB" in
  ''|*[!0-9]*)
    echo "invalid MIN_FREE_GB (expected a non-negative whole number of GiB): $MIN_FREE_GB" >&2
    exit 2
    ;;
esac
if [[ "${#MIN_FREE_GB}" -gt 4 ]]; then
  echo "invalid MIN_FREE_GB (more than 4 digits, a floor that large can never be met): $MIN_FREE_GB" >&2
  exit 2
fi

if [[ ! -f "$DAYS_FILE" || ! -r "$DAYS_FILE" ]]; then
  echo "days file missing or unreadable: $DAYS_FILE" >&2
  exit 2
fi

# Calendar helpers in plain bash, so that macOS and Ubuntu agree (no date -d, no date -v).
days_in_month() {
  local y=$((10#$1)) m=$((10#$2))
  case "$m" in
    1|3|5|7|8|10|12) echo 31 ;;
    4|6|9|11) echo 30 ;;
    *) if (( (y % 4 == 0 && y % 100 != 0) || y % 400 == 0 )); then echo 29; else echo 28; fi ;;
  esac
}
next_day() {
  local y=${1:0:4} m=${1:5:2} d=${1:8:2}
  y=$((10#$y)); m=$((10#$m)); d=$((10#$d + 1))
  if (( d > $(days_in_month "$y" "$m") )); then d=1; m=$((m + 1)); fi
  if (( m > 12 )); then m=1; y=$((y + 1)); fi
  printf '%04d-%02d-%02d' "$y" "$m" "$d"
}

DATES=()
BYTES=()
prev_date=""
seen_dates="|"
listed_files="|"
tab=$'\t'
line_re="^([0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01]))${tab}(0|[1-9][0-9]*)$"
lineno=0

while IFS= read -r line || [[ -n "$line" ]]; do
  lineno=$((lineno + 1))
  case "$line" in
    \#*) continue ;;
  esac
  if ! [[ "$line" =~ $line_re ]]; then
    echo "days file line ${lineno}: malformed line (expected date<TAB>bytes)" >&2
    exit 2
  fi
  d="${BASH_REMATCH[1]}"
  b="${BASH_REMATCH[4]}"
  if [[ "$b" == "0" ]]; then
    echo "days file line ${lineno}: size 0 for ${d} is refused (curl reads --max-filesize 0 as no limit)" >&2
    exit 2
  fi
  if [[ "$d" < "$FIRST_DATE" || "$d" > "$LAST_DATE" ]]; then
    echo "days file line ${lineno}: date ${d} out of range ${FIRST_DATE}..${LAST_DATE}" >&2
    exit 2
  fi
  if (( 10#${d:8:2} > $(days_in_month "${d:0:4}" "${d:5:2}") )); then
    echo "days file line ${lineno}: ${d} is not a calendar date" >&2
    exit 2
  fi
  case "$seen_dates" in
    *"|${d}|"*)
      echo "days file line ${lineno}: duplicate date ${d}" >&2
      exit 2
      ;;
  esac
  if [[ -n "$prev_date" && "$d" != "$(next_day "$prev_date")" ]]; then
    echo "days file line ${lineno}: ${d} does not follow ${prev_date} (a day is missing or the order is wrong)" >&2
    exit 2
  fi
  prev_date="$d"
  seen_dates="${seen_dates}${d}|"
  listed_files="${listed_files}date=${d}.trades.parquet|"
  DATES[${#DATES[@]}]="$d"
  BYTES[${#BYTES[@]}]="$b"
done < "$DAYS_FILE"

total_days=${#DATES[@]}
if [[ "$total_days" -eq 0 ]]; then
  echo "days file has no day entries: $DAYS_FILE" >&2
  exit 2
fi

file_size() {
  wc -c < "$1" | tr -d '[:space:]'
}

get_free_kb() {
  df -Pk "$1" | awk 'NR == 2 { print $4 }'
}

compute_sha256() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{ print $1 }'
  else
    shasum -a 256 "$1" | awk '{ print $1 }'
  fi
}

compute_md5() {
  if command -v md5sum >/dev/null 2>&1; then
    md5sum "$1" | awk '{ print $1 }'
  elif command -v md5 >/dev/null 2>&1; then
    md5 -q "$1"
  else
    return 1
  fi
}

DAYS_SHA256="$(compute_sha256 "$DAYS_FILE")"

# ---------------------------------------------------------------------------------------------
# Destination: absolute, real path, refused list, agreed parent.
# ---------------------------------------------------------------------------------------------

# Prints the real path (symlinks resolved) of an absolute path that may not exist yet: the deepest
# existing folder is resolved with cd -P, the missing rest is appended. Nothing is created.
resolve_real() {
  local p="$1" rest="" base real
  while [[ "$p" == */ && "$p" != "/" ]]; do p="${p%/}"; done
  while [[ "$p" == *//* ]]; do p="${p//\/\//\/}"; done
  while [[ ! -d "$p" ]]; do
    if [[ -e "$p" || -L "$p" ]]; then
      echo "not a folder: $p" >&2
      return 1
    fi
    base="${p##*/}"
    p="${p%/*}"
    [[ -z "$p" ]] && p="/"
    rest="/${base}${rest}"
  done
  real=$(cd -P "$p" 2>/dev/null && pwd -P) || return 1
  if [[ "$real" == "/" ]]; then
    printf '%s' "${rest:-/}"
  else
    printf '%s%s' "$real" "$rest"
  fi
}

# True when $1 is equal to $2 or lies inside it ($2 = "/" contains everything).
path_within() {
  [[ "$2" == "/" || "$1" == "$2" || "$1" == "$2"/* ]]
}

refuse_dest() {
  echo "destination refused: $1" >&2
  echo "  the real path is ${2}" >&2
  exit 2
}

# The home folder of the account from the passwd entry, without trusting $HOME. Prints nothing when
# it cannot be found. getent where it exists, else the shell's own ~user expansion (macOS).
account_home() {
  local user h=""
  user=$(id -un 2>/dev/null) || return 0
  case "$user" in
    ''|*[!A-Za-z0-9._-]*) return 0 ;;
  esac
  if command -v getent >/dev/null 2>&1; then
    h=$(getent passwd "$user" 2>/dev/null | awk -F: 'NR == 1 { print $6 }') || h=""
  fi
  if [[ -z "$h" ]]; then
    h=$(eval "echo ~${user}" 2>/dev/null) || h=""
  fi
  if [[ "$h" == /* ]]; then
    printf '%s' "$h"
  fi
}

PARENT_REAL=""
PARENT_OK=0
HOMES=()
HOME_REALS=()

# Refuses (exit 2) a real path that is a home folder, "/", a folder that contains a home folder, or equal
# to, under or containing a refused folder. The refused trees are applied to every home in HOMES (the union).
check_refusals() {
  local real="$1" h rr r refused refused_list
  for h in "${HOME_REALS[@]}"; do
    # The home folder itself, "/" and every folder that contains a home folder.
    if path_within "$h" "$real"; then
      refuse_dest "it is the home folder, \"/\" or a folder that contains the home folder" "$real"
    fi
  done
  if [[ -n "${LIGHTER_ARCHIVE_REFUSE:-}" ]]; then
    IFS=':' read -r -a refused_list <<< "$LIGHTER_ARCHIVE_REFUSE"
    for r in "${refused_list[@]}"; do
      [[ -z "$r" ]] && continue
      if [[ "$r" != /* ]]; then
        echo "LIGHTER_ARCHIVE_REFUSE entry is not an absolute path: $r" >&2
        exit 2
      fi
    done
  fi
  refused=""
  for h in "${HOMES[@]}"; do
    refused="${refused}${refused:+:}${h}/sandbox:${h}/x1-calibration:${h}/horizon-v1:${h}/lighter-track"
  done
  if [[ -n "${LIGHTER_ARCHIVE_REFUSE:-}" ]]; then
    refused="${refused}:${LIGHTER_ARCHIVE_REFUSE}"
  fi
  IFS=':' read -r -a refused_list <<< "$refused"
  for r in "${refused_list[@]}"; do
    [[ -z "$r" ]] && continue
    rr=$(resolve_real "$r") || { echo "cannot resolve refused folder: $r" >&2; exit 2; }
    if path_within "$real" "$rr" || path_within "$rr" "$real"; then
      refuse_dest "it is, lies under or contains the refused folder ${rr}" "$real"
    fi
  done
}

# Creates the missing folders of a real path one at a time with plain mkdir (mode 700 through the umask) and
# checks after each one that it lies where it was resolved to. If a link was swapped in between, the folder
# that was just made is removed again, the refusals run on the new real path, and the run ends with exit 2.
make_dest_dirs() {
  local p="$1" missing=() n cur now created
  while [[ ! -d "$p" ]]; do
    missing[${#missing[@]}]="$p"
    p="${p%/*}"
    [[ -z "$p" ]] && p="/"
  done
  n=${#missing[@]}
  while [[ "$n" -gt 0 ]]; do
    n=$((n - 1))
    cur="${missing[$n]}"
    created=0
    if mkdir "$cur" 2>/dev/null; then
      created=1
    elif [[ ! -d "$cur" ]]; then
      echo "cannot create the destination: $cur" >&2
      exit 2
    fi
    now=$(cd -P "$cur" 2>/dev/null && pwd -P) || now=""
    if [[ "$now" != "$cur" ]]; then
      if [[ "$created" -eq 1 ]]; then
        rmdir "$cur" 2>/dev/null || true
      fi
      echo "destination moved while it was created (a link was swapped in): $cur" >&2
      if [[ -n "$now" ]]; then
        check_refusals "$now"
      fi
      echo "  it now resolves to ${now:-nothing}, run refused" >&2
      exit 2
    fi
  done
}

# The destination must still resolve to the real path that was approved.
recheck_dest() {
  local now
  now=$(cd -P "$DEST" 2>/dev/null && pwd -P) || now=""
  if [[ "$now" != "$DEST" ]]; then
    echo "destination moved after it was approved: $DEST" >&2
    if [[ -n "$now" ]]; then
      check_refusals "$now"
    fi
    echo "  it now resolves to ${now:-nothing}, run refused" >&2
    exit 2
  fi
}

prepare_dest() {
  local raw="$1"
  if [[ "$raw" != /* ]]; then
    echo "destination must be an absolute path: $raw" >&2
    exit 2
  fi
  case "/${raw}/" in
    */../*|*/./*)
      echo "destination must not contain . or .. components: $raw" >&2
      exit 2
      ;;
  esac
  local home="${HOME:-}"
  if [[ -z "$home" || "$home" != /* ]]; then
    echo "HOME is not set to an absolute path" >&2
    exit 2
  fi

  local real home_real acct acct_real=""
  real=$(resolve_real "$raw") || { echo "cannot resolve the destination: $raw" >&2; exit 2; }
  home_real=$(resolve_real "$home") || { echo "cannot resolve HOME: $home" >&2; exit 2; }
  HOMES=("$home")
  HOME_REALS=("$home_real")
  acct=$(account_home)
  if [[ -n "$acct" ]]; then
    acct_real=$(resolve_real "$acct") || acct_real=""
  fi
  if [[ -n "$acct_real" && "$acct_real" != "$home_real" ]]; then
    HOMES[${#HOMES[@]}]="$acct"
    HOME_REALS[${#HOME_REALS[@]}]="$acct_real"
    echo "note: HOME (${home}) is not the home folder of the account (${acct}), the home and refused-folder checks apply to both"
  fi

  check_refusals "$real"

  local parent_raw="${LIGHTER_ARCHIVE_PARENT:-${home}/lighter-archive}"
  if [[ "$parent_raw" != /* ]]; then
    echo "LIGHTER_ARCHIVE_PARENT is not an absolute path: $parent_raw" >&2
    exit 2
  fi
  PARENT_REAL=$(resolve_real "$parent_raw") || { echo "cannot resolve the agreed parent: $parent_raw" >&2; exit 2; }
  PARENT_OK=0
  if [[ "$real" != "$PARENT_REAL" ]] && path_within "$real" "$PARENT_REAL"; then
    PARENT_OK=1
  else
    local allow="${LIGHTER_ARCHIVE_ALLOW_DEST:-}" allow_real=""
    if [[ -n "$allow" && "$allow" == /* ]]; then
      allow_real=$(resolve_real "$allow") || allow_real=""
    fi
    if [[ -z "$allow_real" || "$allow_real" != "$real" ]]; then
      echo "destination is outside the agreed parent ${PARENT_REAL}: $real" >&2
      echo "  to use it anyway set LIGHTER_ARCHIVE_ALLOW_DEST=${real}" >&2
      exit 2
    fi
  fi

  DEST="$real"
  LOCK_DIR="${DEST}/.lock"
  LOCK_FILE="${DEST}/.lock.flock"
  SUMS_FILE="${DEST}/SHA256SUMS"
  HEADERS_FILE="${DEST}/SOURCE-HEADERS.tsv"
  MISMATCH_FILE="${DEST}/MISMATCH-LOG.tsv"

  if [[ "$MODE" != "verify" ]]; then
    make_dest_dirs "$real"
    # Before anything in it is changed: the destination must still be where it was approved.
    recheck_dest
    chmod 700 "$real" || { echo "cannot set mode 700 on the destination: $real" >&2; exit 2; }
    recheck_dest
    # Only the agreed parent itself ($HOME/lighter-archive) is chmodded when it already existed. The mode of
    # any other folder, such as an overridden parent, is left alone (a folder this run made is 700 by the umask).
    local agreed_real=""
    agreed_real=$(resolve_real "${home}/lighter-archive") || agreed_real=""
    if [[ "$PARENT_OK" -eq 1 && -d "$PARENT_REAL" && "$PARENT_REAL" == "$agreed_real" ]]; then
      chmod 700 "$PARENT_REAL" || { echo "cannot set mode 700 on the agreed parent: $PARENT_REAL" >&2; exit 2; }
    fi
  fi
}

# ---------------------------------------------------------------------------------------------
# Lock for the whole run: flock where it exists, otherwise a mkdir lock with the pid inside.
# ---------------------------------------------------------------------------------------------

take_lock() {
  # First of all: nothing is created or removed in the destination unless it is still where it was approved.
  recheck_dest
  if [[ "${LIGHTER_ARCHIVE_LOCK:-auto}" != "mkdir" ]] && command -v flock >/dev/null 2>&1; then
    # fd 9 stays open for the whole run and is inherited by every curl, so an orphaned curl keeps the lock.
    exec 9>"$LOCK_FILE"
    if ! flock -n 9; then
      echo "another run holds lock: ${LOCK_FILE}" >&2
      exit 3
    fi
    echo "lock: flock on ${LOCK_FILE}"
    # Holding the flock proves that no other flock run is alive. A .lock folder is then a leftover of a crashed
    # run, unless it names a live process: a run that holds the mkdir lock does not know about this flock.
    if [[ -e "$LOCK_DIR" || -L "$LOCK_DIR" ]]; then
      local flock_owner=""
      [[ -f "$LOCK_DIR/pid" ]] && flock_owner=$(tr -cd '0-9' < "$LOCK_DIR/pid")
      if [[ -n "$flock_owner" ]] && kill -0 "$flock_owner" 2>/dev/null; then
        echo "another run holds lock: $LOCK_DIR (owner ${flock_owner})" >&2
        exit 3
      fi
      rm -rf "$LOCK_DIR"
    fi
    mkdir "$LOCK_DIR"
  else
    if [[ "${LIGHTER_ARCHIVE_LOCK:-auto}" == "mkdir" ]]; then
      echo "lock: mkdir ${LOCK_DIR} (forced by LIGHTER_ARCHIVE_LOCK)"
    else
      echo "lock: mkdir ${LOCK_DIR} (flock not found on this machine)"
    fi
    if ! mkdir "$LOCK_DIR" 2>/dev/null; then
      local owner=""
      [[ -f "$LOCK_DIR/pid" ]] && owner=$(tr -cd '0-9' < "$LOCK_DIR/pid")
      if [[ -n "$owner" ]] && ! kill -0 "$owner" 2>/dev/null; then
        echo "taking over the lock of process ${owner}, which is not running: $LOCK_DIR" >&2
        rm -f "$LOCK_DIR/pid"
        rmdir "$LOCK_DIR" 2>/dev/null || { echo "cannot remove the stale lock: $LOCK_DIR" >&2; exit 3; }
        mkdir "$LOCK_DIR" 2>/dev/null || { echo "another run holds lock: $LOCK_DIR" >&2; exit 3; }
      else
        echo "another run holds lock: $LOCK_DIR (owner ${owner:-unknown})" >&2
        exit 3
      fi
    fi
  fi
  LOCK_HELD=1
  echo "$$" > "$LOCK_DIR/pid"
  # The destination must still be where it was approved (a failure here removes the lock again through the exit trap).
  recheck_dest
  SUMS_TMP="${DEST}/.SHA256SUMS.tmp.$$"
  HEADERS_TMP="${DEST}/.SOURCE-HEADERS.tsv.tmp.$$"
  # Temporary files of an earlier run that died: the lock is ours, so they belong to nobody.
  rm -f "$DEST"/.SHA256SUMS.tmp.* "$DEST"/.SOURCE-HEADERS.tsv.tmp.* 2>/dev/null || true
  # Files of an earlier run are narrowed to mode 600 (a link is never followed).
  local f
  for f in "$SUMS_FILE" "$HEADERS_FILE" "$MISMATCH_FILE" "$LOCK_FILE"; do
    if [[ -f "$f" && ! -L "$f" ]]; then
      chmod 600 "$f" 2>/dev/null || echo "warning: cannot set mode 600 on ${f##*/}" >&2
    fi
  done
}

# ---------------------------------------------------------------------------------------------
# SHA256SUMS and SOURCE-HEADERS.tsv
# ---------------------------------------------------------------------------------------------

lookup_sum() {
  local fname="$1"
  if [[ ! -f "$SUMS_FILE" ]]; then
    return 0
  fi
  # No regex interval such as {64}: mawk on Ubuntu 22.04 matches nothing with it, without an error.
  awk -v target="$fname" 'NF == 2 && $2 == target && length($1) == 64 && $1 ~ /^[0-9a-fA-F]+$/ { h = $1 } END { if (h != "") print h }' "$SUMS_FILE"
}

remove_sum() {
  local fname="$1"
  if [[ -f "$SUMS_FILE" ]]; then
    awk -v target="$fname" '$2 != target { print }' "$SUMS_FILE" > "$SUMS_TMP"
    mv "$SUMS_TMP" "$SUMS_FILE"
  fi
}

set_sum() {
  local fname="$1"
  local hash="$2"
  if [[ -f "$SUMS_FILE" ]]; then
    awk -v target="$fname" '$2 != target { print }' "$SUMS_FILE" > "$SUMS_TMP"
  else
    : > "$SUMS_TMP"
  fi
  printf '%s  %s\n' "$hash" "$fname" >> "$SUMS_TMP"
  mv "$SUMS_TMP" "$SUMS_FILE"
}

# md5_check value of the line for a date, empty when there is none.
header_md5() {
  if [[ -f "$HEADERS_FILE" ]]; then
    awk -F'\t' -v d="$1" '$1 == d { v = $5 } END { if (v != "") print v }' "$HEADERS_FILE"
  fi
}

# Replaces the line of a date (or adds it), sorted by date, through a temporary file and a rename.
set_header_line() {
  {
    if [[ -f "$HEADERS_FILE" ]]; then
      awk -F'\t' -v d="$1" '$1 != d' "$HEADERS_FILE"
    fi
    printf '%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5"
  } | sort > "$HEADERS_TMP"
  mv "$HEADERS_TMP" "$HEADERS_FILE"
}

# Reads response headers on stdin (one or more blocks, CRLF or LF) and prints
# "content_length|etag|last_modified" of the LAST block. A 206 answer gives the total of Content-Range.
# A missing header is "-".
parse_headers() {
  awk '
    function trim(s) { sub(/^[ \t]+/, "", s); sub(/[ \t]+$/, "", s); return s }
    { sub(/\r$/, "") }
    /^HTTP\// { cl = ""; cr = ""; et = ""; lm = ""; next }
    {
      low = tolower($0)
      if (index(low, "content-length:") == 1) { cl = trim(substr($0, 16)) }
      else if (index(low, "content-range:") == 1) { cr = trim(substr($0, 15)) }
      else if (index(low, "etag:") == 1) { et = trim(substr($0, 6)) }
      else if (index(low, "last-modified:") == 1) { lm = trim(substr($0, 15)) }
    }
    END {
      total = cl
      if (cr != "") { n = split(cr, parts, "/"); if (parts[n] ~ /^[0-9]+$/) total = parts[n] }
      if (total == "") total = "-"
      if (et == "") et = "-"
      if (lm == "") lm = "-"
      printf "%s|%s|%s\n", total, et, lm
    }'
}

md5_etag_re='^"([0-9a-fA-F]{32})"$'
multipart_etag_re='^"[0-9a-fA-F]+-[0-9]+"$'

# Prints the md5_check value for a received file and the ETag of its response.
md5_verdict() {
  local file="$1" etag="$2" want got
  if [[ "$etag" =~ $multipart_etag_re ]]; then
    echo "n/a-multipart"
  elif [[ "$etag" =~ $md5_etag_re ]]; then
    want=$(printf '%s' "${BASH_REMATCH[1]}" | tr 'A-F' 'a-f')
    if ! got=$(compute_md5 "$file"); then
      echo "n/a-no-md5-tool"
      return 0
    fi
    got=$(printf '%s' "$got" | tr 'A-F' 'a-f')
    if [[ "$got" == "$want" ]]; then echo "match"; else echo "MISMATCH"; fi
  else
    echo "n/a-etag-not-md5"
  fi
}

# Sets EV_LEN, EV_ETAG and EV_LM from the response headers of a day (file $1) or, failing that, the ETag
# saved with its partial file (file $2). A missing value is "-".
load_evidence() {
  local parsed
  EV_LEN="-"
  EV_ETAG="-"
  EV_LM="-"
  if [[ -s "$1" ]]; then
    parsed=$(parse_headers < "$1")
    IFS='|' read -r EV_LEN EV_ETAG EV_LM <<< "$parsed"
  fi
  if [[ "$EV_ETAG" == "-" && -s "$2" ]]; then
    EV_ETAG=$(tr -d '\r\n' < "$2")
  fi
}

# Moves a refused file to <final path>.bad, or .bad.2, .bad.3 and so on when a name is taken. A .bad file is
# never deleted by this tool.
keep_bad() {
  local src="$1" base="$2" name="$2" n=1
  while [[ -e "$name" || -L "$name" ]]; do
    n=$((n + 1))
    name="${base}.${n}"
  done
  mv "$src" "$name"
}

# A received file whose bytes do not match the plain-MD5 ETag: one line in MISMATCH-LOG.tsv (append only),
# the file kept as .bad, the day's sidecar line set to MISMATCH. Arguments: date, file, final path, expected
# bytes, ETag, content length, last modified.
quarantine_mismatch() {
  local d="$1" file="$2" fpath="$3" expected="$4" etag="$5" len="$6" lm="$7" got md5 ts
  got=$(file_size "$file")
  md5=$(compute_md5 "$file") || md5="n/a"
  ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$ts" "$d" "$expected" "$got" "$etag" "$md5" >> "$MISMATCH_FILE"
  chmod 600 "$MISMATCH_FILE" 2>/dev/null || true
  keep_bad "$file" "${fpath}.bad"
  set_header_line "$d" "$len" "$etag" "$lm" "MISMATCH"
}

# ---------------------------------------------------------------------------------------------
# pull
# ---------------------------------------------------------------------------------------------

run_pull() {
  take_lock
  PRINT_SUMS_SHA=1

  local floor_kb=$((10#$MIN_FREE_GB * 1048576))
  local present=0
  local downloaded=0
  local failed=0
  local consec_failures=0
  local i=0

  while [[ "$i" -lt "$total_days" ]]; do
    local d="${DATES[$i]}"
    local expected_bytes="${BYTES[$i]}"
    i=$((i + 1))

    local fname="date=${d}.trades.parquet"
    local fpath="${DEST}/${fname}"
    local part="${fpath}.part"
    local bad="${fpath}.bad"
    local etag_file="${part}.etag"
    local hdr_file="${part}.hdr"
    local url="${BASE_URL}/date=${d}/trades.parquet"

    if [[ -f "$fpath" ]]; then
      local actual_bytes
      actual_bytes=$(file_size "$fpath")
      if [[ "$actual_bytes" -eq "$expected_bytes" ]]; then
        # Accepted already: a .part next to it is stale. The ETag and header files stay until the day has its
        # sums line and its sidecar line, so a run that was killed after the rename can still record the ETag.
        rm -f "$part"
        chmod 400 "$fpath" || echo "warning: cannot set mode 400 on ${fname}" >&2
        local have_line verdict="n/a-preexisting"
        have_line=$(header_md5 "$d")
        load_evidence "$hdr_file" "$etag_file"
        # Evidence of the source (an ETag left by a run that was killed after the rename) is always judged and
        # always recorded, whatever line the day has: a line written by head or by an earlier mismatch is replaced.
        if [[ "$EV_ETAG" != "-" ]]; then
          verdict=$(md5_verdict "$fpath" "$EV_ETAG")
          if [[ "$verdict" == "MISMATCH" ]]; then
            echo "MD5 MISMATCH ${d} etag ${EV_ETAG}"
            remove_sum "$fname"
            quarantine_mismatch "$d" "$fpath" "$fpath" "$expected_bytes" "$EV_ETAG" "$EV_LEN" "$EV_LM"
            rm -f "$etag_file" "$hdr_file"
            failed=$((failed + 1))
            consec_failures=$((consec_failures + 1))
            if [[ "$consec_failures" -ge 5 ]]; then
              break
            fi
            continue
          fi
        fi
        local existing_hash
        existing_hash=$(lookup_sum "$fname")
        if [[ -z "$existing_hash" ]]; then
          local h
          h=$(compute_sha256 "$fpath")
          set_sum "$fname" "$h"
        fi
        # With no evidence a line that exists is kept and a day without one is recorded as n/a-preexisting.
        if [[ "$EV_ETAG" != "-" || -z "$have_line" ]]; then
          set_header_line "$d" "$EV_LEN" "$EV_ETAG" "$EV_LM" "$verdict"
        fi
        rm -f "$etag_file" "$hdr_file"
        present=$((present + 1))
        consec_failures=0
        continue
      else
        keep_bad "$fpath" "$bad"
        remove_sum "$fname"
      fi
    fi

    local part_bytes=0
    if [[ -f "$part" ]]; then
      part_bytes=$(file_size "$part")
      if [[ "$part_bytes" -gt "$expected_bytes" ]]; then
        rm -f "$part" "$etag_file" "$hdr_file"
        part_bytes=0
      fi
    fi

    local rem_bytes=$((expected_bytes - part_bytes))
    local rem_kb=$(((rem_bytes + 1023) / 1024))
    local free_kb
    free_kb=$(get_free_kb "$DEST")
    local projected_kb=$((free_kb - rem_kb))
    if [[ "$projected_kb" -lt "$floor_kb" ]]; then
      echo "disk floor: projected_kb=${projected_kb} floor_kb=${floor_kb} free_kb=${free_kb} fetch_kb=${rem_kb}"
      exit 4
    fi

    local fetched=0
    if [[ ! -f "$part" || "$part_bytes" -lt "$expected_bytes" ]]; then
      local attempt=0 curl_rc=0
      # A partial file is continued only when the object's ETag was saved with it and the server still has that
      # object (If-Match). Otherwise two versions of a day could be spliced into one file of the right size.
      if [[ -f "$part" && ! -s "$etag_file" ]]; then
        rm -f "$part" "$etag_file" "$hdr_file"
        part_bytes=0
      fi
      while :; do
        attempt=$((attempt + 1))
        curl_rc=0
        rm -f "$hdr_file"
        # -q is the literal first argument (no .curlrc); only https, also after a redirect; no proxy.
        local args=(-q --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --noproxy '*'
          --connect-timeout 30 --retry 5 --retry-delay 10 --speed-limit 1024 --speed-time 120
          --max-filesize "$expected_bytes" --etag-save "$etag_file" -D "$hdr_file" -o "$part")
        if [[ -f "$part" ]]; then
          local saved_etag
          saved_etag=$(cat "$etag_file")
          args+=(-C - -H "If-Match: ${saved_etag}")
        fi
        if [[ -n "$LIMIT_RATE" ]]; then
          args+=(--limit-rate "$LIMIT_RATE")
        fi
        curl "${args[@]}" "$url" || curl_rc=$?
        if [[ "$curl_rc" -ne 0 && "$attempt" -eq 1 && "$part_bytes" -gt 0 ]]; then
          # The resume was refused (object changed, ranges unsupported): start this day again from zero, once.
          rm -f "$part" "$etag_file" "$hdr_file"
          part_bytes=0
          continue
        fi
        break
      done

      if [[ "$curl_rc" -ne 0 ]]; then
        echo "curl failed ${d} exit=${curl_rc}"
        failed=$((failed + 1))
        consec_failures=$((consec_failures + 1))
        if [[ "$consec_failures" -ge 5 ]]; then
          break
        fi
        continue
      fi
      fetched=1
    fi

    local got_bytes=0
    if [[ -f "$part" ]]; then
      got_bytes=$(file_size "$part")
    fi

    if [[ "$got_bytes" -eq "$expected_bytes" ]]; then
      # Evidence from the source: headers of this run, else the ETag saved with the partial file.
      local verdict
      load_evidence "$hdr_file" "$etag_file"
      if [[ "$fetched" -eq 0 && "$EV_ETAG" == "-" ]]; then
        verdict="n/a-preexisting"
      else
        verdict=$(md5_verdict "$part" "$EV_ETAG")
      fi

      if [[ "$verdict" == "MISMATCH" ]]; then
        echo "MD5 MISMATCH ${d} etag ${EV_ETAG}"
        quarantine_mismatch "$d" "$part" "$fpath" "$expected_bytes" "$EV_ETAG" "$EV_LEN" "$EV_LM"
        rm -f "$etag_file" "$hdr_file"
        failed=$((failed + 1))
        consec_failures=$((consec_failures + 1))
        if [[ "$consec_failures" -ge 5 ]]; then
          break
        fi
        continue
      fi

      mv "$part" "$fpath"
      chmod 400 "$fpath" || echo "warning: cannot set mode 400 on ${fname}" >&2
      local h
      h=$(compute_sha256 "$fpath")
      set_sum "$fname" "$h"
      set_header_line "$d" "$EV_LEN" "$EV_ETAG" "$EV_LM" "$verdict"
      # The evidence files go last: until both lines are written a killed run can still record the ETag.
      rm -f "$etag_file" "$hdr_file"
      downloaded=$((downloaded + 1))
      consec_failures=0
    else
      echo "SIZE MISMATCH ${d} expected ${expected_bytes} got ${got_bytes}"
      failed=$((failed + 1))
      consec_failures=$((consec_failures + 1))
      # A short .part stays only when it can be resumed (its ETag was saved with it).
      if [[ "$got_bytes" -gt "$expected_bytes" || ! -s "$etag_file" ]]; then
        rm -f "$part" "$etag_file"
      fi
      rm -f "$hdr_file"
      if [[ "$consec_failures" -ge 5 ]]; then
        break
      fi
    fi
  done

  local end_free_kb
  end_free_kb=$(get_free_kb "$DEST")
  local end_free_gib=$((end_free_kb / 1048576))
  echo "days=${total_days} present=${present} downloaded=${downloaded} failed=${failed} free_gib=${end_free_gib} span=${DATES[0]}..${DATES[$((total_days - 1))]} days_sha256=${DAYS_SHA256}"

  if [[ "$failed" -eq 0 && $((present + downloaded)) -eq "$total_days" ]]; then
    # Complete by the counts: confirm with a full check of what is on disk (sizes, hashes, leftovers, SHA256SUMS).
    verify_folder pull
    if [[ "$VERIFY_PROBLEMS" -eq 0 ]]; then
      exit 0
    fi
    echo "pull finished its downloads but the folder fails its check (${VERIFY_PROBLEMS} problems)"
  fi
  exit 1
}

# ---------------------------------------------------------------------------------------------
# head: one HEAD request per day, sizes against the day list, headers into SOURCE-HEADERS.tsv.
# ---------------------------------------------------------------------------------------------

run_head() {
  take_lock

  local checked=0 equal=0 different=0 errors=0 consec=0 kept=0 stopped=0
  local i=0

  while [[ "$i" -lt "$total_days" ]]; do
    local d="${DATES[$i]}"
    local expected_bytes="${BYTES[$i]}"
    i=$((i + 1))
    local url="${BASE_URL}/date=${d}/trades.parquet"

    local out="" rc=0
    out=$(curl -q -sS -I --fail --location --proto '=https' --proto-redir '=https' --noproxy '*' \
      --connect-timeout 30 --max-time 120 "$url") || rc=$?

    local h_len="-" h_etag="-" h_lm="-" parsed=""
    if [[ "$rc" -eq 0 ]]; then
      parsed=$(printf '%s\n' "$out" | parse_headers)
      IFS='|' read -r h_len h_etag h_lm <<< "$parsed"
      if ! [[ "$h_len" =~ ^[0-9]+$ ]]; then
        echo "ERROR ${d} no usable Content-Length in the answer"
        rc=1
      fi
    else
      echo "ERROR ${d} curl exit=${rc}"
    fi

    if [[ "$rc" -ne 0 ]]; then
      errors=$((errors + 1))
      consec=$((consec + 1))
      if [[ "$consec" -ge 5 ]]; then
        stopped=1
        break
      fi
      continue
    fi

    consec=0
    checked=$((checked + 1))
    if [[ "$((10#$h_len))" -eq "$expected_bytes" ]]; then
      equal=$((equal + 1))
    else
      different=$((different + 1))
      echo "DIFFERENT ${d} expected ${expected_bytes} source ${h_len}"
    fi

    # A line written by a pull (with an md5 result) is never replaced by a head-only line.
    local existing
    existing=$(header_md5 "$d")
    if [[ -z "$existing" || "$existing" == "n/a-head-only" ]]; then
      set_header_line "$d" "$h_len" "$h_etag" "$h_lm" "n/a-head-only"
    else
      kept=$((kept + 1))
    fi
  done

  if [[ "$stopped" -eq 1 ]]; then
    echo "head stopped after 5 consecutive request failures"
  fi
  echo "head: days=${total_days} checked=${checked} equal=${equal} different=${different} errors=${errors} kept_pull_lines=${kept} span=${DATES[0]}..${DATES[$((total_days - 1))]} days_sha256=${DAYS_SHA256}"
  if [[ "$equal" -eq "$total_days" && "$errors" -eq 0 && "$different" -eq 0 ]]; then
    exit 0
  fi
  exit 1
}

# ---------------------------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------------------------

# Checks the whole folder against the day list and SHA256SUMS. Prints one line per problem and the summary line.
# Sets VERIFY_PROBLEMS. With "pull" as the first argument the lock of this very run is not a problem.
verify_folder() {
  local who="${1:-verify}"
  VERIFY_PROBLEMS=0
  local passed_files=0
  local passed_bytes=0
  local i=0

  while [[ "$i" -lt "$total_days" ]]; do
    local d="${DATES[$i]}"
    local expected_bytes="${BYTES[$i]}"
    i=$((i + 1))

    local fname="date=${d}.trades.parquet"
    local fpath="${DEST}/${fname}"

    if [[ ! -f "$fpath" ]]; then
      echo "MISSING ${fname}"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
      continue
    fi

    local got_bytes
    got_bytes=$(file_size "$fpath")
    if [[ "$got_bytes" -ne "$expected_bytes" ]]; then
      echo "SIZE ${fname} expected ${expected_bytes} got ${got_bytes}"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
      continue
    fi

    local recorded_hash
    recorded_hash=$(lookup_sum "$fname")
    if [[ -z "$recorded_hash" ]]; then
      echo "UNRECORDED ${fname}"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
      continue
    fi

    local actual_hash
    actual_hash=$(compute_sha256 "$fpath")
    if [[ "$actual_hash" != "$recorded_hash" ]]; then
      echo "HASH ${fname}"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
      continue
    fi

    passed_files=$((passed_files + 1))
    passed_bytes=$((passed_bytes + expected_bytes))
  done

  if [[ -d "$DEST" ]]; then
    local entry base
    for entry in "$DEST"/*.trades.parquet; do
      [[ -e "$entry" ]] || continue
      base="${entry##*/}"
      case "$listed_files" in
        *"|${base}|"*) ;;
        *)
          echo "EXTRA ${base}"
          VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
          ;;
      esac
    done
    # Leftovers of an interrupted or doubtful run.
    for entry in "$DEST"/*.part "$DEST"/*.etag "$DEST"/*.hdr; do
      [[ -e "$entry" ]] || continue
      echo "PART ${entry##*/}"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
    done
    # A refused file kept by an earlier run is evidence, not a fault of the folder: counted and named, no problem.
    local bad_kept=0
    for entry in "$DEST"/*.bad "$DEST"/*.bad.[0-9]*; do
      [[ -e "$entry" ]] || continue
      echo "NOTE kept refused file ${entry##*/}"
      bad_kept=$((bad_kept + 1))
    done
    echo "bad_files_kept=${bad_kept}"
    for entry in "$DEST"/.SHA256SUMS.tmp.* "$DEST"/.SOURCE-HEADERS.tsv.tmp.*; do
      [[ -e "$entry" ]] || continue
      echo "TEMP ${entry##*/}"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
    done
    if [[ "$who" != "pull" && -e "$LOCK_DIR" ]]; then
      echo "LOCKED a pull may be writing: ${LOCK_DIR}"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
    fi
  fi

  # SHA256SUMS itself: every line 64 hex characters, two spaces, a listed name, each name once, nothing else.
  if [[ -f "$SUMS_FILE" ]]; then
    local sums_report
    sums_report=$(awk -v listed="$listed_files" '
      {
        ok = (length($1) == 64 && $1 ~ /^[0-9a-fA-F]+$/ && NF == 2 && substr($0, 65, 2) == "  ")
        if (!ok) { print "SUMS_MALFORMED line " NR; next }
        if ($2 in seen) print "SUMS_DUPLICATE " $2
        seen[$2] = 1
        if (index(listed, "|" $2 "|") == 0) print "SUMS_EXTRA " $2
      }' "$SUMS_FILE")
    if [[ -n "$sums_report" ]]; then
      echo "$sums_report"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + $(printf '%s\n' "$sums_report" | wc -l)))
    fi
  fi

  # SOURCE-HEADERS.tsv: counts, offline. A MISMATCH line or a malformed line is a problem, the n/a kinds are not.
  if [[ -f "$HEADERS_FILE" ]]; then
    local headers_report headers_problems
    headers_report=$(awk -F'\t' '
      /^#/ { next }
      {
        n++
        if (NF != 5) { print "SOURCE_MALFORMED line " NR; next }
        v = $5
        if (v == "match") m++
        else if (v == "MISMATCH") { x++; print "SOURCE_MISMATCH " $1 }
        else if (v == "n/a-multipart") mp++
        else if (v == "n/a-preexisting") pre++
        else o++
      }
      END { printf "source_headers lines=%d match=%d mismatch=%d multipart=%d preexisting=%d other_n_a=%d\n", n, m, x, mp, pre, o }
    ' "$HEADERS_FILE")
    headers_problems=$(printf '%s\n' "$headers_report" | awk '/^SOURCE_/')
    if [[ -n "$headers_problems" ]]; then
      echo "$headers_problems"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + $(printf '%s\n' "$headers_problems" | wc -l)))
    fi
    printf '%s\n' "$headers_report" | awk '/^source_headers /'
  fi

  local mismatch_lines=0
  if [[ -f "$MISMATCH_FILE" ]]; then
    mismatch_lines=$(wc -l < "$MISMATCH_FILE" | tr -d '[:space:]')
  fi
  echo "mismatch_log lines=${mismatch_lines}"

  local df_target="$DEST"
  while [[ ! -e "$df_target" && "$df_target" != "/" && "$df_target" != "." ]]; do
    df_target=$(dirname "$df_target")
  done
  if [[ ! -e "$df_target" ]]; then
    df_target="."
  fi
  local free_kb
  free_kb=$(get_free_kb "$df_target")
  local free_gib=$((free_kb / 1048576))

  echo "files=${passed_files} bytes=${passed_bytes} free_gib=${free_gib} days_sha256=${DAYS_SHA256}"
}

run_verify() {
  verify_folder verify
  if [[ -f "$SUMS_FILE" ]]; then
    echo "SUMS_SHA256 $(compute_sha256 "$SUMS_FILE")"
  fi
  if [[ "$VERIFY_PROBLEMS" -eq 0 ]]; then
    echo "VERIFY_EXIT 0"
    exit 0
  fi
  echo "VERIFY_EXIT 1"
  exit 1
}

prepare_dest "$DEST_ARG"

case "$MODE" in
  pull) run_pull ;;
  head) run_head ;;
  *) run_verify ;;
esac
