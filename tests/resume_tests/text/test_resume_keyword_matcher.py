"""Tests for resume/keyword_matcher.py unified keyword matching."""

from __future__ import annotations

import unittest

from resume.keyword_matcher import (
    KeywordInfo,
    KeywordMatcher,
    MatchResult,
    expand_keywords,
    keyword_match,
    normalize_text,
)
from tests.resume_tests.fixtures import KeywordMatcherTestMixin


class TestKeywordInfo(unittest.TestCase):
    """Tests for KeywordInfo dataclass."""

    def test_default_values(self):
        info = KeywordInfo(keyword="Python")
        self.assertEqual(info.keyword, "Python")
        self.assertEqual(info.tier, "preferred")
        self.assertEqual(info.weight, 1)
        self.assertIsNone(info.category)

    def test_with_values(self):
        info = KeywordInfo(
            keyword="Python",
            tier="required",
            weight=3,
            category="languages",
        )
        self.assertEqual(info.tier, "required")
        self.assertEqual(info.weight, 3)
        self.assertEqual(info.category, "languages")


class TestMatchResult(unittest.TestCase):
    """Tests for MatchResult dataclass."""

    def test_default_values(self):
        result = MatchResult(
            keyword="Python",
            tier="required",
            weight=2,
            category="languages",
        )
        self.assertEqual(result.count, 1)
        self.assertEqual(result.contexts, [])

    def test_to_dict(self):
        result = MatchResult(
            keyword="Python",
            tier="required",
            weight=2,
            category="languages",
            count=3,
        )
        d = result.to_dict()
        self.assertEqual(d["skill"], "Python")
        self.assertEqual(d["tier"], "required")
        self.assertEqual(d["weight"], 2)
        self.assertEqual(d["category"], "languages")
        self.assertEqual(d["count"], 3)


class TestKeywordMatcherSynonyms(KeywordMatcherTestMixin, unittest.TestCase):
    """Tests for KeywordMatcher synonym management."""

    def test_add_synonym(self):
        self.matcher.add_synonym("Python", "python3")
        self.assertEqual(self.matcher.canonicalize("python3"), "Python")

    def test_add_synonyms(self):
        self.matcher.add_synonyms({"Python": ["python3", "py"]})
        self.assertEqual(self.matcher.canonicalize("py"), "Python")
        self.assertEqual(self.matcher.canonicalize("python3"), "Python")

    def test_canonicalize_returns_original_if_not_found(self):
        self.assertEqual(self.matcher.canonicalize("Unknown"), "Unknown")

    def test_get_aliases(self):
        self.matcher.add_synonyms({"Python": ["python3", "py"]})
        aliases = self.matcher.get_aliases("Python")
        self.assertIn("python3", aliases)
        self.assertIn("py", aliases)

    def test_get_aliases_empty(self):
        aliases = self.matcher.get_aliases("Unknown")
        self.assertEqual(aliases, [])

    def test_expand(self):
        self.matcher.add_synonyms({"Python": ["python3", "py"]})
        expanded = self.matcher.expand("Python")
        self.assertIn("Python", expanded)
        self.assertIn("python3", expanded)
        self.assertIn("py", expanded)

    def test_expand_alias(self):
        self.matcher.add_synonyms({"Python": ["python3", "py"]})
        expanded = self.matcher.expand("py")
        self.assertIn("Python", expanded)

    def test_expand_all(self):
        self.matcher.add_synonyms({"Python": ["py"], "JavaScript": ["JS"]})
        expanded = self.matcher.expand_all(["Python", "JavaScript"])
        self.assertIn("Python", expanded)
        self.assertIn("py", expanded)
        self.assertIn("JavaScript", expanded)
        self.assertIn("JS", expanded)

    def test_expand_all_deduplicates(self):
        self.matcher.add_synonyms({"Python": ["py"]})
        expanded = self.matcher.expand_all(["Python", "Python"])
        count = sum(1 for k in expanded if k.lower() == "python")
        self.assertEqual(count, 1)

    def test_chaining(self):
        result = self.matcher.add_synonym("A", "a").add_synonyms({"B": ["b"]})
        self.assertIsInstance(result, KeywordMatcher)


