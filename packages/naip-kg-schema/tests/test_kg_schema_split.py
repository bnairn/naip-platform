"""split_statements, including every .cypher shape the two runners it replaces handle (generic labels only)."""

from __future__ import annotations

from naip.kg_schema import split_statements

# The shapes both old runners' tests and schema directories use: whole-line comments, a trailing comment after
# a statement, a ';' inside a comment, a multi-line vector index with backtick-quoted OPTIONS keys, a data
# backfill, and a final statement with no ';'.
RUNNER_FIXTURE = """\
// 001: constraints for the example graph
// Each statement ends with ';' (this comment has one too; it must not split)
CREATE CONSTRAINT thing_id IF NOT EXISTS FOR (t:Thing) REQUIRE t.id IS UNIQUE;
CREATE INDEX thing_kind IF NOT EXISTS FOR (t:Thing) ON (t.kind); // trailing comment; with a semicolon

CREATE VECTOR INDEX thing_embedding IF NOT EXISTS
FOR (t:Thing) ON (t.embedding)
OPTIONS {indexConfig: {
  `vector.dimensions`: 1536,
  `vector.similarity_function`: 'cosine'
}};

// backfill
MATCH (a:Thing)-[:PART_OF]->(b:Group)
MERGE (b)-[:HAS]->(a)
"""


def test_runner_fixture():
    assert split_statements(RUNNER_FIXTURE) == [
        "CREATE CONSTRAINT thing_id IF NOT EXISTS FOR (t:Thing) REQUIRE t.id IS UNIQUE",
        "CREATE INDEX thing_kind IF NOT EXISTS FOR (t:Thing) ON (t.kind)",
        ("CREATE VECTOR INDEX thing_embedding IF NOT EXISTS\nFOR (t:Thing) ON (t.embedding)\n"
        "OPTIONS {indexConfig: {\n  `vector.dimensions`: 1536,\n  `vector.similarity_function`: 'cosine'\n}}"),
        "MATCH (a:Thing)-[:PART_OF]->(b:Group)\nMERGE (b)-[:HAS]->(a)",
    ]


def test_semicolons_and_slashes_inside_strings_are_kept():
    text = """CREATE (:Doc {url: 'https://example.com/a;b'}); CREATE (:Doc {url: "http://x//y;z"});
    MATCH (n:`Odd;Label//x`) RETURN n"""
    assert split_statements(text) == [
        "CREATE (:Doc {url: 'https://example.com/a;b'})",
        'CREATE (:Doc {url: "http://x//y;z"})',
        "MATCH (n:`Odd;Label//x`) RETURN n",
    ]


def test_escaped_quotes():
    text = r"""RETURN 'it\'s; fine' AS a; RETURN "say \"hi;\" // not a comment" AS b; RETURN `a``b;c` AS c"""
    assert split_statements(text) == [
        r"RETURN 'it\'s; fine' AS a",
        r'RETURN "say \"hi;\" // not a comment" AS b',
        "RETURN `a``b;c` AS c",
    ]


def test_block_comments_are_dropped_even_with_semicolons():
    text = "/* header; with a semicolon */ RETURN 1;\nRETURN /* inline; */ 2; /* unterminated ; comment"
    assert split_statements(text) == ["RETURN 1", "RETURN   2"]


def test_empty_and_comment_only_text():
    assert split_statements("") == []
    assert split_statements("// only a comment\n;;\n  ; /* and a block */") == []


def test_unterminated_string_keeps_the_rest():
    assert split_statements("RETURN 'open; string") == ["RETURN 'open; string"]


def test_line_comment_at_end_without_newline():
    assert split_statements("RETURN 1 // done") == ["RETURN 1"]
