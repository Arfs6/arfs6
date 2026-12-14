# arfs6 dotfiles

Personal configurations and small scripts for the tools I use: shell, Neovim,
tmux, oh-my-posh, opencode, and a few utilities.

The repository is designed to be installed once and then kept up to date
automatically. Managed home files are symlinks into this repository, so editing
`~/.sh_aliases` (for example) edits the repository file directly. A systemd timer
commits and pushes those changes without prompting.

## Quick start

Requirements: `git`, `bash`, `rsync`, and systemd user services. `opencode` is
optional but is used to generate commit messages.

```bash
git clone git@github.com:arfs6/arfs6.git ~/repos/arfs6
cd ~/repos/arfs6
./setup.sh
```

On an existing machine whose current home files should become the repository
content, import them first:

```bash
./setup.sh --adopt
```

`setup.sh` safely backs up anything it replaces under
`~/.local/state/arfs6/backups/<timestamp>/`.

Options:

```text
--adopt             Import existing home files into the repo before linking
--interval PERIOD   hourly, daily, weekly, or none (default: daily)
--no-timer          Skip installing the systemd timer
--dry-run           Show what would happen without changing anything
```

No `sudo` is required. Everything is installed in the user's home directory and
runs as a systemd user service.

## Automatic sync

`./setup.sh` installs `arfs6-sync.timer`. Depending on the chosen interval, it
runs `scripts/sync.sh`, which:

1. Commits all repository changes.
2. Asks `opencode` for a short commit message (with a fallback if unavailable).
3. Rebases on the upstream branch and pushes.
4. Pulls remote changes back into the working tree, which updates the symlinked
   home files.

Because this is a user service, it runs while you are logged in. To let it run
when you are logged out, enable lingering once:

```bash
loginctl enable-linger "$USER"
```

Check the timer and logs with:

```bash
systemctl --user list-timers arfs6-sync.timer
journalctl --user -u arfs6-sync.service
```

If systemd user services are not available, `setup.sh` prints an equivalent cron
line instead.

## Manual use

```bash
./sync.sh                 # commit, pull, and push now
./sync.sh --dry-run       # show pending changes
./sync.sh --no-ai         # use the fallback commit message
./sync.sh --message "..." # provide a commit message
./sync.sh --no-push       # commit locally only
```

`setup.sh` also installs `~/.local/bin/arfs6-sync`, so `arfs6-sync` works from
any directory.

## Weekly internship demo

The `weekly-demo` CLI starts a manual Upstat activity review and saves a draft
under `~/videos/cuelabs-weekly-demo/`. It uses the authenticated
GitHub CLI account, defaults to `cuesoftinc/upstat`, and accepts extra work notes
inline or from a file:

```bash
weekly-demo status
weekly-demo run
weekly-demo run --since 2026-12-01T08:30:00+01:00 --notes-file ~/notes/week.md
weekly-demo resume 20261209T153000Z-a1b2c3 --exclude-id 123456789
```

Install the CLI and its OpenCode skill with `./setup.sh --no-timer`. The initial
version collects recent repository events and prepares a draft; it does not yet
render a video or advance the checkpoint. GitHub limits the events feed's
lookback, so the draft reports when activity coverage may be incomplete. Piper
is already set up separately under `~/proj/tts` for the later narration step.

## Encrypted idea notes

The `ideas` command stores note files in a `gocryptfs` encrypted directory in
`~/repos/ideas` and mounts plaintext at `~/ideas`. The CLI is linked to
`~/.local/bin/ideas` by `setup.sh`. It does not create a GitHub repository or
configure a remote for you.

### Requirements

- `gocryptfs` for encrypted storage and FUSE mounting
- `ffmpeg` for converting phone/PC recordings to the transcription format
- A CPU build of `whisper.cpp` and its multilingual `ggml-small.bin` model
- `opencode` for transcript polishing (default; raw transcription is used if
  polishing fails or `--no-polish` is passed)
- `codex` for an optional alternative polisher selected with `--polisher codex`
- A working systemd user manager for automatic lease expiry; without one, the
  CLI warns you to run `ideas lock` manually

On Linuxbrew, install the two programs with:

```bash
brew install gocryptfs whisper.cpp
```