class TestAddKeywordItem(KeywordMatcherTestMixin, unittest.TestCase):
    """Tests for the private _add_keyword_item per-item helper.

    add_keywords_from_spec exercises this indirectly, but not its individual
    input-shape branches (skill-key dict, name-key dict, bare string, and the
    ignore-invalid-input cases) in isolation.
    """

    def test_adds_dict_with_skill_key(self):
        self.matcher._add_keyword_item({"skill": "Python", "weight": 2}, "required")
        info = self.matcher.get_keyword_info("Python")
        self.assertIsNotNone(info)
        self.assertEqual(info.weight, 2)
        self.assertEqual(info.tier, "required")

    def test_adds_dict_with_name_key(self):
        self.matcher._add_keyword_item({"name": "AWS"}, "preferred", category="cloud")
        info = self.matcher.get_keyword_info("AWS")
        self.assertIsNotNone(info)
        self.assertEqual(info.category, "cloud")

    def test_adds_string_item(self):
        self.matcher._add_keyword_item("Docker", "nice")
        info = self.matcher.get_keyword_info("Docker")
        self.assertIsNotNone(info)
        self.assertEqual(info.tier, "nice")

    def test_ignores_empty_dict(self):
        self.matcher._add_keyword_item({}, "required")
        self.assertEqual(len(self.matcher.keywords), 0)

    def test_ignores_empty_string(self):
        self.matcher._add_keyword_item("", "required")
        self.assertEqual(len(self.matcher.keywords), 0)

    def test_ignores_non_string_non_dict(self):
        self.matcher._add_keyword_item(123, "required")
        self.assertEqual(len(self.matcher.keywords), 0)


class TestKeywordMatcherKeywordRegistration(KeywordMatcherTestMixin, unittest.TestCase):
    """Tests for KeywordMatcher keyword registration."""

    def test_add_keyword(self):
        self.matcher.add_keyword("Python", tier="required", weight=2)
        self.assertIn("Python", self.matcher.keywords)
        info = self.matcher.get_keyword_info("Python")
        self.assertEqual(info.tier, "required")
        self.assertEqual(info.weight, 2)

    def test_add_keywords(self):
        self.matcher.add_keywords(["Python", "Java"], tier="required")
        self.assertIn("Python", self.matcher.keywords)
        self.assertIn("Java", self.matcher.keywords)

    def test_add_keywords_from_spec(self):
        spec = {
            "required": ["Python", {"skill": "Java", "weight": 2}],
            "preferred": ["Docker"],
            "categories": {
                "tools": ["Git", "VSCode"],
            },
        }
        self.matcher.add_keywords_from_spec(spec)
        self.assertIn("Python", self.matcher.keywords)
        self.assertIn("Java", self.matcher.keywords)
        self.assertIn("Docker", self.matcher.keywords)
        self.assertIn("Git", self.matcher.keywords)

    def test_get_keyword_info_not_found(self):
        info = self.matcher.get_keyword_info("Unknown")
        self.assertIsNone(info)

    def test_keyword_with_category(self):
        self.matcher.add_keyword("Python", category="languages")
        info = self.matcher.get_keyword_info("Python")
        self.assertEqual(info.category, "languages")

    def test_chaining(self):
        result = self.matcher.add_keyword("A").add_keywords(["B", "C"])
        self.assertIsInstance(result, KeywordMatcher)


