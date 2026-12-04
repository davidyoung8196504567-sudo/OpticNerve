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

# Sets 1500 MHz and reads it back. A set the ended manager left in flight (its child's 1 s limit died with it) could
# land after a first set, so it waits 2 s, sets again and checks; up to three rounds.
restore() {
    for i in 1 2 3; do
        sleep 2
        /system/bin/vcmailbox 0x00038002 12 8 3 $MIN_HZ 0 >/dev/null 2>&1
        rate=$(/system/bin/vcmailbox 0x00030002 8 8 3 0 2>/dev/null | awk '{print $7}')
        if [ "$rate" = "0x59682f00" ]; then
            echo "dvfsmgr.sh: restored 1500 MHz $(date -u)" >>$LOG
            return 0
        fi
    done
    echo "dvfsmgr.sh: restore FAILED (rate $rate) $(date -u)" >>$LOG
    return 1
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
        trap '' HUP # the end of the starting session must not end this shell (and so the restore)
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
    if running; then
        echo "dvfsmgr.sh: still running after 10 s: killing it"
        slay -f -s KILL dvfsmgr-rpi5 >/dev/null 2>&1
        sleep 1
    fi
    restore && echo "dvfsmgr.sh: stopped; $(/system/bin/vcgencmd measure_clock arm 2>/dev/null)" ||
        { echo "dvfsmgr.sh: stopped, but the rate is NOT confirmed at 1500 MHz (see $LOG)"; exit 1; }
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
