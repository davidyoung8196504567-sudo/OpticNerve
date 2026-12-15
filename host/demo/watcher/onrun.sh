#!/bin/bash
# Mark a run boundary for the watcher.  Called over SSH by the host's
# host/demo/run_watched.sh at the start and the end of each test run.
#   onrun.sh start <name>     alerts on
#   onrun.sh end <name>       alerts off, findings still logged
#   onrun.sh status
set -u
W=/data/home/qnxuser/watch
case "${1:-status}" in
  start) printf 'RUN %s\n' "${2:-unnamed}" > "$W/run.state"; echo "alerts ON: RUN ${2:-unnamed}" ;;
  end)   echo IDLE > "$W/run.state"; echo "alerts OFF (still logging)" ;;
  status)
    printf 'state:    %s\n' "$(cat "$W/run.state" 2>/dev/null)"
    if [ -f "$W/onwatch.pid" ] && kill -0 "$(cat "$W/onwatch.pid")" 2>/dev/null; then
      printf 'watcher:  running, pid %s\n' "$(cat "$W/onwatch.pid")"
    else
      printf 'watcher:  NOT running\n'
    fi
    if [ -f "$W/spool" ]; then n=$(wc -l < "$W/spool"); else n=0; fi
    printf 'incidents: %s\n' "$n"
    ;;
  *) echo "usage: onrun.sh start <name> | end <name> | status" >&2; exit 2 ;;
esac