class TestKeywordMatcherTextMatching(KeywordMatcherTestMixin, unittest.TestCase):
    """Tests for KeywordMatcher text matching."""

    def test_match_keyword(self):
        self.assertTrue(self.matcher.match_keyword("I love Python", "Python"))
        self.assertFalse(self.matcher.match_keyword("I love Java", "Python"))

    def test_match_keyword_case_insensitive(self):
        self.assertTrue(self.matcher.match_keyword("I love PYTHON", "python"))

    def test_match_keyword_word_boundary(self):
        # word_boundary=True still falls back to substring if boundary check fails
        # So "Java" matches "JavaScript" via substring
        self.assertTrue(
            self.matcher.match_keyword("JavaScript developer", "Java", word_boundary=True)
        )
        # But "Java" also matches as a standalone word
        self.assertTrue(self.matcher.match_keyword("Java and Python", "Java", word_boundary=True))

    def test_match_keyword_empty(self):
        self.assertFalse(self.matcher.match_keyword("", "Python"))
        self.assertFalse(self.matcher.match_keyword("Python", ""))

    def test_matches(self):
        self.matcher.add_keyword("Python")
        self.assertTrue(self.matcher.matches("Experience with Python"))
        self.assertFalse(self.matcher.matches("Experience with Java"))

    def test_matches_with_synonyms(self):
        self.matcher.add_synonyms({"Python": ["python3"]})
        self.matcher.add_keyword("Python")
        self.assertTrue(self.matcher.matches("Experience with python3"))

    def test_matches_any(self):
        self.assertTrue(self.matcher.matches_any("Python developer", ["Python", "Java"]))
        self.assertFalse(self.matcher.matches_any("Go developer", ["Python", "Java"]))

    def test_matches_any_with_synonyms(self):
        self.matcher.add_synonyms({"Python": ["py"]})
        self.assertTrue(self.matcher.matches_any("py developer", ["Python"]))


class TestKeywordMatcherFindMatches(KeywordMatcherTestMixin, unittest.TestCase):
    """Tests for KeywordMatcher find_matches."""

    def setUp(self):
        super().setUp()
        self.matcher.add_keyword("Python", tier="required", weight=2)
        self.matcher.add_keyword("Docker", tier="preferred", weight=1)

    def test_find_matches(self):
        results = self.matcher.find_matches("Python and Docker experience")
        keywords = [r.keyword for r in results]
        self.assertIn("Python", keywords)
        self.assertIn("Docker", keywords)

    def test_find_matches_empty(self):
        results = self.matcher.find_matches("Java experience")
        self.assertEqual(results, [])

    def test_find_matching_keywords(self):
        matched = self.matcher.find_matching_keywords(
            "Python and Docker",
            ["Python", "Docker", "Java"],
        )
        self.assertIn("Python", matched)
        self.assertIn("Docker", matched)
        self.assertNotIn("Java", matched)


class TestKeywordMatcherScoring(KeywordMatcherTestMixin, unittest.TestCase):
    """Tests for KeywordMatcher scoring."""

    def setUp(self):
        super().setUp()
        self.matcher.add_keyword("Python", weight=3)
        self.matcher.add_keyword("Docker", weight=2)
        self.matcher.add_keyword("Git", weight=1)

    def test_score_single_match(self):
        score = self.matcher.score("Python developer")
        self.assertEqual(score, 3)

    def test_score_multiple_matches(self):
        score = self.matcher.score("Python and Docker experience")
        self.assertEqual(score, 5)

    def test_score_no_matches(self):
        score = self.matcher.score("Java developer")
        self.assertEqual(score, 0)

    def test_score_texts_deduplicates(self):
        # Same keyword in multiple texts should only count once
        score = self.matcher.score_texts(
            [
                "Python developer",
                "More Python experience",
            ]
        )
        self.assertEqual(score, 3)  # Not 6

    def test_score_texts_multiple_keywords(self):
        score = self.matcher.score_texts(
            [
                "Python developer",
                "Docker expert",
            ]
        )
        self.assertEqual(score, 5)


