#!/usr/bin/env python3
"""Unit tests for the HTTP backend (no network, no credentials).
Run: python3 -m unittest test_grok_http -v"""
import io, json, unittest, urllib.error

import grok


class FakeResp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): self.close()


def opener_returning(payload_lines, capture=None):
    def _open(req):
        if capture is not None:
            capture["url"] = req.full_url
            capture["method"] = req.get_method()
            capture["headers"] = dict(req.header_items())
            capture["body"] = json.loads(req.data) if req.data else None
        if isinstance(payload_lines, dict):
            return FakeResp(json.dumps(payload_lines).encode())
        return FakeResp(("\n".join(json.dumps(x) for x in payload_lines) + "\n").encode())
    return _open


class TestClassify(unittest.TestCase):
    def test_auth(self):
        self.assertEqual(grok.classify_http_error(
            401, '{"code":16,"message":"No credentials presented. '
                 '[WKE=unauthenticated:no-credentials]"}'), "auth-expired")

    def test_bot_block_distinct(self):
        self.assertEqual(grok.classify_http_error(403, "Cloudflare challenge"),
                         "bot-blocked")
        self.assertEqual(grok.classify_http_error(403, "nope"), "forbidden")

    def test_rate_limit(self):
        self.assertEqual(grok.classify_http_error(429, ""), "rate-limited")


class TestCookieJar(unittest.TestCase):
    def test_netscape(self):
        jar = "# Netscape HTTP Cookie File\n" \
              ".grok.com\tTRUE\t/\tTRUE\t1893456000\tsso\tAAA\n" \
              ".example.com\tTRUE\t/\tTRUE\t1893456000\tsso\tBBB\n"
        self.assertEqual(grok.parse_cookie_jar(jar), {"sso": "AAA"})

    def test_json_list(self):
        jar = json.dumps([{"name": "sso", "value": "AAA", "domain": ".grok.com"},
                          {"name": "x", "value": "1", "domain": ".other.com"}])
        self.assertEqual(grok.parse_cookie_jar(jar), {"sso": "AAA"})

    def test_cookie_header(self):
        self.assertEqual(grok.parse_cookie_jar("sso=AAA; cf_clearance=BBB"),
                         {"sso": "AAA", "cf_clearance": "BBB"})


class TestStreamCollect(unittest.TestCase):
    def test_tokens_and_final(self):
        events = [
            {"result": {"conversation": {"conversationId": "c1"},
                        "response": {"userResponse": {"responseId": "u1"}}}},
            {"result": {"response": {"token": "thinking...", "isThinking": True}}},
            {"result": {"response": {"token": "Hel"}}},
            {"result": {"response": {"token": "lo",
                                     "modelResponse": {"responseId": "r1",
                                                       "message": "Hello!"}}}},
        ]
        text, cid, rid = grok.collect_stream(events)
        self.assertEqual((text, cid, rid), ("Hello!", "c1", "r1"))

    def test_token_only(self):
        events = [{"result": {"response": {"token": "a"}}},
                  {"result": {"response": {"token": "b"}}}]
        self.assertEqual(grok.collect_stream(events)[0], "ab")

    def test_followup_flat_shape(self):
        # Verified live 2026-12-22: follow-up stream is flat, not wrapped.
        events = [
            {"result": {"userResponse": {"responseId": "u2"}}},
            {"result": {"token": "BAN", "isThinking": False}},
            {"result": {"token": "ANA", "isThinking": False}},
            {"result": {"modelResponse": {"responseId": "r2",
                                          "message": "BANANA"}}},
        ]
        text, cid, rid = grok.collect_stream(events, "c1")
        self.assertEqual((text, cid, rid), ("BANANA", "c1", "r2"))

    def test_error_event(self):
        with self.assertRaises(grok.GrokHTTPError):
            grok.collect_stream([{"error": {"message": "boom"}}])


class TestClient(unittest.TestCase):
    def client(self, payload, capture=None):
        return grok.GrokHTTP(auth={"cookies": {"sso": "AAA"}},
                             opener=opener_returning(payload, capture))

    def test_new_chat_payload(self):
        cap = {}
        c = self.client([{"result": {"conversation": {"conversationId": "c9"},
                                     "response": {"token": "ok"}}}], cap)
        text, cid, _ = c.chat("hi", model="fast")
        self.assertEqual((text, cid), ("ok", "c9"))
        self.assertTrue(cap["url"].endswith("/rest/app-chat/conversations/new"))
        self.assertEqual(cap["body"]["message"], "hi")
        # Verified live: modelMode is required, "fast" as modelName fails.
        self.assertEqual(cap["body"]["modelMode"], "MODEL_MODE_FAST")
        self.assertNotIn("modelName", cap["body"])
        self.assertIn("deviceEnvInfo", cap["body"])
        self.assertIn("Cookie", cap["headers"])
        self.assertIn("X-xai-request-id", cap["headers"])

    def test_followup_payload(self):
        cap = {}
        c = self.client([{"result": {"response": {"token": "ok"}}}], cap)
        c.chat("again", conversation_id="c9", parent_response_id="r1")
        self.assertTrue(cap["url"].endswith(
            "/rest/app-chat/conversations/c9/responses"))
        self.assertEqual(cap["body"]["parentResponseId"], "r1")
        self.assertEqual(cap["body"]["modelMode"], "MODEL_MODE_FAST")

    def test_models_is_post(self):
        cap = {}
        c = self.client({"models": [], "defaultFreeModel": "fast"}, cap)
        c.models()
        self.assertEqual(cap["method"], "POST")
        self.assertTrue(cap["url"].endswith("/rest/models"))

    def test_401_classified(self):
        def bad(req):
            raise urllib.error.HTTPError(
                req.full_url, 401, "unauth", {},
                io.BytesIO(b'{"code":16,"message":"No credentials presented."}'))
        c = grok.GrokHTTP(auth={"cookies": {}}, opener=bad)
        with self.assertRaises(grok.GrokHTTPError) as cm:
            c.list_conversations()
        self.assertEqual(cm.exception.code, "auth-expired")


if __name__ == "__main__":
    unittest.main()
