"""Compare compiled Protobuf fields with SQLite metadata and actual writes.

Run from the project root with python3 -m unittest discover -s tests -p test_schema_generation.py.
"""

import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

try:
    from google.protobuf import descriptor_pool
except ImportError:
    descriptor_pool = None


ROOT = Path(__file__).resolve().parents[1]
SQL = (ROOT / "research_graph/schema.sql").read_text("utf-8")
requires_compiler = unittest.skipUnless(
    descriptor_pool and shutil.which("protoc"), "needs protoc and protobuf"
)


class SchemaGenerationTests(unittest.TestCase):
    def database(self, sql):
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(sql)
        db.execute("INSERT INTO Proposition(id, statement) VALUES ('p', 'True')")
        db.execute("INSERT INTO Inference(id, conclusion) VALUES ('i', 'p')")
        db.execute("INSERT INTO Proof(id, inference_id, lean_code) VALUES ('r', 'i', 'by trivial')")
        return db

    @requires_compiler
    def test_proof_wire_numbers_and_target_choice(self):
        from tools.generate_schema import compile_proto

        proof = next(m for m in compile_proto().message_type if m.name == "Proof")
        fields = {f.name: f.number for f in proof.field}
        self.assertEqual(
            fields,
            {
                "id": 1,
                "proposition_id": 2,
                "inference_id": 3,
                "natural_language": 4,
                "lean_code": 5,
                "status": 6,
            },
        )
        targets = {
            f.name
            for f in proof.field
            if f.HasField("oneof_index") and proof.oneof_decl[f.oneof_index].name == "target"
        }
        self.assertEqual(targets, {"proposition_id", "inference_id"})
        status = next(e for e in proof.enum_type if e.name == "Status")
        self.assertEqual(next(v.number for v in status.value if v.name == "REVOKED"), 6)
        # Message ranges exclude the end, enum ranges include it.
        for number in (7, 8, 9):
            self.assertTrue(any(r.start <= number < r.end for r in proof.reserved_range))
        self.assertTrue(any(r.start <= 5 <= r.end for r in status.reserved_range))

    @requires_compiler
    def test_generated_schema_matches_compiled_descriptors(self):
        from tools.generate_schema import compile_proto, render

        source = compile_proto()
        sql = render(source)
        self.assertEqual(sql, SQL, "Regenerate schema.sql with tools/generate_schema.py")
        db = self.database(sql)
        # Reflection resolves nested enums and presence independently of the generator.
        schema = descriptor_pool.DescriptorPool().AddSerializedFile(source.SerializeToString())
        messages = schema.message_types_by_name
        objects = db.execute("SELECT name, type FROM sqlite_master WHERE type IN ('table','view')")
        self.assertEqual(dict(objects), dict.fromkeys(messages, "table"))
        for table, message in messages.items():
            rows = db.execute("SELECT * FROM pragma_table_info(?) ORDER BY cid", (table,))
            for field, row in zip(message.fields, rows, strict=True):
                with self.subTest(table=table, field=field.name):
                    _, name, kind, required, _, primary = row
                    types = {field.TYPE_STRING: "TEXT", field.TYPE_ENUM: "ENUM"}
                    self.assertEqual((name, kind), (field.name, types[field.type]))
                    self.assertEqual(bool(required), not field.has_presence)
                    self.assertEqual(bool(primary), field.name == "id")
                    if field.enum_type:
                        values = field.enum_type.values_by_number
                        default = db.execute(f"SELECT {name} FROM {table}").fetchone()
                        self.assertEqual(default, (values[1].name,))
                        update = f"UPDATE {table} SET {name}=?"
                        for number, value in values.items():
                            if number:
                                db.execute(update, (value.name,))
                            else:
                                with self.assertRaises(sqlite3.IntegrityError):
                                    db.execute(update, (value.name,))

    def test_sqlite_defaults_and_rejected_rows(self):
        db = self.database(SQL)
        self.assertEqual(db.execute("SELECT status FROM Proposition").fetchone(), ("CONJECTURE",))
        self.assertEqual(
            db.execute("SELECT premises, status FROM Inference").fetchone(), ("[]", "CONJECTURE")
        )
        self.assertEqual(db.execute("SELECT status FROM Proof").fetchone(), ("DRAFT",))
        for bad_row in (
            "Proposition(id, statement) VALUES ('q', 'True')",
            "Proposition(id, statement, status) VALUES ('q', 'Q', 'INVALID')",
            "Inference(id, conclusion, status) VALUES ('j', 'p', 'DRAFT')",
            "Inference(id, conclusion) VALUES ('k', 'missing')",
            "Inference(id, conclusion, premises) VALUES ('l', 'p', '{}')",
            "Proof(id, proposition_id, natural_language, status) VALUES ('a', 'p', 'A', 'INVALID')",
            "Proof(id, proposition_id, lean_code, status) VALUES ('x', 'p', 'by t', 'DISPROVED')",
            "Proof(id, natural_language) VALUES ('b', 'B')",
            "Proof(id, proposition_id, inference_id, natural_language) VALUES ('c', 'p', 'i', 'C')",
            "Proof(id, proposition_id, natural_language) VALUES ('d', 'missing', 'D')",
            "Proof(id, inference_id, natural_language) VALUES ('e', 'missing', 'E')",
            "Proof(id, proposition_id) VALUES ('f', 'p')",
            "Proof(id, proposition_id, natural_language) VALUES ('g', 'p', ' ')",
            "Proof(id, inference_id, lean_code) VALUES ('h', 'i', '')",
        ):
            with self.subTest(row=bad_row), self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO " + bad_row)

    def test_proof_content_and_verification(self):
        db = self.database(SQL)
        insert = """
            INSERT INTO Proof(id, proposition_id, natural_language, lean_code, status)
            VALUES (?, 'p', 'Immediate.', ?, ?)
        """
        for status in ("DRAFT", "REVIEWED"):
            db.execute(insert, (status, None, status))
        for status in ("LEAN_VERIFIED", "FORMALLY_VERIFIED", "REVOKED"):
            with self.subTest(status=status):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(insert, (status, None, status))
                db.execute(insert, (status, "by trivial", status))
        self.assertEqual(db.execute("SELECT status FROM Proposition").fetchone(), ("CONJECTURE",))


