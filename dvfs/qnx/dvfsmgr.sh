#!/bin/sh
# Starts and stops dvfsmgr-rpi5 on the Pi 5, as root:
#
#   dvfsmgr.sh start [manager options]   start it in the background under a guardian that restores after its end
#   dvfsmgr.sh stop                      end it (SIGTERM, then KILL after 10 s), then restore and confirm 1500 MHz
#   dvfsmgr.sh restore                   set the ARM clock to 1500 MHz through the firmware now
#   dvfsmgr.sh status                    the process and /dev/dvfs_ext
#
# The guardian (this script's `guard`, at priority 21 FIFO, above the manager and applications, and immune to hangup)
# waits for the manager and restores after any end of it (a crash, a kill -9, the manager ending itself because the
# firmware stopped answering). The restore is `dvfsmgr-rpi5 -r`: it ends the manager's firmware calls still running,
# sets 1500 MHz and reads it back twice, each call with a time limit. The guardian tries again every 5 s for up to
# 10 minutes, or until a new manager runs.
D=$(cd "$(dirname "$0")" && pwd)
LOG=/data/var/log/dvfsmgr.log

running() { pidin -f an 2>/dev/null | grep -v -e ' -r *$' | grep -q '[d]vfsmgr-rpi5'; }

# restore TRIES [guard]: up to TRIES rounds 5 s apart; as the guardian, it also stops when a new manager runs.
restore() {
    i=0
    while [ $i -lt "$1" ]; do
        if "$D/dvfsmgr-rpi5" -r >>$LOG 2>&1; then
            echo "dvfsmgr.sh: restored 1500 MHz $(date -u)" >>$LOG
            return 0
        fi
        i=$((i + 1))
        [ "$2" = guard ] && running && { echo "dvfsmgr.sh: a new manager runs; restore left to it" >>$LOG; return 0; }
        sleep 5
    done
    echo "dvfsmgr.sh: restore FAILED after $1 tries $(date -u)" >>$LOG
    return 1
}

case "$1" in
start)
    shift
    if running; then
        echo "dvfsmgr.sh: already running"
        exit 1
    fi
    on -p 21f sh "$D/dvfsmgr.sh" guard "$@" >>$LOG 2>&1 </dev/null &
    waitfor /dev/dvfs_ext 5 && echo "dvfsmgr.sh: started" || { echo "dvfsmgr.sh: /dev/dvfs did not appear (see $LOG)"; exit 1; }
    ;;
guard)
    shift
    trap '' HUP # the end of the starting session must end neither the guardian nor the manager (which inherits it)
    echo "=== start $(date -u) $*"
    "$D/dvfsmgr-rpi5" "$@"
    echo "=== manager ended with $? $(date -u); restoring 1500 MHz"
    restore 120 guard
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
    restore 3 && echo "dvfsmgr.sh: stopped; $(/system/bin/vcgencmd measure_clock arm 2>/dev/null)" ||
        { echo "dvfsmgr.sh: stopped, but the rate is NOT confirmed at 1500 MHz (see $LOG)"; exit 1; }
    ;;
restore)
    restore 3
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
