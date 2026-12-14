#!/usr/bin/python3

"""Collect and save a checkpoint-aware, evidence-linked Upstat activity draft."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_REPO = "cuesoftinc/upstat"
DEFAULT_OUTPUT = Path.home() / "videos" / "cuelabs-weekly-demo"
DEFAULT_PIPER_VOICE = "en_US-bryce-medium"
API_LOOKBACK = timedelta(days=30)
API_EVENT_CAP = 300
BOILERPLATE_COMMENTS = {
    "in progress",
    "work in progress",
    "working on it",
    "started working on this",
    "i am working on this",
    "i'm working on this",
    "taking this",
    "i'll take this",
    "on it",
}
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
VOICE_RE = re.compile(r"^[a-z]{2}_[A-Z]{2}-[a-z0-9_]+-(?:x_low|low|medium|high)$")


class WeeklyDemoError(Exception):
    """An expected CLI or GitHub data error."""


def now_local() -> datetime:
    return datetime.now().astimezone().replace(microsecond=0)


def isoformat(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def parse_datetime(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise WeeklyDemoError(
            f"invalid timestamp {value!r}; use ISO 8601, for example "
            "2026-12-01T08:30:00+01:00"
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def week_start(value: datetime) -> datetime:
    local = value.astimezone()
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=midnight.weekday())


def run_gh(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["gh", *args],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise WeeklyDemoError("GitHub CLI (`gh`) was not found on PATH") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit status {result.returncode}"
        raise WeeklyDemoError(f"gh {' '.join(args[:2])} failed: {detail}")
    return result


def authenticated_user() -> str:
    result = run_gh(["api", "user"])
    try:
        data = json.loads(result.stdout)
        login = data["login"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise WeeklyDemoError("GitHub API did not return an authenticated username") from exc
    if not isinstance(login, str) or not login:
        raise WeeklyDemoError("GitHub API returned an empty authenticated username")
    return login


def load_state(output_dir: Path) -> dict[str, Any] | None:
    state_path = output_dir / "state.json"
    if not state_path.exists():
        return None
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WeeklyDemoError(f"could not read checkpoint {state_path}: {exc}") from exc
    if not isinstance(state, dict):
        raise WeeklyDemoError(f"checkpoint must contain a JSON object: {state_path}")
    return state


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
    except OSError as exc:
        raise WeeklyDemoError(f"could not prepare output directory {path.parent}: {exc}") from exc
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_name = handle.name
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        os.chmod(path, 0o600)
    except OSError as exc:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        raise WeeklyDemoError(f"could not write {path}: {exc}") from exc


def collect_api_items(endpoint: str) -> list[dict[str, Any]]:
    result = run_gh(["api", "--paginate", "--jq", ".[]", endpoint])
    items: list[dict[str, Any]] = []
    for line_number, line in enumerate(result.stdout.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise WeeklyDemoError(f"could not parse GitHub API JSON on output line {line_number}") from exc
        if isinstance(value, dict):
            items.append(value)
    return items


def collect_repository_events(repo: str) -> tuple[list[dict[str, Any]], int]:
    events = collect_api_items(f"repos/{repo}/events?per_page=100")
    return events, len(events)


def collect_user_events(actor: str) -> tuple[list[dict[str, Any]], int]:
    events = collect_api_items(f"users/{actor}/events?per_page=100")
    return events, len(events)


def event_url(repo: str, payload: dict[str, Any], event_type: str) -> str:
    for key in ("comment", "issue", "pull_request", "release"):
        value = payload.get(key)
        if isinstance(value, dict) and isinstance(value.get("html_url"), str):
            return value["html_url"]
    if event_type == "PushEvent" and isinstance(payload.get("head"), str):
        return f"https://github.com/{repo}/commit/{payload['head']}"
    return f"https://github.com/{repo}"


def event_summary(event: dict[str, Any], repo: str) -> dict[str, Any] | None:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    event_type = str(event.get("type") or "UnknownEvent")
    issue = payload.get("issue") if isinstance(payload.get("issue"), dict) else {}
    pull_request = payload.get("pull_request") if isinstance(payload.get("pull_request"), dict) else {}
    comment = payload.get("comment") if isinstance(payload.get("comment"), dict) else {}
    release = payload.get("release") if isinstance(payload.get("release"), dict) else {}
    target = pull_request or issue
    number = target.get("number")
    title = target.get("title") or release.get("name") or release.get("tag_name")
    action = payload.get("action")
    category = event_type.removesuffix("Event").replace("PullRequest", "Pull Request ")

    if title:
        description = str(title)
    elif event_type == "PushEvent":
        commits = payload.get("commits")
        messages = []
        for item in commits or []:
            if not isinstance(item, dict):
                continue
            lines = str(item.get("message", "")).splitlines()
            if lines and lines[0].strip():
                messages.append(lines[0].strip())
        description = "; ".join(messages[:3]) or f"push ({payload.get('size', 0)} commits)"
    elif comment.get("body"):
        description = str(comment["body"]).strip().splitlines()[0][:240]
    elif action:
        description = str(action)
    else:
        description = event_type.removesuffix("Event") or "activity"

    if action and title:
        description = f"{action}: {description}"
    if number is not None:
        description = f"#{number} {description}"

    body = str(comment.get("body") or "")
    filtered_reason = "routine status comment" if is_boilerplate(body) else None
    actor = event.get("actor") if isinstance(event.get("actor"), dict) else {}
    created_at = event.get("created_at")
    if not isinstance(created_at, str):
        return None

    return {
        "id": str(event.get("id") or ""),
        "type": event_type,
        "category": category,
        "actor": str(actor.get("login") or ""),
        "created_at": created_at,
        "description": description,
        "body": body or None,
        "url": event_url(repo, payload, event_type),
        "include_by_default": filtered_reason is None,
        "excluded_reason": filtered_reason,
    }


def is_boilerplate(body: str) -> bool:
    normalized = " ".join(body.lower().split()).strip(" .!\t\n")
    if normalized in BOILERPLATE_COMMENTS:
        return True
    return bool(re.match(r"^(?:in progress|work in progress|working on it)\s*[:.!-]", normalized))


def collect_issue_comments(repo: str, since: datetime) -> list[dict[str, Any]]:
    since_utc = since.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return collect_api_items(
        f"repos/{repo}/issues/comments?since={since_utc}&sort=created&direction=asc&per_page=100"
    )


def collect_recent_issues(repo: str, since: datetime) -> list[dict[str, Any]]:
    since_utc = since.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return collect_api_items(f"repos/{repo}/issues?state=all&since={since_utc}&per_page=100")


def issue_number_from_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    match = re.search(r"/(?:issues|pull)/(\d+)(?:$|[#?])", value)
    return match.group(1) if match else None


def comment_summary(comment: dict[str, Any], repo: str) -> dict[str, Any] | None:
    user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
    created_at = comment.get("created_at")
    if not isinstance(created_at, str):
        return None
    body = str(comment.get("body") or "")
    first_line = next((line.strip() for line in body.splitlines() if line.strip()), "commented")
    issue_url = str(comment.get("issue_url") or "")
    number = issue_number_from_url(issue_url)
    description = f"#{number} comment: {first_line[:220]}" if number else f"Comment: {first_line[:220]}"
    filtered = is_boilerplate(body)
    return {
        "id": f"issue-comment-{comment.get('id', '')}",
        "type": "IssueCommentEvent",
        "category": "Issue Comment",
        "actor": str(user.get("login") or ""),
        "created_at": created_at,
        "description": description,
        "body": body or None,
        "url": str(comment.get("html_url") or issue_url or f"https://github.com/{repo}"),
        "include_by_default": not filtered,
        "excluded_reason": "routine status comment" if filtered else None,
        "source": "repository_issue_comments",
    }


def authored_issue_summary(issue: dict[str, Any], repo: str) -> dict[str, Any] | None:
    created_at = issue.get("created_at")
    if not isinstance(created_at, str):
        return None
    pull_request = isinstance(issue.get("pull_request"), dict)
    issue_type = "PullRequestEvent" if pull_request else "IssuesEvent"
    title = str(issue.get("title") or "Untitled")
    number = issue.get("number")
    url = str(issue.get("html_url") or f"https://github.com/{repo}")
    return {
        "id": f"authored-resource-{number}",
        "type": issue_type,
        "category": "Pull Request" if pull_request else "Issue",
        "actor": str((issue.get("user") or {}).get("login") or "") if isinstance(issue.get("user"), dict) else "",
        "created_at": created_at,
        "description": f"#{number} opened: {title}",
        "body": str(issue.get("body") or "") or None,
        "url": url,
        "include_by_default": True,
        "excluded_reason": None,
        "source": "repository_issues",
    }


def load_notes(args: argparse.Namespace, *, prompt: bool = True) -> tuple[str, list[str]]:
    notes: list[str] = []
    sources: list[str] = []
    if args.notes is not None:
        notes.append(args.notes)
        sources.append("inline argument")
    if args.notes_file is not None:
        notes_path = args.notes_file.expanduser()
        try:
            notes.append(notes_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise WeeklyDemoError(f"could not read notes file {notes_path}: {exc}") from exc
        sources.append(f"file: {notes_path}")
    if not notes and prompt and sys.stdin.isatty():
        print("Add work that GitHub does not show (for example, exploration or deployment).")
        print("Enter text; finish with a single '.' line, or press Enter on an empty first line to skip.")
        first = input("> ")
        if first:
            notes.append(first)
            sources.append("interactive prompt")
            while True:
                line = input("  ")
                if line == ".":
                    break
                notes.append(line)
    return "\n".join(item.strip() for item in notes if item.strip()), sources


def estimate_duration_seconds(events: list[dict[str, Any]], notes: str) -> int:
    narration_words = len(notes.split()) + sum(
        len(str(event["description"]).split())
        for event in events
        if event["include_by_default"]
    )
    estimated_speech = round(narration_words / 145 * 60)
    visual_time = min(90, max(18, len(events) * 5))
    return estimated_speech + visual_time


def print_summary(
    *,
    run_id: str,
    repo: str,
    actor: str,
    since: datetime,
    through: datetime,
    events: list[dict[str, Any]],
    completeness: str,
    warnings: list[str],
    notes: str,
    duration: int,
    manifest_path: Path,
) -> None:
    included = [event for event in events if event["include_by_default"]]
    excluded = [event for event in events if not event["include_by_default"]]
    print(f"\nWeekly demo draft {run_id}")
    print(f"Project: {repo} | GitHub user: {actor}")
    print(f"Activity window: {isoformat(since)} → {isoformat(through)}")
    print(f"Coverage: {completeness} ({len(events)} matching activities across checked sources)")
    for warning in warnings:
        print(f"Warning: {warning}")
    print("\nActivity proposed for the video:")
    if included:
        for event in included:
            local_date = parse_datetime(event["created_at"]).astimezone().strftime("%b %d %H:%M")
            print(f"- [{local_date}] {event['description']} ({event['type']}, id={event['id']})")
            print(f"  {event['url']}")
    else:
        print("- No non-routine activity was found in the covered interval.")
    if excluded:
        print(f"\nItems excluded by default: {len(excluded)} (retained in the run manifest)")
        for event in excluded:
            print(f"- {event['description']} (id={event['id']}; {event['excluded_reason']})")
    if notes:
        print("\nAdditional work notes:")
        print(notes)
    else:
        print("\nAdditional work notes: none supplied")
    minutes, seconds = divmod(duration, 60)
    print(f"\nEstimated draft length: {minutes}:{seconds:02d}")
    if duration > 300:
        print("Warning: estimated length exceeds the five-minute target; shorten the scene plan.")
    print("\nProposed video plan:")
    print(f"1. Weekly overview of {len(included)} selected activities.")
    for index, event in enumerate(included[:8], start=2):
        print(f"{index}. Explain {event['description']} with its source link.")
    if len(included) > 8:
        print(f"{len(included) - 8} more selected activities are listed in the run manifest.")
    if notes:
        print(f"{len(notes.splitlines())} line(s) of user notes are available for a separate scene.")
    print(f"\nSaved draft: {manifest_path}")
    print("This draft is ready for scene review; rendering does not advance the checkpoint until you approve the finished video.")


def command_status(args: argparse.Namespace) -> int:
    output_dir = args.output_dir.expanduser()
    state = load_state(output_dir)
    if state is None:
        print(f"No completed video checkpoint at {output_dir / 'state.json'}")
        print(f"First-run default starts at local Monday 00:00: {isoformat(week_start(now_local()))}")
        return 0
    covered = state.get("covered_through")
    completed = state.get("last_completed_at")
    print(f"Output directory: {output_dir}")
    print(f"Covered through: {covered or 'not set'}")
    print(f"Last completed video: {completed or 'not set'}")
    return 0


def command_resume(args: argparse.Namespace) -> int:
    validate_run_id(args.run_id)
    output_dir = args.output_dir.expanduser()
    manifest_path = output_dir / "runs" / args.run_id / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise WeeklyDemoError(f"run manifest not found: {manifest_path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise WeeklyDemoError(f"could not read run manifest {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("run_id") != args.run_id:
        raise WeeklyDemoError(f"invalid run manifest: {manifest_path}")
    activities = manifest.get("activities")
    if not isinstance(activities, list):
        raise WeeklyDemoError(f"run manifest has no activity list: {manifest_path}")

    include_ids = set(args.include_id)
    exclude_ids = set(args.exclude_id)
    if include_ids & exclude_ids:
        raise WeeklyDemoError("the same event ID cannot be both included and excluded")
    known_ids = {str(item.get("id")) for item in activities if isinstance(item, dict)}
    unknown = (include_ids | exclude_ids) - known_ids
    if unknown:
        raise WeeklyDemoError(f"unknown event ID(s): {', '.join(sorted(unknown))}")
    for item in activities:
        if not isinstance(item, dict):
            continue
        event_id = str(item.get("id") or "")
        if event_id in include_ids:
            item["include_by_default"] = True
            item["excluded_reason"] = None
        elif event_id in exclude_ids:
            item["include_by_default"] = False
            item["excluded_reason"] = "excluded by user"

    notes, note_sources = load_notes(args, prompt=False)
    note_data = manifest.get("notes")
    if not isinstance(note_data, dict):
        note_data = {"text": "", "sources": []}
    if notes:
        existing = str(note_data.get("text") or "").strip()
        note_data["text"] = "\n\n".join(value for value in (existing, notes) if value)
        existing_sources = note_data.get("sources")
        if not isinstance(existing_sources, list):
            existing_sources = []
        note_data["sources"] = existing_sources + note_sources
    manifest["notes"] = note_data
    manifest["estimated_duration_seconds"] = estimate_duration_seconds(
        activities, str(note_data.get("text") or "")
    )
    manifest["updated_at"] = isoformat(now_local())
    write_json_atomic(manifest_path, manifest)

    try:
        since = parse_datetime(str(manifest["covered_from"]))
        through = parse_datetime(str(manifest["covered_through"]))
        repo = str(manifest["repository"])
        actor = str(manifest["github_user"])
        coverage = manifest["coverage"]
    except (KeyError, TypeError) as exc:
        raise WeeklyDemoError(f"run manifest is missing required fields: {manifest_path}") from exc
    warnings = list(coverage.get("warnings") or []) if isinstance(coverage, dict) else []
    completeness = str(coverage.get("status") or "partial") if isinstance(coverage, dict) else "partial"
    print_summary(
        run_id=args.run_id,
        repo=repo,
        actor=actor,
        since=since,
        through=through,
        events=activities,
        completeness=completeness,
        warnings=warnings,
        notes=str(note_data.get("text") or ""),
        duration=manifest["estimated_duration_seconds"],
        manifest_path=manifest_path,
    )
    return 0


def validate_run_id(run_id: str) -> None:
    if not re.fullmatch(r"(?:\d{8}T\d{6}Z|week-\d+-\d{8}T\d{6}Z)-[a-f0-9]{6}", run_id):
        raise WeeklyDemoError("run ID must look like week-6-20261209T153000Z-a1b2c3")


def run_media_command(command: list[str], *, label: str) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise WeeklyDemoError(f"{label} executable was not found: {command[0]}") from exc
    if result.returncode:
        detail = result.stderr.strip()[-1800:] or result.stdout.strip()[-1800:]
        raise WeeklyDemoError(f"{label} failed: {detail}")
    return result


def svg_escape(value: str) -> str:
    return html.escape(value, quote=True)


def scene_svg(title: str, bullets: list[str]) -> str:
    rows: list[str] = []
    y = 290
    for bullet in bullets[:5]:
        lines = textwrap.wrap(bullet, width=58) or [""]
        for line in lines[:2]:
            rows.append(f'<text x="150" y="{y}" class="body">{svg_escape(line)}</text>')
            y += 58
        y += 22
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">
<defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#101a33"/><stop offset="1" stop-color="#174d61"/></linearGradient></defs>
<rect width="1280" height="720" fill="url(#bg)"/><rect x="86" y="76" width="1108" height="500" rx="28" fill="#111827" fill-opacity=".82" stroke="#58d5c9" stroke-width="2"/>
<text x="150" y="164" class="eyebrow">UPSTAT · WEEKLY INTERNSHIP DEMO</text>
<text x="150" y="235" class="title">{svg_escape(title[:90])}</text>
{''.join(rows)}
<style>.eyebrow{{font:600 20px sans-serif;fill:#72e2d3;letter-spacing:3px}}.title{{font:700 42px sans-serif;fill:#fff}}.body{{font:400 28px sans-serif;fill:#e5edf5}}</style></svg>'''


def ffmpeg_filter_path(path: Path) -> str:
    return str(path.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def srt_timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{millis:03d}"


def command_render(args: argparse.Namespace) -> int:
    validate_run_id(args.run_id)
    output_dir = args.output_dir.expanduser()
    run_dir = output_dir / "runs" / args.run_id
    manifest_path = run_dir / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WeeklyDemoError(f"could not read run manifest {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("run_id") != args.run_id:
        raise WeeklyDemoError(f"invalid run manifest: {manifest_path}")
    activities = manifest.get("activities")
    if not isinstance(activities, list):
        raise WeeklyDemoError("manifest has no activity list")
    selected = [item for item in activities if isinstance(item, dict) and item.get("include_by_default")]
    notes = manifest.get("notes", {})
    notes_text = str(notes.get("text") or "") if isinstance(notes, dict) else ""
    voice = args.voice or os.environ.get("WEEKLY_DEMO_PIPER_VOICE", DEFAULT_PIPER_VOICE)
    if not VOICE_RE.fullmatch(voice):
        raise WeeklyDemoError("voice must be a Piper model name such as en_US-bryce-medium")
    storyboard_path = args.storyboard.expanduser() if args.storyboard else run_dir / "storyboard.json"
    if not storyboard_path.exists():
        scenes: list[dict[str, Any]] = []
        for item in selected:
            scenes.append({"title": item["description"], "narration": item["description"], "bullets": [item["type"], item["created_at"][:10], item["url"]]})
        if notes_text:
            scenes.append({"title": "Work beyond GitHub", "narration": notes_text, "bullets": notes_text.splitlines()[:5]})
        if not scenes:
            raise WeeklyDemoError("no selected activity or user notes are available to make a demo")
        write_json_atomic(storyboard_path, {"scenes": scenes})
        print(f"Created starter storyboard for agent editing: {storyboard_path}")
        print("Review and improve its narration and slides, then run this command again.")
        return 0
    try:
        storyboard = json.loads(storyboard_path.read_text(encoding="utf-8"))
        scenes = storyboard["scenes"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise WeeklyDemoError(f"invalid storyboard {storyboard_path}: expected {{\"scenes\":[...]}}") from exc
    if not isinstance(scenes, list) or not scenes:
        raise WeeklyDemoError("storyboard must contain at least one scene")
    for number, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict) or not all(isinstance(scene.get(key), str) and scene[key].strip() for key in ("title", "narration")):
            raise WeeklyDemoError(f"scene {number} needs non-empty title and narration")
        if not isinstance(scene.get("bullets", []), list):
            raise WeeklyDemoError(f"scene {number} bullets must be a list")
    piper_project = Path.home() / "proj" / "tts"
    model = piper_project / "models" / "piper" / f"{voice}.onnx"
    config = Path(str(model) + ".json")
    if not model.exists():
        raise WeeklyDemoError(f"Piper voice model not found: {model}")
    segments = run_dir / "media"
    segments.mkdir(mode=0o700, parents=True, exist_ok=True)
    built: list[Path] = []
    for index, scene in enumerate(scenes, start=1):
        base = segments / f"scene-{index:03d}"
        wav_path, svg_path, png_path, mp4_path = base.with_suffix(".wav"), base.with_suffix(".svg"), base.with_suffix(".png"), base.with_suffix(".mp4")
        # Piper accepts text on stdin when no input file is supplied. Reuse
        # existing narration WAVs when rerendering slide/layout changes.
        if not wav_path.is_file() or wav_path.stat().st_size == 0:
            try:
                speech = subprocess.run(["hatch", "run", "piper:python", "-m", "piper_tts", "-m", str(model), "-c", str(config), "-f", str(wav_path)], input=scene["narration"], check=False, capture_output=True, text=True, cwd=piper_project)
            except FileNotFoundError as exc:
                raise WeeklyDemoError("Hatch was not found; install/activate the Piper Hatch project under ~/proj/tts") from exc
            if speech.returncode:
                raise WeeklyDemoError(f"Piper failed: {speech.stderr.strip()[-1800:]}")
        bullets = scene.get("bullets", [])
        svg_path.write_text(scene_svg(scene["title"], [str(value) for value in bullets]), encoding="utf-8")
        srt_path = base.with_suffix(".srt")
        audio_probe = run_media_command(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(wav_path)], label="FFprobe")
        audio_duration = float(audio_probe.stdout.strip())
        words = scene["narration"].split()
        captions = [" ".join(words[offset:offset + 6]) for offset in range(0, len(words), 6)] or [scene["title"]]
        caption_rows = []
        for caption_index, caption in enumerate(captions):
            start = audio_duration * caption_index / len(captions)
            end = audio_duration * (caption_index + 1) / len(captions)
            wrapped_caption = "\n".join(textwrap.wrap(caption, width=34)[:2])
            caption_rows.append(f"{caption_index + 1}\n{srt_timestamp(start)} --> {srt_timestamp(end)}\n{wrapped_caption}\n")
        srt_path.write_text("\n".join(caption_rows), encoding="utf-8")
        run_media_command(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(svg_path), "-frames:v", "1", str(png_path)], label="FFmpeg SVG renderer")
        run_media_command(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-loop", "1", "-framerate", "30", "-i", str(png_path), "-i", str(wav_path), "-vf", f"subtitles='{ffmpeg_filter_path(srt_path)}':force_style='FontName=DejaVu Sans,FontSize=16,PrimaryColour=&H00FFFFFF,OutlineColour=&H80000000,BorderStyle=3,Outline=1,Shadow=0,Alignment=2,MarginV=20'", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(mp4_path)], label="FFmpeg")
        built.append(mp4_path)
    concat_path = segments / "concat.txt"
    concat_path.write_text("".join(f"file '{path.name}'\n" for path in built), encoding="utf-8")
    video_path = run_dir / "weekly-demo.mp4"
    run_media_command(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat_path), "-c", "copy", "-movflags", "+faststart", str(video_path)], label="FFmpeg concat")
    probe = run_media_command(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)], label="FFprobe")
    duration = float(probe.stdout.strip())
    manifest["video"] = {"path": str(video_path), "duration_seconds": round(duration, 2), "storyboard": str(storyboard_path), "captions_burned_in": True, "voice": voice}
    manifest["status"] = "rendered"
    manifest["updated_at"] = isoformat(now_local())
    if duration > 300:
        print(f"ALERT: rendered video is {duration / 60:.1f} minutes, over the five-minute target.")
    write_json_atomic(manifest_path, manifest)
    print(f"Rendered video: {video_path} ({duration / 60:.1f} minutes)")
    print("Review the MP4 before marking the demo complete and advancing its checkpoint.")
    return 0


def command_complete(args: argparse.Namespace) -> int:
    validate_run_id(args.run_id)
    output_dir = args.output_dir.expanduser()
    manifest_path = output_dir / "runs" / args.run_id / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WeeklyDemoError(f"could not read run manifest {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("run_id") != args.run_id:
        raise WeeklyDemoError(f"invalid run manifest: {manifest_path}")
    video = manifest.get("video")
    if manifest.get("status") not in {"rendered", "completed"} or not isinstance(video, dict):
        raise WeeklyDemoError("render this run successfully before completing it")
    video_path = Path(str(video.get("path") or ""))
    if not video_path.is_file():
        raise WeeklyDemoError(f"rendered video is missing: {video_path}")
    now = now_local()
    state = {
        "repository": manifest.get("repository", DEFAULT_REPO),
        "github_user": manifest.get("github_user"),
        "covered_through": manifest.get("covered_through"),
        "last_completed_at": isoformat(now),
        "run_id": args.run_id,
        "video": str(video_path),
        "shared_by_user": bool(args.shared or manifest.get("shared_by_user")),
    }
    write_json_atomic(output_dir / "state.json", state)
    manifest["status"] = "completed"
    manifest["checkpoint_advanced"] = True
    manifest["completed_at"] = isoformat(now)
    if args.shared:
        manifest["shared_by_user"] = True
        manifest["shared_confirmed_at"] = isoformat(now)
    write_json_atomic(manifest_path, manifest)
    shared_message = " The user confirmed the video was shared." if args.shared else ""
    print(f"Demo marked complete. Next collection starts at {state['covered_through']}.{shared_message}")
    return 0


def command_run(args: argparse.Namespace) -> int:
    repo = args.repo
    if not REPO_RE.fullmatch(repo):
        raise WeeklyDemoError("--repo must use owner/name format")

    output_dir = args.output_dir.expanduser()
    state = load_state(output_dir)
    now = now_local()
    through = now
    if args.since:
        since = parse_datetime(args.since)
    elif state and state.get("covered_through"):
        since = parse_datetime(str(state["covered_through"]))
    else:
        since = week_start(now)
        if sys.stdin.isatty():
            print(f"No completed video checkpoint exists. First-run start: {isoformat(since)}")
            replacement = input("Change start time? Enter an ISO 8601 time or press Enter to keep it: ").strip()
            if replacement:
                since = parse_datetime(replacement)

    if since >= through:
        raise WeeklyDemoError("activity window start must be earlier than the fixed run start time")

    actor = authenticated_user()
    if actor.lower() != "arfs6":
        if not sys.stdin.isatty():
            raise WeeklyDemoError(f"gh is authenticated as {actor!r}, expected 'arfs6'; switch accounts or run interactively to confirm")
        answer = input(f"gh is authenticated as {actor!r}, not 'arfs6'. Continue with this account? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            raise WeeklyDemoError("stopped because the authenticated account was not confirmed")

    raw_events, repo_events_returned = collect_repository_events(repo)
    user_events, user_events_returned = collect_user_events(actor)
    comments = collect_issue_comments(repo, since)
    recent_issues = collect_recent_issues(repo, since)
    warnings: list[str] = [
        "User events, authored issues/PRs, and issue comments are checked. Review details, review comments, and full commit lists still need dedicated collection.",
        "GitHub's repository events feed may lag by up to six hours.",
        "The user events feed may be capped and can also be delayed.",
    ]
    completeness = "partial (user events, authored issues, and issue comments)"
    earliest_api_time = through - API_LOOKBACK
    if since < earliest_api_time:
        completeness = "partial"
        warnings.append("The requested window begins more than 30 days ago; the events feed omits older events.")
    if repo_events_returned >= API_EVENT_CAP:
        completeness = "partial"
        warnings.append("The repository events feed returned 300 or more events and may be capped; user-specific sources were also checked.")
    if user_events_returned >= API_EVENT_CAP:
        completeness = "partial"
        warnings.append("The user events feed returned 300 or more events and may be capped.")

    summaries: list[dict[str, Any]] = []
    for raw_event in [*raw_events, *user_events]:
        event_actor = raw_event.get("actor")
        if not isinstance(event_actor, dict) or str(event_actor.get("login") or "").lower() != actor.lower():
            continue
        event_repo = raw_event.get("repo")
        if isinstance(event_repo, dict) and event_repo.get("name") and str(event_repo["name"]).lower() != repo.lower():
            continue
        try:
            created = parse_datetime(str(raw_event.get("created_at") or ""))
        except WeeklyDemoError:
            continue
        if not since <= created <= through:
            continue
        item = event_summary(raw_event, repo)
        if item is not None:
            item["source"] = "user_events" if raw_event in user_events else "repository_events"
            summaries.append(item)

    for comment in comments:
        user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
        if str(user.get("login") or "").lower() != actor.lower():
            continue
        try:
            created = parse_datetime(str(comment.get("created_at") or ""))
        except WeeklyDemoError:
            continue
        if since <= created <= through:
            item = comment_summary(comment, repo)
            if item is not None:
                summaries.append(item)

    for issue in recent_issues:
        user = issue.get("user") if isinstance(issue.get("user"), dict) else {}
        if str(user.get("login") or "").lower() != actor.lower():
            continue
        try:
            created = parse_datetime(str(issue.get("created_at") or ""))
        except WeeklyDemoError:
            continue
        if since <= created <= through:
            item = authored_issue_summary(issue, repo)
            if item is not None:
                summaries.append(item)

    unique: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for item in summaries:
        item_type = str(item.get("type") or "")
        if item_type == "IssueCommentEvent":
            identity = str(item.get("url") or item.get("id") or "")
        else:
            number = re.search(r"#(\d+)", str(item.get("description") or ""))
            identity = number.group(1) if number else str(item.get("url") or "")
        key = (item_type, str(item.get("actor") or "").lower(), str(item.get("created_at") or ""), identity)
        current = unique.get(key)
        if current is None or item.get("source") in {"repository_issue_comments", "repository_issues"}:
            unique[key] = item
    summaries = list(unique.values())
    summaries.sort(key=lambda item: item["created_at"])

    notes, note_sources = load_notes(args)
    utc_now = now.astimezone(timezone.utc)
    first_week_start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    week_number = ((utc_now.date() - first_week_start.date()).days // 7) + 1
    run_id = f"week-{week_number}-{utc_now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    run_dir = output_dir / "runs" / run_id
    manifest_path = run_dir / "manifest.json"
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "status": "draft_inventory",
        "repository": repo,
        "github_user": actor,
        "started_at": isoformat(now),
        "covered_from": isoformat(since),
        "covered_through": isoformat(through),
        "previous_checkpoint": state,
        "coverage": {
            "status": completeness,
            "sources_checked": ["repository_events", "user_events", "repository_issue_comments", "repository_issues"],
            "events_returned_by_api": repo_events_returned,
            "user_events_returned_by_api": user_events_returned,
            "issue_comments_returned_by_api": len(comments),
            "recent_issues_returned_by_api": len(recent_issues),
            "matching_actor_events_in_window": len(summaries),
            "warnings": warnings,
        },
        "activities": summaries,
        "notes": {"text": notes, "sources": note_sources},
        "estimated_duration_seconds": estimate_duration_seconds(summaries, notes),
        "video": None,
        "checkpoint_advanced": False,
    }
    write_json_atomic(manifest_path, manifest)
    print_summary(
        run_id=run_id,
        repo=repo,
        actor=actor,
        since=since,
        through=through,
        events=summaries,
        completeness=completeness,
        warnings=warnings,
        notes=notes,
        duration=manifest["estimated_duration_seconds"],
        manifest_path=manifest_path,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect and review an Upstat weekly-demo activity draft."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"output directory (default: {DEFAULT_OUTPUT})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    status_parser = subparsers.add_parser("status", help="show the last successful video checkpoint")
    status_parser.set_defaults(handler=command_status)

    resume_parser = subparsers.add_parser("resume", help="review or update a saved activity draft")
    resume_parser.add_argument("run_id", help="ID printed when the draft was created")
    resume_parser.add_argument(
        "--include-id", action="append", default=[], help="include a listed activity event ID"
    )
    resume_parser.add_argument(
        "--exclude-id", action="append", default=[], help="exclude a listed activity event ID"
    )
    resume_parser.add_argument("--notes", help="append additional work notes")
    resume_parser.add_argument("--notes-file", type=Path, help="append work notes from a file")
    resume_parser.set_defaults(handler=command_resume)

    run_parser = subparsers.add_parser("run", help="collect activity and save a draft inventory")
    run_parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub repository in owner/name format")
    run_parser.add_argument("--since", help="override the start time for this draft (ISO 8601)")
    run_parser.add_argument("--notes", help="additional work notes not shown on GitHub")
    run_parser.add_argument("--notes-file", type=Path, help="read additional work notes from a file")
    run_parser.set_defaults(handler=command_run)

    render_parser = subparsers.add_parser("render", help="render a storyboard as a narrated MP4")
    render_parser.add_argument("run_id", help="ID printed when the draft was created")
    render_parser.add_argument("--storyboard", type=Path, help="storyboard JSON (defaults to the run's storyboard.json)")
    render_parser.add_argument("--voice", help=f"Piper voice model (default: {DEFAULT_PIPER_VOICE}; WEEKLY_DEMO_PIPER_VOICE also works)")
    render_parser.set_defaults(handler=command_render)

    complete_parser = subparsers.add_parser("complete", help="advance the checkpoint after the user approves the video")
    complete_parser.add_argument("run_id", help="ID printed when the draft was created")
    complete_parser.add_argument("--shared", action="store_true", help="record that the user has shared the video")
    complete_parser.set_defaults(handler=command_complete)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except WeeklyDemoError as exc:
        print(f"weekly-demo: error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nweekly-demo: interrupted; no checkpoint was advanced", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
