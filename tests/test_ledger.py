import json
from concurrent.futures import ThreadPoolExecutor
from support import Life, change, temir
from temir.ledger import Ledger, inline, persona_file, visible
from temir.self_evolution import SEEDS


class LedgerTests(Life):
    def test_birth_once_yaml_and_json(self):
        path = self.home/"initial.yaml"
        path.write_text("name: Iris\nbackground: |\n  An island\n  A bridge\n")
        self.p.birth(path)
        self.log.birth(SEEDS, self.home/"does-not-exist")
        self.assertEqual(self.log.data("self/model"),
                         dict(version=1, text="Iris", source="birth", name="Iris"))
        self.assertIn("bridge", self.log.data("self/narrative")["text"])
        self.assertEqual(len(self.log.browse("procedure/version")), 5)
        self.assertEqual(len(self.log.browse("self/model")), 1)
        second = self.home/"a.json"
        second.write_text(json.dumps(dict(model="new", narrative="new story")))
        prefix = self.log.log.read_bytes()
        temir.commands.slash(self.p, "persona "+str(second))
        self.assertNotEqual(self.log.data("self/model")["text"], "new")
        temir.commands.slash(self.p, "reset")
        self.assertTrue(self.log.log.read_bytes().startswith(prefix))
        self.assertEqual(self.log.data("self/model")["text"], "new")
        self.assertEqual(self.log.data("self/narrative")["version"], 1)

    def test_named_model_at_birth_and_revision_without_name(self):
        path = self.home/"persona.json"
        path.write_text(json.dumps(dict(name=" 小森 ", model="我是一個人工個體。")))
        self.p.birth(path)
        birth = self.log.latest("self/model")
        self.assertEqual(birth["data"], dict(version=1, text="小森\n我是一個人工個體。",
                                             source="birth", name="小森"))
        self.assertEqual(self.log.data("self/narrative")["text"], "")
        revision = change(birth["id"])
        self.p.tool("self_revise", revision, "s")
        self.log.birth(SEEDS, path)
        self.assertEqual(self.log.data("self/model")["version"], 2)
        self.assertEqual(self.log.data("self/model")["text"], revision["text"])

    def test_birth_avoids_duplicate_or_blank_name(self):
        model = "我叫小森，我是一個人工個體。"
        self.log.birth(SEEDS, dict(name="小森", model=model))
        self.assertEqual(self.log.data("self/model"),
                         dict(version=1, text=model, source="birth", name="小森"))
        self.log.append("life/reset", {})
        self.log.birth(SEEDS, dict(name="  ", identity="a traveler"))
        self.assertEqual(self.log.data("self/model"),
                         dict(version=1, text="identity a traveler", source="birth"))

    def test_invalid_persona_name(self):
        path = self.home/"persona.json"
        for name in (None, 7, ["a"]):
            with self.subTest(name=name):
                persona = dict(name=name, model="I enjoy reading.")
                path.write_text(json.dumps(persona))
                with self.assertRaises(ValueError):
                    persona_file(path)
                with self.assertRaises(ValueError):
                    self.log.birth(SEEDS, persona)
        self.assertIsNone(self.log.latest("self/model"))

    def test_empty_birth_and_redaction(self):
        self.p.birth()
        for kind in ("self/model", "self/narrative"):
            self.assertEqual(self.log.data(kind), dict(version=1, text="", source="birth"))
        secret = "synthetic" + "value"
        e = self.log.append("user/message", dict(text="public preference, api_key="+secret,
                                                 nested={"password":secret}))
        self.log.facts(e, ["public preference", "密碼是"+secret, "Bearer "+secret, "token: "+secret])
        self.assertEqual(self.log.data("memory/facts")["facts"], ["public preference"])
        self.assertNotIn(secret, self.log.log.read_text())
        self.assertNotIn(secret.encode(), self.log.index.read_bytes())
        self.assertEqual(visible("<think>hidden</think>hello"), "hello")
        self.assertEqual(visible("<analysis>unfinished"), "")

    def test_fact_identifiers_require_a_match_even_with_shared_terms(self):
        source = "我使用 a@site.org、甲@site.org、https://site.org/info、www.site.org、@reader 和 site.org。"
        event = self.log.append("user/message", dict(text=source), "s")
        valid = ["我使用 " + ref for ref in ("A@SITE.ORG", "甲@site.org", "https://SITE.org/info",
                                            "WWW.site.org", "@Reader", "SITE.ORG")]
        invalid = ["我使用 " + ref for ref in ("b@site.org", "乙@site.org", "https://site.org/else",
                                              "www.site.net", "@read", "site.net")]
        stored = self.log.facts(event, invalid + valid)
        self.assertEqual(stored["data"]["facts"], valid)
        self.assertEqual(stored["causes"], [event["id"]])
        self.assertEqual(stored["session"], "s")

    def test_fact_overlap_length_and_distinctive_words(self):
        event = self.log.append("user/message", dict(text="我用 Safari 看影片，我喜歡安靜。"))
        self.assertIsNone(self.log.facts(event, [
            "我用 Apple Music 看影片", "SAFARI playlist Chrome", "我用AppleとMusic", "開發者是範例團隊", "我用" + "歌"*120,
        ]))
        self.assertFalse(self.log.browse("memory/facts"))
        valid = ["喜歡安靜", "safari"]
        self.assertEqual(self.log.facts(event, valid)["data"]["facts"], valid)

    def test_direct_fact_call_without_message_text(self):
        event = self.log.append("event", {})
        self.log.facts(event, ["傳統中文", "token: hidden"])
        self.assertEqual(self.log.data("memory/facts")["facts"], ["傳統中文"])

    def test_chain_rebuild_and_spill(self):
        seed = self.log.append("opinion", dict(text="遠行者"), "a")
        link = self.log.append("tool", dict(text="a"*800), "b", [seed["id"]])
        end = self.log.append("appraisal", dict(text="found"), "b", [link["id"]])
        self.assertTrue(inline(link)["spilled"])
        self.log.index.unlink()
        recovered = Ledger(self.home)
        self.assertEqual(recovered.browse("tool", "b", seed["id"]), [link])
        self.assertEqual(recovered.recall("遠行", hops=2), [seed, link, end])
        self.assertEqual(recovered.latest(id=end["id"]), end)
        self.assertFalse((self.home/"state.db").exists())

    def test_serialized_concurrent_appends(self):
        other = Ledger(self.home)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda i: (self.log if i%2 else other).append("event", {"i":i}), range(24)))
        self.assertEqual([json.loads(line)["seq"] for line in self.log.log.read_text().splitlines()], list(range(1,25)))

    def test_incomplete_log_refuses_new_writes(self):
        with self.log.log.open("ab") as f:
            f.write(b'{"seq":')
        with self.assertRaises(ValueError):
            self.log.append("event", {})
