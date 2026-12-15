#!/bin/bash
# OpticNerve on-target watcher.
#
# Read-only by construction: it starts nothing, kills nothing, and never
# touches the screen.  Runs as qnxuser.
#
#   watch-<date>.log   every observation, timestamped
#   incidents/NNNN.txt ready-to-send alert bodies, one per coalesced incident
#   spool              one line per incident; the host's run_watched.sh polls it
#   slog2.raw          raw slog2info -W output
#   run.state          "IDLE" or "RUN <name>", written by onrun.sh
#
# Alerts are raised only while run.state names a run.  Outside a run every
# finding still goes to the log.
#
# An idle tick forks nothing: an earlier version ran `echo | grep -q` and
# `tail | head` once a second and stalled after a while.  Everything on the
# hot path is now a bash builtin.

set -u
export TZ=UTC
shopt -s nullglob

WATCH=/data/home/qnxuser/watch
CORES=/data/home/qnxuser/cores
SPOOL=$WATCH/spool
STATE=$WATCH/run.state
RAW=$WATCH/slog2.raw
INC=$WATCH/incidents

TICK=1                   # seconds between samples
GRACE=3                  # how long a restartable app may be absent
COALESCE=10              # at most one incident message per this many seconds
CPU_BUSY=95              # percent of a core...
CPU_SECS=10              # ...held for this long
MEM_FLOOR_KB=786432      # 768 MB free, in absolute terms
MEM_DROP_KB=1572864      # 1.5 GB lost across the window...
MEM_LOW_PCT=35           # ...and only once free is under this share of RAM.
MEM_WINDOW=60            # 600 MB of ordinary drift on a 15 GB box is not news.
RAW_CAP=$((64*1024*1024))
RAW_CHECKED=0
NAME_RETRY=3             # ticks to keep trying to name a new pid

# The apps the obstacle course drives, and the agent that serves VNC on 5901.
# The course kills the first three on purpose and may restart weston, so those
# four get the restart grace.  The agent is never expected to go.
WATCHED=(gtk4-widget-factory gtk4-demo gtk4-print-editor epiphany weston opticnerve vncserv)
# vncserv is started once at boot by /system/etc/startup/post_startup.sh and is
# not expected to restart, so like the agent it gets no grace: any vanish or
# pid change is an alert.
declare -A NEVER_RESTARTS=([opticnerve]=1 [vncserv]=1)

mkdir -p "$INC"
[ -f "$STATE" ] || echo IDLE > "$STATE"

# ---------------------------------------------------------------- time, log

NOW=0; ISO=""; HMS=""
stamp() {
  NOW=$EPOCHSECONDS
  printf -v ISO '%(%Y-%m-%dT%H:%M:%SZ)T' "$NOW"
  printf -v HMS '%(%H:%M:%S)T' "$NOW"
}

LOGDAY=""; LOG=""
pick_log() {
  local d; printf -v d '%(%Y%m%d)T' "$NOW"
  if [ "$d" != "$LOGDAY" ]; then LOGDAY=$d; LOG=$WATCH/watch-$d.log; fi
}

# Nothing that looks like a credential reaches a log or a message.  The test is
# a builtin; sed is only paid for on the rare line that matches.
CREDPAT='(pass(word|wd)?|secret|token|api[-_]?key|key)[[:space:]]*[=:]'
scrub_line() {
  if [[ ${1,,} =~ $CREDPAT ]]; then
    printf '%s' "$1" | sed -E 's/((pass(word|wd)?|secret|token|api[-_]?key|key)[[:space:]]*[=:][[:space:]]*)[^[:space:]]+/\1<redacted>/Ig'
  else
    printf '%s' "$1"
  fi
}

say() {   # say <kind> <text>
  local t; t=$(scrub_line "$2")
  printf '%s %-9s %s\n' "$ISO" "$1" "$t" >> "$LOG"
}

# ---------------------------------------------------------------- incidents