class TestKeywordMatcherBulkOperations(KeywordMatcherTestMixin, unittest.TestCase):
    """Tests for KeywordMatcher bulk operations."""

    def setUp(self):
        super().setUp()
        self.matcher.add_keyword("Python", tier="required", weight=2)
        self.matcher.add_keyword("API", tier="preferred", weight=1)

    def test_collect_matches_from_candidate(self):
        candidate = {
            "summary": "Experienced Python developer",
            "skills": ["Python", "Java"],
            "experience": [
                {
                    "title": "Python Developer",
                    "company": "TechCorp",
                    "bullets": ["Built APIs with Python"],
                }
            ],
        }
        results = self.matcher.collect_matches_from_candidate(candidate)
        self.assertIn("Python", results)
        self.assertIn("API", results)
        # Python appears in summary, skills, title, and bullet
        self.assertGreater(results["Python"].count, 1)

    def test_score_experience_roles(self):
        candidate = {
            "experience": [
                {
                    "title": "Java Developer",
                    "company": "Corp",
                    "bullets": ["Java things"],
                },
                {
                    "title": "Python Developer",
                    "company": "TechCo",
                    "bullets": ["Built APIs", "Python scripts"],
                },
            ],
        }
        scores = self.matcher.score_experience_roles(candidate)
        # Second role (index 1) should score higher
        self.assertEqual(scores[0][0], 1)  # Index of highest scoring role
        self.assertGreater(scores[0][1], scores[1][1])  # Higher score


class TestConvenienceFunctions(unittest.TestCase):
    """Tests for standalone convenience functions."""

    def test_normalize_text(self):
        self.assertEqual(normalize_text("  Hello  World  "), "hello world")
        self.assertEqual(normalize_text(""), "")

    def test_keyword_match(self):
        self.assertTrue(keyword_match("Python developer", "Python"))
        self.assertFalse(keyword_match("Java developer", "Python"))

    def test_expand_keywords(self):
        expanded = expand_keywords(
            ["Python"],
            synonyms={"Python": ["python3", "py"]},
        )
        self.assertIn("Python", expanded)
        self.assertIn("python3", expanded)
        self.assertIn("py", expanded)

    def test_expand_keywords_no_synonyms(self):
        expanded = expand_keywords(["Python", "Java"])
        self.assertIn("Python", expanded)
        self.assertIn("Java", expanded)


class TestKeywordInfoSadPath(unittest.TestCase):
    """Sad-path tests for KeywordInfo dataclass."""

    def test_missing_required_keyword_raises_type_error(self):
        with self.assertRaises(TypeError):
            KeywordInfo()  # keyword has no default; must be supplied


class TestKeywordMatcherConstructorSadPath(unittest.TestCase):
    """Sad-path tests for KeywordMatcher construction."""

    def test_unexpected_keyword_argument_raises_type_error(self):
        with self.assertRaises(TypeError):
            KeywordMatcher(unexpected_kwarg="bad")


class TestKeywordMatcherAddKeywordSadPath(KeywordMatcherTestMixin, unittest.TestCase):
    """Sad-path tests for KeywordMatcher.add_keyword."""

    def test_add_keyword_none_raises_attribute_error(self):
        with self.assertRaises(AttributeError):
            self.matcher.add_keyword(None)

    def test_add_keyword_duplicate_overwrites_previous_metadata(self):
        self.matcher.add_keyword("Python", tier="preferred", weight=1)
        self.matcher.add_keyword("Python", tier="required", weight=5)
        info = self.matcher.get_keyword_info("Python")
        self.assertEqual(info.tier, "required")
        self.assertEqual(info.weight, 5)


class TestKeywordMatcherExpandSadPath(KeywordMatcherTestMixin, unittest.TestCase):
    """Sad-path tests for KeywordMatcher.expand."""

    def test_expand_none_raises_attribute_error(self):
        with self.assertRaises(AttributeError):
            self.matcher.expand(None)