@requires_compiler
class GeneratorCommandTests(unittest.TestCase):
    """Run the real compiler and generator without writing into the checkout."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.proto = self.root / "research_graph/schema.proto"
        self.sql = self.proto.with_suffix(".sql")
        self.script = self.root / "tools/generate_schema.py"
        for dest in (self.proto, self.script):
            dest.parent.mkdir()
            shutil.copyfile(ROOT / dest.relative_to(self.root), dest)

    def generate(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, str(self.script), *args],
            cwd=self.script.parent,
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result.stderr

    def test_check_is_read_only_and_regeneration_is_reproducible(self):
        self.assertIn("out of date", self.generate("--check", success=False))
        self.assertFalse(self.sql.exists())
        self.generate()
        self.assertEqual(self.sql.read_text("utf-8"), SQL)
        self.generate("--check")
        self.sql.write_text("-- stale\n", encoding="utf-8")
        self.assertIn("out of date", self.generate("--check", success=False))
        self.assertEqual(self.sql.read_text("utf-8"), "-- stale\n")
        self.generate()
        self.assertEqual(self.sql.read_text("utf-8"), SQL)

    def test_changed_enum_and_optional_field_reach_sqlite(self):
        self.generate()
        proto = self.proto.read_text("utf-8")
        proto = proto.replace("CONJECTURE = 1;", "OPEN = 1;\n  POSTPONED = 8;  // Deferred")
        proto = proto.replace(
            "message Proposition {",
            "message Proposition {\n  optional string note = 10;  // Optional annotation",
        )
        self.proto.write_text(proto, encoding="utf-8")
        self.generate("--check", success=False)
        self.assertEqual(self.sql.read_text("utf-8"), SQL)
        self.generate()
        self.generate("--check")
        sql = self.sql.read_text("utf-8")
        self.assertIn("-- Optional annotation", sql)
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(sql)
            db.execute("INSERT INTO Proposition(id,statement) VALUES ('p','P')")
            self.assertEqual(
                db.execute("SELECT note,status FROM Proposition").fetchone(), (None, "OPEN")
            )
            db.execute("UPDATE Proposition SET note='Later', status='POSTPONED'")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE Proposition SET status='CONJECTURE'")

    def test_invalid_inputs_never_overwrite_the_existing_schema(self):
        original = self.proto.read_text("utf-8")
        self.sql.write_text(SQL, encoding="utf-8")
        for change, message in (
            ("not a proto", "schema.proto"),
            ("int64 priority = 10;", "unsupported field type"),
            ("repeated Status history = 10;", "unsupported enum cardinality"),
            ("optional string select = 10;", "syntax error"),
        ):
            with self.subTest(change=change):
                modified = original.replace("message Proof {", "message Proof {\n  " + change)
                self.proto.write_text(modified, encoding="utf-8")
                self.assertIn(message, self.generate(success=False))
                self.assertEqual(self.sql.read_text("utf-8"), SQL)
