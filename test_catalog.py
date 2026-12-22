#!/usr/bin/env python3
"""Deep tests for the full action catalog dispatcher (no network).
Every catalog operation is mock-dispatched and its request verified.
Run: python3 -m unittest test_catalog -v"""
import io, json, unittest

import grok


class FakeResp(io.BytesIO):
    headers = {"content-type": "application/json"}
    def __enter__(self): return self
    def __exit__(self, *a): self.close()


def recording_opener(capture, payload=b'{"ok":true}'):
    def _open(req):
        capture["url"] = req.full_url
        capture["method"] = req.get_method()
        capture["body"] = json.loads(req.data) if req.data else None
        return FakeResp(payload)
    return _open


class TestCatalogIntegrity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = grok.load_catalog()
        cls.ops = cls.catalog["web"]["operations"]

    def test_counts(self):
        self.assertGreaterEqual(len(self.ops), 280)
        self.assertGreaterEqual(len(self.catalog["web"]["unmapped_paths"]), 250)
        self.assertGreaterEqual(self.catalog["app"]["grpc_method_count"], 230)
        self.assertGreaterEqual(len(self.catalog["app"]["grpc_services"]), 30)

    def test_unique_method_path(self):
        keys = [(o["method"], o["path"]) for o in self.ops]
        self.assertEqual(len(keys), len(set(keys)))

    def test_paths_wellformed(self):
        for o in self.ops:
            self.assertTrue(o["path"].startswith(("/rest/", "/api/")), o)
            self.assertIn(o["method"], ("GET", "POST", "PUT", "PATCH", "DELETE"))
            for p in o["path_params"]:
                self.assertIn("{" + p + "}", o["path"])

    def test_shortcuts_resolve(self):
        for name, (op_name, _) in grok.SHORTCUTS.items():
            if op_name is None:
                continue
            entry = grok.find_operation(self.catalog, op_name)
            self.assertEqual(entry["operation"], op_name, name)

    def test_app_chat_service_present(self):
        chat = self.catalog["app"]["grpc_services"]["grok_api.Chat"]
        for m in ("CreateConversationAndRespond", "AddResponse",
                  "ListConversations" if "ListConversations" in chat
                  else "CreateConversation"):
            self.assertIn(m, chat)


class TestMockDispatchEveryAction(unittest.TestCase):
    def test_every_operation_dispatches(self):
        catalog = grok.load_catalog()
        failures = []
        for entry in catalog["web"]["operations"]:
            cap = {}
            client = grok.GrokHTTP(
                auth={"cookies": {"sso": "AAA"}},
                opener=recording_opener(
                    cap, b'{"result":{"response":{"token":"x"}}}\n'
                    if entry["path"] in grok.STREAM_PATHS
                    or entry["path"].endswith("/responses")
                    else b'{"ok":true}'))
            params = {p: "test-id" for p in entry["path_params"]}
            try:
                grok.call_entry(client, entry, params=params,
                                query={"pageSize": 1},
                                body={"probe": True}, yes=True)
            except Exception as e:
                failures.append((entry["method"], entry["path"], repr(e)))
                continue
            expected_path = entry["path"]
            for p in entry["path_params"]:
                expected_path = expected_path.replace("{" + p + "}", "test-id")
            if cap.get("method") != entry["method"] or \
                    expected_path not in cap.get("url", ""):
                failures.append((entry["method"], entry["path"],
                                 f"got {cap.get('method')} {cap.get('url')}"))
        self.assertEqual(failures, [])

    def test_destructive_gate(self):
        catalog = grok.load_catalog()
        entry = grok.find_operation(catalog, "chatDeleteConversation")
        client = grok.GrokHTTP(auth={"cookies": {"sso": "AAA"}},
                               opener=recording_opener({}))
        with self.assertRaises(SystemExit):
            grok.call_entry(client, entry,
                            params={"conversationId": "x"}, yes=False)

    def test_missing_param(self):
        with self.assertRaises(SystemExit):
            grok.build_path("/rest/x/{id}", {})

    def test_ndjson_any(self):
        cap = {}
        client = grok.GrokHTTP(
            auth={"cookies": {}},
            opener=recording_opener(cap, b'{"a":1}\n{"b":2}\n'))
        out = grok.request_any(client, "POST", "/rest/suggestions/stream",
                               body={"query": "x"})
        self.assertEqual(out, {"stream_events": [{"a": 1}, {"b": 2}]})

    def test_parse_kv_types(self):
        self.assertEqual(grok.parse_kv(["a=1", "b=true", "c=hi"]),
                         {"a": 1, "b": True, "c": "hi"})


if __name__ == "__main__":
    unittest.main()


class TestExtractMedia(unittest.TestCase):
    def test_card_attachment_image(self):
        card = {"type": "create_image", "cardType": "generated_image_card",
                "resolution": {"width": 1024, "height": 1024},
                "image_chunk": {"imageUrl": "users/u/generated/x/image.jpg",
                                "progress": 100, "mimeType": "image/jpeg",
                                "imageModel": "imagine_x_1"}}
        events = [
            {"result": {"response": {"cardAttachment":
                {"jsonData": json.dumps({**card, "image_chunk":
                    {**card["image_chunk"], "progress": 50}})}}}},
            {"result": {"response": {"cardAttachment":
                {"jsonData": json.dumps(card)}}}},
        ]
        media = grok.extract_media(events)
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["url"],
                         "https://assets.x.ai/users/u/generated/x/image.jpg")
        self.assertEqual(media[0]["model"], "imagine_x_1")
