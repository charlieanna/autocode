"""Credentials must not leave the run directory in an export (#712)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import autocode_util as util
from autocode_github import Client


class RedactionTests(unittest.TestCase):
    def test_known_token_shapes_are_replaced(self):
        samples = (
            "token ghp_abcdefghijklmnopqrstuvwxyz123456",
            "key github_pat_ABCDEFGHIJKLMNOPQRSTUV",
            "sk-ant-oia0123456789abcdef",
            "sk-0123456789abcdefghijklmnopqrstuv",
            "AKIAIOSFODNN7EXAMPLE",
            "Authorization: Bearer ya29.a0AfH6SMBx",
            "api_key=AIzaSyA-very-long-google-key",
            "password: hunter2secret",
        )
        for sample in samples:
            with self.subTest(sample=sample):
                out = util.redact(sample)
                self.assertNotIn(sample.split()[-1] if " " in sample else sample, out)
                self.assertIn("[REDACTED]", out)

    def test_env_style_assignments_and_other_credential_shapes_are_replaced(self):
        # The shapes a provider log or a pasted environment actually carries:
        # an env-style name around the keyword, and credential formats the
        # provider-output redactor already knows (src/autocode/providers/env.py).
        secrets = (
            "sk-proj-" + "A" * 40,
            "sk-svcacct-" + "B" * 40,
            "AIza" + "C" * 35,
            "xoxb-123456789012-" + "d" * 12,
            "glpat-" + "e" * 20,
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0." + "f" * 30,
            "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "z" * 24,
            "s3cr3tpassword",
            "dXNlcjpwYXNzd29yZA==",
            "MIIE" + "g" * 40,
        )
        samples = (
            f"OPENAI_API_KEY={secrets[0]}",
            f"key {secrets[1]}",
            f"GOOGLE_API_KEY={secrets[2]}",
            f"slack {secrets[3]}",
            f"gitlab {secrets[4]}",
            f"jwt {secrets[5]}",
            f"aws_secret_access_key = {secrets[6]}",
            f"SOME_TOKEN={secrets[7]}",
            f'"api_key": "{secrets[7]}"',
            f"https://user:{secrets[8]}@example.com/path",
            f"Authorization: Basic {secrets[9]}",
            f"-----BEGIN RSA PRIVATE KEY-----\n{secrets[10]}\n-----END RSA PRIVATE KEY-----",
        )
        pairs = zip(samples, secrets[:8] + (secrets[7],) + secrets[8:], strict=True)
        for sample, secret in pairs:
            with self.subTest(sample=sample[:40]):
                out = util.redact(sample)
                self.assertNotIn(secret, out)
                self.assertIn("[REDACTED]", out)

    def test_prefixed_api_keys_and_key_assignments_are_replaced(self):
        # Well-known prefixed keys a pasted environment or provider log carries,
        # plus key assignments whose name has no api/secret/token segment.
        secrets = (
            "sk_live_" + "A" * 24,
            "rk_test_" + "B" * 24,
            "whsec_" + "C" * 32,
            "npm_" + "D" * 36,
            "hf_" + "E" * 34,
            "pypi-" + "F" * 40,
            "SG." + "G" * 22 + "." + "H" * 43,
            "dop_v1_" + "a" * 64,
            "I" * 44 + "==",
            "J" * 32,
        )
        samples = (
            f"stripe {secrets[0]}",
            f"stripe restricted {secrets[1]}",
            f"webhook signing {secrets[2]}",
            f"registry {secrets[3]}",
            f"huggingface {secrets[4]}",
            f"upload {secrets[5]}",
            f"mail {secrets[6]}",
            f"cloud {secrets[7]}",
            f"DefaultEndpointsProtocol=https;AccountName=x;AccountKey={secrets[8]};EndpointSuffix=y",
            f"private_key={secrets[9]}",
        )
        for sample, secret in zip(samples, secrets, strict=True):
            with self.subTest(sample=sample[:40]):
                out = util.redact(sample)
                self.assertNotIn(secret, out)
                self.assertIn("[REDACTED]", out)
        # A Stripe publishable key is public by design, and short prefixed
        # words in prose are not credentials.
        for text in ("pk_live_" + "K" * 24, "sk_live_short", "hf_hub", "npm_install"):
            self.assertEqual(text, util.redact(text))

    def test_a_multiline_pem_private_key_is_masked_whole(self):
        # A real PEM body spans many base64 lines; masking only the first
        # line (the old pattern stopped at the first line end) leaks the rest.
        body = ("MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQ", "secondBodyLine1234567890+/==", "third==")
        complete = "before\n-----BEGIN PRIVATE KEY-----\n" + "\n".join(body) + "\n-----END PRIVATE KEY-----\nafter"
        self.assertEqual("before\n[REDACTED]\nafter", util.redact(complete))
        truncated = "-----BEGIN RSA PRIVATE KEY-----\n" + "\n".join(body)
        self.assertEqual("[REDACTED]", util.redact(truncated))
        followed = truncated + "\nthe build then failed: see above"
        self.assertEqual("[REDACTED]\nthe build then failed: see above", util.redact(followed))

    def test_pem_redaction_preserves_intervening_content_and_covers_encoded_and_collapsed_forms(self):
        body = ("MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQ", "secondBodyLine1234567890+/==")
        # A truncated key (or prose BEGIN) before another key must not swallow
        # logs or JSON structure between them.
        two_keys = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            + "\n".join(body)
            + "\nimportant log line\n"
            + "-----BEGIN PRIVATE KEY-----\nOTHER1111111111111111\n-----END PRIVATE KEY-----\nafter"
        )
        self.assertEqual("[REDACTED]\nimportant log line\n[REDACTED]\nafter", util.redact(two_keys))

        nested_json = json.dumps(
            {
                "err": "-----BEGIN PRIVATE KEY-----\n" + "\n".join(body),
                "status": "passed",
                "nested": {"other": "-----BEGIN PRIVATE KEY-----\nOTHER111\n-----END PRIVATE KEY-----"},
            }
        )
        self.assertEqual(
            {"err": "[REDACTED]", "status": "passed", "nested": {"other": "[REDACTED]"}},
            json.loads(util.redact(nested_json)),
        )

        # Bare BEGIN in prose and non-private CERTIFICATE blocks stay safe.
        prose = "starts with -----BEGIN PRIVATE KEY----- in logs.\nKeep this.\nEnds with -----END PRIVATE KEY-----."
        self.assertEqual(
            "starts with [REDACTED] in logs.\nKeep this.\nEnds with -----END PRIVATE KEY-----.",
            util.redact(prose),
        )
        cert = "-----BEGIN CERTIFICATE-----\n" + "\n".join(body) + "\n-----END CERTIFICATE-----"
        self.assertEqual(cert, util.redact(cert))

        # Encrypted OpenSSL PEM headers (complete and truncated).
        encrypted_headers = "Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0123456789ABCDEF0123456789ABCDEF\n\n"
        encrypted_complete = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            + encrypted_headers
            + "\n".join(body)
            + "\n-----END RSA PRIVATE KEY-----\nafter"
        )
        self.assertEqual("[REDACTED]\nafter", util.redact(encrypted_complete))
        encrypted_truncated = (
            "-----BEGIN RSA PRIVATE KEY-----\n" + encrypted_headers + "\n".join(body) + "\nbuild failed: bad key"
        )
        self.assertEqual("[REDACTED]\nbuild failed: bad key", util.redact(encrypted_truncated))

        # JSON-escaped LF/CRLF, indented YAML, trailing spaces, ellipsis cutoffs,
        # and single-line space-collapsed summaries (chat_log._prose).
        for sample, expected in (
            (
                json.dumps({"k": "-----BEGIN PRIVATE KEY-----\n" + "\n".join(body) + "\n-----END PRIVATE KEY-----"}),
                json.dumps({"k": "[REDACTED]"}),
            ),
            (
                json.dumps({"k": "-----BEGIN PRIVATE KEY-----\r\n" + "\r\n".join(body)}),
                json.dumps({"k": "[REDACTED]"}),
            ),
            (
                "  key: |\n    -----BEGIN PRIVATE KEY-----\n    " + "\n    ".join(body) + "\n  other: value",
                "  key: |\n    [REDACTED]\n  other: value",
            ),
            (
                "-----BEGIN PRIVATE KEY----- \n" + " \n".join(body) + "\nafter: ok",
                "[REDACTED]\nafter: ok",
            ),
            (
                "-----BEGIN PRIVATE KEY-----\n" + body[0] + "\nsecondBodyLine1234567890...",
                "[REDACTED]...",
            ),
            (
                "-----BEGIN PRIVATE KEY----- " + " ".join(body),
                "[REDACTED]",
            ),
            (
                "-----BEGIN PRIVATE KEY----- " + body[0] + " failed to parse",
                "[REDACTED] failed to parse",
            ),
            (
                "-----BEGIN PRIVATE KEY----- " + body[0] + " short -----END PRIVATE KEY----- after",
                "[REDACTED] after",
            ),
        ):
            with self.subTest(sample=sample[:60]):
                self.assertEqual(expected, util.redact(sample))

    def test_plain_text_is_untouched(self):
        for text in (
            "the token is not here",
            "PASS 5/5",
            "",
            "ghp_short",
            "input_tokens=12345678",
            "the token budget is 12345678 tokens",
            "passwordless login enabled for everyone",
            "secretary=abcdefgh",
            '"contract_token": "r3:14ffa964e67fae68c3ccec8ce17251991e01625e28247ecf87a6ba174adce7d9"',
            '"token_variable": "AUTOCODE_GOAL_APPROVAL_TOKEN"',
        ):
            self.assertEqual(text, util.redact(text))

    def test_a_risk_declaration_id_is_not_an_sk_key(self):
        declaration = "risk-84112fe04da75ec5cd47e9041294565394e6bc3c180a2d78dd711800f3b0cb07"
        self.assertEqual(declaration, util.redact(declaration))
        self.assertEqual(f'{{"id": "{declaration}"}}', util.redact(f'{{"id": "{declaration}"}}'))
        for sample in (
            'KEY="sk-0123456789abcdefghijklmnopqrstuv"',
            "use sk-0123456789abcdefghijklmnopqrstuv",
            "x_sk-ant-oia0123456789",
            # A key on its own line of a JSON-encoded transcript follows the `n` of `\n`.
            json.dumps({"output": "key:\nsk-0123456789abcdefghijklmnopqrstuv"}),
            json.dumps({"output": "key:\nsk-ant-oia0123456789abcdef"}),
        ):
            with self.subTest(sample=sample):
                self.assertIn("[REDACTED]", util.redact(sample))
                self.assertNotIn("0123456789abcdef", util.redact(sample))

    def test_marked_secret_values_are_removed(self):
        text = "config says my-very-secret-value and again my-very-secret-value"
        out = util.redact(text, secret_values=["my-very-secret-value"])
        self.assertNotIn("my-very-secret-value", out)
        self.assertEqual(2, out.count("[REDACTED]"))

    def test_a_canary_in_a_pr_body_never_escapes(self):
        canary = "ghp_CANARY0123456789abcdef"
        body = f"## Summary\n\nUses {canary} in the test fixture.\n"
        captured = {}

        class Transport:
            def __call__(self, method, url, headers, body):
                captured["payload"] = body
                return 201, {"number": 1}

        client = Client(token="unused")
        client.transport = Transport()
        client.open_pull_request("o", "r", head="h", base="b", title="t", body=body)
        sent = captured["payload"].decode()
        self.assertNotIn(canary, sent)
        self.assertIn("[REDACTED]", sent)


if __name__ == "__main__":
    unittest.main()
