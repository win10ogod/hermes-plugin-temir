import json
from concurrent.futures import ThreadPoolExecutor
from support import Life, temir
from temir.ledger import Ledger, inline, visible
from temir.self_evolution import SEEDS


class LedgerTests(Life):
    def test_birth_once_yaml_and_json(self):
        path = self.home/"initial.yaml"
        path.write_text("name: Iris\nbackground: |\n  An island\n  A bridge\n")
        self.p.birth(path)
        self.log.birth(SEEDS, self.home/"does-not-exist")
        self.assertIn("Iris", self.log.data("self/model")["text"])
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

    def test_empty_birth_and_redaction(self):
        self.p.birth()
        self.assertEqual(self.log.data("self/model")["text"], "")
        secret = "synthetic" + "value"
        e = self.log.append("user/message", dict(text="api_key="+secret, nested={"password":secret}))
        self.log.facts(e, ["public preference", "密碼是"+secret, "Bearer "+secret, "token: "+secret])
        self.assertEqual(self.log.data("memory/facts")["facts"], ["public preference"])
        self.assertNotIn(secret, self.log.log.read_text())
        self.assertNotIn(secret.encode(), self.log.index.read_bytes())
        self.assertEqual(visible("<think>hidden</think>hello"), "hello")
        self.assertEqual(visible("<analysis>unfinished"), "")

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
