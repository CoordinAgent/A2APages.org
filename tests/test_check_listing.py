import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import check_agent_card  # noqa: E402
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

    def test_note_must_be_text(self):
        data = {"name": "A", "card_url": "https://agent.example/c.json", "note": ["x"]}
        self.assertTrue(any("'note'" in line for line in check_listing.problems(data)))


class CardReading(unittest.TestCase):
    def test_null_or_wrong_typed_fields_do_not_raise(self):
        for card in ({"supportedInterfaces": None}, {"skills": None, "url": "https://a.example/x"}, {"supportedInterfaces": [None, 3, {"url": 5}]},
                     {"provider": ["x"], "securitySchemes": {"a": 1}}, {"skills": "x", "supportedInterfaces": "y"}):
            found = check_agent_card.read_card(card, "https://a.example/card.json")
            self.assertIn("missing_fields", found)

    def test_check_never_raises_on_a_bad_card(self):
        original = check_agent_card.fetch
        check_agent_card.fetch = lambda url: {"status": 200, "type": "application/json", "final": url, "cut": False,
                                              "body": b'{"supportedInterfaces": null, "name": "x"}'}
        try:
            self.assertTrue(check_agent_card.check("https://a.example/card.json")["valid_json"] in (True, False))
        finally:
            check_agent_card.fetch = original


class Rebinding(unittest.TestCase):
    def test_a_name_that_turns_private_after_the_first_look_is_not_connected_to(self):
        answers = iter([[(2, 1, 6, "", ("93.184.216.34", 443))]])
        original = check_agent_card.socket.getaddrinfo

        def flipping(host, port, proto=0):
            return next(answers, [(2, 1, 6, "", ("127.0.0.1", 443))])
        check_agent_card.socket.getaddrinfo = flipping
        try:
            got = check_agent_card.fetch("https://rebind.example/card.json")
        finally:
            check_agent_card.socket.getaddrinfo = original
        self.assertNotIn("body", got)
        self.assertIn("non-public", got.get("error", ""))


if __name__ == "__main__":
    unittest.main()