class TestKeywordMatcherExpandAllSadPath(KeywordMatcherTestMixin, unittest.TestCase):
    """Sad-path tests for KeywordMatcher.expand_all."""

    def test_expand_all_empty_iterable_returns_empty_list(self):
        expanded = self.matcher.expand_all([])
        self.assertEqual(expanded, [])

    def test_expand_all_skips_none_and_empty_string_entries(self):
        expanded = self.matcher.expand_all([None, "", "Python"])
        self.assertEqual(expanded, ["Python"])


class TestKeywordMatcherMatchesSadPath(KeywordMatcherTestMixin, unittest.TestCase):
    """Sad-path tests for KeywordMatcher.matches."""

    def test_matches_empty_text_returns_false(self):
        self.matcher.add_keyword("Python")
        self.assertFalse(self.matcher.matches(""))

    def test_matches_with_no_registered_keywords_returns_false(self):
        self.assertFalse(self.matcher.matches("Python developer"))


class TestKeywordMatcherSynonymRegistrationEdges(KeywordMatcherTestMixin, unittest.TestCase):
    """Edge cases for add_synonym / add_synonyms registration."""

    def test_add_synonym_repeated_alias_is_stored_once_and_matches_case_insensitively(self):
        self.matcher.add_synonym("Python", "py")
        self.assertEqual(self.matcher.get_aliases("Python"), ["py"])
        self.matcher.add_synonym("Python", "py")
        self.assertEqual(self.matcher.get_aliases("Python"), ["py"])
        self.assertEqual(self.matcher.canonicalize("PY"), "Python")

    def test_add_synonyms_skips_empty_aliases_and_tolerates_none_values(self):
        self.matcher.add_synonyms({"Python": ["py", "", None], "Go": None})
        self.assertEqual(self.matcher.get_aliases("Python"), ["py"])
        self.assertEqual(self.matcher.canonicalize("py"), "Python")
        self.assertEqual(self.matcher.canonicalize(""), "")
        self.assertEqual(self.matcher.get_aliases("Go"), [])
        self.assertEqual(self.matcher.canonicalize("go"), "Go")

    def test_add_synonyms_none_mapping_registers_nothing_and_returns_self(self):
        result = self.matcher.add_synonyms(None)
        self.assertIs(result, self.matcher)
        self.assertEqual(self.matcher.canonicalize("Python"), "Python")
        self.assertEqual(self.matcher.get_aliases("Python"), [])

    def test_add_synonyms_repeated_alias_is_stored_once(self):
        self.matcher.add_synonyms({"Python": ["py"]})
        self.matcher.add_synonyms({"Python": ["py", "python3"]})
        self.assertEqual(self.matcher.get_aliases("Python"), ["py", "python3"])


class TestKeywordMatchEngineRegistrationEdges(KeywordMatcherTestMixin, unittest.TestCase):
    """Edge cases for add_keywords / add_keywords_from_spec."""

    def test_add_keywords_skips_empty_entries_and_tolerates_none(self):
        result = self.matcher.add_keywords(["Python", "", None, "Go"])
        self.assertIs(result, self.matcher)
        self.assertEqual(self.matcher.keywords, ["Python", "Go"])
        self.matcher.add_keywords(None)
        self.assertEqual(self.matcher.keywords, ["Python", "Go"])

    def test_add_keywords_canonicalizes_aliases_into_one_entry(self):
        self.matcher.add_synonyms({"Python": ["py"]})
        self.matcher.add_keywords(["py", "Python"], tier="required", weight=4)
        self.assertEqual(self.matcher.keywords, ["Python"])
        info = self.matcher.get_keyword_info("py")
        self.assertIsNotNone(info)
        self.assertEqual(info.weight, 4)

    def test_add_keywords_from_spec_tolerates_null_sections_and_skips_blank_items(self):
        spec = {
            "required": None,
            "preferred": [{"weight": 5}, "", "Docker"],
            "nice": [{"name": "Git", "weight": 2}],
            "categories": {"cloud": None, "tools": ["Make"]},
        }
        result = self.matcher.add_keywords_from_spec(spec)
        self.assertIs(result, self.matcher)
        self.assertEqual(sorted(self.matcher.keywords), ["Docker", "Git", "Make"])
        self.assertEqual(self.matcher.get_keyword_info("Git").tier, "nice")
        self.assertEqual(self.matcher.get_keyword_info("Git").weight, 2)
        self.assertEqual(self.matcher.get_keyword_info("Make").category, "tools")

    def test_add_keywords_from_spec_null_categories_and_empty_spec_register_nothing(self):
        self.matcher.add_keywords_from_spec({})
        self.matcher.add_keywords_from_spec({"categories": None})
        self.assertEqual(self.matcher.keywords, [])


