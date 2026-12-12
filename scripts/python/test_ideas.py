#!/usr/bin/python3

import contextlib
import io
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ideas


class FakeVault(ideas.Vault):
    def __init__(self, root):
        super().__init__(root / "repo", root / "mount", root / "state")
        self.repo.mkdir(parents=True)
        self.cipher_dir.mkdir()
        self.notes_dir.mkdir(parents=True)
        self.transcripts_dir.mkdir(parents=True)
        self.write_access_active = False
        self.lock_calls = 0

    @ideas.contextlib.contextmanager
    def read_access(self):
        yield self.mount

    @ideas.contextlib.contextmanager
    def write_access(self):
        self.write_access_active = True
        try:
            yield self.mount
        finally:
            self.write_access_active = False

    def lock(self, *, quiet=False, expected_unit=None):
        self.lock_calls += 1
        return super().lock(quiet=quiet, expected_unit=expected_unit)


class FakeCapture(ideas.CapturePipeline):
    def __init__(self, vault, config, *, language="en", text="A useful idea.", result=None):
        super().__init__(vault, config)
        self.language = language
        self.text = text
        self.result = result

    def convert(self, source, destination):
        if self.vault.write_access_active:
            raise AssertionError("vault was mounted during audio conversion")
        destination.write_bytes(b"fake wav")

    def transcribe(self, wav):
        if self.vault.write_access_active:
            raise AssertionError("vault was mounted during transcription")
        return self.text, self.language

    def polish_plan(self, transcript_path, *, existing=None):
        if isinstance(self.result, Exception):
            raise self.result
        if self.result is None:
            return {
                "actions": [
                    {
                        "action": "create",
                        "title": "Polished idea",
                        "summary": "A short summary.",
                        "status": "developing",
                        "tags": ["test tag"],
                        "depends_on": [],
                        "body": "A clearer explanation.",
                    }
                ]
            }
        if isinstance(self.result, dict):
            return self.result
        return self.result


class ReadOnlyMountVault(ideas.Vault):
    def __init__(self, root):
        super().__init__(root / "repo", root / "mount", root / "state")
        self.mounted = True
        self.mode = "ro"
        self.reopened = False
        self.notes_dir.mkdir(parents=True)
        self.transcripts_dir.mkdir(parents=True)

    def ensure_initialized(self):
        return None

    def is_mounted(self):
        return self.mounted

    def mount_mode(self):
        return self.mode if self.mounted else None

    def lease_valid(self):
        return True

    def _unlock_unlocked(self, minutes=None, *, quiet=False):
        self.reopened = True
        self.mounted = True
        self.mode = "rw"


class UnlockRollbackVault(ideas.Vault):
    def __init__(self, root):
        super().__init__(root / "repo", root / "mount", root / "state")
        self.mounted = False
        self.stopped_units = []

    def ensure_initialized(self):
        return None

    def is_mounted(self):
        return self.mounted

    def _mount(self, mode="rw"):
        self.mounted = True

    def _unmount(self):
        self.mounted = False

    def _schedule_lock(self, seconds):
        return "test-lock"

    def _stop_lock_unit(self, unit):
        self.stopped_units.append(unit)

    def _write_lease(self, expires, unit):
        raise OSError("simulated state storage failure")


class FailedDeleteVault(FakeVault):
    def forget_audio(self, audio, *, keep):
        return False


class IdeasTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.vault = FakeVault(self.root)
        self.config = ideas.Config(
            repo=self.vault.repo,
            mount=self.vault.mount,
            state_dir=self.vault.state_dir,
        )

    def test_note_markdown_round_trip(self):
        note = self.vault.create_note(
            title="A title: with punctuation",
            body="First paragraph.\n\n- A detail",
            status="ready",
            tags=["Audio Ideas", "private"],
            summary="A summary: with punctuation.",
        )

        restored = ideas.Note.from_markdown(
            self.vault.note_path(note.slug).read_text(encoding="utf-8"),
            self.vault.note_path(note.slug),
        )

        self.assertEqual(restored.title, note.title)
        self.assertEqual(restored.status, "ready")
        self.assertEqual(restored.tags, ["audio-ideas", "private"])
        self.assertEqual(restored.summary, note.summary)
        self.assertEqual(restored.body, note.body)

    def test_initialized_recognizes_current_gocryptfs_config_name(self):
        (self.vault.cipher_dir / "gocryptfs.conf").write_text("{}", encoding="utf-8")

        self.assertTrue(self.vault.initialized)

    def test_default_fusermount_prefers_privileged_fuse3_helper(self):
        privileged = SimpleNamespace(st_uid=0, st_mode=ideas.stat.S_ISUID | 0o755)
        with mock.patch.object(ideas.os, "stat", return_value=privileged):
            with mock.patch.object(ideas.os, "access", return_value=True):
                self.assertEqual(ideas.default_fusermount(), "/usr/bin/fusermount3")

    def test_default_fusermount_can_select_legacy_system_helper(self):
        unprivileged = SimpleNamespace(st_uid=1000, st_mode=0o755)
        privileged = SimpleNamespace(st_uid=0, st_mode=ideas.stat.S_ISUID | 0o755)
        with mock.patch.object(
            ideas.os, "stat", side_effect=[unprivileged, unprivileged, privileged]
        ):
            with mock.patch.object(ideas.os, "access", return_value=True):
                self.assertEqual(ideas.default_fusermount(), "/usr/bin/fusermount")

    def test_default_fusermount_falls_back_to_fuse3_on_path(self):
        unprivileged = SimpleNamespace(st_uid=1000, st_mode=0o755)
        with mock.patch.object(ideas.os, "stat", return_value=unprivileged):
            with mock.patch.object(ideas.os, "access", return_value=True):
                with mock.patch.object(
                    ideas.shutil,
                    "which",
                    side_effect=lambda command: {
                        "fusermount3": "/home/linuxbrew/.linuxbrew/bin/fusermount3",
                        "fusermount": "/usr/bin/fusermount",
                    }[command],
                ):
                    self.assertEqual(
                        ideas.default_fusermount(),
                        "/home/linuxbrew/.linuxbrew/bin/fusermount3",
                    )

    def test_mount_environment_excludes_later_homebrew_paths(self):
        vault = ideas.Vault(
            self.root / "repo",
            self.root / "mount",
            self.root / "state",
            fusermount="/custom/fusermount3",
        )
        with mock.patch.object(
            ideas, "resolve_executable", return_value="/custom/fusermount3"
        ):
            environment = vault._mount_environment()

        self.assertEqual(
            environment["PATH"].split(ideas.os.pathsep),
            ["/custom", "/usr/bin", "/bin"],
        )

    def test_inline_front_matter_list_preserves_quoted_commas(self):
        self.assertEqual(
            ideas.parse_scalar_list('["first, item", "second"]'),
            ["first, item", "second"],
        )

    def test_polisher_ignores_non_object_json_events(self):
        response = {
            "actions": [
                {
                    "action": "create",
                    "title": "Polished",
                    "summary": "Summary",
                    "status": "seed",
                    "tags": [],
                    "depends_on": [],
                    "body": "Body",
                }
            ]
        }
        events = "\n".join(
            [
                "true",
                "[]",
                '{"type":"text","part":"not-an-object"}',
                ideas.json.dumps({"type": "text", "part": {"text": ideas.json.dumps(response)}}),
            ]
        )
        process = ideas.subprocess.CompletedProcess([], 0, events, "")
        pipeline = ideas.CapturePipeline(self.vault, self.config)

        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", return_value=process):
                result = pipeline.polish_plan(self.root / "transcript.txt")

        self.assertEqual(result["actions"][0]["title"], "Polished")
        self.assertEqual(result["actions"][0]["body"], "Body")

    def test_opencode_polisher_reports_provider_error_concisely(self):
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        body = '{"type":"error","error":{"type":"FreeUsageLimitError","message":"RAW_BODY_MARKER"}}'
        error_event = {
            "type": "error",
            "error": {
                "type": "provider.free-limit",
                "message": (
                    "Free usage limit reached. Connect a provider or subscribe to "
                    "OpenCode Go to keep going, or switch models."
                ),
                "status": 429,
                "response": {"body": body},
                "retryAfterMs": 36_000_000,
            },
        }
        events = "\n".join(
            [
                ideas.json.dumps({"type": "step_start", "part": {"type": "step-start"}}),
                ideas.json.dumps(error_event),
            ]
        )
        process = ideas.subprocess.CompletedProcess([], 1, events, "")
        seen = {}

        def fake_run(cmd, description, *, timeout=None, input_text=None, check=True):
            seen["check"] = check
            return process

        pipeline = ideas.CapturePipeline(self.vault, self.config)
        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", side_effect=fake_run):
                with self.assertRaises(ideas.IdeasError) as captured:
                    pipeline.polish_plan(transcript)

        message = str(captured.exception)
        self.assertIn("Free usage limit reached", message)
        self.assertIn("provider.free-limit", message)
        self.assertIn("status 429", message)
        self.assertIn("about 10 hours", message)
        self.assertNotIn("RAW_BODY_MARKER", message)
        self.assertFalse(seen["check"])

    def test_opencode_polisher_reports_error_event_without_payload(self):
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        events = ideas.json.dumps({"type": "error", "error": None})
        process = ideas.subprocess.CompletedProcess([], 0, events, "")
        pipeline = ideas.CapturePipeline(self.vault, self.config)

        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", return_value=process):
                with self.assertRaises(ideas.IdeasError) as captured:
                    pipeline.polish_plan(transcript)

        self.assertIn("unknown error", str(captured.exception))

    def test_opencode_polisher_keeps_error_after_later_empty_error_event(self):
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        events = "\n".join(
            [
                ideas.json.dumps(
                    {"type": "error", "error": {"message": "Meaningful failure."}}
                ),
                ideas.json.dumps({"type": "error", "error": None}),
                ideas.json.dumps({"type": "error", "error": {}}),
                ideas.json.dumps({"type": "error", "error": ""}),
                ideas.json.dumps({"type": "error", "error": "   "}),
                ideas.json.dumps({"type": "error", "error": {"message": "   "}}),
                ideas.json.dumps({"type": "error", "error": {"message": ""}}),
            ]
        )
        process = ideas.subprocess.CompletedProcess([], 0, events, "")
        pipeline = ideas.CapturePipeline(self.vault, self.config)

        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", return_value=process):
                with self.assertRaises(ideas.IdeasError) as captured:
                    pipeline.polish_plan(transcript)

        message = str(captured.exception)
        self.assertIn("Meaningful failure", message)
        self.assertNotIn("unknown error", message)

    def test_opencode_polisher_uses_later_meaningful_error(self):
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        events = "\n".join(
            [
                ideas.json.dumps(
                    {"type": "error", "error": {"message": "First failure."}}
                ),
                ideas.json.dumps(
                    {"type": "error", "error": {"message": "Second failure."}}
                ),
            ]
        )
        process = ideas.subprocess.CompletedProcess([], 0, events, "")
        pipeline = ideas.CapturePipeline(self.vault, self.config)

        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", return_value=process):
                with self.assertRaises(ideas.IdeasError) as captured:
                    pipeline.polish_plan(transcript)

        message = str(captured.exception)
        self.assertIn("Second failure", message)
        self.assertNotIn("First failure", message)

    def test_opencode_polisher_prefers_error_over_text(self):
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        response = {"actions": []}
        events = "\n".join(
            [
                ideas.json.dumps(
                    {"type": "text", "part": {"text": ideas.json.dumps(response)}}
                ),
                ideas.json.dumps(
                    {"type": "error", "error": {"message": "Provider failed."}}
                ),
            ]
        )
        process = ideas.subprocess.CompletedProcess([], 0, events, "")
        pipeline = ideas.CapturePipeline(self.vault, self.config)

        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", return_value=process):
                with self.assertRaises(ideas.IdeasError) as captured:
                    pipeline.polish_plan(transcript)

        self.assertIn("Provider failed", str(captured.exception))

    def test_opencode_polisher_reports_nonzero_exit_without_error_event(self):
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        process = ideas.subprocess.CompletedProcess(
            [], 3, '{"type":"step_start"}', "stderr detail"
        )
        pipeline = ideas.CapturePipeline(self.vault, self.config)

        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", return_value=process):
                with self.assertRaisesRegex(
                    ideas.IdeasError, r"failed \(exit 3\): stderr detail"
                ):
                    pipeline.polish_plan(transcript)

    def test_format_opencode_error_accepts_string_payload(self):
        self.assertEqual(ideas.format_opencode_error("  boom  "), "boom")
        self.assertEqual(
            ideas.format_opencode_error("   "), "opencode reported an unknown error"
        )

    def test_format_opencode_error_ignores_payload_without_detail(self):
        for payload in (None, {}, {"message": "   "}, {"retryAfterMs": 0}, [], 0):
            with self.subTest(payload=payload):
                self.assertEqual(
                    ideas.format_opencode_error(payload),
                    "opencode reported an unknown error",
                )

    def test_format_opencode_error_uses_singular_retry_units(self):
        one_second = ideas.format_opencode_error({"retryAfterMs": 1_500})
        one_minute = ideas.format_opencode_error({"retryAfterMs": 60_000})

        self.assertIn("about 1 second", one_second)
        self.assertNotIn("1 seconds", one_second)
        self.assertIn("about 1 minute", one_minute)
        self.assertNotIn("1 minutes", one_minute)

    def test_opencode_polisher_passes_selected_model(self):
        response = {
            "actions": [
                {
                    "action": "create",
                    "title": "Polished",
                    "summary": "Summary",
                    "status": "seed",
                    "tags": [],
                    "depends_on": [],
                    "body": "Body",
                }
            ]
        }
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        events = ideas.json.dumps(
            {"type": "text", "part": {"text": ideas.json.dumps(response)}}
        )
        process = ideas.subprocess.CompletedProcess([], 0, events, "")
        seen = {}

        def fake_run(cmd, description, *, timeout=None, input_text=None, check=True):
            seen["cmd"] = cmd
            return process

        pipeline = ideas.CapturePipeline(
            self.vault, self.config, polisher_model="google/gemini-3.5-flash-lite"
        )
        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", side_effect=fake_run):
                result = pipeline.polish_plan(transcript)

        self.assertEqual(result["actions"][0]["title"], "Polished")
        self.assertIn("--model", seen["cmd"])
        self.assertEqual(
            seen["cmd"][seen["cmd"].index("--model") + 1],
            "google/gemini-3.5-flash-lite",
        )

    def test_opencode_polisher_omits_model_when_unset(self):
        response = {
            "actions": [
                {
                    "action": "create",
                    "title": "Polished",
                    "summary": "Summary",
                    "status": "seed",
                    "tags": [],
                    "depends_on": [],
                    "body": "Body",
                }
            ]
        }
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        events = ideas.json.dumps(
            {"type": "text", "part": {"text": ideas.json.dumps(response)}}
        )
        process = ideas.subprocess.CompletedProcess([], 0, events, "")
        seen = {}

        def fake_run(cmd, description, *, timeout=None, input_text=None, check=True):
            seen["cmd"] = cmd
            return process

        pipeline = ideas.CapturePipeline(self.vault, self.config, polisher_model="")
        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", side_effect=fake_run):
                pipeline.polish_plan(transcript)

        self.assertNotIn("--model", seen["cmd"])

    def test_opencode_polisher_rejects_empty_output(self):
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        process = ideas.subprocess.CompletedProcess([], 0, "", "")
        pipeline = ideas.CapturePipeline(self.vault, self.config)

        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/opencode"):
            with mock.patch.object(ideas, "run_capture", return_value=process):
                with self.assertRaisesRegex(ideas.IdeasError, "returned no text"):
                    pipeline.polish_plan(transcript)

    def test_capture_parser_and_env_configure_polisher_model(self):
        args = ideas.build_parser().parse_args(
            ["capture", "clip.m4a", "--polisher-model", "google/cli"]
        )

        self.assertEqual(args.polisher_model, "google/cli")
        with mock.patch.dict(
            ideas.os.environ, {"IDEAS_POLISHER_MODEL": "google/env"}, clear=False
        ):
            self.assertEqual(
                ideas.Config.from_args(args).polisher_model, "google/env"
            )
        with mock.patch.dict(ideas.os.environ, {}, clear=False):
            ideas.os.environ.pop("IDEAS_POLISHER_MODEL", None)
            self.assertEqual(
                ideas.Config.from_args(args).polisher_model,
                ideas.DEFAULT_POLISHER_MODEL,
            )
        with mock.patch.dict(
            ideas.os.environ, {"IDEAS_POLISHER_MODEL": ""}, clear=False
        ):
            self.assertEqual(ideas.Config.from_args(args).polisher_model, "")

    def test_polisher_model_cli_overrides_environment(self):
        args = ideas.build_parser().parse_args(
            ["capture", "clip.m4a", "--polisher-model", "google/cli"]
        )

        with mock.patch.dict(
            ideas.os.environ, {"IDEAS_POLISHER_MODEL": "google/env"}, clear=False
        ):
            config = ideas.Config.from_args(args)
            pipeline = ideas.CapturePipeline(
                self.vault, config, polisher_model=args.polisher_model
            )

        self.assertEqual(pipeline.polisher_model, "google/cli")

    def test_default_polisher_backend_is_opencode(self):
        pipeline = ideas.CapturePipeline(self.vault, self.config)

        self.assertEqual(pipeline.backend, "opencode")
        self.assertEqual(pipeline.polisher_model, ideas.DEFAULT_POLISHER_MODEL)
        self.assertEqual(pipeline.codex_bin, "codex")
        self.assertIn("Organize everything", ideas.POLISH_PROMPT)

    def test_capture_parser_defaults_to_opencode_backend(self):
        args = ideas.build_parser().parse_args(["capture", "clip.m4a"])

        self.assertIsNone(args.polisher)
        with mock.patch.dict(ideas.os.environ, {}, clear=False):
            ideas.os.environ.pop("IDEAS_POLISHER_BACKEND", None)
            self.assertEqual(ideas.Config.from_args(args).polisher_backend, "opencode")

        args = ideas.build_parser().parse_args(
            ["capture", "clip.m4a", "--polisher", "codex"]
        )
        self.assertEqual(args.polisher, "codex")

    def test_polish_timeout_must_be_positive(self):
        args = ideas.build_parser().parse_args(["status"])
        with mock.patch.dict(ideas.os.environ, {"IDEAS_POLISH_TIMEOUT": "0"}, clear=False):
            with self.assertRaisesRegex(ideas.IdeasError, "IDEAS_POLISH_TIMEOUT"):
                ideas.Config.from_args(args)

    def test_codex_polisher_passes_prompt_and_reads_last_message(self):
        response = {
            "actions": [
                {
                    "action": "create",
                    "title": "Organized idea",
                    "summary": "A short summary.",
                    "status": "seed",
                    "tags": ["ideas"],
                    "depends_on": [],
                    "body": "## Key point\n\n- First detail",
                }
            ]
        }
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        output = self.root / "codex-last-message.txt"
        seen = {}

        def fake_run(cmd, description, *, timeout=None, input_text=None):
            seen["cmd"] = cmd
            seen["input"] = input_text
            seen["timeout"] = timeout
            output.write_text(ideas.json.dumps(response), encoding="utf-8")
            return ideas.subprocess.CompletedProcess(cmd, 0, "", "")

        pipeline = ideas.CapturePipeline(
            self.vault, self.config, backend="codex", codex_bin="/fake/codex"
        )
        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/codex"):
            with mock.patch.object(ideas, "run_capture", side_effect=fake_run):
                result = pipeline.polish_plan(transcript)

        self.assertEqual(result["actions"][0]["title"], "Organized idea")
        self.assertEqual(seen["cmd"][:3], ["/fake/codex", "exec", "--ephemeral"])
        self.assertIn("--sandbox", seen["cmd"])
        self.assertEqual(seen["cmd"][seen["cmd"].index("--sandbox") + 1], "read-only")
        self.assertIn("--skip-git-repo-check", seen["cmd"])
        self.assertIn("-C", seen["cmd"])
        self.assertEqual(seen["cmd"][seen["cmd"].index("-C") + 1], str(transcript.parent))
        self.assertEqual(seen["cmd"][-1], "-")
        self.assertIn("--output-last-message", seen["cmd"])
        self.assertEqual(
            seen["cmd"][seen["cmd"].index("--output-last-message") + 1],
            str(output),
        )
        self.assertIn("A useful idea.", seen["input"])
        self.assertIn("Organize everything", seen["input"])
        self.assertIn("<transcript>", seen["input"])
        self.assertEqual(seen["timeout"], self.config.polish_timeout)

    def test_codex_polisher_uses_stdout_when_last_message_file_is_empty(self):
        response = {
            "actions": [
                {
                    "action": "create",
                    "title": "From stdout",
                    "summary": "Summary",
                    "status": "seed",
                    "tags": [],
                    "depends_on": [],
                    "body": "Body",
                }
            ]
        }
        transcript = self.root / "transcript.txt"
        transcript.write_text("A useful idea.", encoding="utf-8")
        output = self.root / "codex-last-message.txt"
        output.write_text("", encoding="utf-8")
        process = ideas.subprocess.CompletedProcess(
            [], 0, ideas.json.dumps(response), ""
        )
        pipeline = ideas.CapturePipeline(
            self.vault, self.config, backend="codex", codex_bin="/fake/codex"
        )

        with mock.patch.object(ideas, "resolve_executable", return_value="/fake/codex"):
            with mock.patch.object(ideas, "run_capture", return_value=process):
                result = pipeline.polish_plan(transcript)

        self.assertEqual(result["actions"][0]["title"], "From stdout")

    def test_dependency_tree_and_cycle_rejection(self):
        base = self.vault.create_note(title="Base idea", body="Base")
        next_note = self.vault.create_note(title="Next idea", body="Next")
        self.vault.add_dependency(next_note.slug, base.slug)

        self.assertEqual(
            self.vault.dependency_tree(next_note.slug),
            ["- Next idea [next-idea]", "  - Base idea [base-idea]"],
        )
        with self.assertRaisesRegex(ideas.IdeasError, "dependency cycle"):
            self.vault.add_dependency(base.slug, next_note.slug)

    def test_capture_polishes_writes_transcript_and_deletes_audio(self):
        audio = self.root / "voice memo.m4a"
        audio.write_bytes(b"audio")
        pipeline = FakeCapture(self.vault, self.config)

        notes = pipeline.run(audio, assume_yes=True, sync=False)

        self.assertEqual(len(notes), 1)
        note = notes[0]
        self.assertEqual(note.title, "Polished idea")
        self.assertEqual(note.tags, ["test-tag"])
        self.assertEqual(note.body, "A clearer explanation.\n")
        self.assertFalse(audio.exists())
        transcript = self.vault.transcripts_dir / f"{note.slug}.md"
        self.assertIn("A useful idea.", transcript.read_text(encoding="utf-8"))

    def test_capture_rejects_non_english_and_keeps_audio(self):
        audio = self.root / "foreign.wav"
        audio.write_bytes(b"audio")
        pipeline = FakeCapture(self.vault, self.config, language="fr")

        with self.assertRaisesRegex(ideas.LanguageError, "not English"):
            pipeline.run(audio, assume_yes=True, sync=False)

        self.assertTrue(audio.exists())
        self.assertEqual(self.vault.all_notes(), {})

    def test_capture_rejects_missing_language_detection(self):
        audio = self.root / "unknown-language.wav"
        audio.write_bytes(b"audio")
        pipeline = FakeCapture(self.vault, self.config, language="")

        with self.assertRaisesRegex(ideas.LanguageError, "could not detect"):
            pipeline.run(audio, assume_yes=True, sync=False)

        self.assertTrue(audio.exists())
        self.assertEqual(self.vault.all_notes(), {})

    def test_capture_falls_back_to_transcript_when_polisher_fails(self):
        audio = self.root / "raw-thought.mp3"
        audio.write_bytes(b"audio")
        pipeline = FakeCapture(
            self.vault,
            self.config,
            text="A raw thought without a polished title.",
            result=ideas.IdeasError("offline"),
        )

        notes = pipeline.run(audio, polish=True, assume_yes=True, sync=False)
        note = notes[0]

        self.assertEqual(note.title, "Raw Thought")
        self.assertEqual(note.body, "A raw thought without a polished title.\n")
        self.assertEqual(note.source, "audio:raw-thought.mp3")
        self.assertFalse(audio.exists())

    def test_capture_records_audio_unlink_failure(self):
        audio = self.root / "undeletable.wav"
        audio.write_bytes(b"audio")
        vault = FailedDeleteVault(self.root / "failed-delete")
        pipeline = FakeCapture(vault, self.config)

        pipeline.run(audio, assume_yes=True, sync=False)

        self.assertTrue(audio.exists())
        self.assertFalse(pipeline.audio_deleted)

    def test_capture_cli_reports_audio_unlink_failure_truthfully(self):
        note = ideas.Note(title="Done", slug="done")
        pipeline = SimpleNamespace(run=lambda *args, **kwargs: [note], audio_deleted=False)
        args = SimpleNamespace(
            whisper_bin=None,
            model=None,
            agent=None,
            polisher=None,
            audio="still-here.wav",
            title=None,
            status=None,
            tag=[],
            depends_on=[],
            keep_audio=False,
            no_polish=False,
            yes=True,
        )
        output = io.StringIO()
        error = io.StringIO()
        with mock.patch.object(ideas, "CapturePipeline", return_value=pipeline):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                result = ideas.command_capture(args, self.config, self.vault)

        self.assertEqual(result, 0)
        self.assertIn("audio remains", error.getvalue())
        self.assertNotIn("audio deleted", output.getvalue())

    def test_status_handles_malformed_expiry(self):
        self.vault.read_lease = lambda: {"expires": "not-a-number"}
        args = SimpleNamespace(json=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = ideas.command_status(args, self.config, self.vault)

        self.assertEqual(result, 0)
        self.assertIn('"lease_expires": null', output.getvalue())

    def test_status_handles_expiry_too_large_for_float(self):
        self.vault.read_lease = lambda: {"expires": 10**10000}
        args = SimpleNamespace(json=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = ideas.command_status(args, self.config, self.vault)

        self.assertEqual(result, 0)
        self.assertIn('"lease_expires": null', output.getvalue())

    def test_stale_auto_lock_cannot_close_a_renewed_lease(self):
        self.vault.read_lease = lambda: {
            "unit": "new-lock",
            "expires": time.time() + 60,
        }
        self.vault._lock_unlocked = mock.Mock()

        self.vault.lock(quiet=True, expected_unit="old-lock")

        self.vault._lock_unlocked.assert_not_called()

    def test_unlock_rolls_back_mount_when_lease_persistence_fails(self):
        vault = UnlockRollbackVault(self.root / "unlock-rollback")

        with self.assertRaisesRegex(OSError, "simulated state storage failure"):
            vault.unlock(quiet=True)

        self.assertFalse(vault.mounted)
        self.assertEqual(vault.stopped_units, ["test-lock"])
        self.assertFalse(vault.lease_file.exists())

    def test_unlock_rejects_excessive_lease_before_mounting(self):
        vault = UnlockRollbackVault(self.root / "long-lease")
        vault.lease_minutes = ideas.MAX_LEASE_MINUTES + 1

        with self.assertRaisesRegex(ideas.IdeasError, "between 1 and"):
            vault.unlock(quiet=True)

        self.assertFalse(vault.mounted)

    def test_write_access_reopens_a_read_only_mount(self):
        vault = ReadOnlyMountVault(self.root / "read-only-mount")

        with vault.write_access():
            self.assertEqual(vault.mount_mode(), "rw")

        self.assertTrue(vault.reopened)

    def test_resolve_slug_supports_prefix_and_subsequence(self):
        base = self.vault.create_note(title="Audio interface", body="Body")
        notes = self.vault.all_notes()
        self.assertEqual(ideas.resolve_slug(base.slug, notes), base.slug)
        self.assertEqual(ideas.resolve_slug("audio", notes), base.slug)
        self.assertEqual(ideas.resolve_slug("audint", notes), base.slug)
        with self.assertRaisesRegex(ideas.IdeasError, "ambiguous slug"):
            self.vault.create_note(title="Audio internal", body="Body")
            ideas.resolve_slug("audin", self.vault.all_notes())

    def test_list_default_is_concise_and_long_shows_tags(self):
        self.vault.create_note(title="Tagged idea", body="Body", tags=["audio", "ux"])
        args = ideas.build_parser().parse_args(["list"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            ideas.command_list(args, self.config, self.vault)
        line = output.getvalue().strip()
        self.assertIn("tagged-idea", line)
        self.assertNotIn("#audio", line)
        args = ideas.build_parser().parse_args(["list", "--long"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            ideas.command_list(args, self.config, self.vault)
        self.assertIn("#audio", output.getvalue())

    def test_capture_overwrite_replaces_tags_and_status(self):
        existing = self.vault.create_note(title="Audio interface", body="Old body", status="ready", tags=["old"])
        audio = self.root / "voice.wav"
        audio.write_bytes(b"audio")
        pipeline = FakeCapture(
            self.vault,
            self.config,
            result={
                "actions": [
                    {
                        "action": "update",
                        "slug": "audint",
                        "mode": "overwrite",
                        "title": "Audio interface",
                        "summary": "New summary.",
                        "status": "developing",
                        "tags": ["recording"],
                        "depends_on": [],
                        "body": "New body.",
                    }
                ]
            },
        )
        notes = pipeline.run(audio, assume_yes=True, sync=False)
        updated = self.vault.get_note(existing.slug)
        self.assertEqual(updated.status, "developing")
        self.assertEqual(updated.tags, ["recording"])
        self.assertEqual(updated.summary, "New summary.")
        self.assertEqual(updated.body, "New body.\n")

    def test_sync_repo_commits_generic_message(self):
        self.vault.repo.mkdir(parents=True, exist_ok=True)
        (self.vault.repo / ".git").mkdir()
        (self.vault.repo / "vault").mkdir(parents=True, exist_ok=True)
        (self.vault.repo / "vault" / "note.txt").write_text("data")
        calls = []

        class FakeResult:
            def __init__(self, returncode):
                self.returncode = returncode
                self.stdout = ""
                self.stderr = ""

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "diff" in cmd:
                return FakeResult(1)
            return FakeResult(0)

        with mock.patch.object(ideas.subprocess, "run", side_effect=fake_run):
            ok = self.vault.sync_repo("new", enabled=True)

        self.assertTrue(ok)
        commit_call = [cmd for cmd in calls if "commit" in cmd]
        self.assertEqual(len(commit_call), 1)
        self.assertIn("add idea", commit_call[0])
        self.assertEqual(commit_call[0][-2:], ["--", "vault"])
        push_call = [cmd for cmd in calls if cmd[:3] == ["git", "-C", str(self.vault.repo)] and "push" in cmd]
        self.assertTrue(any("push" in cmd for cmd in calls))

    def test_sync_repo_skips_when_disabled_or_no_changes(self):
        self.vault.repo.mkdir(parents=True, exist_ok=True)
        self.vault.repo.joinpath(".git").mkdir()
        with mock.patch.object(ideas.subprocess, "run") as fake_run:
            self.assertFalse(self.vault.sync_repo("new", enabled=False))
        self.assertFalse(fake_run.called)

    def test_capture_ignores_self_dependency_in_update(self):
        existing = self.vault.create_note(title="Audio interface", body="Old")
        audio = self.root / "voice.wav"
        audio.write_bytes(b"audio")
        pipeline = FakeCapture(
            self.vault,
            self.config,
            result={
                "actions": [
                    {
                        "action": "update",
                        "slug": "audio-interface",
                        "mode": "append",
                        "title": "Audio interface",
                        "summary": "S.",
                        "status": "seed",
                        "tags": [],
                        "depends_on": ["audio-interface"],
                        "body": "More",
                    }
                ]
            },
        )
        notes = pipeline.run(audio, assume_yes=True, sync=False)
        updated = self.vault.get_note(existing.slug)
        self.assertEqual(updated.depends_on, [])

    def test_capture_rejects_slug_on_create_action(self):
        pipeline = ideas.CapturePipeline(self.vault, self.config)
        item = {"action": "create", "slug": "foo", "title": "T", "body": "B"}
        with self.assertRaisesRegex(ideas.IdeasError, "create action.*must not include slug"):
            pipeline._normalize_action(item, 1)

    def test_capture_apply_creates_then_update_depends_on_it(self):
        audio = self.root / "voice.wav"
        audio.write_bytes(b"audio")
        pipeline = FakeCapture(
            self.vault,
            self.config,
            result={
                "actions": [
                    {
                        "action": "create",
                        "title": "First idea",
                        "summary": "S.",
                        "status": "seed",
                        "tags": [],
                        "depends_on": [],
                        "body": "B1",
                    },
                    {
                        "action": "create",
                        "title": "Second idea",
                        "summary": "S2.",
                        "status": "seed",
                        "tags": [],
                        "depends_on": ["First idea"],
                        "body": "B2",
                    },
                ]
            },
        )
        notes = pipeline.run(audio, assume_yes=True, sync=False)
        self.assertEqual(len(notes), 2)
        second = self.vault.get_note(notes[1].slug)
        first = self.vault.get_note(notes[0].slug)
        self.assertIn(first.slug, second.depends_on)

    def test_capture_applies_multi_action_plan_and_updates_existing_note(self):
        existing = self.vault.create_note(title="Audio interface", body="Old body", tags=["audio"])
        audio = self.root / "voice.wav"
        audio.write_bytes(b"audio")
        pipeline = FakeCapture(
            self.vault,
            self.config,
            result={
                "actions": [
                    {
                        "action": "update",
                        "slug": "audint",
                        "mode": "append",
                        "title": "Audio interface",
                        "summary": "More detail.",
                        "status": "developing",
                        "tags": ["recording"],
                        "depends_on": [],
                        "body": "New detail.",
                    },
                    {
                        "action": "create",
                        "title": "Second idea",
                        "summary": "Another one.",
                        "status": "seed",
                        "tags": ["extra"],
                        "depends_on": [],
                        "body": "Body two.",
                    },
                ]
            },
        )
        notes = pipeline.run(audio, assume_yes=True, sync=False)
        self.assertEqual(len(notes), 2)
        updated = self.vault.get_note(existing.slug)
        self.assertIn("Old body", updated.body)
        self.assertIn("New detail.", updated.body)
        self.assertIn("recording", updated.tags)
        self.assertTrue(any(note.title == "Second idea" for note in notes))

    def test_capture_requires_yes_in_noninteractive_mode(self):
        audio = self.root / "voice.wav"
        audio.write_bytes(b"audio")
        pipeline = FakeCapture(self.vault, self.config)
        with mock.patch.object(ideas.sys, "stdin") as fake_stdin:
            fake_stdin.isatty.return_value = False
            with self.assertRaisesRegex(ideas.IdeasError, "--yes"):
                pipeline.run(audio, assume_yes=False, sync=False)
        self.assertTrue(audio.exists())
        self.assertEqual(self.vault.all_notes(), {})

    def test_operation_lock_serializes_threads(self):
        first_inside = threading.Event()
        release_first = threading.Event()
        second_inside = threading.Event()

        def first_operation():
            with self.vault.operation_lock():
                first_inside.set()
                release_first.wait(2)

        def second_operation():
            first_inside.wait(2)
            with self.vault.operation_lock():
                second_inside.set()

        first = threading.Thread(target=first_operation)
        second = threading.Thread(target=second_operation)
        first.start()
        second.start()
        self.assertTrue(first_inside.wait(1))
        self.assertFalse(second_inside.wait(0.05))
        release_first.set()
        self.assertTrue(second_inside.wait(1))
        first.join(1)
        second.join(1)


if __name__ == "__main__":
    unittest.main()
