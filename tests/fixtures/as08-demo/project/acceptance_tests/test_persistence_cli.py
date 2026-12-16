import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CLI = PROJECT_ROOT / "task_cli.py"


class TaskPersistenceAcceptanceTests(unittest.TestCase):
    def run_cli(self, path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), "--file", str(path), *arguments],
            cwd=PROJECT_ROOT,
            text=True,
            capture_output=True,
            check=False,
            timeout=5,
        )

    def test_cli_persists_add_complete_and_filters_across_processes(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "tasks.json"
            added = self.run_cli(path, "add", "  Preparar demo  ")
            self.assertEqual(added.returncode, 0, added.stderr)
            task = json.loads(added.stdout)
            self.assertTrue(task["id"])
            self.assertEqual(task["title"], "Preparar demo")
            self.assertFalse(task["completed"])

            listed = self.run_cli(path, "list", "--filter", "open")
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertEqual(json.loads(listed.stdout), [task])

            completed = self.run_cli(path, "complete", task["id"])
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue(json.loads(completed.stdout)["completed"])

            done = self.run_cli(path, "list", "--filter", "done")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)[0]["id"], task["id"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))[0]["id"], task["id"])

    def test_invalid_store_is_reported_without_replacing_its_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "tasks.json"
            original = b"not-json\n"
            path.write_bytes(original)
            result = self.run_cli(path, "list")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
