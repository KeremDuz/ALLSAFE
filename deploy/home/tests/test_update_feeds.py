"""Exercise deploy/server/update-feeds.sh with fake docker and curl commands."""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "deploy/server/update-feeds.sh"


def usable_bash() -> str | None:
    """A bash that can run this script by path (on Windows, Git Bash rather than WSL)."""
    candidate = shutil.which("bash")
    if candidate is None:
        return None
    try:
        probe = subprocess.run(
            [candidate, SCRIPT.as_posix(), "unknown-provider"],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return candidate if probe.returncode == 2 else None


BASH = usable_bash()

FAKE_DOCKER = """#!/usr/bin/env bash
if [[ $1 == ps ]]; then
  [[ -f "$FAKE_DIR/no-container" ]] || echo abc123
  exit 0
fi
if [[ $1 == exec ]]; then
  printf '%s\\n' "$*" >> "$FAKE_DIR/exec.log"
  echo "Warning snapshot updated (sgb): 10 domains, 2 IPs"
  exit "$(cat "$FAKE_DIR/exit-code" 2>/dev/null || echo 0)"
fi
exit 1
"""

FAKE_CURL = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_DIR/notify.log"
"""


@unittest.skipUnless(BASH, "a bash that can run the script by path is required")
class UpdateFeedsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.fake = base / "fake"
        self.bin = base / "bin"
        self.stacks = base / "stacks"
        for directory in (self.fake, self.bin, self.stacks):
            directory.mkdir()
        for name, body in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL)):
            path = self.bin / name
            path.write_text(body, encoding="utf-8", newline="\n")
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        (self.stacks / "notify.env").write_text(
            "NTFY_URL=https://ntfy.example/topic\n", encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_feed(self, provider: str, exit_code: int = 0) -> int:
        (self.fake / "exit-code").write_text(str(exit_code), encoding="utf-8")
        env = {
            **os.environ,
            "PATH": f"{self.bin.as_posix()}{os.pathsep}{os.environ.get('PATH', '')}",
            "FAKE_DIR": self.fake.as_posix(),
            "ALLSAFE_STACKS_DIR": self.stacks.as_posix(),
            "FEED_UPDATE_TIMEOUT": "20",
        }
        return subprocess.run(
            [BASH, SCRIPT.as_posix(), provider],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        ).returncode

    def notifications(self) -> list[str]:
        log = self.fake / "notify.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def test_each_provider_writes_its_own_snapshot(self) -> None:
        self.assertEqual(self.run_feed("certpl"), 0)
        self.assertEqual(self.run_feed("sgb"), 0)
        calls = (self.fake / "exec.log").read_text(encoding="utf-8")
        self.assertIn("--provider certpl --output /app/data/phishing-feed.json", calls)
        self.assertIn("--provider sgb --output /app/data/sgb-feed.json", calls)
        log = (self.stacks / ".cache/feed-sgb.log").read_text(encoding="utf-8")
        self.assertIn(" ok Warning snapshot updated (sgb)", log)
        self.assertEqual(self.notifications(), [])

    def test_unknown_provider_is_rejected(self) -> None:
        self.assertEqual(self.run_feed("openphish"), 2)
        self.assertFalse((self.fake / "exec.log").exists())

    def test_notifies_once_after_repeated_failures_and_once_on_recovery(self) -> None:
        for _ in range(4):
            self.assertEqual(self.run_feed("sgb", exit_code=1), 1)
        self.assertEqual(len(self.notifications()), 1)
        self.assertIn("Priority: high", self.notifications()[0])
        self.assertEqual(self.run_feed("sgb"), 0)
        self.assertEqual(len(self.notifications()), 2)
        self.assertEqual(
            (self.stacks / ".cache/feed-sgb.state").read_text(encoding="utf-8").strip(),
            "0",
        )

    def test_missing_container_counts_as_failure(self) -> None:
        (self.fake / "no-container").write_text("", encoding="utf-8")
        self.assertEqual(self.run_feed("certpl"), 1)
        self.assertFalse((self.fake / "exec.log").exists())
        log = (self.stacks / ".cache/feed-certpl.log").read_text(encoding="utf-8")
        self.assertIn("backend container is not running", log)


if __name__ == "__main__":
    unittest.main()
