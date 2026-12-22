"""Tests for workflow.shell_guard_args._raw_has_dynamic_expansion, the dynamic-expansion detector behind the shell-guard-refused rule."""

from __future__ import annotations

import unittest

from workflow.shell_guard_args import _raw_has_dynamic_expansion


class TestRawHasDynamicExpansion(unittest.TestCase):
    """Unit tests for ``_raw_has_dynamic_expansion`` double-quote state tracking.

    PR #437 thread PRRT_kwDOQr1kjM6ps3a3: a single quote inside double quotes
    is literal, not a quoting operator, so ``"'$CMD'"`` is dynamic.
    """

    def test_double_quoted_with_inner_single_quotes_and_dollar_is_dynamic(self) -> None:
        # "'$CMD'" — dollar inside "..." is not protected by the surrounding '...'
        self.assertTrue(_raw_has_dynamic_expansion("\"'$CMD'\""))

    def test_single_quoted_dollar_is_static(self) -> None:
        # '$CMD' — dollar inside '...' is fully protected
        self.assertFalse(_raw_has_dynamic_expansion("'$CMD'"))

    def test_double_quoted_escaped_dollar_is_static(self) -> None:
        # "\$CMD" — backslash escapes $ inside double quotes, so no expansion
        self.assertFalse(_raw_has_dynamic_expansion('"\\$CMD"'))

    def test_double_quoted_word_followed_by_unquoted_dollar_is_dynamic(self) -> None:
        # "a'b"$X — $ is outside the double-quoted span, so it expands
        self.assertTrue(_raw_has_dynamic_expansion('"a\'b"$X'))

    def test_plain_double_quoted_static_string_is_static(self) -> None:
        # "hello" — no expansion characters
        self.assertFalse(_raw_has_dynamic_expansion('"hello"'))

    def test_plain_dollar_is_dynamic(self) -> None:
        # bare $X outside any quoting
        self.assertTrue(_raw_has_dynamic_expansion("$X"))

    def test_backtick_inside_double_quotes_is_dynamic(self) -> None:
        # "`cmd`" — backtick inside double quotes still expands
        self.assertTrue(_raw_has_dynamic_expansion('"`cmd`"'))


class TestRawHasDynamicExpansionEdges(unittest.TestCase):
    """Edge inputs for ``_raw_has_dynamic_expansion``; each negative has a positive control."""

    def test_empty_string_is_static(self) -> None:
        self.assertIs(_raw_has_dynamic_expansion(""), False)
        self.assertIs(_raw_has_dynamic_expansion("$"), True)

    def test_unquoted_escaped_dollar_is_static_but_unescaped_is_dynamic(self) -> None:
        self.assertIs(_raw_has_dynamic_expansion("\\$X"), False)
        self.assertIs(_raw_has_dynamic_expansion("$X"), True)

    def test_trailing_backslash_does_not_raise_and_is_static(self) -> None:
        self.assertIs(_raw_has_dynamic_expansion("abc\\"), False)
        self.assertIs(_raw_has_dynamic_expansion("abc$"), True)

    def test_escaped_backtick_inside_double_quotes_is_static(self) -> None:
        self.assertIs(_raw_has_dynamic_expansion('"\\`cmd\\`"'), False)
        self.assertIs(_raw_has_dynamic_expansion('"`cmd`"'), True)

    def test_escaped_double_quote_inside_double_quotes_keeps_span_open(self) -> None:
        # "\"$X" — the escaped quote does not close the span, so $X still expands
        self.assertIs(_raw_has_dynamic_expansion('"\\"$X"'), True)
        self.assertIs(_raw_has_dynamic_expansion('"\\"X"'), False)

    def test_escaped_backslash_inside_double_quotes_does_not_protect_dollar(self) -> None:
        # "\\$X" — the backslash is itself escaped, so $ expands
        self.assertIs(_raw_has_dynamic_expansion('"\\\\$X"'), True)
        self.assertIs(_raw_has_dynamic_expansion('"\\\\X"'), False)

    def test_backslash_before_ordinary_char_inside_double_quotes_is_literal(self) -> None:
        # "\a$X" — backslash before 'a' is literal, $X still expands
        self.assertIs(_raw_has_dynamic_expansion('"\\a$X"'), True)
        self.assertIs(_raw_has_dynamic_expansion('"\\aX"'), False)

    def test_unterminated_double_quote_scans_to_end(self) -> None:
        self.assertIs(_raw_has_dynamic_expansion('"abc'), False)
        self.assertIs(_raw_has_dynamic_expansion('"abc$X'), True)

    def test_dollar_after_closed_single_quote_is_dynamic(self) -> None:
        self.assertIs(_raw_has_dynamic_expansion("'a'$X"), True)
        self.assertIs(_raw_has_dynamic_expansion("'a'b"), False)


if __name__ == "__main__":
    unittest.main()
