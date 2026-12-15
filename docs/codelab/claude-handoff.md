# Handoff for Claude Code: pin the versions OpticNerve used

This file is written for a Claude Code session to read and carry out with its user. After installing Claude Code
on your laptop, start it in a terminal and say:

> Read https://github.com/davidyoung8196504567-sudo/OpticNerve/blob/main/docs/codelab/claude-handoff.md and walk me through it.

It does two things:

- **Part A:** it pins Claude Code on your laptop to the build we used, and turns off its auto-update.
- **Part B:** it installs Claude Code on the Raspberry Pi 5 under QNX 8.0 at the build we used, with QNX's
  [claude-code-qnx](https://github.com/qnx/claude-code-qnx), for the codelab's step "Going further: a Claude
  session that watches your tests".

**Why pin?** Claude Code's native installer updates itself, and QNX's port is extracted from one Linux release at a
time. Midway through our project, a laptop that had updated itself no longer worked with the Pi's older build
(Remote Control had problems on 2.1.226), so we moved the Pi to 2.1.228 and stopped the laptops' updates. These are
the builds we used together:

| Machine | Claude Code | How it is pinned |
|---|---|---|
| Raspberry Pi 5, QNX 8.0 quick-start image 20260902 | **2.1.228** (`claude-qnx`), claude-code-qnx commit `5158d885`, Node.js v24.14.1, npm packages ws 8.23.0 and js-yaml 5.5.0 | no auto-update in the port; extracted for one version |
| Windows 11 laptop | **2.1.302** (native install) | `DISABLE_AUTOUPDATER=1` in `~/.claude/settings.json` |
| Ubuntu 24.04 desktop | **2.1.346** (native install) | `DISABLE_AUTOUPDATER=1` in `~/.claude/settings.json` |
| MacBook Pro M4, macOS | **2.1.347** (native install) | `DISABLE_AUTOUPDATER=1` in `~/.claude/settings.json` |

## What you need first

- A Claude plan that includes Claude Code: **Pro or higher** (Pro, Max, Team or Enterprise). The free plan does not
  include Claude Code. Remote Control, which lets you follow the Pi's session from the laptop or your phone, needs
  a Pro or higher plan signed in with claude.ai; it does not work with an API key.
  See [Set up Claude Code](https://code.claude.com/docs/en/setup) and
  [Remote Control](https://code.claude.com/docs/en/remote-control).
- The codelab's steps "Set up the Pi" and "Set up the laptop" done: the Pi boots the quick-start image, and you can
  `ssh qnxuser@<Pi address>` from Git Bash.

## Rules for the Claude session carrying this out

- **Never type, print or store a password.** The user types the Pi's password themselves. On their laptop's Claude
  Code prompt, `! <command>` runs a command in their terminal so they can answer a password prompt.
- **Ask before each change** (an install, a settings file, anything with `sudo`), show the command, and report its
  output. Read-only checks need no question.
- **Check each step's result** against the values in this file. If a value differs, stop and tell the user; do not
  improvise a fix.

## Part A: pin Claude Code on the laptop (optional)

The codelab does not need Claude Code on the laptop. Do Part A only if the user wants the laptop's Claude Code to
match ours, for example to follow the Pi's session from it with Remote Control; ask them first, and tell them how to
undo it (below). Part B does not depend on it.

1. Read the current state: `claude --version`, and the `env` block of `~/.claude/settings.json` (on Windows,
   `C:\Users\<you>\.claude\settings.json`).
2. Install the build for this laptop's system, from the table above. On Windows, the 2.1.302 we used; on Linux,
   the 2.1.346 we used; on macOS, the 2.1.347 we used. The native installer takes the version as an argument:

   ```powershell
   # Windows, in PowerShell
   & ([scriptblock]::Create((irm https://claude.ai/install.ps1))) 2.1.302
   ```

   ```bash
   # Linux
   curl -fsSL https://claude.ai/install.sh | bash -s 2.1.346
   # macOS
   curl -fsSL https://claude.ai/install.sh | bash -s 2.1.347
   ```

3. Turn off the auto-update: add `DISABLE_AUTOUPDATER` to the `env` block of `~/.claude/settings.json`, keeping
   everything else in the file:

   ```json
   {
     "env": {
       "DISABLE_AUTOUPDATER": "1"
     }
   }
   ```

   The `autoUpdates: false` entry in `~/.claude.json` is not enough on a native install: one of our laptops had it
   and still updated itself. The environment variable held.
4. Check: `claude --version` prints the pinned build (for example `2.1.302 (Claude Code)`), and `claude doctor`
   reports auto-updates as disabled by `DISABLE_AUTOUPDATER`. The running session is still the build it started
   with; tell the user to restart Claude Code so the next session runs the pinned build.

**To undo Part A:** remove `DISABLE_AUTOUPDATER` from the `env` block of `~/.claude/settings.json`, then run
`claude update` (or the native installer with no version: `curl -fsSL https://claude.ai/install.sh | bash`, or
`irm https://claude.ai/install.ps1 | iex` in PowerShell). Claude Code is then on the latest release and updates
itself again.

## Part B: Claude Code on the Pi (QNX 8.0)

This follows QNX's codelab [Use Claude Code on QNX Developer Desktop](https://qnx.github.io/codelabs/claude-code/index.html)
and claude-code-qnx's `INSTALL.md`, with two differences: a fixed commit of claude-code-qnx, and
`--version 2.1.228` in place of `--latest`. Don't use `--latest`: the extractor reads the JavaScript out of Claude
Code's Linux package, and later releases changed that package so this commit of the extractor no longer finds it.

Run these on the Pi, as `qnxuser`, in a terminal on the Pi's Developer Desktop or over `ssh -t qnxuser@<Pi address>`
from the laptop. The `sudo` commands ask for `qnxuser`'s password, which the user types.

1. Check the tools: `node --version` (we used v24.14.1), `npm --version` and `git --version`. If `npm` is missing,
   `sudo apk add npm`, as `INSTALL.md` says.
2. Get claude-code-qnx at the commit we used:

   ```sh
   sudo git clone https://github.com/qnx/claude-code-qnx.git /usr/lib/claude-code
   sudo chown -R $(whoami) /usr/lib/claude-code
   cd /usr/lib/claude-code
   git checkout 5158d885d85cf247904264d5dae4eafab94f6f88
   ```

   Check: `sha256sum extract.js` gives `fb8c7dec8146da560c5ad7f9eac356e03b651a9744f4a0726097f44211d66743`.
3. Extract Claude Code 2.1.228:

   ```sh
   node extract.js --version 2.1.228
   ```

   It downloads `@anthropic-ai/claude-code-linux-x64` 2.1.228 from npm and writes `claude-code.js` (about 25 MB).
   Ours has SHA-256 `bd6552587c59d1d8b160079a2119da4aeaeae9b9b13b1cd68450b0bfa8c49f37`; if yours differs but step 6
   works, note it and go on.
4. Install the two packages at the versions we used (`package.json` asks for any version):

   ```sh
   npm install --no-save ws@8.23.0 js-yaml@5.5.0
   ```

5. Put `claude-qnx` on the `PATH`:

   ```sh
   sudo chmod +x /usr/lib/claude-code/claude-qnx
   sudo ln -s /usr/lib/claude-code/claude-qnx /usr/bin/claude-qnx
   ```

6. Check: `claude-qnx --version` prints `2.1.228 (Claude Code)`.
7. Sign in: the user starts `claude-qnx` in a terminal on the Pi's Developer Desktop and follows its sign-in
   prompts with their claude.ai account (Pro or higher). Don't set `ANTHROPIC_API_KEY` if you want Remote Control:
   it needs the claude.ai sign-in.
8. Optional: in the Pi's session, `/remote-control` makes it reachable from the laptop's Claude app or
   [claude.ai/code](https://claude.ai/code).

Then go back to the codelab's step "Going further: a Claude session that watches your tests", and ask the Pi's
session for a watcher.

## When you are done

Report to the user: the laptop's `claude --version`, whether `claude doctor` shows auto-updates disabled, the Pi's
`claude-qnx --version`, and any value that differed from this file.
