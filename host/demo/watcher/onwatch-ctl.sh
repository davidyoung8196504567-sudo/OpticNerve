#!/bin/bash
# start | stop | restart the watcher.
set -u
W=/data/home/qnxuser/watch
case "${1:-}" in
  start)
    if [ -f "$W/onwatch.pid" ] && kill -0 "$(cat "$W/onwatch.pid")" 2>/dev/null; then
      echo "already running, pid $(cat "$W/onwatch.pid")"; exit 0
    fi
    cd "$W" && nohup ./onwatch.sh > "$W/onwatch.out" 2>&1 &
    sleep 2; echo "started, pid $(cat "$W/onwatch.pid" 2>/dev/null)"
    ;;
  stop)
    kill "$(cat "$W/onwatch.pid" 2>/dev/null)" 2>/dev/null
    # the slog2info reader is the watcher's child; it goes with it
    sleep 1
    for p in $(pidin -F "%a|%n" 2>/dev/null | /bin/grep slog2info | cut -d'|' -f1); do
      kill "$p" 2>/dev/null
    done
    echo stopped
    ;;
  restart) "$0" stop; "$0" start ;;
  *) echo "usage: onwatch-ctl.sh start|stop|restart" >&2; exit 2 ;;
esac
