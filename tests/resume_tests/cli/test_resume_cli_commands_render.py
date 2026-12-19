"""Command execution resume CLI tests: render and the onepage template E2E."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

from tests.fixtures import run, temp_yaml_file


def _run_experience_overlay_render(case, tmpdir, profile, template):
    """Render with a profile experience.yaml overlay and assert it replaces the base role.

    Shared by TestResumeCLIRender.test_render_experience_overlay_replaces_base_role
    and the permanently-skipped
    TestResumeCLIOnePageTemplateE2E.test_onepage_render_overlays_experience_from_profile_config,
    which reproduces the same overlay scenario against the (buggy) onepage
    template path documented in ONEPAGE_TEMPLATE_BUG_REASON.
    """
    data_path = os.path.join(tmpdir, "data.json")
    out_path = os.path.join(tmpdir, "out.docx")
    payload = {
        "name": "Overlay Test",
        "experience": [
            {
                "title": "Old Role",
                "company": "OldCo",
                "start": "2020",
                "end": "2021",
                "location": "Remote",
                "bullets": ["Old bullet"],
            }
        ],
    }
    with open(data_path, "w", encoding="utf-8") as f:
        json.dump(payload, f)

    cfg_path = os.path.join("config", f"experience.{profile}.yaml")
    os.makedirs("config", exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(
            "experience:\n"
            "  - title: New Role\n"
            "    company: NewCo\n"
            "    start: 2022\n"
            "    end: 2023\n"
            "    location: Remote\n"
            "    bullets:\n"
            "      - New bullet A\n"
            "      - New bullet B\n"
        )
    try:
        proc = run(
            [
                sys.executable,
                "-m",
                "resume",
                "render",
                "--data",
                data_path,
                "--template",
                template,
                "--profile",
                profile,
                "--out",
                out_path,
            ]
        )
        case.assertEqual(proc.returncode, 0, msg=proc.stderr)
        case.assertTrue(os.path.exists(out_path))

        from docx import Document

        doc = Document(out_path)
        text = "\n".join(p.text for p in doc.paragraphs)
        case.assertIn("New Role at NewCo", text)
        case.assertNotIn("Old Role at OldCo", text)
    finally:
        try:
            os.unlink(cfg_path)
        except OSError:  # nosec B110 - test cleanup
            pass


class TestResumeCLIRender(unittest.TestCase):
    """Test resume render command functionality."""

    def test_render_basic(self):
        """Test render produces a DOCX file."""
        data = {
            "name": "Test User",
            "headline": "Software Engineer",
            "email": "test@example.com",
            "skills": ["Python", "Java"],
            "experience": [
                {
                    "title": "Engineer",
                    "company": "Acme Corp",
                    "start": "2020",
                    "end": "Present",
                    "bullets": ["Built systems", "Led team"],
                }
            ],
        }
        template = {
            "sections": [
                {"key": "header"},
                {"key": "experience", "title": "Experience"},
            ]
        }
        with temp_yaml_file(data) as data_path:
            with temp_yaml_file(template) as template_path:
                with tempfile.TemporaryDirectory() as tmpdir:
                    out_path = os.path.join(tmpdir, "resume.docx")
                    proc = run(
                        [
                            sys.executable,
                            "-m",
                            "resume",
                            "render",
                            "--data",
                            data_path,
                            "--template",
                            template_path,
                            "--out",
                            out_path,
                        ]
                    )
                    self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                    self.assertTrue(os.path.exists(out_path))

    def test_render_with_seed(self):
        """Test render with seed criteria."""
        data = {
            "name": "Test User",
            "skills": ["Python"],
        }
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "resume.docx")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "render",
                        "--data",
                        data_path,
                        "--seed",
                        "keywords=python,aws",
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_render_without_template_emits_body_sections(self):
        """render with no --template must use DEFAULT_TEMPLATE, not an empty dict.

        Regression: cmd_render read `load_template(args.template) if args.template
        else {}`. The `else {}` defeated load_template's own None-fallback, so an
        omitted --template resolved to zero sections and the writer emitted only
        the header. It exited 0 and wrote a plausible file, so nothing surfaced
        the failure — the resume was simply missing its entire body.

        Asserting returncode/existence alone cannot catch this; the assertions
        below are on rendered CONTENT.
        """
        from docx import Document

        data = {
            "name": "Test User",
            "headline": "Software Engineer",
            "summary": "Builds reliable systems.",
            "skills": ["Python", "Kubernetes"],
            "experience": [
                {
                    "title": "Engineer",
                    "company": "Acme Corp",
                    "start": "2020",
                    "end": "Present",
                    "bullets": ["Cut latency by 40%"],
                }
            ],
            "education": [{"degree": "BSc", "institution": "State University", "year": "2015"}],
        }
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "resume.docx")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "render",
                        "--data",
                        data_path,
                        "--out",
                        out_path,
                    ]
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertTrue(os.path.exists(out_path))

                text = "\n".join(p.text for p in Document(out_path).paragraphs if p.text.strip())

                # Header alone is what the bug produced; it is not sufficient.
                self.assertIn("Test User", text)

                # Each default section must actually render.
                for heading in ("Summary", "Skills", "Experience", "Education"):
                    self.assertIn(heading, text, f"missing section heading: {heading}")

                # And carry its content, not just a bare heading.
                self.assertIn("Builds reliable systems.", text)
                self.assertIn("Python", text)
                self.assertIn("Acme Corp", text)
                self.assertIn("Cut latency by 40%", text)
                self.assertIn("State University", text)

    def test_render_pdf_raises_error(self):
        """Test render with .pdf output exits with USAGE error and directs user to export-pdf.

        BLOCKER 1b: The stub message no longer contains uppercase "PDF"; assert on stable
        behaviour — exit USAGE (2) and that the message points the user at export-pdf.
        """
        data = {"name": "Test User"}
        with temp_yaml_file(data) as data_path:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = os.path.join(tmpdir, "resume.pdf")
                proc = run(
                    [
                        sys.executable,
                        "-m",
                        "resume",
                        "render",
                        "--data",
                        data_path,
                        "--out",
                        out_path,
                    ]
                )
                # ExitCode.USAGE == 2 (C5 fix replaced RuntimeError with CLIError(..., ExitCode.USAGE))
                self.assertEqual(proc.returncode, 2)
                # The stub message directs the user to the new subcommand; assert on that
                # rather than on a specific casing that may change with future rewording.
                self.assertIn("export-pdf", proc.stderr)

    def test_render_onepage_template_trims_roles_and_bullets(self):
        """E2E: the onepage template caps margins, roles, and bullets per role.

        Note: --template must point at the packaged template under
        src/resume/config/ — a bare "config/template.onepage.yaml" only
        resolves when the process cwd happens to be src/resume/.
        """
        try:
            import docx  # noqa: F401
        except Exception:
            self.skipTest("python-docx not installed")
        with tempfile.TemporaryDirectory() as tmpdir:
            data_path = os.path.join(tmpdir, "data.json")
            out_path = os.path.join(tmpdir, "out.docx")
            exp = []
            for i in range(1, 6):
                exp.append(
                    {
                        "title": f"Engineer {i}",
                        "company": f"Co{i}",
                        "start": f"202{i}",
                        "end": f"202{i + 1}",
                        "location": "Remote",
                        "bullets": [f"Did thing {j} for role {i}" for j in range(1, 6)],
                    }
                )
            payload = {
                "name": "Test Person",
                "email": "test@example.com",
                "phone": "5550001111",
                "location": "Somewhere, ZZ",
                "summary": "Impactful engineer. Builds reliable systems. Ships results.",
                "skills_groups": [
                    {"title": "Platform", "items": ["AWS", "Kubernetes", "Architecture"]},
                    {
                        "title": "Reliability",
                        "items": ["SLOs", "On-call", "Incidents", "Postmortems"],
                    },
                ],
                "experience": exp,
                "education": [{"degree": "BS CS", "institution": "Uni", "year": "2012"}],
            }
            with open(data_path, "w", encoding="utf-8") as f:
                json.dump(payload, f)

            proc = run(
                [
                    sys.executable,
                    "-m",
                    "resume",
                    "render",
                    "--data",
                    data_path,
                    "--template",
                    "src/resume/config/template.onepage.yaml",
                    "--out",
                    out_path,
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(os.path.exists(out_path))

            from docx import Document

            doc = Document(out_path)
            sec = doc.sections[0]

            def emu_to_in(v):
                try:
                    return v.inches
                except Exception:
                    return float(v) / 914400.0

            # Onepage template caps margins at 0.4"
            self.assertLessEqual(emu_to_in(sec.left_margin), 0.5 + 1e-6)
            text = "\n".join(p.text for p in doc.paragraphs)
            # Only the first 4 roles are rendered
            self.assertIn("Engineer 4 at Co4", text)
            self.assertNotIn("Engineer 5 at Co5", text)
            # Bullets per role trimmed to <=3 (spot check role 1)
            self.assertIn("Did thing 3 for role 1", text)
            self.assertNotIn("Did thing 4 for role 1", text)

    def test_render_experience_overlay_replaces_base_role(self):
        """E2E: a profile experience.yaml overlay replaces the base data's role."""
        try:
            import docx  # noqa: F401
        except Exception:
            self.skipTest("python-docx not installed")
        with tempfile.TemporaryDirectory() as tmpdir:
            _run_experience_overlay_render(
                self,
                tmpdir,
                profile="test_exp_overlay_profile",
                template="src/resume/config/template.onepage.yaml",
            )


