# Research hypergraph

SQLite stores three kinds of records in `Proposition`, `Inference` and `Proof`. A research goal is the ID of an ordinary proposition. A checked inference can remain conditional indefinitely.

## Read the graph

Each proposition has one identity and one current status across the graph. To assume `P` for a particular inference, include its ID in that inference's `premises`. For example, checking `[P] ⇒ (P & True)` establishes the inference. Both `P` and `(P & True)` can still be conjectures.

In the [SQLite schema](research_graph/schema.sql), propositions and inferences each store their current `status`. Each proof has a separate status. This query compares an inference with its conclusion.

```sql
SELECT
    i.premises,
    i.status AS inference_status,
    n.statement,
    n.status AS conclusion_status
FROM Inference i
JOIN Proposition n ON n.id = i.conclusion;
```

### Column guide

| Column | Meaning |
|---|---|
| `id` | Unique within its table. `Graph` also requires proposition and inference IDs to be distinct across the two tables so a proof target is unambiguous. |
| `Proposition.status`, `Inference.status` | `CONJECTURE` and `REVIEWED` are open. `FORMALLY_VERIFIED` means the claim has a checked proof or follows from a verified inference and verified premises. `DISPROVED` means its exact negation is verified. |
| `Proposition.statement` | The text of the claim. Exact duplicates are rejected. Different wordings can coexist even when logically equivalent. |
| `Inference.premises` | Ordered JSON array of distinct proposition IDs. Its order binds proof inputs. An empty array means no assumptions. |
| `Inference.conclusion` | ID of the single proposition this inference would establish. |
| `Inference.proposed_technique` | Optional suggestion for how to prove the inference. |
| `Proof.proposition_id`, `Proof.inference_id` | Exactly one identifies the proof's target. Several proofs may share the same target. |
| `Proof.natural_language`, `Proof.lean_code` | At least one nonblank argument or source is required. Verified and revoked records must retain Lean source. |
| `Proof.status` | Drafts start as `DRAFT` and can be `REVIEWED`. The built-in checker issues `FORMALLY_VERIFIED`. Withdrawn proofs are `REVOKED`. `LEAN_VERIFIED` is reserved. |

SQLite stores enum names and enforces their allowed values with `CHECK` constraints. SQLite foreign keys require the referenced proposition or inference to exist. A `CHECK` constraint requires exactly one of the two target IDs to be set. This keeps a proof of a conditional inference separate from a proof of its conclusion.

### Regenerate the SQLite schema

Edit the [Protobuf schema](research_graph/schema.proto) to change the three records. SQLite cannot import a `.proto` file directly. The official Protobuf compiler, `protoc`, produces a descriptor containing fields, comments, enums and `oneof target`. The project's [generator](tools/generate_schema.py) maps that descriptor to SQLite columns, constraints and indexes. SQL excludes enum value 0 (unspecified) and defaults to the name of value 1.

To regenerate the schema, use Python 3.11 or later, SQLite with JSON functions, and `protoc` 3.15 or later on `PATH`. Install the Python Protobuf package in your virtual environment and run the schema checks from the repository root.

```sh
python3 -m pip install 'protobuf>=4.21'
python3 tools/generate_schema.py          # Regenerate research_graph/schema.sql
python3 tools/generate_schema.py --check  # Check for changes without writing
python3 -m unittest discover -s tests -p test_schema_generation.py -v
```

The generator first executes its output in a temporary SQLite database. `--check` also compares the result with the checked-in SQL. The [schema tests](tests/test_schema_generation.py) compare compiled fields with SQLite column metadata, exercise constraints, modify temporary copies of the Protobuf schema and check that failures preserve the previous SQL file. Tests that require the compiler are skipped when either tool is missing.
