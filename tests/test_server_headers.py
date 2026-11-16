from email.parser import BytesParser
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ai_rm.server import Handler


class ServerHeaderTests(unittest.TestCase):
    def request(self, method, path):
        output = BytesIO()
        connection = Mock()
        connection.makefile.return_value = BytesIO(f"{method} {path} HTTP/1.0\r\n\r\n".encode())
        connection.sendall.side_effect = output.write
        server = SimpleNamespace(capabilities={"rm": True, "audio": False}, identities={})
        with patch.object(Handler, "date_time_string", return_value="Fri, 20 Nov 2026 00:00:00 GMT"):
            Handler(connection, ("127.0.0.1", 12345), server)
        head, body = output.getvalue().split(b"\r\n\r\n", 1)
        status, headers = head.split(b"\r\n", 1)
        return status, BytesParser().parsebytes(headers), body

    def test_asset_embedding_policy_and_head_parity(self):
        expected_policy = (
            "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "base-uri 'none'; frame-ancestors 'self' https://app.neander.ai"
        )
        for path in ("/", "/app", "/rm", "/rm-client.js", "/rm.js", "/rm.css"):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                head_status, head_headers, head_body = self.request("HEAD", path)
                self.assertEqual(status, b"HTTP/1.0 200 OK")
                self.assertEqual(head_status, status)
                self.assertEqual(list(head_headers.items()), list(headers.items()))
                self.assertEqual(headers["Content-Security-Policy"], expected_policy)
                self.assertNotIn("X-Frame-Options", headers)
                self.assertEqual(int(headers["Content-Length"]), len(body))
                self.assertTrue(body)
                self.assertEqual(head_body, b"")

    def test_json_head_has_get_headers_without_body(self):
        for path, expected_status in (("/health", b"HTTP/1.0 200 OK"), ("/missing", b"HTTP/1.0 401 Unauthorized")):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                head_status, head_headers, head_body = self.request("HEAD", path)
                self.assertEqual(status, expected_status)
                self.assertEqual(head_status, status)
                self.assertEqual(list(head_headers.items()), list(headers.items()))
                self.assertNotIn("X-Frame-Options", headers)
                self.assertEqual(int(headers["Content-Length"]), len(body))
                self.assertTrue(body)
                self.assertEqual(head_body, b"")
