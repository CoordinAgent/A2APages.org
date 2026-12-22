"""Offline tests for tools/merge_listings.py: which pull requests it merges, comments on, waits for, or leaves to a person."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import merge_listings as m  # noqa: E402

PR = {"draft": False, "base": {"ref": "main"}}
ONE = [{"filename": "agents/foo-abc123.json", "status": "added", "sha": "b1"}]
BLOB = {"path": "agents/foo-abc123.json", "type": "blob", "mode": "100644", "size": 300, "sha": "b1"}
RUN = {"id": 5, "path": m.WORKFLOW_PATH, "event": "pull_request", "status": "completed", "conclusion": "success",
       "created_at": "2026-12-22T02:00:00Z"}
GOOD_JOBS = lambda _id: [{"steps": [{"name": m.LISTING_STEP, "conclusion": "success"}]}]  # noqa: E731


class DecideTests(unittest.TestCase):
    def test_one_new_listing_that_passed_merges(self):
        self.assertEqual(m.decide(PR, ONE, 1, BLOB, "success")[0], "merge")

    def test_failed_check_gets_a_comment_not_a_merge(self):
        self.assertEqual(m.decide(PR, ONE, 1, BLOB, "failure")[0], "fail")

    def test_unfinished_check_waits(self):
        self.assertEqual(m.decide(PR, ONE, 1, BLOB, None)[0], "wait")

    def test_a_held_check_run_goes_to_a_person(self):
        self.assertEqual(m.decide(PR, ONE, 1, BLOB, "action_required")[0], "person")

    def test_anything_but_one_new_plain_listing_goes_to_a_person_even_when_the_check_passed(self):
        bad_names = ["README.md", ".github/workflows/checks.yml", "tools/check_listing.py", "agents/sub/foo.json", "agents/../x.json",
                     "agents/foo.json\n", "agents/foo.JSON"]
        for name in bad_names:
            self.assertEqual(m.decide(PR, [{"filename": name, "status": "added"}], 1, BLOB, "success")[0], "person", name)
        for status in ("modified", "removed", "renamed"):
            self.assertEqual(m.decide(PR, [{"filename": "agents/foo.json", "status": status}], 1, BLOB, "success")[0], "person", status)
        self.assertEqual(m.decide({**PR, "draft": True}, ONE, 1, BLOB, "success")[0], "person")
        self.assertEqual(m.decide({**PR, "base": {"ref": "other"}}, ONE, 1, BLOB, "success")[0], "person")
        self.assertEqual(m.decide(PR, ONE + ONE, 2, BLOB, "success")[0], "person")
        self.assertEqual(m.decide(PR, ONE, 101, BLOB, "success")[0], "person")
        self.assertEqual(m.decide(PR, [], 0, None, "success")[0], "person")

    def test_a_link_or_a_large_file_is_not_a_listing(self):
        self.assertEqual(m.decide(PR, ONE, 1, {**BLOB, "mode": "120000"}, "success")[0], "person")
        self.assertEqual(m.decide(PR, ONE, 1, {**BLOB, "mode": "100755"}, "success")[0], "person")
        self.assertEqual(m.decide(PR, ONE, 1, {**BLOB, "size": 10**6}, "success")[0], "person")
        self.assertEqual(m.decide(PR, ONE, 1, {**BLOB, "sha": "other"}, "success")[0], "person")
        self.assertEqual(m.decide(PR, ONE, 1, {k: v for k, v in BLOB.items() if k != "size"}, "success")[0], "person")
        self.assertEqual(m.decide(PR, ONE, 1, None, "success")[0], "person")


class VerdictTests(unittest.TestCase):
    def test_success_needs_the_listing_step_to_have_succeeded(self):
        self.assertEqual(m.check_verdict([RUN], GOOD_JOBS), "success")
        skipped = lambda _id: [{"steps": [{"name": m.LISTING_STEP, "conclusion": "skipped"}]}]  # noqa: E731
        self.assertEqual(m.check_verdict([RUN], skipped), "failure")
        self.assertEqual(m.check_verdict([RUN], lambda _id: []), "failure")

    def test_newest_run_decides_and_a_new_unfinished_run_fails_closed(self):
        old_fail = {**RUN, "id": 1, "conclusion": "failure", "created_at": "2026-12-22T01:00:00Z"}
        self.assertEqual(m.check_verdict([old_fail, RUN], GOOD_JOBS), "success")
        queued = {**RUN, "id": 9, "status": "queued", "conclusion": None, "created_at": "2026-12-22T03:00:00Z"}
        self.assertIsNone(m.check_verdict([RUN, queued], GOOD_JOBS))

    def test_other_workflows_and_events_are_ignored(self):
        other = {**RUN, "path": ".github/workflows/evil.yml"}
        push = {**RUN, "event": "push"}
        self.assertIsNone(m.check_verdict([other, push], GOOD_JOBS))

    def test_a_held_run_is_action_required(self):
        held = {**RUN, "status": "completed", "conclusion": "action_required"}
        self.assertEqual(m.check_verdict([held], GOOD_JOBS), "action_required")


def fake_github(calls, files, runs_conclusion="success", comments=None):
    def fake(*args, payload=None):
        path = args[-1]
        calls.append((args, payload))
        if "page=" in path:
            if "page=2" in path:
                return {} if "/actions/" in path else []
            if "/pulls?" in path:
                return [{"number": 1}]
            if "/comments" in path:
                return comments or []
            if "/actions/runs?" in path:
                return {"workflow_runs": [{**RUN, "head_sha": "abc", "conclusion": runs_conclusion,
                                                      "pull_requests": [{"number": 1, "base": {"sha": "basesha"}}]}]}
            if "/jobs" in path:
                return {"jobs": GOOD_JOBS(0)}
        if path == "user":
            return {"login": "bot"}
        if path.endswith("/pulls/1"):
            return {"number": 1, "title": "listing", "draft": False, "base": {"ref": "main"}, "head": {"sha": "abc"}, "mergeable": True}
        if path.endswith("/commits/main"):
            return {"sha": "basesha"}
        if "/compare/" in path:
            return {"status": "ahead", "files": files}
        if "/git/trees/" in path:
            return {"truncated": False, "tree": [BLOB]}
        return None
    return fake


class PagingTests(unittest.TestCase):
    def test_every_page_is_read(self):
        original = m.gh
        m.gh = lambda path, payload=None: [{"n": i} for i in range(100)] if path.endswith("page=1") else [{"n": 100}]
        try:
            self.assertEqual(len(m.gh_all("repos/R/pulls?state=open")), 101)
        finally:
            m.gh = original


class RunTests(unittest.TestCase):
    def run_with(self, fake, dry=False):
        original = m.gh
        m.gh = fake
        try:
            return m.run("R", dry)
        finally:
            m.gh = original

    def test_merge_is_pinned_to_the_judged_head_and_compares_against_the_exact_base(self):
        calls = []
        report = self.run_with(fake_github(calls, ONE))
        merges = [(a, p) for a, p in calls if "-X" in a and a[-4].endswith("/merge") or (a[0].endswith("/merge") and "PUT" in a)]
        self.assertEqual(len(merges), 1)
        self.assertEqual(merges[0][1]["sha"], "abc")
        self.assertTrue(any("/compare/basesha...abc" in a[-1] for a, _ in calls))
        self.assertIn("merge", report[0])

    def test_a_listing_plus_a_workflow_change_is_never_merged(self):
        calls = []
        self.run_with(fake_github(calls, ONE + [{"filename": ".github/workflows/checks.yml", "status": "modified"}]))
        self.assertFalse([a for a, _ in calls if any("/merge" in x for x in a)])

    def test_a_failure_is_commented_once_by_us(self):
        calls = []
        self.run_with(fake_github(calls, ONE, "failure"))
        self.assertEqual(len([a for a, _ in calls if "POST" in a]), 1)
        calls.clear()
        self.run_with(fake_github(calls, ONE, "failure", comments=[{"body": m.MARKER, "user": {"login": "bot"}}]))
        self.assertFalse([a for a, _ in calls if "POST" in a])
        calls.clear()
        self.run_with(fake_github(calls, ONE, "failure", comments=[{"body": m.MARKER, "user": {"login": "stranger"}}]))
        self.assertEqual(len([a for a, _ in calls if "POST" in a]), 1)

    def test_a_held_run_is_never_approved(self):
        calls = []
        report = self.run_with(fake_github(calls, ONE, "action_required"))
        self.assertFalse([a for a, _ in calls if any("approve" in x for x in a)])
        self.assertIn("person", report[0])

    def test_a_run_for_another_request_or_base_does_not_count(self):
        calls = []
        base = fake_github(calls, ONE)

        def other(*args, payload=None):
            answer = base(*args, payload=payload)
            if isinstance(answer, dict) and "workflow_runs" in answer:
                answer["workflow_runs"][0]["pull_requests"] = [{"number": 2, "base": {"sha": "basesha"}}]
            return answer
        report = self.run_with(other)
        self.assertFalse([a for a, _ in calls if any("/merge" in x for x in a)])
        self.assertIn("wait", report[0])

    def test_main_moving_before_the_merge_stops_it(self):
        calls = []
        base = fake_github(calls, ONE)
        seen = []

        def moving(*args, payload=None):
            if args[-1].endswith("/commits/main"):
                seen.append(1)
                return {"sha": "basesha" if len(seen) == 1 else "newer"}
            return base(*args, payload=payload)
        report = self.run_with(moving)
        self.assertFalse([a for a, _ in calls if any("/merge" in x for x in a)])
        self.assertIn("wait", report[0])

    def test_an_incomplete_tree_is_left_to_a_person(self):
        calls = []
        base = fake_github(calls, ONE)

        def truncated(*args, payload=None):
            if "/git/trees/" in args[-1]:
                return {"truncated": True, "tree": [BLOB]}
            return base(*args, payload=payload)
        self.assertIn("person", self.run_with(truncated)[0])

    def test_dry_run_changes_nothing(self):
        calls = []
        self.run_with(fake_github(calls, ONE), dry=True)
        self.assertFalse([a for a, _ in calls if "-X" in a])

    def test_an_error_on_one_request_does_not_stop_the_pass(self):
        def fake(*args, payload=None):
            if args[-1].endswith("page=1"):
                return [{"number": 1}, {"number": 2}]
            if args[-1] == "user":
                return {"login": "bot"}
            raise RuntimeError("boom")
        report = self.run_with(fake)
        self.assertEqual(len(report), 2)
        self.assertIn("error", report[1])


if __name__ == "__main__":
    unittest.main()
