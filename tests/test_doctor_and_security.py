"""Adversarial tests for architecture_guard (7 AST anti-bloat laws), lanterns doctor, 5-plane isolation, and SDK versions."""

from __future__ import annotations

import importlib.metadata
import shutil
from pathlib import Path

import pytest

from lanterns.core.paths import RepoPaths
from lanterns.ops.doctor import run_doctor
from lanterns.validation.architecture_guard import evaluate_epistolary_exam, run_architecture_guard

REPO_ROOT = Path(__file__).resolve().parents[1]


def _copy_minimal_repo_tree(dst: Path) -> Path:
    """Create a fast isolated copy of src/, config/, schemas/, prompts/, docs/ in `dst` for mutation tests."""
    for rel in ("src", "config", "schemas", "collections", "prompts", "docs"):
        src_dir = REPO_ROOT / rel
        if src_dir.is_dir():
            shutil.copytree(
                src_dir,
                dst / rel,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info"),
            )
    for root_file in ("pyproject.toml", "README.md", "AGENTS.md", "DECISIONS.md", "CATALOG_STATUS.md"):
        p = REPO_ROOT / root_file
        if p.is_file():
            shutil.copy2(p, dst / root_file)
    return dst


class TestRuntimeDependenciesAndFivePlaneIsolation:
    def test_google_genai_is_modern_3_2_plus_and_no_deprecated_fitz_or_generativeai(self) -> None:
        version_str = importlib.metadata.version("google-genai")
        parts = [int(x) for x in version_str.split(".")[:2]]
        assert (parts[0], parts[1]) >= (3, 2), f"Expected google-genai >= 3.2.0, got {version_str}"

        with pytest.raises(importlib.metadata.PackageNotFoundError):
            importlib.metadata.version("google-generativeai")

        for py_file in (REPO_ROOT / "src" / "lanterns").rglob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            assert "import fitz" not in src and "from fitz" not in src, (
                f"Deprecated `fitz` import found in {py_file}; use `import pymupdf`!"
            )
            assert "google.generativeai" not in src, f"Deprecated `google.generativeai` found in {py_file}!"

    def test_five_plane_runs_vs_experiments_strict_isolation(self, tmp_path: Path) -> None:
        paths = RepoPaths.from_root(tmp_path)
        exp_dir = paths.run_dir("newton-1756", "probe-01", kind="experiment")
        exp_dir.mkdir(parents=True)
        assert exp_dir == tmp_path / "workspace" / "experiments" / "newton-1756" / "probe-01"

        with pytest.raises(ValueError, match="Plane isolation violation"):
            paths.run_dir("newton-1756", "probe-01", kind="canonical")

        (tmp_path / "workspace" / "runs" / "newton-1756" / "probe-01").mkdir(parents=True)
        issues = paths.check_plane_isolation()
        assert len(issues) == 1
        assert "probe-01" in issues[0]


class TestArchitectureGuardAdversarialMutations:
    def test_real_repository_passes_architecture_guard_and_exam_cleanly(self) -> None:
        res = run_architecture_guard(REPO_ROOT)
        assert res["ok"] is True, f"Real repo violated architecture_guard: {res}"
        assert res["violation_count"] == 0

        exam_res = evaluate_epistolary_exam(REPO_ROOT)
        assert exam_res["manifest_present"] is True
        assert exam_res["ok"] is True, f"Stratified epistolary exam check failed: {exam_res}"

    def test_catches_planted_content_word_regex_in_epistolary(self, tmp_path: Path) -> None:
        fake_repo = _copy_minimal_repo_tree(tmp_path / "repo_regex")
        bad_file = fake_repo / "src" / "lanterns" / "epistolary" / "_planted_hack.py"
        bad_file.write_text(
            'import re\nBAD_RE = re.compile(r"^(?:my\\s+dear|yours\\s+sincerely)", re.I)\n',
            encoding="utf-8",
        )
        res = run_architecture_guard(fake_repo)
        assert res["ok"] is False, "architecture_guard failed to catch content-word regex in epistolary/!"

    def test_catches_planted_book_id_conditional(self, tmp_path: Path) -> None:
        fake_repo = _copy_minimal_repo_tree(tmp_path / "repo_book_id")
        bad_file = fake_repo / "src" / "lanterns" / "epistolary" / "_planted_book_branch.py"
        bad_file.write_text(
            'def route(book_id: str) -> bool:\n    if book_id == "erasmus-epistles":\n        return True\n    return False\n',
            encoding="utf-8",
        )
        res = run_architecture_guard(fake_repo)
        assert res["ok"] is False, "architecture_guard failed to catch `if book_id == ...` special-case!"

    def test_catches_planted_cyclomatic_complexity_and_branch_budget_gaming(self, tmp_path: Path) -> None:
        fake_repo = _copy_minimal_repo_tree(tmp_path / "repo_complexity")
        bad_file = fake_repo / "src" / "lanterns" / "epistolary" / "_planted_spaghetti.py"
        branches = "\n".join(f"    if x == {i}:\n        total += {i}" for i in range(25))
        bad_file.write_text(f"def mega_branch(x: int) -> int:\n    total = 0\n{branches}\n    return total\n", encoding="utf-8")
        res = run_architecture_guard(fake_repo)
        assert res["ok"] is False, "architecture_guard failed to catch cyclomatic complexity > 18!"

    def test_catches_planted_acyclic_layer_violation_and_silent_except(self, tmp_path: Path) -> None:
        fake_repo = _copy_minimal_repo_tree(tmp_path / "repo_layer")
        bad_layer = fake_repo / "src" / "lanterns" / "core" / "_planted_sdk_import.py"
        bad_layer.write_text("from google import genai\n", encoding="utf-8")
        res = run_architecture_guard(fake_repo)
        assert res["ok"] is False, "architecture_guard failed to catch core importing google.genai!"

        fake_repo2 = _copy_minimal_repo_tree(tmp_path / "repo_silent_except")
        bad_exc = fake_repo2 / "src" / "lanterns" / "epistolary" / "_planted_silent.py"
        bad_exc.write_text(
            "def swallow(fn):\n    try:\n        return fn()\n    except Exception:\n        pass\n",
            encoding="utf-8",
        )
        res2 = run_architecture_guard(fake_repo2)
        assert res2["ok"] is False, "architecture_guard failed to catch `except Exception: pass`!"


