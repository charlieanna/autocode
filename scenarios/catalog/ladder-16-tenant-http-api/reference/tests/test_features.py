import http.client
import json
import socket
import threading
import unittest

from app import make_server


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.server = make_server()
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def _request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            raw = response.read()
            return response.status, dict(response.getheaders()), raw
        finally:
            connection.close()

    def test_create_and_list(self):
        headers = {"X-Tenant": "test", "Content-Type": "application/json"}
        status, resp_headers, raw = self._request("POST", "/items", json.dumps({"title": "first"}), headers)
        self.assertEqual(status, 201)
        self.assertEqual(resp_headers.get("Content-Type"), "application/json")
        self.assertEqual(resp_headers.get("Content-Length"), str(len(raw)))
        item = json.loads(raw)

        status, resp_headers, raw = self._request("GET", "/items", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(resp_headers.get("Content-Type"), "application/json")
        self.assertEqual(resp_headers.get("Content-Length"), str(len(raw)))
        self.assertEqual(json.loads(raw), [item])

    def test_item_lifecycle_and_tenant_isolation(self):
        alpha = {"X-Tenant": "alpha", "Content-Type": "application/json"}
        beta = {"X-Tenant": "beta", "Content-Type": "application/json"}
        status, _, raw = self._request("POST", "/items", json.dumps({"title": "a" * 100}), alpha)
        self.assertEqual(status, 201)
        item_id = json.loads(raw)["id"]

        status, _, raw = self._request("GET", f"/items/{item_id}", headers=alpha)
        self.assertEqual((status, json.loads(raw)["title"]), (200, "a" * 100))

        status, _, _ = self._request("GET", f"/items/{item_id}", headers=beta)
        self.assertEqual(status, 404)
        status, _, _ = self._request("GET", "/items/999", headers=alpha)
        self.assertEqual(status, 404)

        status, _, raw = self._request("PATCH", f"/items/{item_id}", json.dumps({"title": "renamed"}), alpha)
        self.assertEqual((status, json.loads(raw)["title"]), (200, "renamed"))
        status, _, raw = self._request("GET", f"/items/{item_id}", headers=alpha)
        self.assertEqual((status, json.loads(raw)["title"]), (200, "renamed"))

        status, resp_headers, raw = self._request("DELETE", f"/items/{item_id}", headers=alpha)
        self.assertEqual((status, raw), (204, b""))
        self.assertNotIn("Content-Type", resp_headers)
        self.assertEqual(resp_headers.get("Content-Length"), "0")
        status, _, _ = self._request("GET", f"/items/{item_id}", headers=alpha)
        self.assertEqual(status, 404)

    def test_auth_routing_content_type_and_payload_validation(self):
        alpha = {"X-Tenant": "alpha", "Content-Type": "application/json"}
        self.assertEqual(self._request("GET", "/items")[0], 401)
        self.assertEqual(self._request("GET", "/unknown", headers=alpha)[0], 404)
        self.assertEqual(self._request("DELETE", "/items", headers=alpha)[0], 404)
        self.assertEqual(
            self._request("POST", "/items", '{"title":"x"}', {"X-Tenant": "alpha", "Content-Type": "text/plain"})[0],
            415,
        )
        for bad_body in (
            "{bad",
            json.dumps({"title": "ok", "extra": 1}),
            json.dumps({"title": "   "}),
            json.dumps({"title": "a" * 101}),
        ):
            with self.subTest(bad_body=bad_body):
                self.assertEqual(self._request("POST", "/items", bad_body, alpha)[0], 400)

        # Negative Content-Length must be rejected even when a valid JSON body follows.
        raw_req = (
            b"POST /items HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"X-Tenant: alpha\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: -1\r\n"
            b"Connection: close\r\n\r\n"
            b'{"title":"ok"}'
        )
        with socket.create_connection(self.server.server_address, timeout=5) as sock:
            sock.sendall(raw_req)
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while chunk := sock.recv(4096):
                chunks.append(chunk)
        self.assertTrue(b"".join(chunks).startswith(b"HTTP/1.0 400 "))