class TestResumeCLIOnePageTemplateE2E(unittest.TestCase):
    """E2E coverage for the onepage template's margin/role/bullet trimming.

    Known pre-existing defect, not introduced by this port: render passes
    --template config/template.onepage.yaml as a literal relative path
    straight into resume.templating.load_template -> read_yaml_or_json,
    which resolves it against the subprocess's CWD. The real file lives at
    src/resume/config/template.onepage.yaml, not <repo-root>/config/. These
    tests only ever passed when CWD happened to be src/resume/ (e.g. run
    directly from within the package tests dir) — from the repo root, which
    is how `make test` / unittest discovery actually run, `render` exits 1
    with "Error: config/template.onepage.yaml" before the docx is written.
    Skipped rather than silently dropped or "fixed" by reaching into
    templating/CLI path resolution, which is out of scope for a test-dedup
    pass. See followup-dead-tests.md for the report.
    """

    ONEPAGE_TEMPLATE_BUG_REASON = (
        "render resolves --template config/template.onepage.yaml against CWD; "
        "the file actually lives at src/resume/config/template.onepage.yaml, "
        "so this only passes when CWD is src/resume/, not from the repo root"
    )

    @unittest.skip(ONEPAGE_TEMPLATE_BUG_REASON)
    def test_onepage_render_trims_roles_and_bullets_within_margins(self):
        try:
            import docx  # noqa: F401
        except Exception:
            self.skipTest("python-docx not installed")

        with tempfile.TemporaryDirectory() as tmpdir:
            data_path = os.path.join(tmpdir, "data.json")
            out_path = os.path.join(tmpdir, "out.docx")
            exp = []
            for i in range(1, 6):
                exp.append(
                    {
                        "title": f"Engineer {i}",
                        "company": f"Co{i}",
                        "start": f"202{i}",
                        "end": f"202{i + 1}",
                        "location": "Remote",
                        "bullets": [f"Did thing {j} for role {i}" for j in range(1, 6)],
                    }
                )
            payload = {
                "name": "Test Person",
                "email": "test@example.com",
                "phone": "5550001111",
                "location": "Somewhere, ZZ",
                "summary": "Impactful engineer. Builds reliable systems. Ships results.",
                "skills_groups": [
                    {"title": "Platform", "items": ["AWS", "Kubernetes", "Architecture"]},
                    {
                        "title": "Reliability",
                        "items": ["SLOs", "On-call", "Incidents", "Postmortems"],
                    },
                ],
                "experience": exp,
                "education": [{"degree": "BS CS", "institution": "Uni", "year": "2012"}],
            }
            with open(data_path, "w", encoding="utf-8") as f:
                json.dump(payload, f)

            proc = run(
                [
                    sys.executable,
                    "-m",
                    "resume",
                    "render",
                    "--data",
                    data_path,
                    "--template",
                    "config/template.onepage.yaml",
                    "--out",
                    out_path,
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(os.path.exists(out_path))

            from docx import Document

            doc = Document(out_path)
            sec = doc.sections[0]

            def emu_to_in(v):
                try:
                    return v.inches
                except Exception:
                    return float(v) / 914400.0

            self.assertLessEqual(emu_to_in(sec.left_margin), 0.5 + 1e-6)
            text = "\n".join(p.text for p in doc.paragraphs)
            self.assertIn("Engineer 4 at Co4", text)
            self.assertNotIn("Engineer 5 at Co5", text)
            self.assertIn("Did thing 3 for role 1", text)
            self.assertNotIn("Did thing 4 for role 1", text)

    @unittest.skip(ONEPAGE_TEMPLATE_BUG_REASON)
    def test_onepage_render_overlays_experience_from_profile_config(self):
        try:
            import docx  # noqa: F401
        except Exception:
            self.skipTest("python-docx not installed")

        with tempfile.TemporaryDirectory() as tmpdir:
            _run_experience_overlay_render(
                self,
                tmpdir,
                profile="test_profile",
                template="config/template.onepage.yaml",
            )