The Whisper formula does not include speech models. Download the multilingual
`small` model from the [upstream whisper.cpp model repository](https://huggingface.co/ggerganov/whisper.cpp/tree/main)
and save it at the configured model path below.

The default Whisper paths are
`~/.local/opt/whisper.cpp/build/bin/whisper-cli` and
`~/.local/share/whisper.cpp/ggml-small.bin`. Override them with
`IDEAS_WHISPER_BIN` and `IDEAS_WHISPER_MODEL`, or pass `--whisper-bin` and
`--model` to `ideas capture`.

### Initialize and use

```bash
ideas init
ideas unlock                 # prompts for the vault passphrase; 60-minute lease
ideas new "A first idea"
ideas list
ideas show a-first-idea
ideas lock
```

`ideas init` creates the encrypted `vault/` directory, a small plaintext
repository README, and a local Git repository. The passphrase is needed to
initialize the vault; losing it means the encrypted notes cannot be recovered.
The private GitHub repository `arfs6/ideas` exists. After initialization, add
it as the `origin` remote with
`git -C ~/repos/ideas remote add origin git@github.com:Arfs6/ideas.git`, then
set the initial upstream once with
`git -C ~/repos/ideas push -u origin main` (after the first commit).
After note-changing commands (`new`, `edit`, `deps add/remove`, `capture`) the
CLI saves the note first, then tries to commit and push the ciphertext vault
repo with a generic message (no idea titles/content). Disable this with
`--no-sync` or `IDEAS_AUTO_SYNC=0`. If git/push fails, the saved note is kept
and the CLI prints a warning.

While unlocked, files are plaintext under `~/ideas` and are readable by other
processes running as the same user. The CLI starts a systemd user timer to
unmount after the lease. `ideas unlock` keeps the vault mounted for viewing or
updating until the lease expires or you run `ideas lock`. A read command outside
an active lease mounts the vault read-only, prompts for the passphrase, then
unmounts when that command finishes. `ideas capture` reuses an active lease (no
second password prompt); if no lease is active it asks for the passphrase once
and keeps the vault open until the lease expires or you lock it.
This is a soft lock: open files or a busy FUSE mount can delay cleanup. Plaintext
may also remain in memory or swap. Do not treat the lease as protection from
malware or another process running as your account.

Notes are Markdown with title, status (`seed`, `developing`, `ready`, `parked`,
or `done`), tags, summary, and `depends_on` slugs in front matter. Use
`ideas deps add <slug> <dependency>` and `ideas deps show <slug>` to manage and
inspect relationships. `ideas search <text>` searches note content and metadata.
`ideas show`/`edit`/`deps` accept fuzzy slug abbreviations when unambiguous
(for example `audio-interface` can match `audint`); ambiguous matches error.

Capture an audio idea with:

```bash
ideas capture ~/Downloads/voice-memo.m4a
ideas capture recording.wav --title "Project thought" --tag product --keep-audio
ideas capture voice.m4a --yes                # apply preview without prompt
```

Capture transcribes locally and checks Whisper's detected language before
writing notes. Non-English or undetected language stops capture and keeps the
original audio. The transcript is polished into one or more idea actions
(create/update). Updates may append or overwrite existing notes; the CLI shows a
preview and asks for confirmation before applying (`--yes` skips the prompt).
When a lease is active, capture reuses it. If no lease is active, capture asks
for the passphrase once, mounts the vault, and keeps it open until lease expiry
or `ideas lock`.
On success it saves notes/transcript, deletes the original audio unless
`--keep-audio` was supplied, then tries to sync the vault repo. Deletion is a
normal filesystem unlink, not guaranteed secure erasure on SSDs or backed-up
filesystems. The transcript (and a compact index of existing note metadata for
update matching) is passed to the selected polisher before save; that step sends
that text to the selected model provider. Use `--polisher codex` (or
`IDEAS_POLISHER_BACKEND=codex`) to polish with Codex instead, or `--no-polish`
to avoid that transfer entirely. OpenCode remains the default unless you set
`IDEAS_POLISHER_BACKEND`.

Codex runs non-interactively in a read-only sandbox and does not persist a
session, but it can still use your local Codex configuration. Treat that as a
broader trust boundary than the dedicated OpenCode `idea-polisher` agent. By
default capture passes `--model google/gemini-3.5-flash-lite` to OpenCode instead
of inheriting the general default model, because capture only needs a small
structured-JSON formatting task and the free default model can hit account usage
limits. Select another model with `--polisher-model`/`IDEAS_POLISHER_MODEL`
(set the environment variable to an empty value to inherit the OpenCode
default), or a different agent with `--agent`/`IDEAS_POLISHER_AGENT`. When the
provider returns an error (for example a rate or usage limit), capture prints
the provider's message and retry hint and falls back to the raw transcript; it
does not dump the full provider JSON. The Codex model can be selected with
`IDEAS_CODEX_MODEL`; binaries can be overridden with
`IDEAS_OPENCODE`/`IDEAS_CODEX`; and polish timeout with `IDEAS_POLISH_TIMEOUT`
(seconds).

Useful commands:

```text
ideas status                  Show mount and lease state
ideas list                    List notes (concise)
ideas list --long --tag x     Include tags / filter by tag
ideas show <slug-or-abbrev>   Show one note (fuzzy slug match)
ideas edit <slug-or-abbrev>   Open a note in $IDEAS_EDITOR, $VISUAL, or $EDITOR
ideas deps add <slug> <slug>  Add a dependency (cycles are rejected)
ideas capture <audio>         Transcribe, preview, and apply idea actions
ideas capture <audio> --yes   Apply capture plan without prompt
ideas capture <audio> --polisher codex  Polish with Codex (OpenCode is default)
```

Bash completion is installed by `setup.sh`/dotfiles manifest as
`~/.local/share/bash-completion/completions/ideas` (it completes commands and
known slugs when the vault is readable).

The vault and lease locations can be changed with `IDEAS_REPO`, `IDEAS_MOUNT`,
and `IDEAS_STATE_DIR`. The lease defaults to 60 minutes and can be changed with
`IDEAS_LEASE_MINUTES` or the global `--lease-minutes` option; leases are capped
at seven days.

## Managed files

The mapping lives in [`dotfiles.manifest`](./dotfiles.manifest):

```text
configs/shells/.bashrc             -> ~/.bashrc
configs/shells/.zshrc              -> ~/.zshrc
configs/shells/.sh_aliases         -> ~/.sh_aliases
configs/shells/.sh_env             -> ~/.sh_env
configs/tmux/.tmux.conf            -> ~/.tmux.conf
configs/ohmyposh/arfs6.omp.json    -> ~/.poshthemes/arfs6.omp.json
configs/neovim/nvim                -> ~/.config/nvim
configs/opencode/opencode.jsonc    -> ~/.config/opencode/opencode.jsonc
configs/opencode/cli.json          -> ~/.config/opencode/cli.json
configs/opencode/AGENTS.md         -> ~/.config/opencode/AGENTS.md
configs/opencode/LEARNING.md       -> ~/.config/opencode/LEARNING.md
configs/opencode/README.md         -> ~/.config/opencode/README.md
configs/opencode/agents            -> ~/.config/opencode/agents
configs/opencode/commands          -> ~/.config/opencode/commands
configs/opencode/skills            -> ~/.config/opencode/skills
configs/opencode/AGENTS.md         -> ~/.codex/AGENTS.md
configs/opencode/skills/*          -> ~/.agents/skills/*
configs/codex/config.toml          -> ~/.codex/config.toml
scripts/bash/clip.sh               -> ~/.local/bin/clip
scripts/bash/paste.sh              -> ~/.local/bin/paste
scripts/python/match.py            -> ~/.local/bin/match
scripts/python/battery_health.pyw  -> ~/.local/bin/battery_health.pyw
scripts/python/ideas.py            -> ~/.local/bin/ideas
```

To add another file or directory, put it in this repository, add a line to
`dotfiles.manifest`, and run `./setup.sh` again. Existing links are left alone.

## Repository layout

```text
.
├── configs/          Tool configurations
│   ├── neovim/       Neovim configuration
│   ├── ohmyposh/     Prompt theme
│   ├── opencode/     opencode agents, commands, skills, and terminal settings
│   ├── shells/       bash, zsh, aliases, and environment
│   └── tmux/         tmux configuration
├── scripts/          Utility scripts and the sync implementation
├── dotfiles.manifest Repo path to home path mapping
├── setup.sh          Install links, command, and timer
└── sync.sh           Commit, pull, and push changes
```

## Removing the automatic sync

```bash
systemctl --user disable --now arfs6-sync.timer
```

Then remove the symlinks you no longer want and restore files from the backup
directory if needed.

## Links

- Website: <https://arfs6.me> or <https://arfs6.github.io>
- Email: arfs6.mail@gmail.com
- Mastodon: [arfs6@hachyderm.io](https://hachyderm.io/@arfs6)
- X: <https://twitter.com/arf_s6>

# Weekly internship demo

The OpenCode `weekly-demo` skill builds a narrated Upstat weekly demo from
GitHub activity and notes for work that GitHub does not capture. Install the
dotfiles links in `dotfiles.manifest`, then run `weekly-demo status` and
`weekly-demo run`. The skill presents the collected activity inline, prepares
an editable storyboard, and renders an MP4 under
`~/videos/cuelabs-weekly-demo/runs/` using Piper from `~/proj/tts` and FFmpeg.

The generated storyboard JSON uses `{"scenes":[{"title":"...",
"narration":"...","bullets":["..."]}]}`. Edit it to refine scene order,
narration, and slide text before rendering. Captions are burned into the video.
Activity collection checks repository events, the authenticated user's
activity feed (including private events when `gh` is authenticated as that
user), issues and PRs they authored, and their repository issue comments. It
filters duplicate records and routine status comments. Coverage is reported as
partial while review details, review comments, complete commit lists, and
GitHub feed caps may leave gaps.
The default male voice is Piper's Bryce medium model at
`~/proj/tts/models/piper/en_US-bryce-medium.onnx`. Select another installed model
with `weekly-demo render <run-id> --voice en_US-name-medium`, or set
`WEEKLY_DEMO_PIPER_VOICE`. Once the user approves the
video, run `weekly-demo complete <run-id>` to save the activity cutoff for the
next demo. Rendering alone does not advance the checkpoint.
