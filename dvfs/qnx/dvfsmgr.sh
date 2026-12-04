#!/bin/sh
# Starts and stops dvfsmgr-rpi5 on the Pi 5, as root:
#
#   dvfsmgr.sh start [manager options]   start it in the background under a guardian that restores after its end
#   dvfsmgr.sh stop                      end it (SIGTERM, then KILL after 10 s), wait for the guardian's restore,
#                                        then restore and confirm 1500 MHz once more
#   dvfsmgr.sh restore                   set the ARM clock to 1500 MHz through the firmware now (no manager running)
#   dvfsmgr.sh status                    the processes and /dev/dvfs_ext
#
# The guardian (this script's `guard`, at priority 65 FIFO, above the manager's 64, immune to hangup and SIGTERM) starts the manager, waits
# for it and restores after any end of it (a crash, a kill -9, the manager ending itself because the firmware stopped
# answering). The restore is `dvfsmgr-rpi5 -r`: it ends the manager's firmware calls still running, sets 1500 MHz and
# reads it back twice, each call with a time limit. The guardian tries again every 5 s, 120 times, or until a new
# manager runs. A manager runs while /dev/dvfs exists; the two process IDs are kept in /dev/shmem. The guardian also
# watches the manager's heartbeat (the sample number in $BEAT, written each tick): unchanged for 25 s (above the slowest tick, about 18 s: 6 calls of up to 3 s), the manager
# is killed and the restore runs at once, without waiting for an end that a blocked manager may never reach.
D=$(cd "$(dirname "$0")" && pwd)
LOG=/data/var/log/dvfsmgr.log
MGR_PID=/dev/shmem/dvfsmgr-rpi5.pid
GUARD_PID=/dev/shmem/dvfsmgr-guard.pid
BEAT=/dev/shmem/dvfsmgr-rpi5.beat

running() { [ -e /dev/dvfs ]; }
alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }

# restore TRIES [guard]: up to TRIES rounds 5 s apart, at the guardian's priority; as the guardian, it stops when a
# new manager runs (from the second round: the dead manager's /dev/dvfs can still be seen at the first).
restore() {
    i=0
    while [ $i -lt "$1" ]; do
        [ "$2" = guard ] && [ $i -gt 0 ] && running && { echo "dvfsmgr.sh: a new manager runs; restore left to it" >>$LOG; return 0; }
        if on -p 65f "$D/dvfsmgr-rpi5" -r >>$LOG 2>&1; then
            echo "dvfsmgr.sh: restored 1500 MHz $(date -u)" >>$LOG
            return 0
        fi
        i=$((i + 1))
        [ $i -lt "$1" ] && sleep 5
    done
    echo "dvfsmgr.sh: restore FAILED after $1 tries $(date -u)" >>$LOG
    return 1
}

case "$1" in
start)
    shift
    if running || alive $GUARD_PID; then
        echo "dvfsmgr.sh: already running (or its guardian is still restoring)"
        exit 1
    fi
    on -p 65f sh "$D/dvfsmgr.sh" guard "$@" >>$LOG 2>&1 </dev/null &
    waitfor /dev/dvfs_ext 5 && echo "dvfsmgr.sh: started" || { echo "dvfsmgr.sh: /dev/dvfs did not appear (see $LOG)"; exit 1; }
    ;;
guard)
    shift
    trap '' HUP TERM # neither the end of the starting session nor a stray TERM ends the guardian (and its restore)
    echo $$ >$GUARD_PID
    echo "=== start $(date -u) $*"
    "$D/dvfsmgr-rpi5" "$@" &
    mgr=$!
    echo $mgr >$MGR_PID
    last=x
    seen=$SECONDS # when the beat last changed, in the shell's seconds
    hung=
    while kill -0 $mgr 2>/dev/null; do
        sleep 2
        b=
        read -r b <$BEAT 2>/dev/null
        if [ "$b" != "$last" ]; then
            last=$b
            seen=$SECONDS
        elif [ $((SECONDS - seen)) -ge 25 ]; then
            kill -KILL $mgr # first: the log is on storage that may itself be what stalls
            hung=1
            echo "=== manager silent for 25 s (sample ${b:-none}) $(date -u); killed it, restoring 1500 MHz"
            break
        fi
    done
    rm -f $MGR_PID
    if [ -z "$hung" ]; then
        wait $mgr
        echo "=== manager ended with $? $(date -u); restoring 1500 MHz"
        restore 120 guard
    else
        restore 120 # no hand-over: the killed manager's /dev/dvfs can stay while it cannot die
    fi
    rm -f $GUARD_PID $BEAT
    ;;
stop)
    if alive $MGR_PID; then
        kill -TERM "$(cat $MGR_PID)"
        i=0
        while running && [ $i -lt 10 ]; do sleep 1; i=$((i + 1)); done
        if running; then
            echo "dvfsmgr.sh: still running after 10 s: killing it"
            kill -KILL "$(cat $MGR_PID)" 2>/dev/null
        fi
    elif running; then
        echo "dvfsmgr.sh: /dev/dvfs exists but no manager process is recorded ($MGR_PID)"
        exit 1
    fi
    i=0 # the guardian's restore first, so that two restores never run at once
    while alive $GUARD_PID && [ $i -lt 60 ]; do sleep 1; i=$((i + 1)); done
    alive $GUARD_PID && { echo "dvfsmgr.sh: the guardian is still restoring after 60 s (see $LOG)"; exit 1; }
    restore 3 && echo "dvfsmgr.sh: stopped; $(/system/bin/vcgencmd measure_clock arm 2>/dev/null)" ||
        { echo "dvfsmgr.sh: stopped, but the rate is NOT confirmed at 1500 MHz (see $LOG)"; exit 1; }
    ;;
restore)
    if running || alive $GUARD_PID; then
        echo "dvfsmgr.sh: a manager or its guardian is running: use stop"
        exit 1
    fi
    restore 3 && echo "dvfsmgr.sh: restored 1500 MHz" || { echo "dvfsmgr.sh: restore FAILED (see $LOG)"; exit 1; }
    ;;
status)
    running && echo "dvfsmgr.sh: running" || echo "dvfsmgr.sh: not running"
    alive $GUARD_PID && echo "dvfsmgr.sh: guardian $(cat $GUARD_PID)"
    [ -e /dev/dvfs_ext ] && cat /dev/dvfs_ext
    ;;
*)
    echo "usage: dvfsmgr.sh start [options] | stop | restore | status"
    exit 2
    ;;
esac
