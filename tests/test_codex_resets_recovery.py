import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


crc = load("recovery_crc", ROOT / "bin" / "codex-resets-check")
gather = load("recovery_gather", ROOT / "bin" / "coding-gather")


def bar(count=0, credits=None):
    return [{
        "provider": "codex",
        "usage": {
            "secondary": {
                "usedPercent": 10,
                "windowMinutes": 10080,
                "resetsAt": "2099-01-08T01:08:35Z",
            },
            "codexResetCredits": {"availableCount": count, "credits": credits or []},
        },
    }]


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.state = self.dir / "state" / "credits.json"
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for key in ("CODEX_RESETS_NOW", "CODEX_RESETS_USAGE_JSON"):
            os.environ.pop(key, None)

    def run_checker(self, usage, extra=(), codexbar=None):
        out = io.StringIO()
        with mock.patch.object(crc, "run_live_usage", return_value=usage), \
             mock.patch.object(crc, "fetch_codexbar", return_value=codexbar), \
             redirect_stdout(out):
            rc = crc.run(["--json", "--state", str(self.state), *extra])
        return rc, json.loads(out.getvalue())

    def run_gather(self):
        out = io.StringIO()
        with mock.patch.object(gather, "_load_checker", return_value=crc), \
             mock.patch.object(crc, "DEFAULT_STATE", self.state), \
             mock.patch.object(crc, "run_live_usage", return_value=None), \
             mock.patch.object(crc, "fetch_codexbar", return_value=None), \
             mock.patch.object(crc, "USAGE_GLOBS", ()), \
             mock.patch.object(gather, "STATE_DIR", self.dir / "gather"), \
             redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = gather.run(["--json", "--no-underpace", "--no-brief-items", "--no-fs-poller"])
        return rc, json.loads(out.getvalue())

    def test_codexbar_array(self):
        u = crc.extract_codex_usage(bar(0), "codexbar")
        self.assertEqual(u["available_count"], 0)
        self.assertEqual(u["used_percent"], 10)
        self.assertTrue(crc._is_weekly(u["windows"][0]))

    def test_creates_private_empty_state_from_zero(self):
        u = {"provider": "codex", "used_percent": 10.0, "windows": [],
             "available_count": 0, "source": "aiuse --json", "error": None}
        rc, data = self.run_checker(u, ["--write-state"])
        self.assertEqual(rc, 0)
        self.assertTrue(data["state_initialized"])
        self.assertEqual(json.loads(self.state.read_text())["credits"], [])
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o600)

    def test_new_credit_expiry_is_imported_later(self):
        self.run_checker(crc.extract_codex_usage(bar(0), "codexbar usage --provider codex"), ["--write-state"])
        u = {"provider": "codex", "used_percent": 10.0, "windows": [],
             "available_count": 1, "source": "aiuse --json", "error": None}
        detail = crc.extract_codex_usage(
            bar(1, [{"id": "credit-1", "status": "available", "expires_at": "2099-01-15T20:00:00Z"}]),
            "codexbar usage --provider codex")
        self.run_checker(u, ["--write-state"], detail)
        self.run_checker(u, ["--write-state"], detail)
        credits = json.loads(self.state.read_text())["credits"]
        self.assertEqual(len(credits), 1)
        self.assertEqual(credits[0]["expires_at"], "2099-01-15T20:00:00Z")

    def test_manual_credit_is_not_duplicated(self):
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"credits": [{
            "id": "2099-01-15T20:00:00Z", "expires_at": "2099-01-15T20:00:00Z",
            "status": "unused", "source": "operator"}]}))
        u = crc.extract_codex_usage(
            bar(1, [{"id": "credit-1", "status": "available", "expires_at": "2099-01-15T20:00:00Z"}]),
            "codexbar usage --provider codex")
        self.run_checker(u, ["--write-state"])
        credits = json.loads(self.state.read_text())["credits"]
        self.assertEqual(len(credits), 1)
        self.assertEqual(credits[0]["source"], "operator")

    def test_read_only_and_fake_clock_do_not_create_state(self):
        u = crc.extract_codex_usage(bar(0), "codexbar usage --provider codex")
        for args in ([], ["--write-state", "--now", "2026-12-31T12:00:00-05:00"]):
            with self.assertRaises(SystemExit):
                self.run_checker(u, args)
            self.assertFalse(self.state.exists())

    def test_gather_reports_unknown_without_inventing_state(self):
        rc, data = self.run_gather()
        self.assertEqual(rc, 0)
        self.assertIsNone(data["codex_resets"]["available_credits"])
        self.assertIn("unknown / missing", data["markdown"])
        self.assertFalse(self.state.exists())

    def test_corrupt_state_is_preserved(self):
        self.state.parent.mkdir()
        self.state.write_text("{broken")
        rc, data = self.run_gather()
        self.assertEqual(rc, 0)
        self.assertIn("unknown / missing", data["markdown"])
        self.assertEqual(self.state.read_text(), "{broken")

    def test_stale_cached_usage_does_not_initialize(self):
        u = crc.extract_codex_usage(bar(0), "/tmp/old-snapshot.json")
        with self.assertRaises(SystemExit):
            self.run_checker(u, ["--write-state"])
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
