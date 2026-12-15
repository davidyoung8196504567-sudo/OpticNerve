# On-target watcher

The watcher of the codelab's step "Going further: a Claude session that watches your tests" and of the demo video's
watched run. Claude Code running on the Pi 5 (QNX 8.0, `claude-qnx` 2.1.226 at the time) wrote it on 2026-11-18,
when we asked it for a watcher of our test runs; it ran on the Pi from then on. These files were copied from the
Pi's backup card on 2026-12-14; only comments, and the host name printed in an incident, were changed.

It tells the host's test runs about failures that never reach the screen. Read-only: it starts nothing, kills
nothing, never touches the screen, and runs as `qnxuser`.

## Install it on the target

```sh
# from the repository root on the laptop
scp host/demo/watcher/onwatch.sh host/demo/watcher/onwatch-ctl.sh host/demo/watcher/onrun.sh \
    qnxuser@$ON_HOST:/data/home/qnxuser/watch/        # make the folder first: ssh qnxuser@$ON_HOST mkdir -p watch cores
ssh qnxuser@$ON_HOST 'cd watch && chmod +x *.sh && ./onwatch-ctl.sh start && ./onrun.sh status'
```

The folder is fixed in the scripts (`/data/home/qnxuser/watch`, cores in `/data/home/qnxuser/cores`).
`host/demo/run_watched.sh` finds it there, or at `ON_WATCH_DIR`.

    ./onwatch-ctl.sh start | stop | restart
    ./onrun.sh start <name>     # alerts on   (a run starts)
    ./onrun.sh end   <name>     # alerts off, still logging (the run ended)
    ./onrun.sh status

## Files it writes

    watch-<date>.log   every observation
    incidents/NNNN.txt one ready-to-send alert body per incident
    spool              one line per incident; host/demo/run_watched.sh polls it
    run.state          IDLE | RUN <name>
    slog2.raw          raw slog2info -W -S output

## What it watches

1. The system log (`slog2info -W -S`), live: signals and aborts, `SLOG2_ERROR` and `SLOG2_CRITICAL`, and error lines
   from display, graphics and VNC sources. slog2's routine `-----ONLINE-----` markers are filtered out.
2. The processes in `WATCHED` (at the top of `onwatch.sh`), once a second, from `/proc`: vanishing, coming back, and
   pid changes. The apps our tests start and stop get a 3 s restart grace; the agent (`opticnerve`) and `vncserv`
   get none.
3. New or grown core files in `/data/home/qnxuser/cores`.
4. Free memory from `/proc/vm/stats`, and watched processes held near 100 % CPU for more than 10 s.

Alerts fire only while `run.state` names a run. Outside a run every finding still reaches the log. At most one
incident per 10 s; the rest are folded into the next one and counted.

Edit `WATCHED` for the processes your own tests use.

## Limits

- It runs as `qnxuser`. Root's processes, the agent among them, are seen alive or gone through `/proc`, but their CPU
  and memory are not, and a core dump of a root process goes to `/data/home/root/cores`, which it cannot read.
- Nothing on the per-second path forks, and every file is read to its end before it is closed; the comments in
  `onwatch.sh` say why.
- File-change notification (`tail -f`, `inotifywait`) isn't used: the spool is read by polling, on the target and by
  `run_watched.sh` on the host (every 10 s).