class TestKeywordMatchEngineMatchingEdges(KeywordMatcherTestMixin, unittest.TestCase):
    """Edge cases for find_matching_keywords / score_texts."""

    def test_find_matching_keywords_skips_empty_and_dedupes_by_canonical(self):
        self.matcher.add_synonyms({"Python": ["py"]})
        matched = self.matcher.find_matching_keywords(
            "py developer", ["Python", "py", "", None, "Java"]
        )
        self.assertEqual(matched, ["Python"])

    def test_find_matching_keywords_none_keywords_returns_empty_list(self):
        self.assertEqual(self.matcher.find_matching_keywords("Python", None), [])
        self.assertEqual(self.matcher.find_matching_keywords("Python", ["Python"]), ["Python"])

    def test_find_matching_keywords_without_synonym_expansion_misses_alias(self):
        self.matcher.add_synonyms({"Python": ["py"]})
        self.assertEqual(
            self.matcher.find_matching_keywords("py dev", ["Python"], expand_synonyms=False), []
        )
        self.assertEqual(self.matcher.find_matching_keywords("py dev", ["Python"]), ["Python"])

    def test_score_texts_none_and_empty_inputs_score_zero(self):
        self.matcher.add_keyword("Python", weight=3)
        self.assertEqual(self.matcher.score_texts(None), 0)
        self.assertEqual(self.matcher.score_texts([]), 0)
        self.assertEqual(self.matcher.score_texts(["", "Java"]), 0)
        self.assertEqual(self.matcher.score_texts(["", "Python"]), 3)

    def test_score_texts_without_registered_keywords_scores_zero(self):
        self.assertEqual(self.matcher.score_texts(["Python developer"]), 0)

    def test_score_texts_counts_synonym_hits_across_texts_once(self):
        self.matcher.add_synonyms({"Python": ["py"]})
        self.matcher.add_keyword("Python", weight=3)
        self.assertEqual(self.matcher.score_texts(["py dev", "Python dev"]), 3)
        self.assertEqual(
            self.matcher.score_texts(["py dev"], expand_synonyms=False),
            0,
        )


class TestExpandKeywordsEdges(unittest.TestCase):
    """Edge cases for the standalone expand_keywords helper."""

    def test_expand_keywords_skips_empty_inputs_and_empty_aliases(self):
        expanded = expand_keywords(
            ["Python", "", None],
            synonyms={"Python": ["py", ""]},
        )
        self.assertEqual(expanded, ["Python", "py"])

    def test_expand_keywords_none_keywords_returns_empty_list(self):
        self.assertEqual(expand_keywords(None, synonyms={"Python": ["py"]}), [])
        self.assertEqual(expand_keywords(["Python"], synonyms={"Python": ["py"]}), ["Python", "py"])


class TestMatchResultToDictEdges(unittest.TestCase):
    """Edge cases for MatchResult.to_dict."""

    def test_to_dict_keeps_none_category_and_omits_contexts(self):
        result = MatchResult(
            keyword="Go",
            tier="nice",
            weight=1,
            category=None,
            count=2,
            contexts=["[summary] Go dev"],
        )
        self.assertEqual(
            result.to_dict(),
            {"skill": "Go", "tier": "nice", "weight": 1, "category": None, "count": 2},
        )


if __name__ == "__main__":
    unittest.main()
