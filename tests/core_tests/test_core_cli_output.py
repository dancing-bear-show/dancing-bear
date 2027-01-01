"""Tests for core/cli_output.py uncovered branches."""

from __future__ import annotations

import json
import sys
import unittest
import unittest.mock
from dataclasses import dataclass
from enum import Enum
from io import StringIO
from typing import Any, cast

from core.cli_output import (
    OutputConfig,
    OutputFormat,
    OutputWriter,
    csv_safe_cell,
    emit_one,
    emit_rows,
    normalize_for_output,
    output,
    output_json,
    output_table,
    output_yaml,
)


@dataclass
class SampleData:
    name: str
    value: int


class SampleEnum(Enum):
    FIRST = "first"


class TestOutputConfig(unittest.TestCase):
    def test_default_stream_is_stdout(self):
        import sys

        config = OutputConfig()
        self.assertIs(config.stream, sys.stdout)

    def test_custom_file_stream(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        self.assertIs(config.stream, buf)


class TestOutputWriterPrint(unittest.TestCase):
    def test_print_to_stream(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        writer.print("hello world")
        self.assertIn("hello world", buf.getvalue())

    def test_quiet_mode_suppresses_print(self):
        buf = StringIO()
        config = OutputConfig(file=buf, quiet=True)
        writer = OutputWriter(config)
        writer.print("should not appear")
        self.assertEqual(buf.getvalue(), "")

    def test_print_error_to_stderr(self):
        buf = StringIO()
        writer = OutputWriter()
        with unittest.mock.patch("sys.stderr", buf):
            writer.print_error("something went wrong")
        self.assertIn("Error: something went wrong", buf.getvalue())

    def test_print_error_honours_configured_file(self):
        """An explicit file captures diagnostics, not just normal output.

        Without this, a caller that injects OutputConfig(file=buf) to capture
        output silently misses everything print_error writes.
        """
        buf = StringIO()
        writer = OutputWriter(OutputConfig(file=buf))
        writer.print_error("boom")
        self.assertIn("Error: boom", buf.getvalue())

    def test_print_warning_honours_configured_file(self):
        buf = StringIO()
        writer = OutputWriter(OutputConfig(file=buf))
        writer.print_warning("careful")
        self.assertIn("Warning: careful", buf.getvalue())

    def test_print_warning_to_stderr(self):
        buf = StringIO()
        writer = OutputWriter()
        with unittest.mock.patch("sys.stderr", buf):
            writer.print_warning("be careful")
        self.assertIn("Warning: be careful", buf.getvalue())

    def test_print_verbose_when_verbose(self):
        buf = StringIO()
        config = OutputConfig(file=buf, verbose=True)
        writer = OutputWriter(config)
        writer.print_verbose("verbose message")
        self.assertIn("verbose message", buf.getvalue())

    def test_print_verbose_suppressed_when_not_verbose(self):
        buf = StringIO()
        config = OutputConfig(file=buf, verbose=False)
        writer = OutputWriter(config)
        writer.print_verbose("should not appear")
        self.assertEqual(buf.getvalue(), "")

    def test_print_success(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        writer.print_success("all good")
        self.assertIn("all good", buf.getvalue())

    def test_print_dry_run(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        writer.print_dry_run("would do something")
        self.assertIn("[dry-run] would do something", buf.getvalue())


class TestOutputWriterDataFormats(unittest.TestCase):
    def test_print_data_json(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.JSON, file=buf)
        writer = OutputWriter(config)
        writer.print_data({"key": "value"})
        data = json.loads(buf.getvalue())
        self.assertEqual(data["key"], "value")

    def test_print_data_json_list(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.JSON, file=buf)
        writer = OutputWriter(config)
        writer.print_data([1, 2, 3])
        data = json.loads(buf.getvalue())
        self.assertEqual(data, [1, 2, 3])

    def test_print_data_text_string(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TEXT, file=buf)
        writer = OutputWriter(config)
        writer.print_data("plain text")
        self.assertIn("plain text", buf.getvalue())

    def test_print_data_text_list(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TEXT, file=buf)
        writer = OutputWriter(config)
        writer.print_data(["item1", "item2"])
        self.assertIn("item1", buf.getvalue())
        self.assertIn("item2", buf.getvalue())

    def test_print_data_text_dict(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TEXT, file=buf)
        writer = OutputWriter(config)
        writer.print_data({"a": 1, "b": 2})
        self.assertIn("a", buf.getvalue())
        self.assertIn("b", buf.getvalue())

    def test_print_data_text_dataclass(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TEXT, file=buf)
        writer = OutputWriter(config)
        writer.print_data(SampleData(name="test", value=42))
        self.assertIn("name", buf.getvalue())
        self.assertIn("value", buf.getvalue())

    def test_print_data_text_other(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TEXT, file=buf)
        writer = OutputWriter(config)
        writer.print_data(12345)
        self.assertIn("12345", buf.getvalue())

    def test_print_data_yaml_fallback_json(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.YAML, file=buf)
        writer = OutputWriter(config)
        with unittest.mock.patch.dict("sys.modules", {"yaml": None}):
            writer.print_data({"key": "value"})
        # If yaml not available, should fallback to JSON
        output = buf.getvalue()
        self.assertTrue(output.strip())  # some output produced

    def test_print_data_table_with_headers(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TABLE, file=buf)
        writer = OutputWriter(config)
        data = [{"name": "Alice", "age": "30"}, {"name": "Bob", "age": "25"}]
        writer.print_data(data, headers=["name", "age"])
        output = buf.getvalue()
        self.assertIn("name", output)
        self.assertIn("Alice", output)
        self.assertIn("Bob", output)

    def test_print_data_table_infers_headers(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TABLE, file=buf)
        writer = OutputWriter(config)
        data = [{"name": "Alice", "score": "100"}]
        writer.print_data(data)
        output = buf.getvalue()
        self.assertIn("name", output)
        self.assertIn("Alice", output)

    def test_print_data_table_no_headers_list_of_lists(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TABLE, file=buf)
        writer = OutputWriter(config)
        data = [["a", "b"], ["c", "d"]]
        writer.print_data(data)
        output = buf.getvalue()
        self.assertIn("a | b", output)

    def test_print_data_table_no_headers_simple_values(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TABLE, file=buf)
        writer = OutputWriter(config)
        writer.print_data(["single", "items"])
        output = buf.getvalue()
        self.assertIn("single", output)

    def test_print_data_table_empty(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.TABLE, file=buf)
        writer = OutputWriter(config)
        writer.print_data([])
        # Empty table produces no output
        self.assertEqual(buf.getvalue(), "")


class TestOutputWriterList(unittest.TestCase):
    def test_print_list_default_bullet(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        writer.print_list(["apple", "banana"])
        self.assertIn("- apple", buf.getvalue())
        self.assertIn("- banana", buf.getvalue())

    def test_print_list_custom_bullet(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        writer.print_list(["item"], bullet="*")
        self.assertIn("* item", buf.getvalue())

    def test_print_list_with_indent(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        writer.print_list(["item"], indent=4)
        self.assertIn("    - item", buf.getvalue())

    def test_print_list_json_format(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.JSON, file=buf)
        writer = OutputWriter(config)
        writer.print_list(["a", "b"])
        data = json.loads(buf.getvalue())
        self.assertEqual(data, ["a", "b"])

    def test_print_list_yaml_format(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.YAML, file=buf)
        writer = OutputWriter(config)
        writer.print_list(["a", "b"])
        # Should call _print_yaml
        output = buf.getvalue()
        self.assertTrue(output.strip())


class TestOutputWriterDict(unittest.TestCase):
    def test_print_dict_text(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        writer.print_dict({"key": "value", "num": 42})
        output = buf.getvalue()
        self.assertIn("key: value", output)
        self.assertIn("num: 42", output)

    def test_print_dict_custom_separator(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        writer.print_dict({"k": "v"}, separator=" = ")
        self.assertIn("k = v", buf.getvalue())

    def test_print_dict_with_indent(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        writer.print_dict({"k": "v"}, indent=2)
        self.assertIn("  k: v", buf.getvalue())

    def test_print_dict_json_format(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.JSON, file=buf)
        writer = OutputWriter(config)
        writer.print_dict({"x": 1})
        data = json.loads(buf.getvalue())
        self.assertEqual(data["x"], 1)

    def test_print_dict_yaml_format(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.YAML, file=buf)
        writer = OutputWriter(config)
        writer.print_dict({"x": 1})
        output = buf.getvalue()
        self.assertTrue(output.strip())


class TestNormalizeForJson(unittest.TestCase):
    def test_dataclass_normalized(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.JSON, file=buf)
        writer = OutputWriter(config)
        writer.print_data(SampleData(name="test", value=99))
        data = json.loads(buf.getvalue())
        self.assertEqual(data["name"], "test")
        self.assertEqual(data["value"], 99)

    def test_enum_normalized(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.JSON, file=buf)
        writer = OutputWriter(config)
        writer.print_data({"fmt": SampleEnum.FIRST})
        data = json.loads(buf.getvalue())
        self.assertEqual(data["fmt"], "first")

    def test_nested_list_normalized(self):
        buf = StringIO()
        config = OutputConfig(format=OutputFormat.JSON, file=buf)
        writer = OutputWriter(config)
        writer.print_data({"items": [SampleData("a", 1)]})
        data = json.loads(buf.getvalue())
        self.assertEqual(data["items"][0]["name"], "a")


class TestConvenienceFunctions(unittest.TestCase):
    def test_output_json(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            output_json({"key": "val"})
        data = json.loads(buf.getvalue())
        self.assertEqual(data["key"], "val")

    def test_output_yaml(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            output_yaml({"key": "val"})
        # Should produce some output
        self.assertTrue(buf.getvalue().strip())

    def test_output_table(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            output_table([{"col": "row1"}, {"col": "row2"}])
        self.assertIn("col", buf.getvalue())
        self.assertIn("row1", buf.getvalue())

    def test_output_table_with_explicit_headers(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            output_table([{"col": "val"}], headers=["col"])
        self.assertIn("col", buf.getvalue())

    def test_output_text(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            output("plain text")
        self.assertIn("plain text", buf.getvalue())


class TestRowToStrings(unittest.TestCase):
    def setUp(self):
        self.writer = OutputWriter()

    def test_dict_with_headers(self):
        row = {"name": "Alice", "age": 30}
        result = self.writer._row_to_strings(row, ["name", "age"])
        self.assertEqual(result, ["Alice", "30"])

    def test_dict_without_headers(self):
        row = {"name": "Bob", "age": 25}
        result = self.writer._row_to_strings(row)
        self.assertIn("Bob", result)

    def test_list_row(self):
        row = ["col1", "col2"]
        result = self.writer._row_to_strings(row)
        self.assertEqual(result, ["col1", "col2"])

    def test_tuple_row(self):
        row = ("a", "b")
        result = self.writer._row_to_strings(row)
        self.assertEqual(result, ["a", "b"])

    def test_scalar_row(self):
        result = self.writer._row_to_strings("single")
        self.assertEqual(result, ["single"])


class TestToRows(unittest.TestCase):
    def setUp(self):
        self.writer = OutputWriter()

    def test_list_returned_as_is(self):
        result = self.writer._to_rows([1, 2, 3])
        self.assertEqual(result, [1, 2, 3])

    def test_tuple_converted_to_list(self):
        result = self.writer._to_rows((1, 2))
        self.assertEqual(result, [1, 2])

    def test_dict_wrapped_in_list(self):
        result = self.writer._to_rows({"a": 1})
        self.assertEqual(result, [{"a": 1}])

    def test_dataclass_wrapped(self):
        result = self.writer._to_rows(SampleData("test", 5))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["name"], "test")

    def test_other_wrapped_in_list(self):
        result = self.writer._to_rows("string")
        self.assertEqual(result, ["string"])


class TestOutputWriterPrintSadPath(unittest.TestCase):
    def test_print_raises_on_invalid_file_kwarg(self):
        writer = OutputWriter()

        class NoWrite:
            """Object without a write() method, invalid as a print() file target."""

        with self.assertRaises(AttributeError):
            writer.print("hello", file=NoWrite())


class TestOutputWriterListSadPath(unittest.TestCase):
    def test_print_list_raises_on_none_items(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        with self.assertRaises(TypeError):
            # cast exercises the Sequence contract on list() — intentional wrong type.
            writer.print_list(cast(Any, None))


class TestOutputWriterDictSadPath(unittest.TestCase):
    def test_print_dict_raises_on_non_dict_data(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        with self.assertRaises(AttributeError):
            # cast exercises the dict.items() contract — intentional wrong type.
            writer.print_dict(cast(Any, "not a dict"))

    def test_print_dict_raises_on_none_data(self):
        buf = StringIO()
        config = OutputConfig(file=buf)
        writer = OutputWriter(config)
        with self.assertRaises(AttributeError):
            # cast exercises the dict.items() contract — intentional wrong type.
            writer.print_dict(cast(Any, None))


class TestToRowsSadPath(unittest.TestCase):
    def setUp(self):
        self.writer = OutputWriter()

    def test_to_rows_raises_on_dataclass_type_not_instance(self):
        # SampleData the class itself (not an instance) is_dataclass()==True,
        # but asdict() requires an instance and raises TypeError.
        with self.assertRaises(TypeError):
            self.writer._to_rows(SampleData)


class TestOutputTableSadPath(unittest.TestCase):
    def test_output_table_raises_on_dataclass_type_not_instance(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            with self.assertRaises(TypeError):
                output_table(SampleData)


class TestNonAsciiRoundTrip(unittest.TestCase):
    """Non-ASCII user data must reach stdout literally, never \\uXXXX-escaped.

    These CLIs carry email subjects, sender display names, and attachment
    filenames, where escaping is lossy for the reader.
    """

    SUBJECT = "Café ☕"

    def _capture(self, fn) -> str:
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            fn()
        return buf.getvalue()

    def assertUnescaped(self, out: str) -> None:
        self.assertIn(self.SUBJECT, out)
        self.assertNotIn("\\u00e9", out)
        self.assertNotIn("\\u2615", out)

    def test_emit_one_json_emits_literal_utf8(self):
        out = self._capture(lambda: emit_one({"subject": self.SUBJECT}))
        self.assertUnescaped(out)
        self.assertEqual(json.loads(out)["subject"], self.SUBJECT)

    def test_emit_one_jsonl_emits_literal_utf8(self):
        out = self._capture(lambda: emit_one({"subject": self.SUBJECT}, fmt="jsonl"))
        self.assertUnescaped(out)
        self.assertEqual(json.loads(out)["subject"], self.SUBJECT)

    def test_emit_rows_json_emits_literal_utf8(self):
        out = self._capture(lambda: emit_rows([{"subject": self.SUBJECT}], fmt="json"))
        self.assertUnescaped(out)
        self.assertEqual(json.loads(out)[0]["subject"], self.SUBJECT)

    def test_output_writer_json_emits_literal_utf8(self):
        out = self._capture(lambda: output_json({"subject": self.SUBJECT}))
        self.assertUnescaped(out)
        self.assertEqual(json.loads(out)["subject"], self.SUBJECT)

    def test_output_writer_yaml_emits_literal_utf8(self):
        out = self._capture(lambda: output_yaml({"subject": self.SUBJECT}))
        self.assertUnescaped(out)
        self.assertNotIn("\\xE9", out)

    def test_emit_rows_csv_emits_literal_utf8(self):
        out = self._capture(lambda: emit_rows([{"subject": self.SUBJECT}], fmt="csv"))
        self.assertUnescaped(out)


class TestEmitRowsYamlAndEmpty(unittest.TestCase):
    def _run(self, *args, **kwargs):
        out, err = StringIO(), StringIO()
        with unittest.mock.patch("sys.stdout", out), unittest.mock.patch("sys.stderr", err):
            rc = emit_rows(*args, **kwargs)
        return rc, out.getvalue(), err.getvalue()

    def test_yaml_rows(self):
        import yaml

        rc, out, _ = self._run([{"a": 1, "b": "x"}], "yaml")
        self.assertEqual(rc, 0)
        self.assertEqual(yaml.safe_load(out), [{"a": 1, "b": "x"}])

    def test_empty_default_prints_only_message(self):
        rc, out, err = self._run([], "json", empty_msg="none")
        self.assertEqual((rc, out), (0, ""))
        self.assertIn("none", err)

    def test_empty_structured_json_and_yaml_emit_empty_list(self):
        for fmt in ("json", "yaml"):
            with self.subTest(fmt=fmt):
                rc, out, err = self._run([], fmt, empty_msg="none", structured_empty=True)
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(out), [])
                self.assertIn("none", err)

    def test_empty_structured_csv_emits_header_only(self):
        _, out, _ = self._run([], "csv", headers=["slug", "type"], structured_empty=True)
        self.assertEqual(out.strip(), "slug,type")

    def test_empty_structured_table_prints_nothing(self):
        _, out, err = self._run([], "table", empty_msg="none", structured_empty=True)
        self.assertEqual(out, "")
        self.assertIn("none", err)


class TestEmitOneFormats(unittest.TestCase):
    def _run(self, data, fmt):
        out = StringIO()
        with unittest.mock.patch("sys.stdout", out):
            rc = emit_one(data, fmt)
        return rc, out.getvalue()

    def test_returns_zero_for_json(self):
        rc, out = self._run({"k": 1}, "json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {"k": 1})

    def test_yaml_mapping(self):
        import yaml

        _, out = self._run({"k": 1, "s": "v"}, "yaml")
        self.assertEqual(yaml.safe_load(out), {"k": 1, "s": "v"})

    def test_csv_renders_one_row(self):
        _, out = self._run({"k": 1, "s": "v"}, "csv")
        self.assertEqual(out.splitlines(), ["k,s", "1,v"])

    def test_non_dict_table_falls_back_to_json(self):
        _, out = self._run([1, 2], "table")
        self.assertEqual(json.loads(out), [1, 2])


class Color(Enum):
    RED = "red"


@dataclass
class Row:
    name: str
    color: Color
    tags: tuple[str, ...] = ()


class TestNormalizeForOutput(unittest.TestCase):
    def test_dataclass_enum_and_tuple(self):
        self.assertEqual(
            normalize_for_output(Row("a", Color.RED, ("x",))),
            {"name": "a", "color": "red", "tags": ["x"]},
        )

    def test_nested_containers(self):
        self.assertEqual(
            normalize_for_output({"rows": [Row("a", Color.RED)]}),
            {"rows": [{"name": "a", "color": "red", "tags": []}]},
        )

    def test_plain_values_and_dataclass_type_untouched(self):
        self.assertEqual(normalize_for_output("s"), "s")
        self.assertIs(normalize_for_output(Row), Row)


class TestEmitNormalizesDataclasses(unittest.TestCase):
    def _capture(self, fn, *args, **kwargs):
        out = StringIO()
        with unittest.mock.patch("sys.stdout", out):
            rc = fn(*args, **kwargs)
        return rc, out.getvalue()

    def test_emit_one_json_matches_plain_dict(self):
        _, got = self._capture(emit_one, Row("a", Color.RED))
        _, want = self._capture(emit_one, {"name": "a", "color": "red", "tags": []})
        self.assertEqual(got, want)

    def test_emit_one_jsonl_and_yaml(self):
        import yaml

        row = Row("a", Color.RED)
        _, jl = self._capture(emit_one, row, "jsonl")
        self.assertEqual(json.loads(jl)["color"], "red")
        _, ym = self._capture(emit_one, row, "yaml")
        self.assertEqual(yaml.safe_load(ym)["name"], "a")

    def test_emit_one_dataclass_csv_renders_columns(self):
        _, out = self._capture(emit_one, Row("a", Color.RED), "csv")
        self.assertEqual(out.splitlines()[0], "name,color,tags")

    def test_emit_rows_json_and_csv_with_dataclass_rows(self):
        rows = [Row("a", Color.RED), Row("b", Color.RED)]
        _, js = self._capture(emit_rows, rows, "json")
        self.assertEqual([r["name"] for r in json.loads(js)], ["a", "b"])
        _, csv_out = self._capture(emit_rows, rows, "csv", ["name", "color"])
        self.assertEqual(csv_out.splitlines(), ["name,color", "a,red", "b,red"])

    def test_emit_rows_dict_rows_unchanged_in_csv_cells(self):
        _, out = self._capture(emit_rows, [{"k": (1, 2)}], "csv")
        self.assertIn("(1, 2)", out)


class TestEmittersRouteThroughWriter(unittest.TestCase):
    """emit_one/emit_rows honor an injected OutputWriter instead of the process streams."""

    def _run(self, fn, *args, quiet=False, **kwargs):
        out, err = StringIO(), StringIO()
        writer = OutputWriter(OutputConfig(quiet=quiet))
        writer.config.file = out
        with unittest.mock.patch("sys.stdout", new=StringIO()) as real_out:
            with unittest.mock.patch("sys.stderr", new=err):
                fn(*args, writer=writer, **kwargs)
        return out.getvalue(), err.getvalue(), real_out.getvalue()

    def test_emit_rows_json_lands_in_writer_buffer_not_stdout(self):
        out, _, real = self._run(emit_rows, [{"a": 1}], "json")
        self.assertEqual(json.loads(out), [{"a": 1}])
        self.assertEqual(real, "")

    def test_emit_rows_csv_and_yaml_honor_writer(self):
        for fmt in ("csv", "yaml"):
            with self.subTest(fmt=fmt):
                out, _, real = self._run(emit_rows, [{"a": 1}], fmt)
                self.assertIn("a", out)
                self.assertEqual(real, "")

    def test_emit_one_honors_writer(self):
        out, _, real = self._run(emit_one, {"k": "v"}, "json")
        self.assertEqual(json.loads(out), {"k": "v"})
        self.assertEqual(real, "")

    def test_quiet_writer_suppresses_stdout_output(self):
        out, _, real = self._run(emit_rows, [{"a": 1}], "json", quiet=True)
        self.assertEqual((out, real), ("", ""))

    def test_empty_message_goes_to_writer_error_stream(self):
        out, _, real = self._run(emit_rows, [], "json", empty_msg="nothing", structured_empty=True)
        self.assertEqual(out.splitlines(), ["nothing", "[]"])
        self.assertEqual(real, "")

    def test_without_writer_output_still_goes_to_stdout(self):
        with unittest.mock.patch("sys.stdout", new=StringIO()) as real:
            emit_rows([{"a": 1}], "json")
        self.assertIn('"a"', real.getvalue())


class TestCsvSafe(unittest.TestCase):
    def test_formula_prefixes_are_neutralized(self):
        for text in ("=1+1", "+1", "-1", "@SUM(A1)", "\tx", "\rx"):
            with self.subTest(text=text):
                self.assertEqual(csv_safe_cell(text), "'" + text)

    def test_safe_values_pass_through(self):
        for value in ("plain", "a=b", "", 5, None, 1.5):
            with self.subTest(value=value):
                self.assertEqual(csv_safe_cell(value), value)

    def test_emit_rows_csv_safe_flag(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", new=buf):
            emit_rows([{"name": "=cmd()", "n": 1}], "csv", csv_safe=True)
        self.assertEqual(buf.getvalue().splitlines(), ["name,n", "'=cmd(),1"])

    def test_emit_rows_csv_default_is_verbatim(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", new=buf):
            emit_rows([{"name": "=cmd()"}], "csv")
        self.assertIn("=cmd()", buf.getvalue())
        self.assertNotIn("'=cmd()", buf.getvalue())


class TestOutputQuietAndFallbackSadPath(unittest.TestCase):
    def test_print_success_suppressed_when_quiet(self):
        loud = StringIO()
        OutputWriter(OutputConfig(file=loud)).print_success("done")
        quiet = StringIO()
        OutputWriter(OutputConfig(file=quiet, quiet=True)).print_success("done")
        self.assertEqual(loud.getvalue(), "done\n")
        self.assertEqual(quiet.getvalue(), "")

    def test_print_error_and_warning_not_suppressed_when_quiet(self):
        buf = StringIO()
        writer = OutputWriter(OutputConfig(file=buf, quiet=True))
        writer.print("hidden")
        writer.print_error("bad")
        writer.print_warning("careful")
        self.assertEqual(buf.getvalue(), "Error: bad\nWarning: careful\n")

    def test_output_yaml_falls_back_to_parseable_json_without_pyyaml(self):
        buf = StringIO()
        with (
            unittest.mock.patch.dict("sys.modules", {"yaml": None}),
            unittest.mock.patch("sys.stdout", buf),
        ):
            output_yaml({"key": "val"})
        self.assertEqual(json.loads(buf.getvalue()), {"key": "val"})

    def test_output_yaml_emits_yaml_when_pyyaml_available(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            output_yaml({"key": "val"})
        self.assertEqual(buf.getvalue().strip(), "key: val")

    def test_output_json_stringifies_unserializable_values(self):
        class Opaque:
            def __str__(self) -> str:
                return "opaque-value"

        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            output_json({"item": Opaque(), "n": 1})
        self.assertEqual(json.loads(buf.getvalue()), {"item": "opaque-value", "n": 1})

    def test_output_unknown_format_falls_back_to_text(self):
        buf = StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            output("plain", cast(Any, "bogus"))
            output("plain", OutputFormat.JSON)
        self.assertEqual(buf.getvalue(), 'plain\n"plain"\n')


class TestEmitDoesNotSwapProcessStreams(unittest.TestCase):
    """Emitters write to the writer's streams without redirecting sys.stdout/stderr."""

    def _emit_all(self, writer):
        emit_one({"a": 1}, writer=writer)
        emit_one({"a": 1}, "yaml", writer=writer)
        emit_one({"a": 1}, "csv", writer=writer)
        emit_rows([{"a": 1}], "json", writer=writer)
        emit_rows([{"a": 1}], "csv", writer=writer)
        emit_rows([{"a": 1}], "table", writer=writer)
        emit_rows([], "json", writer=writer)

    def test_sys_streams_untouched_while_emitting_to_writer(self):
        from core.cli_output import OutputConfig, OutputWriter

        seen = []

        class Probe(StringIO):
            def write(self, text):
                seen.append((sys.stdout, sys.stderr))
                return super().write(text)

        probe = Probe()
        out_before, err_before = sys.stdout, sys.stderr
        self._emit_all(OutputWriter(OutputConfig(file=probe)))
        self.assertIn('"a": 1', probe.getvalue())
        self.assertTrue(seen)
        for out, err in seen:
            self.assertIs(out, out_before)
            self.assertIs(err, err_before)

    def test_writer_output_not_captured_by_process_stdout(self):
        from core.cli_output import OutputConfig, OutputWriter

        proc_out, proc_err, own = StringIO(), StringIO(), StringIO()
        with (
            unittest.mock.patch("sys.stdout", proc_out),
            unittest.mock.patch("sys.stderr", proc_err),
        ):
            self._emit_all(OutputWriter(OutputConfig(file=own)))
        self.assertEqual(proc_out.getvalue(), "")
        self.assertEqual(proc_err.getvalue(), "")
        self.assertIn("No results.", own.getvalue())

    def test_quiet_writer_discards_stdout_but_keeps_diagnostics(self):
        from core.cli_output import OutputConfig, OutputWriter

        proc_out, proc_err = StringIO(), StringIO()
        with (
            unittest.mock.patch("sys.stdout", proc_out),
            unittest.mock.patch("sys.stderr", proc_err),
        ):
            emit_rows([{"a": 1}], "json", writer=OutputWriter(OutputConfig(quiet=True)))
            emit_rows([], "json", writer=OutputWriter(OutputConfig(quiet=True)))
        self.assertEqual(proc_out.getvalue(), "")
        self.assertEqual(proc_err.getvalue(), "No results.\n")


if __name__ == "__main__":
    unittest.main()