class TestDoctorMarkdownCapAndInnerHTMLBan:
    def test_doctor_catches_sprawl_markdown_and_innerhtml(self, tmp_path: Path) -> None:
        fake_repo = _copy_minimal_repo_tree(tmp_path / "repo_sprawl")
        (fake_repo / "RANDOM_NOTES_V2_FINAL.md").write_text("# Unapproved Sprawl\n", encoding="utf-8")
        res = run_doctor(fake_repo)
        assert res["ok"] is False, "lanterns doctor failed to catch unapproved root .md sprawl!"

        fake_repo2 = _copy_minimal_repo_tree(tmp_path / "repo_innerhtml")
        bad_renderer = fake_repo2 / "src" / "lanterns" / "renderers" / "_bad_dom.py"
        bad_renderer.write_text('JS = "panel.innerHTML = userText;"\n', encoding="utf-8")
        res2 = run_doctor(fake_repo2)
        assert res2["ok"] is False, "lanterns doctor failed to catch innerHTML in renderers/!"

        fake_repo3 = _copy_minimal_repo_tree(tmp_path / "repo_dup_rules")
        (fake_repo3 / ".agents" / "rules").mkdir(parents=True, exist_ok=True)
        (fake_repo3 / ".agents" / "rules" / "duplicate.md").write_text("# Duplicate rule\n", encoding="utf-8")
        res3 = run_doctor(fake_repo3)
        assert res3["ok"] is False, "lanterns doctor failed to catch duplicate .agents/rules/*.md sprawl!"


