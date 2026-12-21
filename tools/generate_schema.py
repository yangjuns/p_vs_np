"""Generate research_graph/schema.sql from research_graph/schema.proto.

Requires protoc 3.15+ on PATH and the Python protobuf package (4.21+).
Run python3 tools/generate_schema.py --check to verify the checked-in SQL.
"""

import argparse
import shutil
import sqlite3
import subprocess
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTO = Path("research_graph/schema.proto")
SQL = ROOT / PROTO.with_suffix(".sql")

# Relationships and constraints that Protobuf alone cannot express.
CONSTRAINTS = {
    "Inference": ("FOREIGN KEY (conclusion) REFERENCES Proposition(id)",),
    "Proof": (
        "FOREIGN KEY (proposition_id) REFERENCES Proposition(id)",
        "FOREIGN KEY (inference_id) REFERENCES Inference(id)",
        "CHECK (natural_language IS NULL OR length(trim(natural_language)) > 0)",
        "CHECK (lean_code IS NULL OR length(trim(lean_code)) > 0)",
        "CHECK (natural_language IS NOT NULL OR lean_code IS NOT NULL)",
        (
            "CHECK (status NOT IN ('LEAN_VERIFIED', 'FORMALLY_VERIFIED', 'REVOKED') "
            "OR lean_code IS NOT NULL)"
        ),
    ),
}

INDEXES = """-- 只防止重复录入完全相同的文本。写法不同的等价命题仍可分别保存。
CREATE UNIQUE INDEX statement_identity ON Proposition(statement);

-- 沿结论反查所有可能的推理路径。
CREATE INDEX incoming ON Inference(conclusion);"""


def compile_proto():
    from google.protobuf import descriptor_pb2 as pb

    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "schema.pb"
        subprocess.run(
            ["protoc", "--include_source_info", f"--descriptor_set_out={output}", str(PROTO)],
            cwd=ROOT,
            check=True,
        )
        return pb.FileDescriptorSet.FromString(output.read_bytes()).file[0]


def render(schema):
    from google.protobuf import descriptor_pb2 as pb

    # SourceCodeInfo paths alternate between a descriptor field number and a list index.
    comments = {
        tuple(loc.path): "\n-- ".join(
            line.strip() for line in (loc.trailing_comments or loc.leading_comments).splitlines()
        )
        for loc in schema.source_code_info.location
    }
    header = (
        f"-- 由 {PROTO.as_posix()} 生成。修改源文件后运行 python3 tools/generate_schema.py。\n"
        "-- SQLite 保存枚举名称，取值由 CHECK 约束。枚举值 0 表示消息未指定，1 是数据库默认值。"
    )
    sections = [header]
    enums = {}

    def register_enum(enum, path, parent=""):
        name = parent + enum.name
        values = {v.number: v.name for v in enum.value if v.number}
        if 1 not in values or len(values) != len(enum.value) - 1:
            raise ValueError(f"{name} requires a default numbered 1 and distinct enum numbers")
        enums[f".{schema.package}.{name}"] = values
        notes = [
            f"--   {value.name}  {comments[path + (pb.EnumDescriptorProto.VALUE_FIELD_NUMBER, i)]}"
            for i, value in enumerate(enum.value)
            if value.number
        ]
        sections.append("\n".join([f"-- {name}", *notes]))

    for i, enum in enumerate(schema.enum_type):
        register_enum(enum, (pb.FileDescriptorProto.ENUM_TYPE_FIELD_NUMBER, i))
    for i, message in enumerate(schema.message_type):
        path = (pb.FileDescriptorProto.MESSAGE_TYPE_FIELD_NUMBER, i)
        for j, enum in enumerate(message.enum_type):
            register_enum(
                enum, path + (pb.DescriptorProto.ENUM_TYPE_FIELD_NUMBER, j), message.name + "."
            )

        columns, checks = [], []
        choices = defaultdict(list)
        for j, field in enumerate(message.field):
            name = field.name
            if field.type == field.TYPE_ENUM:
                if field.label == field.LABEL_REPEATED or field.HasField("oneof_index"):
                    raise ValueError(f"unsupported enum cardinality for {message.name}.{name}")
                enum = enums[field.type_name]
                spec = f"ENUM NOT NULL DEFAULT '{enum[1]}'"
                allowed = ", ".join(f"'{value}'" for value in enum.values())
                checks.append(f"CHECK ({name} IN ({allowed}))")
            elif field.type != field.TYPE_STRING:
                raise ValueError(f"unsupported field type for {message.name}.{name}")
            elif field.label == field.LABEL_REPEATED:
                spec = "TEXT NOT NULL DEFAULT '[]'"
                checks.append(f"CHECK (json_valid({name}) AND json_type({name}) = 'array')")
            elif name == "id":
                spec = "TEXT PRIMARY KEY NOT NULL"
            elif field.proto3_optional:
                spec = "TEXT"
            elif field.HasField("oneof_index"):
                spec = "TEXT"
                choices[field.oneof_index].append(name)
            else:
                spec = "TEXT NOT NULL"
            note = comments[path + (pb.DescriptorProto.FIELD_FIELD_NUMBER, j)]
            columns.append((f"    {name} {spec}", note))

        for names in choices.values():
            # The database requires a choice even though wire messages may omit it.
            count = " + ".join(f"({name} IS NOT NULL)" for name in names)
            checks.append(f"CHECK ({count} = 1)")
        checks.extend(CONSTRAINTS.get(message.name, ()))
        lines = [f"-- {comments[path]}", f"CREATE TABLE {message.name} ("]
        for index, (column, note) in enumerate(columns):
            if checks or index < len(columns) - 1:
                column += ","
            lines.append(column.ljust(48) + "-- " + note)
        if checks:
            lines.append(",\n".join("    " + check for check in checks))
        lines.append(");")
        sections.append("\n".join(lines))
    return "\n\n".join([*sections, INDEXES]) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the SQL is out of date")
    args = parser.parse_args()
    if not shutil.which("protoc"):
        parser.error("install protoc 3.15 or later and make it available on PATH")
    try:
        sql = render(compile_proto())
    except ImportError as exc:
        parser.error(f"install the Python protobuf package (4.21 or later): {exc}")
    # Let SQLite validate the generated DDL before replacing a working schema.
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(sql)
        db.execute("PRAGMA foreign_key_check").fetchall()
    if args.check:
        if not SQL.is_file() or SQL.read_text(encoding="utf-8") != sql:
            raise SystemExit("schema.sql is out of date. Run python3 tools/generate_schema.py")
    else:
        SQL.write_text(sql, encoding="utf-8")


if __name__ == "__main__":
    main()
