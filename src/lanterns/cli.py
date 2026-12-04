"""Unified CLI (`lanterns`) for Paper Lanterns v2 archival correspondence compiler & proofing system.

ROLE: Parse user CLI commands and dispatch to core, source, extraction, epistolary, validation, and renderer entry points.
INPUTS: Command-line arguments (`sys.argv`).
OUTPUTS: JSON/console summaries and exit code (`0` on success, `1` on validation/gate failure).
INVARIANT: Enforces 5-plane separation (`workspace/experiments/` -> `previews/`, `workspace/runs/` -> `library/`).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lanterns.core.atomic import atomic_write_json
from lanterns.core.config import BookConfig, CollectionConfig
from lanterns.core.env import load_env
from lanterns.core.genre_ui import get_genre_ui
from lanterns.core.hashes import sha256_file
from lanterns.core.paths import RepoPaths
from lanterns.ops import garbage_collect_workspace, generate_catalog_status, run_doctor
from lanterns.renderers import (
    render_book_web,
    render_complete_edition,
    render_edition_report,
    render_proofing_studio,
)


def _print_json(payload: Any) -> None:
    print(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            default=lambda o: o.model_dump(mode="json") if hasattr(o, "model_dump") else str(o),
        )
    )


def _cmd_init_book(args: argparse.Namespace, repo: RepoPaths) -> int:
    authors = list(args.author or [])
    author_str = ", ".join(authors)
    genre_val = args.genre or (
        CollectionConfig.load(args.collection, paths=repo).genre
        if repo.collection_path(args.collection).is_file()
        else "epistolary"
    )
    cfg = BookConfig(
        book_id=args.book_id,
        title=args.title,
        author_or_editor=author_str,
        authors=authors,
        publication_year=args.year,
        collection=args.collection,
        genre=genre_val,
        language=args.language,
        archive_id=args.archive_id or "",
        source_pdf=args.source_pdf or "",
        profile=args.profile,
    )
    saved_path = cfg.save(paths=repo)
    (repo.corrections_dir(cfg.book_id)).mkdir(parents=True, exist_ok=True)
    (repo.scan_overrides_dir(cfg.book_id)).mkdir(parents=True, exist_ok=True)
    _print_json({"ok": True, "book_id": cfg.book_id, "book_toml": str(saved_path)})
    return 0


def _cmd_search_archive(args: argparse.Namespace, _repo: RepoPaths) -> int:
    from lanterns.source.archive_org import search_archive_correspondence

    hits = search_archive_correspondence(args.query, limit=args.limit)
    _print_json({"ok": True, "count": len(hits), "results": hits})
    return 0


def _sync_book_toml_after_fetch(
    bcfg: BookConfig | None,
    res: dict[str, Any],
    repo: RepoPaths,
) -> None:
    if bcfg is None:
        return
    orig_info = res.get("originals_pdf")
    prim_info = res.get("primary")
    pdf_info: dict[str, Any] | None = None
    if isinstance(orig_info, dict) and str(orig_info.get("path") or "").lower().endswith(".pdf"):
        pdf_info = orig_info
    elif isinstance(prim_info, dict) and str(prim_info.get("path") or "").lower().endswith(".pdf"):
        pdf_info = prim_info
    if pdf_info is None:
        return
    pdf_path = Path(str(pdf_info["path"])).resolve()
    if not pdf_path.is_file():
        return
    repo_root = repo.root.resolve()
    try:
        bcfg.source_pdf = pdf_path.relative_to(repo_root).as_posix()
    except ValueError:
        bcfg.source_pdf = str(pdf_path)
    bcfg.source_pdf_sha256 = str(pdf_info.get("sha256") or sha256_file(pdf_path))
    saved_toml = bcfg.save(paths=repo)
    res["source_pdf"] = bcfg.source_pdf
    res["source_pdf_sha256"] = bcfg.source_pdf_sha256
    res["book_toml_updated"] = str(saved_toml)


def _cmd_fetch_archive(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.source.archive_org import download_archive_source

    identifier = args.identifier
    bcfg: BookConfig | None = None
    book_toml = repo.book_dir(identifier) / "book.toml"
    if book_toml.is_file():
        bcfg = BookConfig.load(identifier, paths=repo)
        if bcfg.archive_id:
            identifier = bcfg.archive_id
    dest = Path(args.dest_dir) if args.dest_dir else (repo.sources_dir / identifier)
    leaves: list[int] | None = None
    if args.leaves:
        leaves = [int(x.strip()) for x in args.leaves.split(",") if x.strip()]
    expected_pages = getattr(bcfg, "page_count", None) if bcfg is not None else None
    res = download_archive_source(
        identifier,
        dest,
        prefer_jp2=not args.prefer_pdf,
        leaf_indices=leaves,
        stream_slice_only=args.stream_slice,
        expected_page_count=expected_pages if (isinstance(expected_pages, int) and expected_pages > 0) else None,
    )
    _sync_book_toml_after_fetch(bcfg, res, repo)
    _print_json(res)
    return 0


def _cmd_triage_pdf(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.extraction.pipeline import triage_book_pdf

    report = triage_book_pdf(args.target, sample_pages=args.pages, repo_root=repo.root)
    _print_json(report)
    return 0


def _cmd_extract(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.extraction.pipeline import run_extraction

    scanline_opt: bool | None = True if args.use_scanline_prefix else None
    report = run_extraction(
        args.book_id,
        kind=args.kind,
        run_id=args.run_id,
        pages=args.pages,
        model=args.model,
        profile=args.profile,
        max_workers=args.max_workers,
        cost_ceiling_usd=args.cost_ceiling_usd,
        resume=args.resume,
        batch=args.batch,
        batch_chunk_size=args.batch_chunk_size,
        batch_poll_seconds=args.batch_poll_seconds,
        use_scanline_prefix=scanline_opt,
        source_pdf=args.source_pdf,
        repo_root=repo.root,
    )
    _print_json(report)
    return 0


def _cmd_verify_hotspots(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.extraction.hotspot_verifier import verify_hotspots

    report = verify_hotspots(
        args.book_id,
        run_id=args.run_id,
        verify_id=args.verify_id,
        cost_ceiling_usd=args.cost_ceiling_usd,
        model=args.model,
        source_pdf=args.source_pdf,
        repo_root=repo.root,
    )
    _print_json(report)
    return 0


def _resolve_compile_target_dir(
    book: BookConfig,
    run_id: str,
    run_kind: str,
    args: argparse.Namespace,
    repo: RepoPaths,
) -> Path:
    if args.output_dir:
        return Path(args.output_dir).resolve()
    if run_kind == "canonical" or args.publish_preview_to_library:
        return repo.edition_dir(book.collection, book.book_id)
    return repo.preview_edition_dir(book.book_id, run_id)


def _cmd_compile(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.epistolary import compile_collection_ast, load_proof_ledger
    from lanterns.validation import run_ast_validators, score_collection_rubric, validate_compiled_edition

    book = BookConfig.load(args.book_id, paths=repo)
    resolved_run_id = book.resolve_run_id(args.run_id)
    run_dir, run_kind = repo.resolve_run_dir_with_kind(book.book_id, resolved_run_id)
    if not run_dir.is_dir():
        raise FileNotFoundError(f"Run directory not found: {run_dir}")

    if args.set_active:
        if run_kind != "canonical" and not args.publish_preview_to_library:
            raise ValueError(
                f"Refusing `--set-active` on experiment run {resolved_run_id!r}; pass `--kind canonical` or `--publish-preview-to-library`."
            )
        book.active_run_id = resolved_run_id
        book.save(paths=repo)

    out_dir = _resolve_compile_target_dir(book, resolved_run_id, run_kind, args, repo)
    proof_ledger = load_proof_ledger(book.book_id, repo_root=repo.root)
    pdf_path = book.resolve_source_pdf_path(args.source_pdf, paths=repo)

    ast = compile_collection_ast(
        book_id=book.book_id,
        title=book.title,
        collection=book.collection,
        author_or_editor=book.author_or_editor,
        year=book.publication_year,
        archive_id=book.archive_id or None,
        active_run_id=resolved_run_id,
        run_dir=run_dir,
        repo_root=repo.root,
        proof_ledger=proof_ledger,
    )
    findings = run_ast_validators(ast, proof_ledger=proof_ledger, declared_scripts=book.declared_scripts)
    ast = ast.model_copy(update={"findings": findings})
    prelim_rubric = score_collection_rubric(ast, proof_ledger=proof_ledger, compiled_gate_result=None)
    ast = ast.model_copy(update={"rubric": prelim_rubric})

    final_info = render_complete_edition(
        ast,
        out_dir,
        proof_ledger=proof_ledger,
        run_dir=run_dir,
        source_pdf=pdf_path,
        bundle_scans=args.bundle_scans,
        relay_url=args.relay_url,
        include_proofing=True,
    )
    gate_res = validate_compiled_edition(out_dir, ast, require_proofing=True, validate_hugo=False)
    gate_findings = list(gate_res.get("findings") or ())
    if gate_findings:
        seen_fkeys = {
            (f.code, f.severity, f.page_number, f.block_id, f.letter_id, f.message)
            for f in ast.findings
        }
        merged_findings = list(ast.findings)
        for gf in gate_findings:
            fkey = (gf.code, gf.severity, gf.page_number, gf.block_id, gf.letter_id, gf.message)
            if fkey not in seen_fkeys:
                seen_fkeys.add(fkey)
                merged_findings.append(gf)
        ast = ast.model_copy(update={"findings": merged_findings})
    rubric = score_collection_rubric(ast, proof_ledger=proof_ledger, compiled_gate_result=gate_res)
    if rubric != prelim_rubric or gate_findings:
        ast = ast.model_copy(update={"rubric": rubric})
        has_local_scans = bool(final_info["proofing"].get("bundled_scans", 0) > 0)
        render_book_web(
            ast,
            out_dir,
            has_letters_edition=True,
            has_epub=True,
            has_markdown=True,
            has_tei=True,
            has_proofing=True,
            has_local_scans=has_local_scans,
        )
        atomic_write_json(out_dir / "collection_ast.json", ast.model_dump(mode="json"))
        atomic_write_json(out_dir / "rubric_score.json", rubric.model_dump(mode="json"))
        manifest = {
            **final_info["manifest"],
            "provenance_tier": rubric.provenance_tier,
            "rubric_score": rubric.total_score,
            "blocker_count": rubric.blocker_count,
            "hotspot_count": rubric.hotspot_count,
        }
        atomic_write_json(out_dir / "edition_manifest.json", manifest)
        render_edition_report(ast, out_dir, run_dir=run_dir)
    is_ok = bool(gate_res.get("ok", False)) and rubric.blocker_count == 0
    _print_json(
        {
            "ok": is_ok,
            "book_id": book.book_id,
            "run_id": resolved_run_id,
            "run_kind": run_kind,
            "edition_dir": str(out_dir),
            "letter_count": len(ast.letters),
            "rubric_score": rubric.total_score,
            "provenance_tier": rubric.provenance_tier,
            "compiled_gate_errors": gate_res.get("error_count", 0),
            "formats": final_info["manifest"]["formats"],
        }
    )
    return 0 if is_ok else 1


def _cmd_structure(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.extraction.structure_pass import run_structure_pass

    book_id = args.book or args.book_pos
    if not book_id:
        raise ValueError("Provide a book identifier (`book_id` or `--book`).")
    toml_p = repo.book_dir(book_id) / "book.toml"
    book = BookConfig.load(book_id, paths=repo) if toml_p.is_file() else BookConfig(book_id=book_id, title=book_id)
    eff_run_id = args.run_id or book.active_run_id or "manual"
    resolved_run_dir = Path(args.run_dir).resolve() if args.run_dir else (
        repo.find_run_dir(book_id, eff_run_id) if (toml_p.is_file() or args.run_id) else None
    )
    pdf_path = book.resolve_source_pdf_path(args.source_pdf, paths=repo) if toml_p.is_file() else None
    plan = run_structure_pass(
        book_id=book_id,
        active_run_id=eff_run_id,
        run_dir=resolved_run_dir,
        out_path=Path(args.out).resolve() if args.out else None,
        repo_root=repo.root,
        source_pdf=pdf_path,
        cost_ceiling_usd=float(args.cost_ceiling_usd),
        max_concurrency=int(args.max_concurrency),
        skip_decisions=bool(args.skip_decisions),
    )
    _print_json(
        {
            "ok": True,
            "book_id": book_id,
            "run_id": eff_run_id,
            "section_count": len(plan["sections"]),
            "unit_count": sum(len(s["units"]) for s in plan["sections"]),
            "decisions_verified": plan["decisions_verified"],
            "escalated_count": plan["escalated_count"],
            "max_call_output_tokens": plan.get("max_call_output_tokens", 0),
            "total_cost_usd": plan["total_cost_usd"],
        }
    )
    return 0


def _cmd_validate_edition(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.core.models import CollectionAST
    from lanterns.validation import validate_compiled_edition

    targets: list[Path] = []
    if args.edition_dir:
        targets.append(Path(args.edition_dir).resolve())
    elif args.all:
        if repo.library_dir.is_dir():
            targets.extend(sorted(p.parent for p in repo.library_dir.rglob("edition_manifest.json")))
    elif args.book_id:
        book = BookConfig.load(args.book_id, paths=repo)
        targets.append(repo.edition_dir(book.collection, book.book_id))
    else:
        raise ValueError("Provide `book_id`, `--edition-dir`, or `--all`.")

    results: list[dict[str, Any]] = []
    all_ok = True
    for ed_dir in targets:
        ast_file = ed_dir / "collection_ast.json"
        ast_obj = (
            CollectionAST.model_validate(json.loads(ast_file.read_text(encoding="utf-8")))
            if ast_file.is_file()
            else None
        )
        res = validate_compiled_edition(
            ed_dir,
            ast_obj,
            require_proofing=not args.skip_proofing,
            require_hugo=bool(args.require_hugo),
            run_external_tools=bool(args.external_tools),
        )
        results.append(res)
        if not res.get("ok", False):
            all_ok = False

    _print_json({"ok": all_ok, "checked": len(results), "results": results})
    return 0 if all_ok else 1


def _cmd_proof_site(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.core.models import CollectionAST
    from lanterns.epistolary import compile_collection_ast, load_proof_ledger

    book = BookConfig.load(args.book_id, paths=repo)
    resolved_run_id = book.resolve_run_id(args.run_id)
    run_dir, run_kind = repo.resolve_run_dir_with_kind(book.book_id, resolved_run_id)
    ed_dir = (
        Path(args.output_dir).resolve()
        if args.output_dir
        else (
            repo.edition_dir(book.collection, book.book_id)
            if run_kind == "canonical"
            else repo.preview_edition_dir(book.book_id, resolved_run_id)
        )
    )
    proof_ledger = load_proof_ledger(book.book_id, repo_root=repo.root)
    ast_path = ed_dir / "collection_ast.json"
    if ast_path.is_file():
        ast = CollectionAST.model_validate(json.loads(ast_path.read_text(encoding="utf-8")))
    else:
        ast = compile_collection_ast(
            book_id=book.book_id,
            title=book.title,
            collection=book.collection,
            author_or_editor=book.author_or_editor,
            year=book.publication_year,
            archive_id=book.archive_id or None,
            active_run_id=resolved_run_id,
            run_dir=run_dir,
            repo_root=repo.root,
            proof_ledger=proof_ledger,
        )

    pdf_path = book.resolve_source_pdf_path(args.source_pdf, paths=repo)
    info = render_proofing_studio(
        ast,
        ed_dir,
        proof_ledger=proof_ledger,
        run_dir=run_dir,
        source_pdf=pdf_path,
        bundle_scans=args.bundle_scans,
        relay_url=args.relay_url,
        has_book_web=(ed_dir / "web" / "index.html").is_file(),
        has_letters=(ed_dir / get_genre_ui(ast.genre).dir_name / "index.html").is_file(),
    )
    _print_json({"ok": True, **info})
    return 0


def _cmd_render_hugo(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.core.edition_overlay import load_edition_overlay
    from lanterns.core.models import CollectionAST
    from lanterns.renderers.render_hugo import HugoEditionMeta, collect_download_files, render_hugo_edition

    book = BookConfig.load(args.book_id, paths=repo)
    ed_dir = repo.edition_dir(book.collection, book.book_id)
    ast_path = ed_dir / "collection_ast.json"
    if not ast_path.is_file():
        raise FileNotFoundError(f"No compiled edition at {ast_path}; run `lanterns compile {book.book_id}` first")
    ast = CollectionAST.model_validate(json.loads(ast_path.read_text(encoding="utf-8")))
    manifest = json.loads((ed_dir / "edition_manifest.json").read_text(encoding="utf-8"))
    meta = HugoEditionMeta(
        subtitle=book.subtitle,
        imprint=book.imprint,
        authors=tuple(book.authors),
        compiled_at=str(manifest.get("compiled_at", "")),
        overlay=load_edition_overlay(repo.book_dir(book.book_id) / "edition.toml"),
        downloads=collect_download_files(ed_dir, book.book_id),
        source_ast_sha256=sha256_file(ast_path),
    )
    _print_json({"ok": True, **render_hugo_edition(ast, ed_dir, meta)})
    return 0


def _pages_from_proofing_shards(shards_dir: Path) -> tuple[list[Any], dict[int, list[str]], set[int]]:
    from lanterns.core.models import BlockIR, PageIR, TableCell
    from lanterns.core.tags import parse_tagged_text

    out: list[PageIR] = []
    pre_baked: dict[int, list[str]] = {}
    legacy_missing: set[int] = set()
    for sp in sorted(shards_dir.glob("p*.json")):
        raw = json.loads(sp.read_text(encoding="utf-8"))
        pnum = int(raw["page_number"])
        if "applied_correction_ids" in raw:
            pre_baked[pnum] = [str(cid) for cid in (raw.get("applied_correction_ids") or [])]
        else:
            legacy_missing.add(pnum)
        blocks: list[BlockIR] = []
        for idx, rb in enumerate(raw.get("blocks") or [], start=1):
            tagged, plain, spans = parse_tagged_text(str(rb.get("tagged_text") or ""))
            cells = [TableCell.model_validate(c) for c in (rb.get("cells") or [])]
            blocks.append(
                BlockIR(
                    block_id=str(rb.get("block_id") or f"p{pnum:04d}-b{idx:04d}"),
                    page_number=pnum,
                    reading_order=int(rb.get("reading_order") or idx),
                    type=str(rb.get("type") or "body"),
                    alignment=str(rb.get("alignment") or "left"),
                    epistolary_transition=str(rb.get("epistolary_transition") or "none"),
                    line_breaks_preserved=bool(rb.get("line_breaks_preserved", False)),
                    note_label=rb.get("note_label"),
                    heading_level=rb.get("heading_level"),
                    continues_from_prev=bool(rb.get("continues_from_prev", False)),
                    continues_to_next=bool(rb.get("continues_to_next", False)),
                    table_role=rb.get("table_role"),
                    cells=cells,
                    bbox=[int(v) for v in (rb.get("bbox") or [0, 0, 1000, 1000])],
                    tagged_text=tagged,
                    plain_text=plain,
                    spans=spans,
                )
            )
        out.append(
            PageIR(
                page_number=pnum,
                printed_folio=str(raw.get("printed_folio") or "") or None,
                source_page_sha256=str(raw.get("source_page_sha256") or ""),
                blocks=blocks,
            )
        )
    return out, pre_baked, legacy_missing


def _cmd_intake(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.core.models import CollectionAST
    from lanterns.epistolary import intake_proposal, load_pages_from_run_dir
    from lanterns.extraction.proof_overlay import load_book_corrections

    prop_path = args.proposal or args.proposal_pos
    if not prop_path:
        raise ValueError("Provide proposal JSON path via positional argument or `--proposal`.")
    pages = None
    witness_dir = None
    pages_already_overlaid = False
    pre_baked_ids_by_page: dict[int, list[str]] | None = None
    if (repo.book_dir(args.book_id) / "book.toml").is_file():
        book = BookConfig.load(args.book_id, paths=repo)
        if book.active_run_id:
            run_dir = repo.find_run_dir(book.book_id, book.active_run_id)
            if run_dir is not None and run_dir.is_dir():
                pages = load_pages_from_run_dir(run_dir)
                witness_dir = run_dir / "witnesses"
        if pages is None:
            ed_dir = repo.edition_dir(book.collection, book.book_id)
            ast_path = ed_dir / "collection_ast.json"
            if ast_path.is_file():
                ast_obj = CollectionAST.model_validate(json.loads(ast_path.read_text(encoding="utf-8")))
                pages = list(ast_obj.pages)
                pages_already_overlaid = True
                raw_applied = (ast_obj.proof_summary or {}).get("applied_ids_by_page") or {}
                pre_baked_ids_by_page = {
                    int(k): [str(cid) for cid in v]
                    for k, v in raw_applied.items()
                    if str(k).isdigit()
                }
            elif (ed_dir / "proofing" / "pages").is_dir():
                pages, pre_baked_ids_by_page, legacy_missing = _pages_from_proofing_shards(
                    ed_dir / "proofing" / "pages"
                )
                pages_already_overlaid = True
                corr_pages = {int(c["page_number"]) for c in load_book_corrections(book.book_id, repo_root=repo.root)}
                if legacy_missing & corr_pages:
                    raise ValueError(
                        "Proofing shards lack applied_correction_ids metadata while prior corrections exist; "
                        "recompile edition with collection_ast.json or restore workspace/runs before intake."
                    )
    res = intake_proposal(
        args.book_id,
        prop_path,
        repo_root=repo.root,
        pages=pages,
        witness_dir=witness_dir,
        pages_already_overlaid=pages_already_overlaid,
        pre_baked_ids_by_page=pre_baked_ids_by_page,
    )
    _print_json(res)
    return 0


def _cmd_status(_args: argparse.Namespace, repo: RepoPaths) -> int:
    res = generate_catalog_status(repo.root, write_markdown=True)
    _print_json(
        {
            "ok": True,
            "catalog_status_path": res["catalog_status_path"],
            "book_count": len(res["books"]),
            "canonical_run_count": len(res["canonical_runs"]),
            "experiment_run_count": len(res["experiment_runs"]),
        }
    )
    return 0


def _cmd_doctor(_args: argparse.Namespace, repo: RepoPaths) -> int:
    res = run_doctor(repo.root)
    _print_json(res)
    return 0 if res["ok"] else 1


def _cmd_gc(args: argparse.Namespace, repo: RepoPaths) -> int:
    res = garbage_collect_workspace(
        repo.root,
        apply=args.apply,
        prune_previews=args.prune_previews,
        force=bool(getattr(args, "force", False)),
    )
    _print_json(res)
    return 0


def _cmd_benchmark(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.validation.architecture_guard import evaluate_epistolary_exam

    res = evaluate_epistolary_exam(
        repo.root,
        exam_dir=args.exam_dir,
        predictions_dir=args.predictions_dir,
        require_predictions=not getattr(args, "validate_manifest_only", False),
    )
    _print_json(res)
    return 0 if res.get("ok", True) else 1


def _cmd_gold_score(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.validation.gold_standard import score_gold_set

    exam_dir = Path(args.exam_dir) if args.exam_dir else repo.benchmarks_dir / "epistolary_exam"
    res = score_gold_set(exam_dir, Path(args.predictions_dir))
    if not args.per_page:
        res.pop("pages")
    _print_json(res)
    return 0


def _cmd_gold_draft(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.validation.gold_standard import draft_gold_from_prediction

    exam_dir = Path(args.exam_dir) if args.exam_dir else repo.benchmarks_dir / "epistolary_exam"
    target = exam_dir / "gold" / f"{args.page_id}.json"
    if target.exists():
        print(f"Refusing to overwrite existing gold file: {target}", file=sys.stderr)
        return 1
    prediction = json.loads(Path(args.from_prediction).read_text(encoding="utf-8"))
    label = args.drafted_from or str(prediction.get("model") or Path(args.from_prediction).name)
    draft = draft_gold_from_prediction(args.page_id, prediction, drafted_from=label)
    atomic_write_json(target, draft.model_dump(mode="json"))
    print(f"Wrote draft gold page {target} (status: draft; check it against the scan before relying on it)")
    return 0


def _cmd_gold_review(args: argparse.Namespace, repo: RepoPaths) -> int:
    from lanterns.renderers.gold_review import render_gold_review

    exam_dir = Path(args.exam_dir) if args.exam_dir else repo.benchmarks_dir / "epistolary_exam"
    out_dir = repo.root / "workspace" / "builds" / "previews" / "gold_review"
    index = render_gold_review(exam_dir, out_dir)
    print(f"Wrote gold review page: {index}")
    if not args.serve:
        return 0
    import functools
    import http.server

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out_dir))
    with http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        print(f"Open http://127.0.0.1:{args.port}/ in your browser. Press Ctrl+C to stop.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopped.")
    return 0


def _cmd_gold_intake(args: argparse.Namespace, repo: RepoPaths) -> int:
    from datetime import date

    from lanterns.validation.gold_standard import GoldScoringError, apply_gold_review

    exam_dir = Path(args.exam_dir) if args.exam_dir else repo.benchmarks_dir / "epistolary_exam"
    review = json.loads(Path(args.review_file).read_text(encoding="utf-8"))
    reviewer = args.reviewer or str(review.get("reviewer") or "")
    try:
        summary = apply_gold_review(exam_dir, review, reviewer=reviewer, today=date.today().isoformat())
    except GoldScoringError as exc:
        print(f"Review not applied: {exc}", file=sys.stderr)
        return 1
    _print_json({"reviewer": reviewer.strip(), "pages": summary})
    return 0


def _register_ingest_subparsers(sub: Any) -> None:
    p_init = sub.add_parser("init-book", help="Register a correspondence volume in books/<book_id>/book.toml")
    p_init.add_argument("book_id")
    p_init.add_argument("--title", required=True)
    p_init.add_argument("--author", action="append", default=[])
    p_init.add_argument("--year", type=int, default=None)
    p_init.add_argument("--collection", default="world-correspondence")
    p_init.add_argument("--genre", choices=["epistolary", "diary", "mixed"], default=None)
    p_init.add_argument("--archive-id", default="")
    p_init.add_argument("--profile", default="english_epistolary")
    p_init.add_argument("--source-pdf", default="")
    p_init.add_argument("--language", default="en")

    p_sa = sub.add_parser("search-archive", help="Search Internet Archive for public-domain correspondence")
    p_sa.add_argument("query")
    p_sa.add_argument("--limit", type=int, default=10)

    p_fa = sub.add_parser("fetch-archive", help="Download SHA-256-verified JP2/PDF source from Internet Archive")
    p_fa.add_argument("identifier")
    p_fa.add_argument("--dest-dir", default=None)
    p_fa.add_argument("--prefer-pdf", action="store_true")
    p_fa.add_argument("--leaves", default=None, help="Comma-separated leaf indices for slice download")
    p_fa.add_argument("--stream-slice", action="store_true")

    p_tri = sub.add_parser("triage-pdf", help="Inspect optical DPI, OCR layer, and JBIG2 risk on a PDF or book_id")
    p_tri.add_argument("target")
    p_tri.add_argument("--pages", default=None)


def _register_pipeline_subparsers(sub: Any) -> None:
    p_ext = sub.add_parser("extract", help="Run diplomatic VLM extraction into workspace/{experiments,runs}/")
    p_ext.add_argument("book_id")
    p_ext.add_argument("--kind", choices=["experiment", "canonical"], default="experiment")
    p_ext.add_argument("--run-id", default=None)
    p_ext.add_argument("--pages", default=None)
    p_ext.add_argument("--model", default=None)
    p_ext.add_argument("--profile", default=None)
    p_ext.add_argument("--max-workers", type=int, default=None)
    p_ext.add_argument("--cost-ceiling-usd", type=float, default=None)
    p_ext.add_argument("--resume", dest="resume", action="store_true", default=True)
    p_ext.add_argument("--no-resume", dest="resume", action="store_false")
    p_ext.add_argument("--batch", action="store_true", help="Submit 50%%-discounted Anthropic/Gemini Batch jobs")
    p_ext.add_argument("--batch-chunk-size", type=int, default=25, help="Pages per batch job (default: 25)")
    p_ext.add_argument("--batch-poll-seconds", type=float, default=10.0, help="Seconds between batch status polls")
    p_ext.add_argument("--use-scanline-prefix", action="store_true")
    p_ext.add_argument("--source-pdf", default=None)

    p_vh = sub.add_parser("verify-hotspots", help="Run 450-DPI isolated crop & boundary hotspot verification")
    p_vh.add_argument("book_id")
    p_vh.add_argument("--run-id", default=None)
    p_vh.add_argument("--verify-id", default=None)
    p_vh.add_argument("--cost-ceiling-usd", type=float, default=0.10)
    p_vh.add_argument("--model", default=None)
    p_vh.add_argument("--source-pdf", default=None)

    p_comp = sub.add_parser("compile", help="Compile CollectionAST into Web, Online Letters, EPUB 3, MD, TEI, & Proofing")
    p_comp.add_argument("book_id")
    p_comp.add_argument("--run-id", default=None)
    p_comp.add_argument("--set-active", action="store_true")
    p_comp.add_argument("--bundle-scans", action="store_true")
    p_comp.add_argument("--output-dir", default=None)
    p_comp.add_argument("--publish-preview-to-library", action="store_true")
    p_comp.add_argument("--relay-url", default="")
    p_comp.add_argument("--source-pdf", default=None)

    p_str = sub.add_parser("structure", help="Run Pass 2A/2B/2C structure pass to emit ir/structure_auto.json")
    p_str.add_argument("book_pos", nargs="?", default=None)
    p_str.add_argument("--book", default=None)
    p_str.add_argument("--run-id", default=None)
    p_str.add_argument("--run-dir", default=None)
    p_str.add_argument("--out", default=None)
    p_str.add_argument("--source-pdf", default=None)
    p_str.add_argument("--cost-ceiling-usd", type=float, default=0.25)
    p_str.add_argument("--max-concurrency", type=int, default=4)
    p_str.add_argument("--skip-decisions", action="store_true")


def _register_ops_subparsers(sub: Any) -> None:
    p_val = sub.add_parser("validate-edition", help="Validate compiled Web, Letters, EPUB 3, Markdown, TEI, & Proofing")
    p_val.add_argument("book_id", nargs="?", default=None)
    p_val.add_argument("--edition-dir", default=None)
    p_val.add_argument("--all", action="store_true")
    p_val.add_argument("--skip-proofing", action="store_true")
    p_val.add_argument("--require-hugo", action="store_true", help="Require Hugo bundle and manifest to be current")
    p_val.add_argument("--external-tools", action="store_true", help="Run xmllint tei_all.rng and EPUBCheck 5.1.0")

    p_hugo = sub.add_parser("render-hugo", help="Write Hugo website content for a compiled edition ($0, offline)")
    p_hugo.add_argument("book_id")

    p_ps = sub.add_parser("proof-site", help="Build safe-DOM Distributed Proofreaders (P1 -> P2) Studio")
    p_ps.add_argument("book_id")
    p_ps.add_argument("--run-id", default=None)
    p_ps.add_argument("--bundle-scans", action="store_true")
    p_ps.add_argument("--relay-url", default="")
    p_ps.add_argument("--output-dir", default=None)
    p_ps.add_argument("--source-pdf", default=None)

    p_int = sub.add_parser("intake", help="Ingest community correction/sign-off proposal JSON into books/<book_id>/")
    p_int.add_argument("book_id")
    p_int.add_argument("proposal_pos", nargs="?", default=None)
    p_int.add_argument("--proposal", default=None)

    sub.add_parser("status", help="Regenerate master CATALOG_STATUS.md")
    sub.add_parser("doctor", help="Run anti-sprawl, security, dependency, plane-isolation, schema, & AST checks")

    p_gc = sub.add_parser("gc", help="Reclaim regenerable workspace PNG caches (dry-run default)")
    p_gc.add_argument("--apply", action="store_true")
    p_gc.add_argument("--prune-previews", action="store_true")
    p_gc.add_argument("--force", action="store_true", help="Prune even if run.lock or active batch job exists")

    p_bm = sub.add_parser("benchmark", help="Score tuning vs held-out epistolary exam generalization")
    p_bm.add_argument("--exam-dir", default=None)
    p_bm.add_argument("--predictions-dir", default=None)
    p_bm.add_argument(
        "--validate-manifest-only",
        action="store_true",
        help="Validate exam splits and expectations without scoring PageIR predictions",
    )
    p_gs = sub.add_parser("gold-score", help="Score page predictions against hand-checked gold transcriptions ($0)")
    p_gs.add_argument("--predictions-dir", required=True, help="Directory of <page_id>.json PageIR or wire predictions")
    p_gs.add_argument("--exam-dir", default=None)
    p_gs.add_argument("--per-page", action="store_true", help="Include every page's scores and type confusions")
    p_gd = sub.add_parser("gold-draft", help="Start a draft gold transcription from a model prediction")
    p_gd.add_argument("page_id")
    p_gd.add_argument("--from-prediction", required=True, help="PageIR or wire JSON to start from")
    p_gd.add_argument("--drafted-from", default=None, help="Label recorded as the draft's origin")
    p_gd.add_argument("--exam-dir", default=None)
    p_gr = sub.add_parser("gold-review", help="Build the local scan-beside-text page for verifying gold pages")
    p_gr.add_argument("--serve", action="store_true", help="Also serve it at http://127.0.0.1:<port>/ until Ctrl+C")
    p_gr.add_argument("--port", type=int, default=8731)
    p_gr.add_argument("--exam-dir", default=None)
    p_gi = sub.add_parser("gold-intake", help="Apply a downloaded gold review file to the gold pages")
    p_gi.add_argument("review_file")
    p_gi.add_argument("--reviewer", default=None, help="Name recorded as verifier (defaults to the name in the file)")
    p_gi.add_argument("--exam-dir", default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lanterns",
        description="Paper Lanterns v2 — Archival Correspondence Compiler & Community Proofing Platform",
    )
    parser.add_argument("--root", default=None, help="Override repository root directory")
    sub = parser.add_subparsers(dest="command", required=True)
    _register_ingest_subparsers(sub)
    _register_pipeline_subparsers(sub)
    _register_ops_subparsers(sub)
    return parser


COMMAND_HANDLERS: dict[str, Callable[[argparse.Namespace, RepoPaths], int]] = {
    "init-book": _cmd_init_book,
    "search-archive": _cmd_search_archive,
    "fetch-archive": _cmd_fetch_archive,
    "triage-pdf": _cmd_triage_pdf,
    "extract": _cmd_extract,
    "structure": _cmd_structure,
    "verify-hotspots": _cmd_verify_hotspots,
    "compile": _cmd_compile,
    "validate-edition": _cmd_validate_edition,
    "proof-site": _cmd_proof_site,
    "render-hugo": _cmd_render_hugo,
    "intake": _cmd_intake,
    "status": _cmd_status,
    "doctor": _cmd_doctor,
    "gc": _cmd_gc,
    "benchmark": _cmd_benchmark,
    "gold-score": _cmd_gold_score,
    "gold-draft": _cmd_gold_draft,
    "gold-review": _cmd_gold_review,
    "gold-intake": _cmd_gold_intake,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo = RepoPaths.from_root(args.root)
    load_env(repo.root / ".env")
    handler = COMMAND_HANDLERS[args.command]
    return handler(args, repo)


if __name__ == "__main__":
    sys.exit(main())
