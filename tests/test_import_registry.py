"""Offline tests for tools/import_registry.py: which registry entries become listing files, and what the files hold."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import import_registry as ir  # noqa: E402


def item(name="Nexora", url="https://nexora.example/agent-card.json", status="ACTIVE"):
    return {"displayName": name, "manifestUrl": url, "status": status}


class ListingTests(unittest.TestCase):
    def test_a_good_entry_becomes_a_listing_with_only_name_address_and_note(self):
        listing = ir.listing_for(item())
        self.assertEqual(set(listing), {"name", "card_url", "note"})
        self.assertEqual(listing["note"], ir.NOTE)

    def test_bad_entries_are_left_out(self):
        for bad in (item(status="INACTIVE"), item(url="http://x.example/c.json"), item(url=None), item(url="https://x.example/a b"), item(name=""),
                    item(name=None), {"manifestUrl": "https://x.example/c.json"}):
            self.assertIsNone(ir.listing_for(bad), bad)

    def test_a_long_name_is_cut_to_the_limit(self):
        self.assertLessEqual(len(ir.listing_for(item(name="N" * 300))["name"]), 80)

    def test_file_names_match_the_existing_shape(self):
        name = ir.file_name("A2A Cards Registry", "https://a2acards.com/.well-known/agent-card.json")
        self.assertEqual(name, "a2a-cards-registry-e8b397.json")
        self.assertTrue(ir.file_name("???", "https://x.example/c.json").startswith("agent-"))


class BatchTests(unittest.TestCase):
    def test_already_listed_and_repeated_addresses_are_skipped_and_the_limit_holds(self):
        registry = [item("A", "https://a.example/c.json"), item("B", "https://b.example/c.json"), item("B again", "https://b.example/c.json"),
                    item("C", "https://c.example/c.json"), item("D", "https://d.example/c.json")]
        got = ir.new_listings(registry, {"https://a.example/c.json"}, 2)
        self.assertEqual([listing["card_url"] for _, listing in got], ["https://b.example/c.json", "https://c.example/c.json"])

    def test_an_entry_that_is_not_an_object_does_not_stop_the_batch(self):
        got = ir.new_listings([None, "x", 3, item()], set(), 10)
        self.assertEqual(len(got), 1)


if __name__ == "__main__":
    unittest.main()
