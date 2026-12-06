"""Local tasks shared by the agenda and e-paper clients."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import sys

from terminal_errors import tagged


def screen_todos(rows):
    """The installed screen firmware accepts six entries, in display order."""
    return sorted(rows, key=lambda row: row["done"])[:6]


class TodoStore:
    def __init__(self, directory=None):
        root = (Path(sys.executable).resolve().parent.parent if getattr(sys, "frozen", False)
                else Path(__file__).resolve().parent)
        default = root / "agenda" / "data"
        folder = Path(directory).resolve() if directory is not None else default
        self.path = folder / "events.sqlite3"
        self.legacy = root / "desktop" / "output" / "settings.json" if folder == default else None

    @staticmethod
    def _text(text):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 100 or len(text.strip().splitlines()) != 1:
            raise ValueError("待办请填写 1～100 字的单行文字。")
        return text.strip()

    def _legacy_rows(self):
        if self.legacy is None:
            return []
        try:
            settings = json.loads(self.legacy.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise tagged(ValueError("原控制台设置暂时无法读取。"), "INPUT-003") from exc
        try:
            rows = settings.get("todos", [])
            if not isinstance(rows, list):
                raise ValueError()
            result = []
            for row in rows:
                if type(row["done"]) is not bool:
                    raise ValueError()
                # Older controllers allowed embedded line breaks in edited tasks.
                text = row["text"]
                if not isinstance(text, str) or not 1 <= len(text.strip()) <= 100:
                    raise ValueError()
                result.append((text, row["done"]))
            return result
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise tagged(ValueError("原控制台的待办格式有误。"), "INPUT-003") from exc

    @staticmethod
    def _exists(db):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='todos'").fetchone()

    @staticmethod
    def _rows(db):
        rows = []
        for uid, text, done in db.execute("SELECT id,text,done FROM todos ORDER BY id"):
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 100 or done not in (0, 1):
                raise tagged(ValueError("待办数据有误。"), "STORE-004")
            rows.append({"id": uid, "text": text, "done": bool(done)})
        return rows

    @contextmanager
    def snapshot(self):
        """Read tasks and any dated records on the same SQLite snapshot."""
        try:
            self.path.stat()
        except FileNotFoundError:
            if not self._legacy_rows():
                yield None, []
                return
            self.apply("list")
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            if not self._exists(db):
                if not self._legacy_rows():
                    yield db, []
                    return
                db.rollback()
                self.apply("list")
                db.execute("BEGIN")
            yield db, self._rows(db)

    def list(self):
        with self.snapshot() as (_, rows):
            return rows

    def apply(self, operation, *, text=None, uid=None, index=None):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self._exists(db):
                old = self._legacy_rows()
                db.execute("""CREATE TABLE todos (id INTEGER PRIMARY KEY AUTOINCREMENT,
                              text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0 CHECK(done IN (0,1)))""")
                db.executemany("INSERT INTO todos(text,done) VALUES (?,?)", old)
            if operation == "add":
                db.execute("INSERT INTO todos(text) VALUES (?)", (self._text(text),))
            elif operation != "list":
                if index is not None:
                    if type(index) is not int or index < 1 or index > 2**63 - 1:
                        raise ValueError("待办序号超出范围。")
                    row = db.execute("SELECT id FROM todos ORDER BY id LIMIT 1 OFFSET ?", (index - 1,)).fetchone()
                    uid = row[0] if row else None
                if type(uid) is not int or not db.execute("SELECT 1 FROM todos WHERE id=?", (uid,)).fetchone():
                    raise tagged(ValueError("找不到这条待办，请重新查看列表。"), "AGENDA-006")
                if operation == "edit":
                    db.execute("UPDATE todos SET text=? WHERE id=?", (self._text(text), uid))
                elif operation in ("done", "undo"):
                    db.execute("UPDATE todos SET done=? WHERE id=?", (operation == "done", uid))
                elif operation == "remove":
                    db.execute("DELETE FROM todos WHERE id=?", (uid,))
                else:
                    raise ValueError("待办操作无效。")
            return self._rows(db)


def add_todo_commands(commands, *, by_position=False):
    sub = commands.add_parser("todo", help="查看或修改待办").add_subparsers(dest="operation", required=True)
    sub.add_parser("list")
    sub.add_parser("add").add_argument("text")
    for op in ("edit", "done", "undo", "remove"):
        parser = sub.add_parser(op)
        parser.add_argument("index" if by_position else "uid", type=int,
                            help="从 1 开始的列表序号" if by_position else "列表中的 id")
        if op == "edit":
            parser.add_argument("text")
