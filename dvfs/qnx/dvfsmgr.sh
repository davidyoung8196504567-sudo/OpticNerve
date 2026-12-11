#!/bin/sh
# Starts and stops dvfsmgr-rpi5 on the Pi 5, as root:
#
#   dvfsmgr.sh start [manager options]   start it in the background under a guardian that restores after its end
#   dvfsmgr.sh stop                      end it (SIGTERM, then KILL after 10 s), wait for the guardian's restore,
#                                        then restore and confirm 1500 MHz once more
#   dvfsmgr.sh restore                   set the ARM clock to 1500 MHz through the firmware now (no manager running)
#   dvfsmgr.sh status                    the processes, the heartbeat and /dev/dvfs_ext
#
# The guardian (this script's `guard`, at priority 65 FIFO, above the manager's 64, immune to hangup) starts the
# manager, watches it and restores after any end of it (a crash, a kill -9, the manager ending itself because the
# firmware stopped answering). A SIGTERM to the guardian (a shutdown's, which reaches every process; or one sent by
# hand) ends the manager (SIGTERM, which sets 1500 MHz itself, then KILL after 10 s), restores with at most three
# tries, and ends the guardian: once the system is going down it keeps no retries running that would hold the
# shutdown up, and a reboot puts the clock back from the firmware's boot settings anyway. It also watches the manager's heartbeat (the sample number in $BEAT,
# written at the end of each tick): unchanged for over 25 s (the slowest healthy gap between beats is about 23 s: 6 calls
# of up to about 3.2 s, and one client request before the tick), the manager is killed and the restore runs at once,
# without waiting for an end that a blocked manager may never reach. The restore is `dvfsmgr-rpi5 -r`: it ends the
# firmware calls still recorded, sets 1500 MHz and reads it back twice, each call with a time limit. The guardian
# tries every 5 s, 120 times, and after that every 60 s until the rate is confirmed, or until a SIGTERM, after which
# it makes at most three tries, 5 s apart (start and restore are refused
# meanwhile; stop waits for it 60 s). Nothing starts the manager again: `start` does. Not covered: a stall of the storage this script,
# the manager, vcmailbox and the log live on, which blocks the restore as well. Its liveness is `kill -0` on the
# manager, its own child not yet waited for (so the process ID is not reused; it fails as soon as the child has ended,
# measured), and an end is only taken as one when that fails.
#
# The process IDs are in /dev/shmem, written only by root: /dev/shmem has no symbolic links, and its sticky bit keeps
# other users from removing or replacing root's files there (measured). A file of the same name made first by someone
# else is removed, and noclobber takes only a new one; a file not owned by root is not read.
D=$(cd "$(dirname "$0")" && pwd)
LOG=/data/var/log/dvfsmgr.log
MGR_PID=/dev/shmem/dvfsmgr-rpi5.pid
GUARD_PID=/dev/shmem/dvfsmgr-guard.pid
BEAT=/dev/shmem/dvfsmgr-rpi5.beat
term=     # the guardian has had a SIGTERM
guarding= # this shell is the guardian

