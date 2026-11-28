from concurrent.futures import ThreadPoolExecutor
import json
import tempfile
import unittest

from timetable import database_path
from shared_todos import TodoStore


class SharedTaskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = database_path(temp.name).parent
        self.store = TodoStore(folder)
        self.peer = TodoStore(folder)
        self.store.legacy = self.peer.legacy = folder / "settings.json"

    def test_concurrent_migration_and_independent_edits(self):
        self.store.legacy.write_text(json.dumps({"todos": [{"text": "旧待办", "done": True}]}), encoding="utf-8")
        with ThreadPoolExecutor(2) as pool:
            add = pool.submit(self.store.apply, "add", text="新待办")
            read = pool.submit(self.peer.list)
            self.assertEqual(read.result()[0]["text"], "旧待办")
            old, new = add.result()
            self.assertTrue(old["done"])
            edit = pool.submit(self.store.apply, "edit", uid=new["id"], text="已改名")
            done = pool.submit(self.peer.apply, "done", uid=new["id"])
            edit.result()
            done.result()
        self.assertEqual(self.store.list()[1], {"id": new["id"], "text": "已改名", "done": True})
        self.store.apply("remove", index=1)
        self.assertEqual(self.peer.apply("remove", uid=new["id"]), [])
        self.assertEqual(self.store.list(), [])
        with self.assertRaises(ValueError):
            self.store.apply("done", uid=old["id"])

    def test_last_slot_is_atomic(self):
        for n in range(5):
            self.store.apply("add", text=str(n))
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(store.apply, "add", text="第六条") for store in (self.store, self.peer)]
            self.assertCountEqual([type(r.exception()) for r in results], [type(None), ValueError])
        self.assertEqual(len(self.store.list()), 6)

    def test_failed_migration_retries_without_touching_legacy(self):
        self.store.legacy.write_text("{}", encoding="utf-8")
        self.assertEqual(self.store.list(), [])
        self.assertFalse(self.store.path.exists())
        content = '{"todos":[{"text":"unfinished"}]}'
        self.store.legacy.write_text(content, encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.apply("add", text="新待办")
        self.assertEqual(self.store.legacy.read_text(encoding="utf-8"), content)
        self.store.legacy.write_text('{"todos":[{"text":"restored","done":true}]}', encoding="utf-8")
        self.assertTrue(self.peer.list()[0]["done"])
