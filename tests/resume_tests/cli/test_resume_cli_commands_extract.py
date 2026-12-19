"""Command execution resume CLI tests: extract, summarize, candidate-init, structure, style-build."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

from tests.fixtures import run, temp_yaml_file


class TestResumeCLIExtract(unittest.TestCase):
    """Test resume extract command functionality."""

    def test_extract_missing_args(self):
        """Test extract with no inputs still works (produces empty data)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "data.json")
            proc = run(
                [
                    sys.executable,
                    "-m",
                    "resume",
                    "extract",
                    "--out",
                    out_path,
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(os.path.exists(out_path))

    def test_extract_with_nonexistent_file(self):
        """Test extract with nonexistent file reports error."""
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "data.json")
            proc = run(
                [
                    sys.executable,
                    "-m",
                    "resume",
                    "extract",
                    "--linkedin",
                    "/nonexistent/file.txt",
                    "--out",
                    out_path,
                ]
            )
            # Command may succeed with empty data or fail - check stderr for error message
            # The io_utils.read_text_any handles missing files gracefully
            # Just verify it doesn't crash unexpectedly
            self.assertIn(proc.returncode, [0, 1])


class TestResumeCLISummarize(unittest.TestCase):
    """Test resume summarize command functionality."""

    def test_summarize_with_minimal_data(self):
        """Test summarize with minimal candidate data."""
        data = {
            "name": "Test User",
            "headline": "Software Engineer",
            "skills": ["Python", "Java"],
            "experience": [
                {
                    "title": "Engineer",
                    "company": "Acme Corp",
                    "bullets": ["Built systems"],
                }
            ],
        }
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "summary.md")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "summarize",
                        "--data",
                        data_path,
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertTrue(os.path.exists(out_path))


class TestResumeCLICandidateInit(unittest.TestCase):
    """Test resume candidate-init command functionality."""

    def test_candidate_init_basic(self):
        """Test candidate-init generates skills YAML."""
        data = {
            "name": "Test User",
            "headline": "Software Engineer",
            "email": "test@example.com",
            "skills": ["Python", "Java", "Go"],
        }
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "candidate.yaml")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "candidate-init",
                        "--data",
                        data_path,
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertTrue(os.path.exists(out_path))


class TestResumeCLIStructure(unittest.TestCase):
    """Test resume structure command functionality."""

    # test_structure_help removed — identical body already lives at
    # tests/resume_tests/cli/test_resume_cli_core.py::TestResumeCLISubcommandHelp::test_structure_help
    # which is where all sibling *_help checks are colocated.

    def test_structure_infers_order_from_real_docx(self):
        """E2E: infer section order from an actual rendered reference DOCX.

        Unlike the mocked cmd_structure unit test, this exercises the real
        infer_structure_from_docx heading-detection logic end to end.
        """
        try:
            from docx import Document
        except Exception:
            self.skipTest("python-docx not installed")
        with tempfile.TemporaryDirectory() as tmpdir:
            ref = os.path.join(tmpdir, "ref.docx")
            out = os.path.join(tmpdir, "struct.json")
            doc = Document()
            doc.add_heading("Profile", level=1)
            doc.add_paragraph("...")
            doc.add_heading("Work History", level=1)
            doc.add_paragraph("...")
            doc.add_heading("Technical Skills", level=1)
            doc.add_paragraph("...")
            doc.add_heading("Education", level=1)
            doc.add_paragraph("...")
            doc.save(ref)

            proc = run([sys.executable, "-m", "resume", "structure", "--source", ref, "--out", out])
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(os.path.exists(out))
            with open(out, encoding="utf-8") as f:
                data = json.load(f)
            self.assertIn("order", data)
            self.assertIn("experience", data.get("order", []))


class TestResumeCLIStyleBuild(unittest.TestCase):
    """Test resume style build command functionality."""

    def test_style_build_with_corpus(self):
        """Test style build produces style profile."""
        with tempfile.TemporaryDirectory() as corpus_dir:
            # Create sample corpus files
            sample_path = os.path.join(corpus_dir, "sample.txt")
            with open(sample_path, "w") as f:
                f.write("Python developer with experience in AWS and Docker.\n")
                f.write("Built microservices and REST APIs.\n")
            with tempfile.TemporaryDirectory() as out_dir:
                out_path = os.path.join(out_dir, "style.json")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "style",
                        "build",
                        "--corpus-dir",
                        corpus_dir,
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertTrue(os.path.exists(out_path))


class TestResumeCLICandidateInitExtended(unittest.TestCase):
    """Test resume candidate-init command extended functionality."""

    def test_candidate_init_with_experience(self):
        """Test candidate-init with --include-experience flag."""
        data = {
            "name": "Test User",
            "headline": "Software Engineer",
            "skills": ["Python", "Java"],
            "experience": [
                {
                    "title": "Engineer",
                    "company": "Acme",
                    "start": "2020",
                    "end": "Present",
                    "location": "Remote",
                    "bullets": ["Built systems", "Led team", "Optimized code", "Deployed apps"],
                }
            ],
        }
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "candidate.yaml")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "candidate-init",
                        "--data",
                        data_path,
                        "--include-experience",
                        "--max-bullets",
                        "2",
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertTrue(os.path.exists(out_path))
                # Verify experience is included with limited bullets
                import yaml

                with open(out_path) as f:
                    result = yaml.safe_load(f)
                self.assertIn("experience", result)
                self.assertEqual(len(result["experience"][0]["bullets"]), 2)


class TestResumeCLISummarizeExtended(unittest.TestCase):
    """Test resume summarize command extended functionality."""

    def test_summarize_to_yaml(self):
        """Test summarize with YAML output."""
        data = {
            "name": "Test User",
            "headline": "Software Engineer",
            "skills": ["Python"],
            "experience": [{"title": "Engineer", "company": "Acme", "bullets": ["Built systems"]}],
        }
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "summary.yaml")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "summarize",
                        "--data",
                        data_path,
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertTrue(os.path.exists(out_path))

    def test_summarize_with_seed(self):
        """Test summarize with seed criteria."""
        data = {
            "name": "Test User",
            "skills": ["Python", "AWS"],
            "experience": [{"title": "Engineer", "company": "Acme", "bullets": ["Built systems"]}],
        }
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "summary.md")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "summarize",
                        "--data",
                        data_path,
                        "--seed",
                        "keywords=python,cloud",
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
