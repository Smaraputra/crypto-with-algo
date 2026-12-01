#!/usr/bin/env bash
# Resumable downloader and offline verifier for the public Lighter daily trade archive.
# Usage: lighter-archive-pull.sh pull|verify <dest-dir>

set -euo pipefail
export LC_ALL=C

readonly BASE_URL="https://aws-public-blockchain.s3.amazonaws.com/v1.1/lighter/core/mainnet/trades"
readonly FIRST_DATE="2025-01-17"
readonly LAST_DATE="2026-06-30"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DAYS_FILE="${DAYS_FILE:-${SCRIPT_DIR}/lighter-archive-days.tsv}"
MIN_FREE_GB="${MIN_FREE_GB:-60}"
LIMIT_RATE="${LIMIT_RATE:-}"

usage() {
  echo "Usage: lighter-archive-pull.sh pull|verify <dest-dir>" >&2
}

if [[ $# -ne 2 ]] || [[ -z "$2" ]] || [[ "$1" != "pull" && "$1" != "verify" ]]; then
  usage
  exit 2
fi

MODE="$1"
DEST="$2"
LOCK_DIR="${DEST}/.lock"
LOCK_HELD=0
SUMS_FILE="${DEST}/SHA256SUMS"
SUMS_TMP=""

cleanup() {
  local rc=$?
  if [[ "$LOCK_HELD" -eq 1 ]]; then
    rm -f "$LOCK_DIR/pid" 2>/dev/null || true
    rmdir "$LOCK_DIR" 2>/dev/null || true
  fi
  if [[ -n "$SUMS_TMP" && -f "$SUMS_TMP" ]]; then
    rm -f "$SUMS_TMP" 2>/dev/null || true
  fi
  if [[ "$MODE" == "pull" ]]; then
    echo "PULL_EXIT $rc"
  fi
}

trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
trap cleanup EXIT

case "$MIN_FREE_GB" in
  ''|*[!0-9]*)
    echo "invalid MIN_FREE_GB (expected non-negative integer): $MIN_FREE_GB" >&2
    exit 2
    ;;
esac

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
line_re="^([0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01]))${tab}(0|[1-9][0-9]*)${tab}(0|[1-9][0-9]*)$"
lineno=0

while IFS= read -r line || [[ -n "$line" ]]; do
  lineno=$((lineno + 1))
  case "$line" in
    \#*) continue ;;
  esac
  if ! [[ "$line" =~ $line_re ]]; then
    echo "days file line ${lineno}: malformed line (expected date<TAB>bytes<TAB>rows)" >&2
    exit 2
  fi
  d="${BASH_REMATCH[1]}"
  b="${BASH_REMATCH[4]}"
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

sha256_stdin() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum | awk '{ print $1 }'
  else
    shasum -a 256 | awk '{ print $1 }'
  fi
}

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

