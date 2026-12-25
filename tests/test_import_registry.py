"""Offline tests for tools/import_registry.py: which registry entries become listing files, what the files hold, and how a batch is written."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import import_registry as ir  # noqa: E402


def item(name="Nexora", url="https://nexora.example/agent-card.json", status="ACTIVE"):
    return {"displayName": name, "manifestUrl": url, "status": status}


class ListingTests(unittest.TestCase):
    def test_a_restricted_seller_gets_no_new_listing(self):
        self.assertIsNone(ir.listing_for(item(url="https://sanhaoyoung821208-x.example/card.json")))

    def test_a_removed_card_is_not_listed_again(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "removed.txt"
            self.assertEqual(ir.removed_cards(file), set())
            file.write_text("# asked to be removed\n" + item()["manifestUrl"] + "\n", encoding="utf-8")
            self.assertEqual(ir.new_listings([item()], ir.removed_cards(file), 5), [])

    def test_a_good_entry_becomes_a_listing_with_only_name_address_and_note(self):
        listing = ir.listing_for(item())
        self.assertEqual(set(listing), {"name", "card_url", "note"})
        self.assertEqual(listing["note"], ir.NOTE)

    def test_bad_entries_are_left_out_without_raising(self):
        bad_urls = ["http://x.example/c.json", None, 5, "https://x.example/a b", "https://[bad", "https:///nohost", "https://x.example:99999/c",
                    "https://x.example/c\x00", "https://x.example/" + "a" * 11000, ""]
        for url in bad_urls:
            self.assertIsNone(ir.listing_for(item(url=url)), url)
        for bad in (item(status="INACTIVE"), item(name=""), item(name=None), {"manifestUrl": "https://x.example/c.json"}):
            self.assertIsNone(ir.listing_for(bad), bad)

    def test_a_long_name_is_cut_to_the_limit(self):
        self.assertLessEqual(len(ir.listing_for(item(name="N" * 300))["name"]), 80)

    def test_file_names_match_the_existing_shape_and_differ_between_cards(self):
        name = ir.file_name("A2A Cards Registry", "https://a2acards.com/.well-known/agent-card.json", 6)
        self.assertEqual(name, "a2a-cards-registry-e8b397.json")
        self.assertTrue(ir.file_name("???", "https://x.example/c.json").startswith("agent-"))
        self.assertNotEqual(ir.file_name("Same", "https://a.example/c"), ir.file_name("Same", "https://b.example/c"))

    def test_two_cards_with_one_name_never_share_a_file(self):
        with tempfile.TemporaryDirectory() as folder:
            first = {"name": "Same", "card_url": "https://a.example/c", "note": ir.NOTE}
            second = {"name": "Same", "card_url": "https://b.example/c", "note": ir.NOTE}
            path = ir.free_path(Path(folder), "x", first)
            path.write_text(json.dumps(first), encoding="utf-8")
            other = ir.free_path(Path(folder), "x", second)
            self.assertNotEqual(path, other)
            self.assertFalse(other.exists())


class BatchTests(unittest.TestCase):
    def test_already_listed_and_repeated_addresses_are_skipped_and_the_limit_holds(self):
        registry = [item("A", "https://a.example/c.json"), item("B", "https://b.example/c.json"), item("B again", "https://b.example/c.json"),
                    item("C", "https://c.example/c.json"), item("D", "https://d.example/c.json")]
        got = ir.new_listings(registry, {"https://a.example/c.json"}, 2)
        self.assertEqual([listing["card_url"] for _, listing in got], ["https://b.example/c.json", "https://c.example/c.json"])

    def test_a_limit_of_zero_or_less_gives_an_empty_batch(self):
        for limit in (0, -1):
            self.assertEqual(ir.new_listings([item()], set(), limit), [])

    def test_an_entry_that_is_not_an_object_does_not_stop_the_batch(self):
        self.assertEqual(len(ir.new_listings([None, "x", 3, item()], set(), 10)), 1)

    def test_half_characters_in_a_name_or_address_are_skipped_and_do_not_break_the_batch(self):
        lone = "\ud800"
        for bad in (item(name="Bad" + lone), item(url="https://x.example/" + lone)):
            self.assertIsNone(ir.listing_for(bad))
        got = ir.new_listings([item("Good", "https://good.example/c.json"), item("Bad" + lone, "https://bad.example/c.json"),
                               item("Bad two", "https://bad.example/" + lone)], set(), 10)
        self.assertEqual([listing["name"] for _, listing in got], ["Good"])

    def test_one_bad_address_does_not_abort_the_batch(self):
        got = ir.new_listings([item("Bad", "https://[bad"), item("Good", "https://good.example/c.json")], set(), 10)
        self.assertEqual([listing["name"] for _, listing in got], ["Good"])


class RegistryReadTests(unittest.TestCase):
    ANSWER = {"agents": [item()], "total": 1}

    def read(self, cache_text, answer):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / "cache.json"
            if cache_text is not None:
                cache.write_text(cache_text, encoding="utf-8")
            reply = mock.MagicMock()
            reply.__enter__.return_value = reply
            reply.read.return_value = json.dumps(answer).encode()
            with mock.patch.object(ir.urllib.request, "urlopen", return_value=reply):
                got = ir.fetch_registry(cache)
            return got, cache.exists(), list(Path(folder).glob("*.tmp"))

    def test_a_damaged_or_empty_cache_is_read_again(self):
        for text in ("{not json", "[]", '"x"'):
            got, _, _ = self.read(text, self.ANSWER)
            self.assertEqual(len(got), 1, text)

    def test_the_cache_is_written_whole_and_leaves_no_temporary_file(self):
        _, exists, leftovers = self.read(None, self.ANSWER)
        self.assertTrue(exists)
        self.assertEqual(leftovers, [])

    def test_a_good_cache_is_used_without_asking_the_registry(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / "cache.json"
            cache.write_text(json.dumps([item()]), encoding="utf-8")
            with mock.patch.object(ir.urllib.request, "urlopen", side_effect=AssertionError("asked the registry")):
                self.assertEqual(len(ir.fetch_registry(cache)), 1)

    def test_unexpected_answers_are_errors(self):
        for answer in (["not", "an", "object"], {"agents": "x", "total": 1}, {"agents": [], "total": "many"}, {"total": 3},
                       {"agents": [], "total": True}, {"agents": [], "total": -1}):
            with self.assertRaises(ValueError, msg=answer):
                self.read(None, answer)


class SizeTests(unittest.TestCase):
    def test_a_page_over_the_size_limit_is_refused_before_parsing(self):
        reply = mock.MagicMock()
        reply.__enter__.return_value = reply
        reply.read.return_value = b"x" * (ir.MAX_PAGE_BYTES + 1)
        with mock.patch.object(ir.urllib.request, "urlopen", return_value=reply), self.assertRaises(ValueError):
            ir.fetch_registry(Path("/nonexistent/cache.json"))


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout


class EndToEndTests(unittest.TestCase):
    """A real git repository with a real remote, in a temporary folder."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.remote, self.repo = base / "remote.git", base / "work"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.remote))
        git(base, "clone", "-q", str(self.remote), str(self.repo))
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "user.email", "t@example.org")
        (self.repo / "agents").mkdir()
        (self.repo / "agents" / "keep.txt").write_text("x", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "start")
        git(self.repo, "push", "-q", "origin", "main")
        self.patches = [mock.patch.object(ir, "REPO", self.repo), mock.patch.object(ir, "LOCK_PATH", str(base / "lock")),
                        mock.patch.object(ir, "IDENT", ["-c", "user.name=CoordinAgent", "-c", "user.email=hello@coordinagent.org"]),
                        mock.patch.object(ir, "fetch_registry", return_value=[item(f"Agent {i}", f"https://a{i}.example/c.json") for i in range(5)])]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.temp.cleanup()

    def run_main(self, *extra):
        with mock.patch.object(sys, "argv", ["import_registry.py", *extra]):
            return ir.main()

    def remote_count(self):
        return int(git(self.remote, "rev-list", "--count", "main").strip())

    def test_a_batch_is_written_committed_and_pushed_once(self):
        self.run_main("--limit", "3")
        self.assertEqual(len(list((self.repo / "agents").glob("*.json"))), 3)
        self.assertEqual(self.remote_count(), 2)
        self.run_main("--limit", "3")
        self.assertEqual(len(list((self.repo / "agents").glob("*.json"))), 5)

    def test_a_dirty_checkout_is_refused_and_nothing_is_written(self):
        (self.repo / "agents" / "keep.txt").write_text("changed", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.run_main("--limit", "3")
        self.assertEqual(list((self.repo / "agents").glob("*.json")), [])

    def test_a_commit_left_by_a_failed_push_is_pushed_by_the_next_run(self):
        real = ir.git

        def failing(*args, **kwargs):
            if args[:1] == ("push",) and not getattr(failing, "done", False):
                failing.done = True
                raise subprocess.CalledProcessError(1, "git push")
            return real(*args, **kwargs)
        with mock.patch.object(ir, "git", failing), self.assertRaises(subprocess.CalledProcessError):
            self.run_main("--limit", "2")
        self.assertEqual(self.remote_count(), 1)
        self.run_main("--limit", "2")
        self.assertEqual(self.remote_count(), 3)

    def test_a_write_that_fails_halfway_leaves_no_file_behind(self):
        real = Path.open
        calls = {"n": 0}

        class Flaky:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.handle.close()

            def write(self, text):
                self.handle.write(text[:5])
                raise OSError("disk trouble")

        def opener(path, mode="r", *args, **kwargs):
            handle = real(path, mode, *args, **kwargs)
            if mode == "x":
                calls["n"] += 1
                if calls["n"] == 2:
                    return Flaky(handle)
            return handle
        with mock.patch.object(Path, "open", opener), self.assertRaises(OSError):
            self.run_main("--limit", "3")
        self.assertEqual(list((self.repo / "agents").glob("*.json")), [])
        self.run_main("--limit", "3")
        self.assertEqual(len(list((self.repo / "agents").glob("*.json"))), 3)

    def test_a_commit_that_is_not_the_importers_is_never_pushed(self):
        (self.repo / "unrelated.txt").write_text("x", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "unrelated")
        with self.assertRaises(RuntimeError):
            self.run_main("--limit", "0")
        self.assertEqual(self.remote_count(), 1)

    def test_dry_run_writes_nothing(self):
        self.run_main("--dry")
        self.assertEqual(list((self.repo / "agents").glob("*.json")), [])


if __name__ == "__main__":
    unittest.main()