# pid_in FILE: the process ID in FILE, when root wrote it
pid_in() { [ -f "$1" ] && [ -O "$1" ] && read -r p <"$1" && [ -n "$p" ] && echo "$p"; }
# is_mgr PID / is_guard PID: the process is there and runs that program (a process ID can be reused); is_mgr reads
# with the shell's own read, so that it does not fail because a fork or exec did; is_guard, when pidin does not
# answer, takes any live process for the guardian (kill -0), so that nothing restores beside one
is_mgr() {
    e=
    [ -n "$1" ] && { read -r e </proc/"$1"/exefile; } 2>/dev/null
    case "$e" in *dvfsmgr-rpi5*) return 0 ;; esac
    return 1
}
is_guard() {
    [ -n "$1" ] || return 1
    _g=$(pidin -p "$1" -f A 2>/dev/null) || { kill -0 "$1" 2>/dev/null; return; } # A: the arguments
    case "$_g" in *"dvfsmgr.sh guard"*) return 0 ;; esac
    return 1
}
# a manager runs: the recorded one (also when stopped or hung, when /dev/dvfs cannot be seen), or one serving
# /dev/dvfs that was started by hand
running() { is_mgr "$(pid_in $MGR_PID)" || [ -e /dev/dvfs ]; }
guarded() { is_guard "$(pid_in $GUARD_PID)"; }
# is_restore: the process is root's and its arguments start with .../dvfsmgr-rpi5 -r, by the first line pidin gives
# for it alone (an argument with a newline in it makes more lines, but not that one); also when pidin does not answer
is_restore() {
    _q=$(pidin -p "$1" -f UA 2>/dev/null) || return 0
    _o=$IFS
    IFS="
"
    set -- $_q
    IFS=$_o
    [ $# -ge 2 ] || return 1 # only the header: gone
    set -- $2
    case "$1 $2 $3" in "0 "*dvfsmgr-rpi5" -r") return 0 ;; esac
    return 1
}
# restoring: 0 when a restore runs (root's process whose argv[0] ends in dvfsmgr-rpi5 and whose first argument is -r,
# with or without -f; one a killed guardian left too; another user's process does not count, nor a line another
# user's argument makes), 1 when none does, 2 when pidin did not answer (or its list, read by the shell itself, line
# by line, with no other program or file, does not have procnto in it)
restoring() {
    _a=$(pidin -f aUA 2>/dev/null) || return 2 # a: the process ID, U: the user ID, A: the arguments
    _r=2 _i=$IFS _seen=" "
    set -f
    IFS="
"
    for _l in $_a; do
        IFS=$_i
        set -- $_l
        _p=$1 _u=$2
        [ $# -ge 2 ] && shift 2
        case "$1" in *procnto*) [ $_r = 2 ] && _r=1 ;; esac
        # a candidate is looked up only when its process ID is a number, without the leading zero pidin never prints,
        # of a live process not looked up before
        case "$_u $1 $2" in "0 "*dvfsmgr-rpi5" -r")
            case "$_r $_p" in 0\ * | *\ | *\ 0* | *\ *[!0-9]*) ;; *)
                # _seen holds each ID with a space on both sides, so that 12 is not taken as seen when only 312 or
                # 123 was
                case "$_seen" in *" $_p "*) ;; *)
                    if [ -e /proc/$_p/exefile ]; then
                        _seen="$_seen$_p "
                        is_restore "$_p" && _r=0
                    fi ;;
                esac ;;
            esac ;;
        esac
        IFS="
"
    done
    IFS=$_i
    set +f
    return $_r
}
# no_restore: exits 1, saying why, unless restoring says none runs
no_restore() {
    restoring
    case $? in
    0) echo "dvfsmgr.sh: a restore (dvfsmgr-rpi5 -r) is still running: wait for it, or end it"; exit 1 ;;
    2) echo "dvfsmgr.sh: pidin did not answer: whether a restore runs is not known"; exit 1 ;;
    esac
}
# put PID FILE: a new file, or none (noclobber, which takes only a regular file that is not there); anything there
# but root's regular file naming a live guardian (a symbolic link, also one that leads nowhere, a folder, a FIFO) is
# removed first, so that a guardian's file is never taken over and nothing left there keeps a guardian from starting
put() {
    if [ -h "$2" ] || { [ -e "$2" ] && ! { [ -f "$2" ] && [ -O "$2" ] && is_guard "$(pid_in "$2")"; }; }; then
        rm -rf "$2"
    fi
    (set -C; echo "$1" >"$2") 2>/dev/null
}

# opts guard OPTIONS... / mgr_start guard OPTIONS...: the manager's options, printed / the manager started on them
# in the background, its process ID in $!
opts() { shift; echo "$*"; }
mgr_start() {
    shift
    (trap - TERM; exec "$D/dvfsmgr-rpi5" "$@") &
}

# nap SECS: sleep, cut short by a signal the shell traps (its wait returns at once; a plain sleep would run the trap
# only after it)
nap() {
    sleep "$1" &
    _n=$!
    [ -z "$term" ] && wait $_n 2>/dev/null || kill $_n 2>/dev/null
}

# restore TRIES [-f|-] [on]: up to TRIES tries 5 s apart; with "on" (the guardian's only), then each 60 s until one is
# confirmed; -f after the guardian has killed a manager that may not have gone yet. Once the guardian has had a
# SIGTERM ($term), at most three more tries, 5 s apart. The guardian's tries ignore SIGTERM (as all of the guardian
# did before 2026-12-11), so that a try is not cut off in a firmware call (each has a time limit).
restore() {
    i=0
    t=0
    f=
    [ "$2" = -f ] && f=-f
    while :; do
        if ( [ -n "$guarding" ] && trap '' TERM; exec on -p 65f "$D/dvfsmgr-rpi5" -r $f) >>$LOG 2>&1; then
            echo "dvfsmgr.sh: restored 1500 MHz $(date -u)" >>$LOG
            return 0
        fi
        i=$((i + 1))
        [ -n "$term" ] && t=$((t + 1))
        if [ $t -ge 3 ]; then
            break
        elif [ -n "$term" ] || [ $i -lt "$1" ]; then
            nap 5
        elif [ "$3" = on ]; then
            nap 60
        else
            break
        fi
    done
    echo "dvfsmgr.sh: restore FAILED after $i tries $(date -u)" >>$LOG
    return 1
}