run_pull() {
  mkdir -p "$DEST"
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
  LOCK_HELD=1
  echo "$$" > "$LOCK_DIR/pid"
  SUMS_TMP="${DEST}/.SHA256SUMS.tmp.$$"

  local floor_kb=$((MIN_FREE_GB * 1048576))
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
    local url="${BASE_URL}/date=${d}/trades.parquet"

    if [[ -f "$fpath" ]]; then
      local actual_bytes
      actual_bytes=$(file_size "$fpath")
      if [[ "$actual_bytes" -eq "$expected_bytes" ]]; then
        local existing_hash
        existing_hash=$(lookup_sum "$fname")
        if [[ -z "$existing_hash" ]]; then
          local h
          h=$(compute_sha256 "$fpath")
          set_sum "$fname" "$h"
        fi
        present=$((present + 1))
        consec_failures=0
        continue
      else
        mv "$fpath" "$bad"
        remove_sum "$fname"
      fi
    fi

    local part_bytes=0
    if [[ -f "$part" ]]; then
      part_bytes=$(file_size "$part")
      if [[ "$part_bytes" -gt "$expected_bytes" ]]; then
        rm -f "$part"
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

    if [[ ! -f "$part" || "$part_bytes" -lt "$expected_bytes" ]]; then
      local attempt=0 curl_rc=0
      # A partial file is continued only when the object's ETag was saved with it and the server still has that
      # object (If-Match). Otherwise two versions of a day could be spliced into one file of the right size.
      if [[ -f "$part" && ! -s "$etag_file" ]]; then
        rm -f "$part" "$etag_file"
        part_bytes=0
      fi
      while :; do
        attempt=$((attempt + 1))
        curl_rc=0
        local args=(--fail --silent --show-error --location --connect-timeout 30 --retry 5 --retry-delay 10
          --speed-limit 1024 --speed-time 120 --max-filesize "$expected_bytes" --etag-save "$etag_file" -o "$part")
        if [[ -f "$part" ]]; then
          local saved_etag
          saved_etag=$(cat "$etag_file")
          args=(-C - -H "If-Match: ${saved_etag}" "${args[@]}")
        fi
        [[ -n "$LIMIT_RATE" ]] && args=(--limit-rate "$LIMIT_RATE" "${args[@]}")
        curl "${args[@]}" "$url" || curl_rc=$?
        if [[ "$curl_rc" -ne 0 && "$attempt" -eq 1 && "$part_bytes" -gt 0 ]]; then
          # The resume was refused (object changed, ranges unsupported): start this day again from zero, once.
          rm -f "$part" "$etag_file"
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
    fi

    local got_bytes=0
    if [[ -f "$part" ]]; then
      got_bytes=$(file_size "$part")
    fi

    if [[ "$got_bytes" -eq "$expected_bytes" ]]; then
      mv "$part" "$fpath"
      rm -f "$etag_file" "$bad"
      local h
      h=$(compute_sha256 "$fpath")
      set_sum "$fname" "$h"
      downloaded=$((downloaded + 1))
      consec_failures=0
    else
      echo "SIZE MISMATCH ${d} expected ${expected_bytes} got ${got_bytes}"
      failed=$((failed + 1))
      if [[ "$got_bytes" -gt "$expected_bytes" ]]; then
        rm -f "$part"
      fi
    fi
  done

  local end_free_kb
  end_free_kb=$(get_free_kb "$DEST")
  local end_free_gb=$((end_free_kb / 1048576))
  echo "days=${total_days} present=${present} downloaded=${downloaded} failed=${failed} free_gb=${end_free_gb} span=${DATES[0]}..${DATES[$((total_days - 1))]}"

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
    for entry in "$DEST"/*.part "$DEST"/*.etag; do
      [[ -e "$entry" ]] || continue
      echo "PART ${entry##*/}"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
    done
    for entry in "$DEST"/*.bad; do
      [[ -e "$entry" ]] || continue
      echo "BAD ${entry##*/}"
      VERIFY_PROBLEMS=$((VERIFY_PROBLEMS + 1))
    done
    for entry in "$DEST"/.SHA256SUMS.tmp.*; do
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

  local sums_sha256
  if [[ -f "$SUMS_FILE" ]]; then
    sums_sha256=$(sort "$SUMS_FILE" | sha256_stdin)
  else
    sums_sha256=$(printf '' | sha256_stdin)
  fi

  local df_target="$DEST"
  while [[ ! -e "$df_target" && "$df_target" != "/" && "$df_target" != "." ]]; do
    df_target=$(dirname "$df_target")
  done
  if [[ ! -e "$df_target" ]]; then
    df_target="."
  fi
  local free_kb
  free_kb=$(get_free_kb "$df_target")
  local free_gb=$((free_kb / 1048576))

  echo "files=${passed_files} bytes=${passed_bytes} sums_sha256=${sums_sha256} free_gb=${free_gb}"
}

run_verify() {
  verify_folder verify
  if [[ "$VERIFY_PROBLEMS" -eq 0 ]]; then
    echo "VERIFY_EXIT 0"
    exit 0
  fi
  echo "VERIFY_EXIT 1"
  exit 1
}

if [[ "$MODE" == "pull" ]]; then
  run_pull
else
  run_verify
fi
