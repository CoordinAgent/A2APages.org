import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import check_listing  # noqa: E402


class Shape(unittest.TestCase):
    def test_good_listing_has_no_problems(self):
        data = {k: "https://a2a-registry.org/x" if k.endswith("_url") else "Name" for k in check_listing.REQUIRED}
        data["card_url"] = "https://agent.example/.well-known/agent-card.json"
        self.assertEqual(check_listing.problems(data), [])

    def test_missing_and_unknown_fields_are_named(self):
        found = check_listing.problems({"name": "", "colour": "red"})
        self.assertTrue(any("'name'" in line for line in found))
        self.assertTrue(any("'colour'" in line for line in found))

    def test_card_address_must_be_https(self):
        data = dict.fromkeys(check_listing.REQUIRED, "x")
        data["card_url"] = "http://agent.example/card.json"
        self.assertTrue(any("https" in line for line in check_listing.problems(data)))


if __name__ == "__main__":
    unittest.main()
