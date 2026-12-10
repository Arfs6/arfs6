#!/usr/bin/python3

"""Collect and save a checkpoint-aware, evidence-linked Upstat activity draft."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_REPO = "cuesoftinc/upstat"
DEFAULT_OUTPUT = Path.home() / "videos" / "cuelabs-weekly-demo"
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


def collect_repository_events(repo: str) -> tuple[list[dict[str, Any]], int]:
    endpoint = f"repos/{repo}/events?per_page=100"
    result = run_gh(["api", "--paginate", "--jq", ".[]", endpoint])
    events: list[dict[str, Any]] = []
    for line_number, line in enumerate(result.stdout.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise WeeklyDemoError(f"could not parse GitHub event JSON on output line {line_number}") from exc
        if isinstance(value, dict):
            events.append(value)
    return events, len(events)


def event_url(repo: str, payload: dict[str, Any], event_type: str) -> str:
    for key in ("issue", "pull_request", "comment", "release"):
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
    normalized_body = " ".join(body.lower().split()).strip(" .!\t\n")
    filtered_reason = "routine status comment" if normalized_body in BOILERPLATE_COMMENTS else None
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
    print(f"Coverage: {completeness} ({len(events)} matching events from repository events feed)")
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
    print("This initial CLI slice does not render video and does not advance the checkpoint.")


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
    if not re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{6}", args.run_id):
        raise WeeklyDemoError("run ID must look like 20261209T153000Z-a1b2c3")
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

    raw_events, total_returned = collect_repository_events(repo)
    warnings: list[str] = [
        "This initial version checks repository events only; resource-specific comments, reviews, and commit queries are not included yet.",
        "GitHub's repository events feed may lag by up to six hours.",
    ]
    completeness = "partial (initial version checks repository events only)"
    earliest_api_time = through - API_LOOKBACK
    if since < earliest_api_time:
        completeness = "partial"
        warnings.append("The requested window begins more than 30 days ago; the events feed omits older events.")
    if total_returned >= API_EVENT_CAP:
        completeness = "partial"
        warnings.append("The events feed returned 300 or more events and may be capped; some activity may be missing.")

    summaries: list[dict[str, Any]] = []
    for raw_event in raw_events:
        event_actor = raw_event.get("actor")
        if not isinstance(event_actor, dict) or str(event_actor.get("login") or "").lower() != actor.lower():
            continue
        try:
            created = parse_datetime(str(raw_event.get("created_at") or ""))
        except WeeklyDemoError:
            continue
        if not since <= created <= through:
            continue
        item = event_summary(raw_event, repo)
        if item is not None:
            summaries.append(item)
    summaries.sort(key=lambda item: item["created_at"])

    notes, note_sources = load_notes(args)
    run_id = f"{now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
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
            "sources_checked": ["repository_events"],
            "events_returned_by_api": total_returned,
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
