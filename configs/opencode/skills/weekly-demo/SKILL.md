---
name: weekly-demo
description: Start or resume the user's Upstat internship demo, review GitHub activity and undocumented work notes, and prepare an evidence-linked scene plan.
---

# Weekly internship demo

Use `weekly-demo` as the interface for a manual Upstat demo run. This initial
version saves an activity draft; it does not render the video yet. Since this
version cannot advance the checkpoint, rerunning covers the same interval and
creates another draft rather than losing uncovered activity.

## Run flow

1. Read the checkpoint with `weekly-demo status`.
2. If no checkpoint exists, show the proposed start of the current local week
   and ask the user to confirm or provide a different ISO 8601 start time.
3. Ask for work that GitHub does not show, such as exploration or deployment.
   Accept a short inline answer or a file path. Do not fill gaps by guessing.
4. Run `weekly-demo run`. Pass `--since` when the user changes the start time;
   pass `--notes` or `--notes-file` for supplied work details. The CLI checks
   the `gh` login and asks before continuing if it is not `arfs6`.
5. Read the generated `manifest.json`. Explain which events were found, which
   routine comments were excluded, which event sources were checked, and any
   coverage warnings. Do not describe the result as a complete activity history
   when coverage is marked partial.
6. Present a concise activity summary and proposed scene list in the
   conversation so it is visible inline. Keep every GitHub claim linked to its
   source. If the user changes the selection, save it with
   `weekly-demo resume <run-id> --include-id <event-id>` or
   `--exclude-id <event-id>`. Append new notes with `--notes` or `--notes-file`.
   The resume command reprints and updates the saved draft without fetching a
   new activity window.

## Guardrails

- The default project is `cuesoftinc/upstat`; this skill does not write to
  GitHub.
- Keep work details supplied by the user separate from GitHub evidence and
  label their source.
- Never imply that this initial CLI slice produced a video. It saves a draft
  under `~/videos/cuelabs-weekly-demo/runs/` and does not advance the checkpoint.
- GitHub's repository events source has a limited lookback and can be delayed.
  Report the coverage status and warnings from the manifest.
- VHS is not required for this initial workflow. If terminal-video capture is
  considered later, explain that it scripts terminal actions into a repeatable
  video before adding it as a dependency.
