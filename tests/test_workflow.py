import unittest
from pathlib import Path

import yaml

WF = Path(__file__).parents[1] / ".github" / "workflows" / "hourly.yml"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.wf = yaml.safe_load(WF.read_text(encoding="utf-8"))
        self.on = self.wf.get("on", self.wf.get(True))  # YAML 1.1 reads bare `on` as True

    def test_hourly_cron(self):
        minute, hour, *rest = self.on["schedule"][0]["cron"].split()
        self.assertTrue(minute.isdigit())
        self.assertEqual((hour, rest), ("*", ["*", "*", "*"]))

    def test_uses_rolling_release_not_git_commits(self):
        # No workflow-wide permissions; only the fetch job may write (release upload).
        self.assertEqual(self.wf.get("permissions"), {})
        self.assertEqual(self.wf["jobs"]["fetch"]["permissions"].get("contents"), "write")
        runs = "\n".join(s.get("run", "") for s in self.wf["jobs"]["fetch"]["steps"])
        self.assertNotIn("git add", runs)
        self.assertNotIn("git commit", runs)
        self.assertNotIn("git push", runs)
        self.assertIn("gh release download data-latest", runs)
        self.assertIn("gh release upload data-latest data/global_pulse.db --clobber", runs)

    def test_runs_pipeline(self):
        runs = " ".join(s.get("run", "") for s in self.wf["jobs"]["fetch"]["steps"])
        self.assertIn("python -m gp run", runs)


if __name__ == "__main__":
    unittest.main()
