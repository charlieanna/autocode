"""The Codex billing refusal (autocode_codex_settings.billing_refusal) names a fix a person can take."""

import unittest

import autocode_codex_settings as codex_settings


class BillingRefusalTests(unittest.TestCase):
    def test_a_key_in_the_environment_names_a_fix_for_every_client(self):
        # The fix said "then restart VS Code" after the extension was retired (2026-11-30): a person
        # starting AutoCode from their own agent or a shell was told to restart an editor they may not use.
        refusal = codex_settings.billing_refusal({"auth_mode": "ChatGPT", "environment_auth_present": True})
        self.assertIn("OPENAI_API_KEY", refusal)
        self.assertNotIn("VS Code", refusal)
        self.assertIn("start AutoCode again from a new shell or agent session", refusal)

    def test_a_chatgpt_login_with_nothing_else_is_accepted(self):
        self.assertIsNone(codex_settings.billing_refusal({"auth_mode": "ChatGPT"}))


if __name__ == "__main__":
    unittest.main()
