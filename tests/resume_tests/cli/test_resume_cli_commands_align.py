"""Command execution resume CLI tests: align."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

from tests.fixtures import run, temp_yaml_file


class TestResumeCLIAlign(unittest.TestCase):
    """Test resume align command functionality."""

    def test_align_basic(self):
        """Test align produces alignment report."""
        candidate = {
            "name": "Test User",
            "skills": ["Python", "AWS", "Docker"],
            "experience": [
                {
                    "title": "Engineer",
                    "company": "Acme",
                    "bullets": ["Built Python services", "Deployed to AWS"],
                }
            ],
        }
        job = {
            "title": "Senior Engineer",
            "required_skills": ["Python", "AWS"],
            "preferred_skills": ["Docker", "Kubernetes"],
        }
        with temp_yaml_file(candidate) as cand_path:
            with temp_yaml_file(job) as job_path:
                with tempfile.TemporaryDirectory() as tmpdir:
                    out_path = os.path.join(tmpdir, "alignment.json")
                    proc = run(
                        [
                            sys.executable,
                            "-m",
                            "resume",
                            "align",
                            "--data",
                            cand_path,
                            "--job",
                            job_path,
                            "--out",
                            out_path,
                        ]
                    )
                    self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                    self.assertTrue(os.path.exists(out_path))


class TestResumeCLIAlignExtended(unittest.TestCase):
    """Test resume align command extended functionality."""

    def test_align_resolves_synonyms_and_categories_from_job_yaml(self):
        """E2E: real job.yaml with weighted tiers, categories, and synonyms.

        Unlike the fully-mocked cmd_align unit tests, this exercises real
        build_keyword_spec + align_candidate_to_job + build_tailored_candidate
        integration, including synonym resolution ("k8s" -> "Kubernetes").
        """
        candidate = {
            "name": "Alex Test",
            "skills": ["Python", "AWS", "Docker", "Kubernetes", "Grafana"],
            "experience": [
                {
                    "title": "SRE",
                    "company": "Acme",
                    "start": "2020",
                    "end": "2024",
                    "location": "Remote",
                    "bullets": [
                        "Managed Kubernetes clusters",
                        "Built dashboards in Grafana",
                        "Automated deployments with Docker",
                    ],
                },
                {
                    "title": "DevOps",
                    "company": "Other",
                    "start": "2018",
                    "end": "2020",
                    "location": "Remote",
                    "bullets": ["Provisioned AWS infrastructure", "Wrote Python tooling"],
                },
            ],
        }
        job_yaml = """
title: Senior SRE
company: ExampleCo
keywords:
  required:
    - skill: Kubernetes
      weight: 3
    - skill: AWS
      weight: 3
  preferred:
    - skill: Grafana
      weight: 2
  soft_skills:
    - Communication
    - Collaboration
  tech_skills:
    - Python
    - Docker
  synonyms:
    Kubernetes: [k8s, EKS]
""".strip()
        with tempfile.TemporaryDirectory() as tmpdir:
            cand_path = os.path.join(tmpdir, "cand.json")
            job_path = os.path.join(tmpdir, "job.yaml")
            align_out = os.path.join(tmpdir, "align.json")
            tailored_out = os.path.join(tmpdir, "tailored.json")
            with open(cand_path, "w", encoding="utf-8") as f:
                json.dump(candidate, f)
            with open(job_path, "w", encoding="utf-8") as f:
                f.write(job_yaml)

            proc = run(
                [
                    sys.executable,
                    "-m",
                    "resume",
                    "align",
                    "--data",
                    cand_path,
                    "--job",
                    job_path,
                    "--out",
                    align_out,
                    "--tailored",
                    tailored_out,
                    "--max-bullets",
                    "2",
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)

            with open(align_out, encoding="utf-8") as f:
                a = json.load(f)
            self.assertIn("matched_keywords", a)
            matched_skills = {x["skill"] for x in a["matched_keywords"]}
            self.assertIn("Kubernetes", matched_skills)
            self.assertIn("AWS", matched_skills)
            self.assertIn("missing_by_category", a)

            with open(tailored_out, encoding="utf-8") as f:
                t = json.load(f)
            self.assertIn("experience", t)
            self.assertTrue(
                any(
                    "Kubernetes" in b or "Grafana" in b or "AWS" in b
                    for e in t["experience"]
                    for b in e.get("bullets", [])
                )
            )

    def test_align_with_tailored_output(self):
        """Test align with --tailored flag produces tailored candidate."""
        candidate = {
            "name": "Test User",
            "skills": ["Python", "AWS"],
            "experience": [
                {
                    "title": "Engineer",
                    "company": "Acme",
                    "bullets": ["Built Python services", "Deployed to AWS", "Extra bullet"],
                }
            ],
        }
        job = {
            "title": "Senior Engineer",
            "required_skills": ["Python"],
        }
        with temp_yaml_file(candidate) as cand_path:
            with temp_yaml_file(job) as job_path:
                with tempfile.TemporaryDirectory() as tmpdir:
                    align_path = os.path.join(tmpdir, "alignment.json")
                    tailored_path = os.path.join(tmpdir, "tailored.yaml")
                    proc = run(
                        [
                            sys.executable,
                            "-m",
                            "resume",
                            "align",
                            "--data",
                            cand_path,
                            "--job",
                            job_path,
                            "--tailored",
                            tailored_path,
                            "--max-bullets",
                            "2",
                            "--out",
                            align_path,
                        ]
                    )
                    self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                    self.assertTrue(os.path.exists(tailored_path))
