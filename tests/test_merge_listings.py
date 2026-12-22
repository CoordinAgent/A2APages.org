"""Offline tests for tools/merge_listings.py: which pull requests it merges, comments on, waits for, or leaves to a person."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import merge_listings as m  # noqa: E402

ONE = [{"filename": "agents/foo-abc123.json", "status": "added"}]


class DecideTests(unittest.TestCase):
    def test_one_new_listing_that_passed_merges(self):
        self.assertEqual(m.decide({"draft": False}, ONE, "success")[0], "merge")

    def test_failed_check_gets_a_comment_not_a_merge(self):
        self.assertEqual(m.decide({"draft": False}, ONE, "failure")[0], "fail")

    def test_unfinished_check_waits(self):
        self.assertEqual(m.decide({"draft": False}, ONE, None)[0], "wait")

    def test_anything_but_one_new_listing_goes_to_a_person_even_when_the_check_passed(self):
        cases = [
            ({"draft": True}, ONE),
            ({"draft": False}, ONE + [{"filename": "README.md", "status": "modified"}]),
            ({"draft": False}, [{"filename": ".github/workflows/checks.yml", "status": "modified"}]),
            ({"draft": False}, [{"filename": "tools/check_listing.py", "status": "modified"}]),
            ({"draft": False}, [{"filename": "agents/foo.json", "status": "modified"}]),
            ({"draft": False}, [{"filename": "agents/foo.json", "status": "removed"}]),
            ({"draft": False}, [{"filename": "agents/sub/foo.json", "status": "added"}]),
            ({"draft": False}, [{"filename": "agents/../x.json", "status": "added"}]),
            ({"draft": False}, []),
        ]
        for pr, files in cases:
            self.assertEqual(m.decide(pr, files, "success")[0], "person", files)


class CheckTests(unittest.TestCase):
    def test_newest_checks_run_decides(self):
        runs = [{"name": "checks", "status": "completed", "conclusion": "failure", "started_at": "2026-12-22T01:00:00Z"},
                {"name": "checks", "status": "completed", "conclusion": "success", "started_at": "2026-12-22T02:00:00Z"},
                {"name": "other", "status": "completed", "conclusion": "failure", "started_at": "2026-12-22T03:00:00Z"}]
        self.assertEqual(m.check_conclusion(runs), "success")

    def test_running_or_missing_check_is_none(self):
        self.assertIsNone(m.check_conclusion([]))
        self.assertIsNone(m.check_conclusion([{"name": "checks", "status": "in_progress", "conclusion": None, "started_at": "2026-12-22T01:00:00Z"}]))


class RunTests(unittest.TestCase):
    def test_only_the_merge_verdict_calls_merge_and_a_failure_is_commented_once(self):
        calls = []
        prs = [{"number": 1, "title": "good", "draft": False, "head": {"sha": "a"}},
               {"number": 2, "title": "bad", "draft": False, "head": {"sha": "b"}},
               {"number": 3, "title": "odd", "draft": False, "head": {"sha": "c"}}]

        def fake(*args, payload=None):
            path = args[0]
            calls.append((path.split("?")[0], args[1:] and args[2] if len(args) > 2 else None))
            if path.startswith("repos/R/pulls?"):
                return prs
            if "/pulls/3/files" in path:
                return [{"filename": "README.md", "status": "modified"}]
            if "/files" in path:
                return ONE
            if "check-runs" in path:
                conclusion = "success" if "/a/" in path else "failure"
                return {"check_runs": [{"name": "checks", "status": "completed", "conclusion": conclusion, "started_at": "x"}]}
            if path.endswith("/comments?per_page=100"):
                return [{"body": m.MARKER}] if any("comments" in c[0] and c[1] == "POST" for c in calls) else []
            return None
        original = m.gh
        m.gh = fake
        try:
            report = m.run("R", dry=False)
            m.run("R", dry=False)
        finally:
            m.gh = original
        merges = [c for c in calls if c[0].endswith("/pulls/1/merge")]
        self.assertEqual(len(merges), 2)                      # merged on each pass in this fake; the real PR closes after the first
        self.assertFalse([c for c in calls if c[0].endswith("/pulls/3/merge") or c[0].endswith("/pulls/2/merge")])
        self.assertEqual(len([c for c in calls if c[0].endswith("/issues/2/comments") and c[1] == "POST"]), 1)
        self.assertIn("person", report[2])

    def test_a_held_check_run_is_approved_only_for_the_one_listing_shape(self):
        calls = []

        def fake(*args, payload=None):
            calls.append(args)
            path = args[0]
            if path.startswith("repos/R/pulls?"):
                return [{"number": 1, "title": "newcomer", "draft": False, "head": {"sha": "a"}},
                        {"number": 2, "title": "changes the check", "draft": False, "head": {"sha": "b"}}]
            if "/pulls/2/files" in path:
                return [{"filename": ".github/workflows/checks.yml", "status": "modified"}]
            if "/files" in path:
                return ONE
            if "check-runs" in path:
                return {"check_runs": []}
            if "actions/runs?" in path:
                return {"workflow_runs": [{"id": 77, "conclusion": "action_required"}]}
            return None
        original = m.gh
        m.gh = fake
        try:
            report = m.run("R", dry=False)
        finally:
            m.gh = original
        approved = [c for c in calls if c[0].endswith("/approve")]
        self.assertEqual([c[0] for c in approved], ["repos/R/actions/runs/77/approve"])
        self.assertIn("check run approved", report[0])
        self.assertIn("person", report[1])

    def test_dry_run_changes_nothing(self):
        calls = []

        def fake(*args, payload=None):
            calls.append(args)
            path = args[0]
            if path.startswith("repos/R/pulls?"):
                return [{"number": 1, "title": "good", "draft": False, "head": {"sha": "a"}}]
            if "/files" in path:
                return ONE
            if "check-runs" in path:
                return {"check_runs": [{"name": "checks", "status": "completed", "conclusion": "success", "started_at": "x"}]}
            return None
        original = m.gh
        m.gh = fake
        try:
            m.run("R", dry=True)
        finally:
            m.gh = original
        self.assertFalse([c for c in calls if "-X" in c])


if __name__ == "__main__":
    unittest.main()
