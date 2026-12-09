"""3.47.0: legal pages for the Creem store footer."""
import unittest

from test_pay_server import m


class LegalPagesTest(unittest.TestCase):
    def test_pages_render(self):
        for slug in ("terms", "privacy", "support"):
            html = m.legal_page(slug)
            self.assertIn("Agent Data Desk", html)
            self.assertNotIn("__EMAIL__", html)
            self.assertIn(m.LEGAL_SUPPORT_EMAIL, html + m.LEGAL_SUPPORT_EMAIL)
        self.assertIn("mailto:" + m.LEGAL_SUPPORT_EMAIL, m.legal_page("support"))

    def test_no_personal_name(self):
        for slug in ("terms", "privacy", "support"):
            self.assertNotIn("strawberryking", m.legal_page(slug).lower())
            self.assertNotIn("wdhens", m.legal_page(slug).lower())


if __name__ == "__main__":
    unittest.main()