declare -a BUF_CLS=() BUF_WHAT=() BUF_LINE=()
declare -A SEV=([core]=60 [signal]=60 [agent]=50 [app]=40 [slog]=30 [mem]=20 [cpu]=20)
LAST_EMIT=0
SEQ=0
RUN_SEEN=""

event() {  # event <class> <short-what> <detail>
  say "EVENT" "[$1] $2 -- $3"
  if [[ $RUN_SEEN == RUN\ * ]]; then
    BUF_CLS+=("$1"); BUF_WHAT+=("$2"); BUF_LINE+=("$3")
  fi
}

flush_events() {
  local n=${#BUF_CLS[@]}
  [ "$n" -eq 0 ] && return 0
  if [ "$LAST_EMIT" -ne 0 ] && [ $((NOW - LAST_EMIT)) -lt "$COALESCE" ]; then
    return 0                               # still inside the coalescing window
  fi

  local best=-1 best_what="" i s
  for ((i=0; i<n; i++)); do
    s=${SEV[${BUF_CLS[i]}]:-10}
    if [ "$s" -gt "$best" ]; then best=$s; best_what=${BUF_WHAT[i]}; fi
  done

  SEQ=$((SEQ+1))
  local file; printf -v file '%s/%04d.txt' "$INC" "$SEQ"
  {
    printf 'ALERT %s at %s UTC\n' "$best_what" "$HMS"
    printf 'run: %s\n' "$RUN_SEEN"
    [ "$n" -gt 1 ] && printf '(%d events folded into this message)\n' "$n"
    printf '\n'
    for ((i=0; i<n; i++)); do printf '  %s\n' "$(scrub_line "${BUF_LINE[i]}")"; done
    printf '\nhost: %s | log: %s\n' "${HOSTNAME:-target}" "$LOG"
  } > "$file"

  printf '%04d %s UTC %s\n' "$SEQ" "$HMS" "$best_what" >> "$SPOOL"
  LAST_EMIT=$NOW
  BUF_CLS=(); BUF_WHAT=(); BUF_LINE=()
}

# ---------------------------------------------------------------- run state

# Every file here is opened on an explicit fd and DRAINED TO EOF before it is
# closed.  That is not tidiness: abandoning a read part-way
# through a file (a `break` out of a read loop, or `read -d ""` stopping at the
# first NUL of a cmdline) leaves the rest buffered, and bash then serves that
# buffer to the *next* read on a different descriptor -- run.state came back
# holding lines from /proc/vm/stats.  Read to the end, then close.
check_state() {
  local s="" l seen=0
  if exec 8< "$STATE" 2>/dev/null; then
    while IFS= read -r -u 8 l; do
      if [ "$seen" = 0 ]; then s=$l; seen=1; fi
    done
    exec 8<&-
  fi
  if [ -z "$s" ]; then s=IDLE; fi
  if [ "$s" != IDLE ] && [[ $s != RUN\ * ]]; then
    say "STATE" "ignoring an unreadable run.state value: $s"
    return 0
  fi
  if [ "$s" != "$RUN_SEEN" ]; then
    say "STATE" "run.state -> $s"
    RUN_SEEN=$s
    BUF_CLS=(); BUF_WHAT=(); BUF_LINE=()    # don't carry events over a boundary
  fi
}

# ---------------------------------------------------------------- processes

# pid -> basename of argv[0].  Steady state costs no reads at all: a pid that
# is already named is only checked for the existence of its /proc entry, so a
# process that is dying while we scan is never read from.
declare -A PNAME TRIES SEEN
declare -A PIDS_NOW PIDS_PREV GONE_SINCE
first_scan=1

scan_procs() {
  local p pid first base w
  for w in "${WATCHED[@]}"; do PIDS_NOW[$w]=""; done
  SEEN=()

  for p in /proc/[0-9]*; do
    pid=${p##*/}
    SEEN[$pid]=1
    # Re-read cmdline when the pid is unnamed, or when its cached name is one we
    # follow.  Both halves of that are bug fixes, found during
    # obstacle-course-2:
    #   * A fork inherits the parent's argv until it execs, so a URL-launcher
    #     child of gtk4-widget-factory read as "gtk4-widget-factory".  Cached
    #     once and never rechecked, its exit was reported as the Widget Factory
    #     exiting.  Re-reading watched pids means it drops out of the set as
    #     soon as it execs.  (The host's test session spotted this one.)
    #   * A pid whose cmdline reads empty -- normal in the instant after a fork
    #     -- used to be cached as nameless *permanently*, so a process caught at
    #     that moment stayed invisible for its whole life and was then reported
    #     gone.  Now it is retried for as long as it lives.
    # Cost stays low: the re-read covers only unnamed pids and the handful whose
    # cached name is in WATCHED, not all ~66 processes.
    local cached=${PNAME[$pid]:-} recheck=0
    if [ -z "${PNAME[$pid]+x}" ] || [ -z "$cached" ]; then
      recheck=1
    else
      for w in "${WATCHED[@]}"; do [ "$cached" = "$w" ] && recheck=1; done
    fi
    if [ "$recheck" = 1 ]; then
      first=""
      if [ -r "$p/cmdline" ] && exec 6< "$p/cmdline" 2>/dev/null; then
        local part
        while IFS= read -r -t 1 -d "" -u 6 part; do
          [ -n "$first" ] || first=$part
        done
        exec 6<&-
      fi
      if [ -n "$first" ]; then
        base=${first##*/}; base=${base%% *}
        if [ -n "$cached" ] && [ "$base" != "$cached" ]; then
          say "PROC" "pid $pid renamed itself: $cached -> $base (a fork that has now exec'd)"
        fi
        PNAME[$pid]=$base
        unset "TRIES[$pid]"
      else
        TRIES[$pid]=$(( ${TRIES[$pid]:-0} + 1 ))
        if [ "${TRIES[$pid]}" = "$NAME_RETRY" ]; then
          say "PROC" "pid $pid has no readable cmdline after $NAME_RETRY tries; still retrying"
        fi
        PNAME[$pid]=""          # placeholder only; the branch above retries it
        continue
      fi
    fi
    base=${PNAME[$pid]}
    [ -n "$base" ] || continue
    for w in "${WATCHED[@]}"; do
      if [ "$base" = "$w" ]; then PIDS_NOW[$w]="${PIDS_NOW[$w]} $pid"; fi
    done
  done

  for pid in "${!PNAME[@]}"; do
    [ -z "${SEEN[$pid]+x}" ] && unset "PNAME[$pid]" "TRIES[$pid]"
  done
}

check_procs() {
  local w cur prev since
  scan_procs
  for w in "${WATCHED[@]}"; do
    cur=${PIDS_NOW[$w]# }
    prev=${PIDS_PREV[$w]:-}; prev=${prev# }

    if [ "$first_scan" = 1 ]; then
      if [ -n "$cur" ]; then say "PROC" "$w present, pid $cur"
      else say "PROC" "$w not running at start"; fi
      PIDS_PREV[$w]=$cur
      continue
    fi

    if [ -z "$cur" ] && [ -n "$prev" ]; then
      GONE_SINCE[$w]=$NOW
      say "PROC" "$w vanished (was pid $prev)"
      if [ -n "${NEVER_RESTARTS[$w]:-}" ]; then
        event agent "$w vanished" \
          "$w (pid $prev) is gone from /proc; it is not expected to exit"
        unset "GONE_SINCE[$w]"
      fi
    elif [ -n "$cur" ] && [ -z "$prev" ]; then
      since=${GONE_SINCE[$w]:-0}
      if [ "$since" -ne 0 ] && [ $((NOW - since)) -le "$GRACE" ]; then
        say "PROC" "$w back as pid $cur after $((NOW - since))s -- a restart, not an alert"
      else
        say "PROC" "$w appeared as pid $cur"
      fi
      unset "GONE_SINCE[$w]"
    elif [ -n "$cur" ] && [ -n "$prev" ] && [ "$cur" != "$prev" ]; then
      say "PROC" "$w pid changed: $prev -> $cur"
      if [ -n "${NEVER_RESTARTS[$w]:-}" ]; then
        event agent "$w restarted" \
          "$w pid changed from $prev to $cur with no exit seen in between -- it was replaced during the run"
      fi
    fi
    PIDS_PREV[$w]=$cur
  done

  for w in "${!GONE_SINCE[@]}"; do
    since=${GONE_SINCE[$w]}
    if [ $((NOW - since)) -gt "$GRACE" ]; then
      event app "$w gone for more than ${GRACE}s" \
        "$w exited $((NOW - since))s ago and has not come back -- not the usual slay-and-restart"
      unset "GONE_SINCE[$w]"
    fi
  done
  first_scan=0
}

# ---------------------------------------------------------------- core dumps

# The core name carries no pid, so a second crash of the same program
# overwrites the file: mtime and size are the signal, not the name.
declare -A CORE_SEEN
core_first=1
check_cores() {
  local f key
  for f in "$CORES"/*; do
    [ -f "$f" ] || continue
    key=""
    key=$(stat -c '%Y %s' "$f" 2>/dev/null) || continue
    if [ "${CORE_SEEN[$f]:-}" != "$key" ]; then
      if [ "$core_first" = 1 ]; then
        say "CORE" "core already present at start: $f ($key)"
      else
        say "CORE" "new or grown core: $f ($key)"
        event core "a core dump, ${f##*/}" \
          "dumper wrote $f (mtime+size $key) -- a process on this Pi crashed"
      fi
      CORE_SEEN[$f]=$key
    fi
  done
  core_first=0
}

# ---------------------------------------------------------------- slog2

# slog2info appends to a file; the loop keeps that file open on fd 9 and reads
# whatever has arrived.  At EOF `read` returns immediately, so an idle tick
# costs one failed read and no processes.
SLOG_PID=""
start_slog() {
  exec 9<&- 2>/dev/null || true
  : > "$RAW"
  slog2info -W -S >> "$RAW" 2>/dev/null &
  SLOG_PID=$!
  exec 9< "$RAW"
  say "SLOG" "slog2info -W -S started as pid $SLOG_PID"
}

# slog2 stamps its own routine buffer markers with the SLOG2_SHUTDOWN
# severity, so every ssh login announced itself as "an error in the system
# log".  Benign lines are matched first and go straight to the log.
BENIGNPAT='-----online-----|-----offline-----|buffer set (registered|created)'
SIGPAT='sigsegv|sigbus|sigabrt|sigill|sigfpe|segmentation (violation|fault)|bus error|core dumped|assertion|abort'
ERRPAT='slog2_critical|slog2_error|slog2_shutdown|fatal|panic|terminated|crash|fault'
SRCPAT='weston|drm|rpi|gpu|display|screen|vnc|opticnerve|graphic|mesa|egl|gbm|io-snd|winmgr|demolauncher'
FAILPAT='error|failed|failure|cannot|unable|refused|timeout'

check_slog() {
  if [ -n "$SLOG_PID" ] && ! kill -0 "$SLOG_PID" 2>/dev/null; then
    say "SLOG" "slog2info exited; restarting it"
    start_slog
    return 0
  fi
  if [ $((NOW - RAW_CHECKED)) -ge 60 ]; then
    RAW_CHECKED=$NOW
    local sz=0
    sz=$(stat -c '%s' "$RAW" 2>/dev/null) || sz=0
    if [ "$sz" -gt "$RAW_CAP" ]; then
      say "SLOG" "slog2.raw passed $RAW_CAP bytes; truncating and restarting the reader"
      kill "$SLOG_PID" 2>/dev/null
      start_slog
      return 0
    fi
  fi

  local l lc n=0
  while IFS= read -r -t 1 -u 9 l; do
    [ -n "$l" ] || continue
    lc=${l,,}
    if [ "$n" -ge 500 ]; then
      n=$((n+1)); continue             # drain the rest without flooding
    fi
    if [[ $lc =~ $BENIGNPAT ]]; then
      say "slog2" "$l"
    elif [[ $lc =~ $SIGPAT ]]; then
      event signal "a signal or abort in the system log" "slog2: $l"
    elif [[ $lc =~ $ERRPAT ]]; then
      event slog "an error in the system log" "slog2: $l"
    elif [[ $lc =~ $SRCPAT ]] && [[ $lc =~ $FAILPAT ]]; then
      event slog "a display or driver error" "slog2: $l"
    else
      say "slog2" "$l"
    fi
    n=$((n+1))
    if [ "$n" = 500 ]; then
      say "SLOG" "more than 500 log lines in one tick; still draining, not raising more events"
    fi
  done
  return 0
}

# ---------------------------------------------------------------- memory

declare -a MEM_TS=() MEM_KB=()
MEM_LAST_ALERT=0
check_mem() {
  local l kb=0 total=0 hex
  exec 7< /proc/vm/stats 2>/dev/null || return 0
  while IFS= read -r -u 7 l; do
    if [[ $l == pages_free=* ]]; then
      hex=${l#pages_free=0x}; hex=${hex%% *}
      kb=$(( 16#$hex * 4 ))             # 4 KiB pages
    elif [[ $l == page_count=* ]]; then
      hex=${l#page_count=0x}; hex=${hex%% *}
      total=$(( 16#$hex * 4 ))
    fi
  done
  exec 7<&-
  [ "$kb" -gt 0 ] || return 0

  MEM_TS+=("$NOW"); MEM_KB+=("$kb")
  while [ ${#MEM_TS[@]} -gt 1 ] && [ $((NOW - ${MEM_TS[0]})) -gt "$MEM_WINDOW" ]; do
    MEM_TS=("${MEM_TS[@]:1}"); MEM_KB=("${MEM_KB[@]:1}")
  done
  local oldest=${MEM_KB[0]} drop=$(( ${MEM_KB[0]} - kb ))
  [ $((NOW - MEM_LAST_ALERT)) -ge "$MEM_WINDOW" ] || return 0
  if [ "$kb" -lt "$MEM_FLOOR_KB" ]; then
    event mem "free memory below $((MEM_FLOOR_KB/1024)) MB" \
      "free memory is $((kb/1024)) MB, was $((oldest/1024)) MB ${MEM_WINDOW}s ago"
    MEM_LAST_ALERT=$NOW
  elif [ "$drop" -gt "$MEM_DROP_KB" ] && [ "$total" -gt 0 ] \
       && [ $(( kb * 100 / total )) -lt "$MEM_LOW_PCT" ]; then
    event mem "free memory falling steadily" \
      "free memory fell $((drop/1024)) MB in ${MEM_WINDOW}s, from $((oldest/1024)) MB to $((kb/1024)) MB -- $(( kb * 100 / total ))% of $((total/1024)) MB left"
    MEM_LAST_ALERT=$NOW
  fi
}

# ---------------------------------------------------------------- cpu

# pidin can only introspect this user's processes, so the agent -- which runs
# as root -- is not covered here.  That gap is reported, not worked around.
declare -A CPU_PREV CPU_HOT
UCS=0
utime_cs() {   # "0.001" | "8m54s" | "1h02m" | "12" -> centiseconds in UCS
  local s=$1 h=0 m=0 x=0
  if [[ $s =~ ^([0-9]+)\.([0-9]+)$ ]]; then
    UCS=$(( ${BASH_REMATCH[1]} * 100 + 10#${BASH_REMATCH[2]:0:2} )); return
  fi
  if [[ $s =~ ^[0-9]+$ ]]; then UCS=$(( s * 100 )); return; fi
  [[ $s =~ ([0-9]+)h ]] && h=10#${BASH_REMATCH[1]}
  [[ $s =~ ([0-9]+)m ]] && m=10#${BASH_REMATCH[1]}
  [[ $s =~ ([0-9]+)s ]] && x=10#${BASH_REMATCH[1]}
  UCS=$(( (h*3600 + m*60 + x) * 100 ))
}

check_cpu() {
  local out line pid name secs key prev pcs pts dt pct hit w
  out=$(pidin -F "%a|%n|%u" 2>/dev/null) || return 0
  local oldifs=$IFS
  IFS=$'\n'
  local -a lines=($out)
  IFS=$oldifs
  local rest
  for line in "${lines[@]}"; do
    [[ $line == *\|*\|* ]] || continue
    pid=${line%%|*}
    rest=${line#*|}
    name=${rest%%|*}
    secs=${rest##*|}
    pid=${pid// /}
    [[ $pid =~ ^[0-9]+$ ]] || continue
    name=${name##*/}; name=${name%% *}; name=${name%%[[:space:]]*}
    secs=${secs// /}
    hit=0
    for w in "${WATCHED[@]}"; do [ "$name" = "$w" ] && hit=1; done
    [ "$hit" = 1 ] || continue
    utime_cs "$secs"
    key="$pid:$name"
    prev=${CPU_PREV[$key]:-}
    if [ -n "$prev" ]; then
      pcs=${prev%% *}; pts=${prev##* }
      dt=$((NOW - pts))
      if [ "$dt" -gt 0 ]; then
        pct=$(( (UCS - pcs) / dt ))
        if [ "$pct" -ge "$CPU_BUSY" ]; then
          CPU_HOT[$key]=$(( ${CPU_HOT[$key]:-0} + dt ))
          if [ "${CPU_HOT[$key]}" -ge "$CPU_SECS" ]; then
            event cpu "$name pinned at about 100% CPU" \
              "$name (pid $pid) has held ${pct}% of a core for ${CPU_HOT[$key]}s"
            CPU_HOT[$key]=0
          fi
        else
          # Decay rather than reset.  A single sample under the bar -- easy to
          # get when the box is busy and sampling drifts -- used to throw away
          # a whole streak, so a genuinely spinning process went unreported.
          local hot=$(( ${CPU_HOT[$key]:-0} - dt ))
          [ "$hot" -lt 0 ] && hot=0
          CPU_HOT[$key]=$hot
        fi
      fi
    fi
    CPU_PREV[$key]="$UCS $NOW"
  done
  return 0
}

# ---------------------------------------------------------------- main

cleanup() {
  stamp; pick_log
  say "STOP" "watcher stopping (pid $$)"
  [ -n "$SLOG_PID" ] && kill "$SLOG_PID" 2>/dev/null
  exit 0
}
trap cleanup TERM INT

echo $$ > "$WATCH/onwatch.pid"
[ -f "$SPOOL" ] || : > "$SPOOL"
# Continue the incident numbering across restarts so an old 0003.txt is never
# overwritten by a new one.
for _f in "$INC"/[0-9][0-9][0-9][0-9].txt; do
  _n=${_f##*/}; _n=${_n%.txt}
  # `[ "10#$_n" -gt 0 ]` was the bug: `[` cannot parse "10#0001" as an integer,
  # so the test failed for every file, SEQ stayed 0, and the first incident
  # after a restart overwrote 0001.txt.  The base conversion has to happen in
  # arithmetic context, where 10# means "read this as base 10" and stops a
  # leading zero being taken for octal.
  _v=$((10#$_n))
  [ "$_v" -gt "$SEQ" ] && SEQ=$_v
done
stamp; pick_log
say "START" "watcher up, pid $$, following: ${WATCHED[*]}"
say "START" "cores=$CORES grace=${GRACE}s coalesce=${COALESCE}s tick=${TICK}s"
say "START" "the agent runs as root: liveness and pid are visible, its CPU, memory and core dumps are not"
check_state
start_slog

HEARTBEAT=$NOW
while :; do
  stamp; pick_log
  check_state
  check_procs
  check_cores
  check_slog
  check_mem
  check_cpu
  flush_events
  if [ $((NOW - HEARTBEAT)) -ge 300 ]; then
    say "ALIVE" "still watching; state=$RUN_SEEN incidents=$SEQ"
    HEARTBEAT=$NOW
  fi
  /bin/sleep "$TICK"
done
