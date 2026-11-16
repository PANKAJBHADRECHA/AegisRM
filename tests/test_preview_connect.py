import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from ai_rm.server import Server


ROOT = Path(__file__).resolve().parents[1]

CUSTOMER = "customer-token-" + "c" * 20
RM = "rm-token-" + "r" * 20
OPERATOR = "operator-token-" + "o" * 20
AUTHOR = "author-token-" + "a" * 20
REVIEWER = "reviewer-token-" + "v" * 20
RELEASE = "release-token-" + "p" * 20


class PreviewConnectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.identities = {
            CUSTOMER: ("local-customer", "customer"),
            RM: ("local-rm", "rm"),
            OPERATOR: ("local-operator", "operator"),
            AUTHOR: ("local-author", "author"),
            REVIEWER: ("local-reviewer", "reviewer"),
            RELEASE: ("local-release", "release"),
        }
        self.server = Server(("127.0.0.1", 0), os.path.join(self.tmp.name, "preview.sqlite3"), dict(self.identities))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.tmp.cleanup()

    def get(self, path):
        request = urllib.request.Request(self.url + path)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def preview(self):
        status, text = self.get("/v1/preview/identities")
        return status, text, (json.loads(text) if text else None)

    def test_gate_off_returns_404_and_leaks_no_tokens(self):
        self.assertFalse(self.server.preview_connect)
        status, text, body = self.preview()
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "NOT_FOUND")
        for token in self.identities:
            self.assertNotIn(token, text)

    def test_gate_on_returns_only_allowed_role_tokens(self):
        with patch.dict(os.environ, {"RM_ENABLE_PREVIEW_CONNECT": "1"}):
            server = Server(("127.0.0.1", 0), os.path.join(self.tmp.name, "on.sqlite3"), dict(self.identities))
            try:
                self.assertTrue(server.preview_connect)
                self.assertEqual(server.preview_identities, {"customer": CUSTOMER, "rm": RM, "operator": OPERATOR})
                self.assertNotIn(AUTHOR, server.preview_identities.values())
            finally:
                server.server_close()
        self.server.preview_connect = True
        self.server.preview_identities = {"customer": CUSTOMER, "rm": RM, "operator": OPERATOR}
        status, text, body = self.preview()
        self.assertEqual(status, 200)
        self.assertTrue(body["preview"])
        self.assertEqual(body["identities"], {"customer": CUSTOMER, "rm": RM, "operator": OPERATOR})
        for token in (AUTHOR, REVIEWER, RELEASE):
            self.assertNotIn(token, text)

    def test_missing_role_token_is_null(self):
        self.server.preview_connect = True
        self.server.preview_identities = {"customer": CUSTOMER, "rm": None, "operator": None}
        status, text, body = self.preview()
        self.assertEqual(status, 200)
        self.assertIsNone(body["identities"]["rm"])
        self.assertIsNone(body["identities"]["operator"])
        self.assertEqual(body["identities"]["customer"], CUSTOMER)
        self.assertNotIn('""', text)

    def test_head_matches_get_without_body(self):
        self.server.preview_connect = True
        self.server.preview_identities = {"customer": CUSTOMER, "rm": RM, "operator": OPERATOR}

        def raw(method):
            request = urllib.request.Request(self.url + "/v1/preview/identities", method=method)
            with urllib.request.urlopen(request) as response:
                return response.status, response.headers, response.read()

        get_status, get_headers, get_body = raw("GET")
        head_status, head_headers, head_body = raw("HEAD")
        self.assertEqual(get_status, 200)
        self.assertEqual(head_status, get_status)
        self.assertEqual(head_headers["Content-Length"], get_headers["Content-Length"])
        self.assertTrue(get_body)
        self.assertEqual(head_body, b"")

    def test_pages_reference_preview_identities_and_notice(self):
        with urllib.request.urlopen(self.url + "/rm") as response:
            workbench = response.read().decode()
        self.assertIn('id="previewNotice"', workbench)
        script = (ROOT / "ai_rm/rm.js").read_text()
        self.assertIn("/v1/preview/identities", script)
        lab = (ROOT / "ai_rm/ui.html").read_text()
        self.assertIn('id="previewNotice"', lab)
        self.assertIn("/v1/preview/identities", lab)


if __name__ == "__main__":
    unittest.main()
