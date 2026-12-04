#!/bin/sh
# Starts and stops dvfsmgr-rpi5 on the Pi 5, as root:
#
#   dvfsmgr.sh start [manager options]   start it in the background, with the restore after its end
#   dvfsmgr.sh stop                      end it (SIGTERM), then check that the rate is back at the lowest level
#   dvfsmgr.sh restore                   set the ARM clock to 1500 MHz through the firmware now
#   dvfsmgr.sh status                    the process and /dev/dvfs_ext
#
# The background shell waits for the manager and runs the restore after any end of it (a crash, a kill -9), so
# the clock never stays above the lowest level with no manager.
D=$(cd "$(dirname "$0")" && pwd)
LOG=/data/var/log/dvfsmgr.log
MIN_HZ=1500000000

restore() {
    /system/bin/vcmailbox 0x00038002 12 8 3 $MIN_HZ 0 >/dev/null 2>&1 ||
        echo "dvfsmgr.sh: restore FAILED $(date -u)" >>$LOG
}

running() { pidin -f an 2>/dev/null | grep -q '[d]vfsmgr-rpi5'; }

case "$1" in
start)
    shift
    if running; then
        echo "dvfsmgr.sh: already running"
        exit 1
    fi
    (
        echo "=== start $(date -u) $*"
        "$D/dvfsmgr-rpi5" "$@"
        echo "=== manager ended with $? $(date -u); restoring 1500 MHz"
        restore
    ) >>$LOG 2>&1 &
    waitfor /dev/dvfs_ext 5 && echo "dvfsmgr.sh: started" || { echo "dvfsmgr.sh: /dev/dvfs did not appear (see $LOG)"; exit 1; }
    ;;
stop)
    slay -f -s TERM dvfsmgr-rpi5 >/dev/null 2>&1
    i=0
    while running && [ $i -lt 10 ]; do sleep 1; i=$((i + 1)); done
    running && { echo "dvfsmgr.sh: still running after 10 s"; exit 1; }
    sleep 1
    restore
    echo "dvfsmgr.sh: stopped; $(/system/bin/vcgencmd measure_clock arm 2>/dev/null)"
    ;;
restore)
    restore
    ;;
status)
    running && echo "dvfsmgr.sh: running" || echo "dvfsmgr.sh: not running"
    [ -e /dev/dvfs_ext ] && cat /dev/dvfs_ext
    ;;
*)
    echo "usage: dvfsmgr.sh start [options] | stop | restore | status"
    exit 2
    ;;
esac