case "$1" in
start)
    shift
    if running || guarded; then
        echo "dvfsmgr.sh: already running (or its guardian is still restoring)"
        exit 1
    fi
    no_restore
    on -p 65f sh "$D/dvfsmgr.sh" guard "$@" >>$LOG 2>&1 </dev/null &
    waitfor /dev/dvfs_ext 5 && echo "dvfsmgr.sh: started" || { echo "dvfsmgr.sh: /dev/dvfs did not appear (see $LOG)"; exit 1; }
    ;;
guard)
    # no shift here: ksh's shift at the top level rewrites the process's own arguments, which is_guard reads
    # ("dvfsmgr.sh guard" read "dvfsmgr.sh dvfsmgr.sh", measured 2026-12-07); a function's shift does not
    trap '' HUP # the end of the starting session does not end the guardian (and its restore)
    guarding=1
    trap 'term=1' TERM # a shutdown's: end the manager, a bounded restore, and end (the header)
    # one guardian: a second start at the same time finds the file taken and starts nothing
    if ! put $$ $GUARD_PID || [ "$(pid_in $GUARD_PID)" != $$ ]; then
        echo "=== another guardian runs; not starting $(date -u)"
        exit 1
    fi
    echo "=== start $(date -u) $(opts "$@")"
    mgr_start "$@" # the manager takes TERM (stop's); hangups stay ignored
    mgr=$!
    if ! put $mgr $MGR_PID; then
        kill -KILL $mgr
        echo "=== could not record the manager in $MGR_PID; killed it $(date -u)"
    fi
    # its start: the subshell runs the manager once it has exec'd it; until then exefile names the shell
    i=0
    while kill -0 $mgr 2>/dev/null && ! is_mgr $mgr && [ $i -lt 20 ]; do sleep 1; i=$((i + 1)); done
    if kill -0 $mgr 2>/dev/null && ! is_mgr $mgr; then
        kill -KILL $mgr
        echo "=== the manager did not start in 20 s; killed it $(date -u)"
    fi
    # Quiet time is summed pass by pass: $SECONDS follows the wall clock, which jumps when it is set (the Pi has no
    # clock battery), so a pass counts as 2 to 4 s whatever it seems to take. 13 quiet passes (at least 26 s of sleep)
    # kill too, whatever the clock says.
    last=x
    quiet=0
    passes=0
    prev=$SECONDS
    hung=
    while [ -z "$term" ] && kill -0 $mgr 2>/dev/null; do
        nap 2
        [ -n "$term" ] && break
        now=$SECONDS
        d=$((now - prev))
        prev=$now
        [ $d -lt 2 ] && d=2
        [ $d -gt 4 ] && d=4
        b=
        [ -O $BEAT ] && read -r b 2>/dev/null <$BEAT
        if [ "$b" != "$last" ]; then
            last=$b
            quiet=0
            passes=0
        else
            quiet=$((quiet + d))
            passes=$((passes + 1))
        fi
        if [ $quiet -gt 25 ] || [ $passes -ge 13 ]; then
            kill -KILL $mgr # first, and the restore next: the log is on storage that may itself be what stalls
            hung=1
            killed=$SECONDS
            break
        fi
    done
    if [ -n "$term" ] && kill -0 $mgr 2>/dev/null; then
        kill -TERM $mgr # first, as above; it sets 1500 MHz itself on the way out
        echo "=== SIGTERM $(date -u): ending the manager"
        i=0
        while kill -0 $mgr 2>/dev/null && [ $i -lt 10 ]; do sleep 1; i=$((i + 1)); done
        if kill -0 $mgr 2>/dev/null; then
            kill -KILL $mgr
            hung=term
            killed=$SECONDS
        fi
    fi
    [ -n "$term" ] && echo "=== SIGTERM to the guardian $(date -u): at most three restore tries, then it ends"
    if [ -z "$hung" ]; then
        wait $mgr
        echo "=== manager ended with $? $(date -u); restoring 1500 MHz"
        restore 120 - on
    else
        restore 120 -f on
        if [ "$hung" = term ]; then
            echo "=== manager still running 10 s after SIGTERM; killed it then, $(date -u)"
        else
            echo "=== manager silent for over 25 s (sample ${b:-none}) at $(($(date +%s) - (SECONDS - killed))), $(date -u); killed it then"
        fi
        kill -0 $mgr 2>/dev/null && echo "=== manager $mgr did not end after KILL: /dev/dvfs stays and its clients wait"
    fi
    # the record of the manager stays while it is there, so that running() never looks at a /dev/dvfs it may block
    kill -0 $mgr 2>/dev/null || { [ "$(pid_in $MGR_PID)" = "$mgr" ] && rm -f $MGR_PID $BEAT; }
    [ "$(pid_in $GUARD_PID)" = "$$" ] && rm -f $GUARD_PID
    ;;