class TestPhaseA1HygieneAndGuardReform:
    def test_catches_planted_ternary_boolop_evasion(self, tmp_path: Path) -> None:
        fake_repo = _copy_minimal_repo_tree(tmp_path / "repo_evasion")
        bad_file = fake_repo / "src" / "lanterns" / "renderers" / "_planted_evasion.py"
        bad_file.write_text(
            'def fmt(flag: bool, name: str | None) -> str:\n'
            '    a = (flag and "yes") or "no"\n'
            '    b = name and f"/{name}"\n'
            '    return f"{a}:{b}"\n',
            encoding="utf-8",
        )
        res = run_architecture_guard(fake_repo)
        assert res["ok"] is False, "architecture_guard failed to catch BoolOp ternary evasion!"
        assert any(v["rule"] == "ternary_boolop_evasion" for v in res["violations"])

    def test_core_env_no_hardcoded_user_path_and_opt_in_donor_and_quotes(self, tmp_path: Path, monkeypatch) -> None:
        from lanterns.core import env as env_mod

        env_src = (REPO_ROOT / "src" / "lanterns" / "core" / "env.py").read_text(encoding="utf-8")
        assert "/home/" not in env_src, "core/env.py must not hardcode developer home paths!"

        donor = tmp_path / "donor.env"
        donor.write_text(
            'GEMINI_API_KEY="gem-key-1" # inline comment\n'
            "ANTHROPIC_API_KEY='\"nested\"'\n"
            "UNRELATED_SECRET=ignored\n",
            encoding="utf-8",
        )
        local = tmp_path / "local.env"
        local.write_text("# empty local\n", encoding="utf-8")

        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("UNRELATED_SECRET", raising=False)
        monkeypatch.setenv("LANTERNS_DONOR_ENV_FILE", str(donor))

        applied = env_mod.load_env(local)
        assert "GEMINI_API_KEY" in applied
        assert env_mod.os.environ["GEMINI_API_KEY"] == "gem-key-1"
        assert env_mod.os.environ["ANTHROPIC_API_KEY"] == '"nested"'
        assert "UNRELATED_SECRET" not in env_mod.os.environ

    def test_tracked_source_books_and_docs_have_no_personal_paths(self) -> None:
        for check_path in [
            *(REPO_ROOT / "src" / "lanterns").rglob("*.py"),
            *(REPO_ROOT / "books").glob("*/book.toml"),
            REPO_ROOT / "README.md",
            REPO_ROOT / "AGENTS.md",
            REPO_ROOT / "docs" / "LAB_NOTEBOOK.md",
            REPO_ROOT / "docs" / "reference" / "gemini-api" / "INDEX.md",
        ]:
            if check_path.is_file():
                txt = check_path.read_text(encoding="utf-8")
                assert "/home/bebhuvan" not in txt, f"Hardcoded personal path found in {check_path}"

    def test_edition_manifest_formats_are_relative_paths(self, tmp_path: Path) -> None:
        from lanterns.epistolary.compiler import compile_collection_ast
        from lanterns.renderers import render_complete_edition
        from tests.conftest import make_block, make_page

        fake_repo = tmp_path / "repo"
        ed_dir = fake_repo / "library" / "test-coll" / "rel-manifest-test"
        pages = [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "letter_header", "LETTER I.", epistolary_transition="starts_new_letter"),
                    make_block("p0001-b0002", 1, "body", "Dear friend, hello."),
                ],
                printed_folio="1",
            )
        ]
        ast = compile_collection_ast(pages, book_id="rel-manifest-test", title="Manifest Rel Test", collection="test-coll", repo_root=fake_repo)
        res = render_complete_edition(ast, ed_dir, include_proofing=False)
        for fmt_key, fmt_val in res["manifest"]["formats"].items():
            if fmt_val is not None:
                assert not Path(fmt_val).is_absolute(), f"Manifest format {fmt_key!r} is absolute: {fmt_val!r}"
                assert not fmt_val.startswith("/"), fmt_val

    def test_catalog_status_preserves_zero_blocker_count(self, tmp_path: Path) -> None:
        from lanterns.core.atomic import atomic_write_json
        from lanterns.core.config import BookConfig
        from lanterns.core.paths import RepoPaths
        from lanterns.ops.catalog_status import generate_catalog_status

        repo = RepoPaths.from_root(tmp_path)
        (tmp_path / "books" / "zero-blk").mkdir(parents=True)
        BookConfig(book_id="zero-blk", title="Zero Blockers", collection="test-coll").save(paths=repo)
        ed_dir = repo.edition_dir("test-coll", "zero-blk")
        ed_dir.mkdir(parents=True)
        atomic_write_json(
            ed_dir / "rubric_score.json",
            {
                "total_score": 65.0,
                "provenance_tier": "blocked",
                "blocker_count": 0,
                "hotspot_count": 2,
            },
        )
        res = generate_catalog_status(tmp_path, write_markdown=False)
        assert res["books"][0]["next_action"] == "Resolve blockers (`0`) and re-compile"

    def test_cli_compile_rerenders_web_when_gate_downgrades_rubric(self, tmp_path: Path, monkeypatch) -> None:
        import argparse
        from lanterns import cli as cli_mod
        from lanterns.core.atomic import atomic_write_json
        from lanterns.core.config import BookConfig
        from lanterns.core.paths import RepoPaths
        from tests.conftest import make_block, make_page

        repo = RepoPaths.from_root(tmp_path)
        (tmp_path / "collections").mkdir(parents=True)
        (tmp_path / "collections" / "test-coll.toml").write_text('slug = "test-coll"\nname = "Test Coll"\n', encoding="utf-8")
        BookConfig(
            book_id="cli-badge-test",
            title="CLI Badge Test",
            collection="test-coll",
            active_run_id="canon-1",
        ).save(paths=repo)
        run_dir = repo.run_dir("cli-badge-test", "canon-1", kind="canonical")
        (run_dir / "ir").mkdir(parents=True)
        pg = make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "LETTER I.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "Hello world."),
            ],
            printed_folio="1",
        )
        atomic_write_json(run_dir / "ir" / "pages.json", {"pages": [pg.model_dump(mode="json")]})

        import lanterns.validation as val_mod

        def _fake_gate(*args, **kwargs):
            return {
                "ok": False,
                "valid": False,
                "error_count": 1,
                "errors": [{"code": "fake_err", "surface": "epub", "message": "Simulated gate failure"}],
                "findings": [],
            }

        monkeypatch.setattr(val_mod, "validate_compiled_edition", _fake_gate)
        args = argparse.Namespace(
            book_id="cli-badge-test",
            run_id="canon-1",
            output_dir=None,
            set_active=False,
            publish_preview_to_library=False,
            source_pdf=None,
            bundle_scans=False,
            relay_url="",
        )
        rc = cli_mod._cmd_compile(args, repo)
        assert rc == 1
        ed_dir = repo.edition_dir("test-coll", "cli-badge-test")
        web_index = (ed_dir / "web" / "index.html").read_text(encoding="utf-8")
        sec_html = (ed_dir / "web" / "sections" / "sec-01.html").read_text(encoding="utf-8")
        assert "Blocked" in web_index
        assert "Blocked" in sec_html
        assert "Machine-Checked Edition" not in web_index
        assert "Machine-Checked Edition" not in sec_html
