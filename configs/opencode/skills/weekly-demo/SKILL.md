---
name: weekly-demo
description: Start or resume the user's Upstat internship demo, review GitHub activity and undocumented work notes, and prepare an evidence-linked scene plan.
---

# Weekly internship demo

Use `weekly-demo` as the interface for a manual Upstat demo run. It collects an
activity draft, prepares an editable storyboard, and renders a narrated MP4
with Piper and FFmpeg. The checkpoint advances only after the user reviews and
approves the finished video.

## Run flow

1. Read the checkpoint with `weekly-demo status`.
2. If no checkpoint exists, show the proposed start of the current local week
   and ask the user to confirm or provide a different ISO 8601 start time.
3. Ask for work that GitHub does not show, such as exploration or deployment.
   Accept a short inline answer or a file path. Do not fill gaps by guessing.
4. Run `weekly-demo run`. Pass `--since` when the user changes the start time;
   pass `--notes` or `--notes-file` for supplied work details. The CLI checks
   the `gh` login and asks before continuing if it is not `arfs6`.
5. Read the generated `manifest.json`. Explain which activities were found,
   which routine comments were excluded, which sources were checked, and any
   coverage warnings. Do not describe the result as a complete activity history
   when coverage is marked partial.
6. Present a concise activity summary and proposed scene list in the
   conversation so it is visible inline. Keep every GitHub claim linked to its
   source. If the user changes the selection, save it with
   `weekly-demo resume <run-id> --include-id <event-id>` or
   `--exclude-id <event-id>`. Append new notes with `--notes` or `--notes-file`.
   The resume command reprints and updates the saved draft without fetching a
   new activity window.
7. Ask the CLI to create a starter storyboard with
   `weekly-demo render <run-id>`. Read `storyboard.json`, then rewrite its scenes
   into a concise, accurate script. Every scene has `title`, `narration`, and
   `bullets`; keep GitHub source links visible in bullets where relevant. Use
   generated slides as the default visual. Include only work the user did in the
   covered interval: merged changes, open PR work, authored issues/comments,
   reviews, commits, and explicitly supplied work notes. Exclude video-making
   details, source-coverage caveats, generic process narration, and unsupported
   guesses from the narrated video. Keep GitHub status factual and current.
   End with a brief recap of the week's demonstrated work; do not add open-ended
   uncertainty, speculative next steps, or commentary about the video itself.
   Keep the estimated video below five minutes; if it is likely to exceed five
   minutes, tell the user and trim the scene plan before rendering.
8. Show the final scene outline and narration plan inline before rendering.
   Render by running `weekly-demo render <run-id>` again. It uses the Bryce
   medium male Piper voice from `~/proj/tts` by default, generates slides, burns
   visible captions into the video, and reports actual duration. If it exceeds five minutes,
   alert the user and offer to shorten and rerender.
9. Provide the MP4 path under `~/videos/cuelabs-weekly-demo/` for playback.
   Wait for the user's review. Apply requested narration or scene edits in
   `storyboard.json` and rerender. Run
   `weekly-demo complete <run-id>` only after the user approves the final video.

## Guardrails

- The default project is `cuesoftinc/upstat`; this skill does not write to
  GitHub.
- Keep work details supplied by the user separate from GitHub evidence and
  label their source.
- The `weekly-demo complete` command advances the checkpoint only after the
  user approves the final video. A rendered draft alone does not advance it.
- Piper lives under `~/proj/tts`. The default narration voice is
  `en_US-bryce-medium`; `--voice` or
  `WEEKLY_DEMO_PIPER_VOICE` can override it. Do not describe generated slides as
  screenshots or recordings of the live application.
- The collector checks repository events, the authenticated user's activity
  feed (including private events when `gh` is authenticated as that user),
  issues/PRs authored in the interval, and repository issue
  comments authored in the interval. Reviews, review comments, and commits still
  need dedicated collection. The public feeds can be capped and delayed; report
  the coverage status and warnings from the manifest.
- VHS is not required for this initial workflow. If terminal-video capture is
  considered later, explain that it scripts terminal actions into a repeatable
  video before adding it as a dependency.