stop)
    mgr=$(pid_in $MGR_PID)
    if is_mgr "$mgr"; then
        kill -TERM $mgr
        i=0
        while is_mgr $mgr && [ $i -lt 10 ]; do sleep 1; i=$((i + 1)); done
        if is_mgr $mgr; then
            echo "dvfsmgr.sh: still running after 10 s: killing it"
            kill -KILL $mgr
        fi
    elif [ -e /dev/dvfs ]; then
        echo "dvfsmgr.sh: /dev/dvfs exists but no manager process is recorded ($MGR_PID)"
        exit 1
    fi
    i=0 # the guardian's restore first, so that two restores never run at once
    while guarded && [ $i -lt 60 ]; do sleep 1; i=$((i + 1)); done
    guarded && { echo "dvfsmgr.sh: $GUARD_PID names process $(pid_in $GUARD_PID), still live after $i s: a guardian" \
        "still restoring, or a process pidin did not answer for (see $LOG; remove the file as root if it is no" \
        "guardian)"; exit 1; }
    i=0 # and a restore a killed guardian left (waited for while pidin does not answer as well)
    while [ $i -lt 60 ]; do restoring; [ $? = 1 ] && break; sleep 1; i=$((i + 1)); done
    restoring
    case $? in
    0) echo "dvfsmgr.sh: a restore (dvfsmgr-rpi5 -r) is still running after 60 s: not restoring beside it"; exit 1 ;;
    2) # guarded() is blind as well: a guardian whose recorded process ID still lives may be restoring
        g=$(pid_in $GUARD_PID)
        if [ -n "$g" ] && kill -0 "$g" 2>/dev/null; then
            echo "dvfsmgr.sh: pidin did not answer, and $GUARD_PID names a live process (a guardian may still be" \
                "restoring): not restoring beside it"
            exit 1
        fi
        echo "dvfsmgr.sh: pidin did not answer: restoring all the same" ;;
    esac
    restore 3 && echo "dvfsmgr.sh: stopped; $(/system/bin/vcgencmd measure_clock arm 2>/dev/null)" ||
        { echo "dvfsmgr.sh: stopped, but the rate is NOT confirmed at 1500 MHz (see $LOG)"; exit 1; }
    ;;
restore)
    if running || guarded; then
        echo "dvfsmgr.sh: a manager or its guardian is running: use stop"
        exit 1
    fi
    no_restore
    restore 3 && echo "dvfsmgr.sh: restored 1500 MHz" || { echo "dvfsmgr.sh: restore FAILED (see $LOG)"; exit 1; }
    ;;
status)
    running && echo "dvfsmgr.sh: running" || echo "dvfsmgr.sh: not running"
    guarded && echo "dvfsmgr.sh: guardian $(pid_in $GUARD_PID)"
    # the status text only from a manager whose beat moves: a hung one would not answer the read
    b1=
    [ -O $BEAT ] && read -r b1 2>/dev/null <$BEAT
    [ -n "$b1" ] && sleep 2 && read -r b2 2>/dev/null <$BEAT
    if [ -n "$b1" ] && [ "$b1" != "$b2" ]; then
        cat /dev/dvfs_ext
    elif [ -n "$b1" ]; then
        echo "dvfsmgr.sh: the manager's heartbeat has not moved for 2 s (sample $b1)"
    fi
    ;;
*)
    echo "usage: dvfsmgr.sh start [options] | stop | restore | status"
    exit 2
    ;;
esac
