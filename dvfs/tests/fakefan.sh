#!/bin/sh
# A fan and a temperature for a target without them (the QEMU guest, with the manager built by make fake): the power
# panel's FAN and TEMPERATURE tiles and graph lines then move with the clock, as on the Pi. Never on the Pi: it refuses
# when a /dev/fan is there that is not its own link. As root (the link is made in the process manager's path space).
#
#   fakefan.sh [FAKEFW_DIR]       start, in the foreground (default /data/opticnerve/dvfs/fakefw); end it with a signal
#
# Once a second it reads the fake firmware's clock (FAKEFW_DIR/rate, Hz; 1500 MHz while there is none) and moves
# the fan (/dev/shmem/fan, 0 to 255, as fan-rpi5's /dev/fan) and the temperature (FAKEFW_DIR/temp, m°C, which the fake
# firmware answers with) a step towards that clock's values: 1500 MHz 64 and 45 C, up to 2400 MHz 204 and 62 C, in
# a straight line between. The fan moves up to 16 a second and the temperature 0.5 C, so the graph ramps like a fan
# spinning up. Both are simulated: they show the panel working, not how a Pi behaves.
D=${1:-/data/opticnerve/dvfs/fakefw}
FAN=/dev/shmem/fan
[ -x "$D/vcmailbox" ] || { echo "fakefan.sh: no fake firmware at $D/vcmailbox"; exit 1; }
if [ -e /dev/fan ]; then
    ls -l /dev/fan 2>/dev/null | grep -q -e "-> *$FAN" || { echo "fakefan.sh: /dev/fan is there and not ours: not on a target with a fan"; exit 1; }
fi
PID=/dev/shmem/fakefan.pid   # one copy only: the first to end would remove the link and files under the other
if [ -f $PID ] && kill -0 "$(cat $PID)" 2>/dev/null; then echo "fakefan.sh: already running (pid $(cat $PID))"; exit 1; fi
echo $$ > $PID
f=64 t=45000
printf '%3d\n' $f 1<> $FAN   # always 4 bytes, not truncated first: a reader never finds it empty
[ -e /dev/fan ] || ln -sP $FAN /dev/fan || { echo "fakefan.sh: could not link /dev/fan"; rm -f $PID; exit 1; }
trap 'rm -f /dev/fan $FAN "$D/temp" "$D/temp.new" $PID; exit 0' TERM INT HUP
step() {   # step VALUE TARGET MAX: VALUE moved towards TARGET by at most MAX
    if [ $1 -lt $2 ]; then n=$(($1 + $3)); [ $n -gt $2 ] && n=$2
    elif [ $1 -gt $2 ]; then n=$(($1 - $3)); [ $n -lt $2 ] && n=$2
    else n=$1; fi
    echo $n
}
while :; do
    hz=$(cat "$D/rate" 2>/dev/null); mhz=$(( ${hz:-1500000000} / 1000000 ))
    [ $mhz -lt 1500 ] && mhz=1500; [ $mhz -gt 2400 ] && mhz=2400
    f=$(step $f $((64 + (mhz - 1500) * 140 / 900)) 16)
    t=$(step $t $((45000 + (mhz - 1500) * 17000 / 900)) 500)
    printf '%3d\n' $f 1<> $FAN
    echo $t > "$D/temp.new" && mv -f "$D/temp.new" "$D/temp"
    sleep 1
done
