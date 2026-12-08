"""Remembers how far a project's run got, so a stopped run continues where it left off.

One JSON file per project in .checkpoints/:
    {"max": 2000, "done_steps": ["jira", ...], "done_prs": {"commits": [11500, 11499, ...], ...}}
"""

import json
from pathlib import Path


class Checkpoint:
    def __init__(self, path, max_items, restart=False):
        self.path = Path(path)
        self.path.parent.mkdir(exist_ok=True)
        self.state = {"max": max_items, "done_steps": [], "done_prs": {}}
        if not restart and self.path.exists():
            saved = json.loads(self.path.read_text())
            if saved["max"] == max_items:  # another --max means another amount of data: start again
                self.state = saved

    def step_done(self, step):
        return step in self.state["done_steps"]

    def mark_step(self, step):
        self.state["done_steps"].append(step)
        self._save()

    def done_prs(self, step):
        return set(self.state["done_prs"].get(step, []))

    def mark_pr(self, step, number):
        self.state["done_prs"].setdefault(step, []).append(number)
        self._save()

    def _save(self):
        self.path.write_text(json.dumps(self.state))
