"""Reusable PaddleOCR-VL-1.8 PDF/image batch parser for murder-mystery script ingestion.

Features:
- Reads API token from ``PADDLEOCR_TOKEN`` environment variable (or ``--token`` CLI flag).
- Inspects scanned PDFs to detect dark/full-bleed decorative cover pages that can confuse OCR.
- Trims skipped pages (covers, back covers, credits) via PyMuPDF BEFORE uploading to PaddleOCR.
- Optionally exports pure map/diagram pages at high DPI directly as PNGs without OCR distortion.
- Runs concurrent PaddleOCR-VL-1.8 async jobs with automatic resume caching.

Usage examples:
  python scripts/ocr_pdf_paddle.py inspect "D:\\path\\to\\script_dir"
  set PADDLEOCR_TOKEN=your_token
  python scripts/ocr_pdf_paddle.py run --manifest jobs.json --out-dir work_ocr --workers 4
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import pymupdf
import requests
from PIL import Image

JOB_URL = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
DEFAULT_MODEL = "PaddleOCR-VL-1.8"


def _page_mean_luma(page: pymupdf.Page) -> float:
    pix = page.get_pixmap(dpi=25)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples).resize((32, 32)).convert("L")
    data = list(img.getdata())
    return sum(data) / max(1, len(data))


def detect_cover_pages(pdf_path: Path, *, luma_threshold: float = 185.0) -> Tuple[int, List[int]]:
    """Return ``(total_pages, dark_or_cover_page_indices)`` (0-based)."""
    doc = pymupdf.open(pdf_path)
    try:
        dark: List[int] = []
        for idx in range(len(doc)):
            if _page_mean_luma(doc[idx]) < luma_threshold:
                dark.append(idx)
        return len(doc), dark
    finally:
        doc.close()


def _parse_page_indices(spec: str, total_pages: int) -> Set[int]:
    """Parse 0-based page specs like ``0,1,-1,-2`` or ``0-2``."""
    out: Set[int] = set()
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part and not part.startswith("-"):
            a_s, b_s = part.split("-", 1)
            a, b = int(a_s), int(b_s)
            for idx in range(a, b + 1):
                if 0 <= idx < total_pages:
                    out.add(idx)
        else:
            idx = int(part)
            if idx < 0:
                idx = total_pages + idx
            if 0 <= idx < total_pages:
                out.add(idx)
    return out


def prepare_trimmed_pdf(
    src_pdf: Path,
    skip_pages: Set[int],
    extract_image_pages: Set[int],
    figure_dir: Path,
    *,
    cover_dir: Optional[Path] = None,
    save_skipped_covers: bool = True,
    extract_dpi: int = 180,
    cover_dpi: int = 150,
) -> Tuple[Optional[Path], List[int], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Build a temporary PDF excluding ``skip_pages``, export ``extract_image_pages`` as PNGs,
    and preserve skipped cover/decorative pages as JPEGs so covers are never discarded.

    Returns ``(temp_pdf_path_or_none, kept_original_page_indices, extracted_figures, saved_covers)``.
    """
    doc = pymupdf.open(src_pdf)
    extracted: List[Dict[str, Any]] = []
    saved_covers: List[Dict[str, Any]] = []
    kept: List[int] = []
    try:
        total = len(doc)
        for idx in sorted(extract_image_pages):
            if 0 <= idx < total:
                figure_dir.mkdir(parents=True, exist_ok=True)
                pix = doc[idx].get_pixmap(dpi=extract_dpi)
                out_png = figure_dir / f"page_{idx + 1:03d}_diagram.png"
                pix.save(str(out_png))
                extracted.append(
                    {
                        "source_page": idx + 1,
                        "file": out_png.name,
                        "width": pix.width,
                        "height": pix.height,
                    }
                )
        if save_skipped_covers and cover_dir is not None:
            for idx in sorted(skip_pages - extract_image_pages):
                if 0 <= idx < total:
                    cover_dir.mkdir(parents=True, exist_ok=True)
                    pix = doc[idx].get_pixmap(dpi=cover_dpi)
                    out_jpg = cover_dir / f"page_{idx + 1:03d}_cover.jpg"
                    pix.save(str(out_jpg))
                    saved_covers.append(
                        {
                            "source_page": idx + 1,
                            "file": out_jpg.name,
                            "rel_path": f"covers/{out_jpg.name}",
                            "width": pix.width,
                            "height": pix.height,
                        }
                    )
        for idx in range(total):
            if idx not in skip_pages:
                kept.append(idx)
        if not kept:
            return None, [], extracted, saved_covers

        if len(kept) == total:
            return src_pdf, kept, extracted, saved_covers

        trimmed = pymupdf.open()
        try:
            for idx in kept:
                trimmed.insert_pdf(doc, from_page=idx, to_page=idx)
            fd, tmp_name = tempfile.mkstemp(prefix="paddle_trim_", suffix=".pdf")
            os.close(fd)
            trimmed.save(tmp_name)
            return Path(tmp_name), kept, extracted, saved_covers
        finally:
            trimmed.close()
    finally:
        doc.close()


def images_to_temp_pdf(image_paths: Sequence[Path]) -> Path:
    """Pack one or more local images into a temporary PDF for a single PaddleOCR job."""
    doc = pymupdf.open()
    try:
        for img_path in image_paths:
            img_doc = pymupdf.open(str(img_path))
            try:
                pdf_bytes = img_doc.convert_to_pdf()
            finally:
                img_doc.close()
            page_pdf = pymupdf.open("pdf", pdf_bytes)
            try:
                doc.insert_pdf(page_pdf)
            finally:
                page_pdf.close()
        fd, tmp_name = tempfile.mkstemp(prefix="paddle_imgs_", suffix=".pdf")
        os.close(fd)
        doc.save(tmp_name)
        return Path(tmp_name)
    finally:
        doc.close()


def submit_and_poll_paddle_job(
    file_path: Path,
    token: str,
    *,
    model: str = DEFAULT_MODEL,
    optional_payload: Optional[Dict[str, Any]] = None,
    poll_interval: float = 5.0,
    timeout_s: float = 900.0,
    label: str = "",
) -> Tuple[str, str, Dict[str, Any]]:
    """Submit a local file to PaddleOCR-VL-1.8 async API and poll until completion."""
    headers = {"Authorization": f"bearer {token}"}
    opt = optional_payload or {
        "useDocOrientationClassify": False,
        "useDocUnwarping": False,
        "useChartRecognition": False,
    }
    data = {"model": model, "optionalPayload": json.dumps(opt)}

    last_err: Optional[Exception] = None
    job_id = ""
    for attempt in range(3):
        try:
            with open(file_path, "rb") as f:
                resp = requests.post(
                    JOB_URL,
                    headers=headers,
                    data=data,
                    files={"file": (file_path.name, f, "application/pdf")},
                    timeout=180,
                )
            if resp.status_code == 200:
                body = resp.json()
                job_id = str(body["data"]["jobId"])
                break
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        except Exception as exc:
            last_err = exc
            time.sleep(3.0 * (attempt + 1))
    if not job_id:
        raise RuntimeError(f"[{label}] submit failed: {last_err}")

    print(f"  [SUBMIT] {label} -> job_id={job_id}", flush=True)
    deadline = time.time() + timeout_s
    while True:
        if time.time() > deadline:
            raise TimeoutError(f"[{label}] job {job_id} timed out after {timeout_s}s")
        res = requests.get(f"{JOB_URL}/{job_id}", headers=headers, timeout=60)
        res.raise_for_status()
        payload = res.json()["data"]
        state = payload.get("state")
        if state == "done":
            jsonl_url = payload["resultUrl"]["jsonUrl"]
            prog = payload.get("extractProgress") or {}
            print(
                f"  [DONE]   {label} pages={prog.get('extractedPages')} job_id={job_id}",
                flush=True,
            )
            return job_id, jsonl_url, prog
        if state == "failed":
            raise RuntimeError(f"[{label}] job {job_id} failed: {payload.get('errorMsg')}")
        time.sleep(poll_interval)


def download_paddle_results(
    jsonl_url: str,
    out_dir: Path,
    kept_original_pages: Sequence[int],
    *,
    saved_covers: Sequence[Dict[str, Any]] = (),
    extracted_figures: Sequence[Dict[str, Any]] = (),
    download_output_images: bool = False,
) -> Dict[str, Any]:
    """Download JSONL, per-page markdown, and cropped inline images, then interleave
    exported covers and diagram images back into ``merged.md`` at their original page order.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    resp = requests.get(jsonl_url, timeout=180)
    resp.raise_for_status()
    lines = [ln.strip() for ln in resp.text.splitlines() if ln.strip()]

    merged_by_page: Dict[int, str] = {}
    page_records: List[Dict[str, Any]] = []
    page_idx = 0

    for line in lines:
        result = json.loads(line)["result"]
        for res in result.get("layoutParsingResults") or []:
            orig_page = (
                kept_original_pages[page_idx] + 1
                if page_idx < len(kept_original_pages)
                else page_idx + 1
            )
            md_obj = res.get("markdown") or {}
            md_text = str(md_obj.get("text") or "").strip()
            md_file = out_dir / f"page_{orig_page:03d}.md"
            md_file.write_text(md_text, encoding="utf-8")

            saved_imgs: List[str] = []
            for img_rel, img_url in (md_obj.get("images") or {}).items():
                target = out_dir / img_rel
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    ir = requests.get(img_url, timeout=60)
                    if ir.status_code == 200:
                        target.write_bytes(ir.content)
                        saved_imgs.append(img_rel)
                except Exception as exc:
                    print(f"    [img warn] {img_rel}: {exc}", flush=True)

            if download_output_images:
                for img_name, img_url in (res.get("outputImages") or {}).items():
                    try:
                        ir = requests.get(img_url, timeout=60)
                        if ir.status_code == 200:
                            (out_dir / f"{img_name}_{orig_page:03d}.jpg").write_bytes(ir.content)
                    except Exception:
                        pass

            merged_by_page[orig_page] = f"<!-- source_page: {orig_page} -->\n\n{md_text}"
            page_records.append(
                {
                    "source_page": orig_page,
                    "md_file": md_file.name,
                    "chars": len(md_text),
                    "images": saved_imgs,
                }
            )
            page_idx += 1

    # 将裁切导出的封面与高清平面图按原始页码回插到 merged.md 的对应位置，避免资产丢失
    for cov in saved_covers:
        pno = int(cov["source_page"])
        rel = cov.get("rel_path") or f"covers/{cov['file']}"
        if pno not in merged_by_page:
            merged_by_page[pno] = (
                f"<!-- source_page: {pno} (cover) -->\n\n![第 {pno} 页封面]({rel})"
            )
    for fig in extracted_figures:
        pno = int(fig["source_page"])
        rel = f"diagrams/{fig['file']}"
        if pno not in merged_by_page:
            merged_by_page[pno] = (
                f"<!-- source_page: {pno} (diagram) -->\n\n![第 {pno} 页图示]({rel})"
            )

    merged_parts = [merged_by_page[pno] for pno in sorted(merged_by_page)]
    merged_path = out_dir / "merged.md"
    merged_path.write_text("\n\n---\n\n".join(merged_parts), encoding="utf-8")
    return {"pages": page_records, "merged_md": merged_path.name}


def process_one_job(
    job_spec: Dict[str, Any],
    base_out_dir: Path,
    token: str,
    *,
    model: str = DEFAULT_MODEL,
    force: bool = False,
) -> Dict[str, Any]:
    """Process one manifest job (PDF or image group) with resume support."""
    job_name = str(job_spec["id"])
    job_out = base_out_dir / job_name
    manifest_path = job_out / "manifest.json"
    if manifest_path.exists() and not force:
        cached = json.loads(manifest_path.read_text(encoding="utf-8"))
        if cached.get("state") == "done":
            print(f"  [SKIP]   {job_name} (already done)", flush=True)
            return cached

    job_out.mkdir(parents=True, exist_ok=True)
    tmp_to_delete: Optional[Path] = None
    extracted_figures: List[Dict[str, Any]] = []
    saved_covers: List[Dict[str, Any]] = []

    if "images" in job_spec:
        img_paths = [Path(p) for p in job_spec["images"]]
        upload_pdf = images_to_temp_pdf(img_paths)
        tmp_to_delete = upload_pdf
        kept_pages = list(range(len(img_paths)))
    else:
        src_pdf = Path(job_spec["path"])
        total, auto_dark = detect_cover_pages(src_pdf)
        skip_set: Set[int] = set()
        if job_spec.get("auto_skip_covers", True):
            skip_set.update(auto_dark)
        if job_spec.get("skip_pages"):
            skip_set.update(_parse_page_indices(str(job_spec["skip_pages"]), total))
        extract_set = _parse_page_indices(str(job_spec.get("extract_image_pages") or ""), total)
        # Diagram pages can optionally be skipped from OCR if requested
        if job_spec.get("skip_extracted_from_ocr", False):
            skip_set.update(extract_set)
        upload_pdf, kept_pages, extracted_figures, saved_covers = prepare_trimmed_pdf(
            src_pdf,
            skip_set,
            extract_set,
            job_out / "diagrams",
            cover_dir=job_out / "covers",
            save_skipped_covers=bool(job_spec.get("save_skipped_covers", True)),
        )
        if upload_pdf is not None and upload_pdf != src_pdf:
            tmp_to_delete = upload_pdf

    try:
        if upload_pdf is None:
            result_info: Dict[str, Any] = {"pages": [], "merged_md": ""}
            job_id = ""
            prog: Dict[str, Any] = {}
        else:
            job_id, jsonl_url, prog = submit_and_poll_paddle_job(
                upload_pdf,
                token,
                model=model,
                optional_payload=job_spec.get("optional_payload"),
                label=job_name,
            )
            result_info = download_paddle_results(
                jsonl_url,
                job_out,
                kept_pages,
                saved_covers=saved_covers,
                extracted_figures=extracted_figures,
            )

        summary = {
            "id": job_name,
            "state": "done",
            "job_id": job_id,
            "source": job_spec.get("path") or job_spec.get("images"),
            "kept_pages_1based": [p + 1 for p in kept_pages],
            "extracted_figures": extracted_figures,
            "saved_covers": saved_covers,
            "progress": prog,
            **result_info,
        }
        manifest_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary
    finally:
        if tmp_to_delete is not None and tmp_to_delete.exists():
            try:
                tmp_to_delete.unlink()
            except OSError:
                pass


def cmd_inspect(args: argparse.Namespace) -> int:
    root = Path(args.target)
    pdfs = [root] if root.is_file() else sorted(root.rglob("*.pdf"))
    print(f"Found {len(pdfs)} PDF(s) under {root}")
    for pdf in pdfs:
        total, dark = detect_cover_pages(pdf, luma_threshold=args.luma)
        rel = str(pdf.relative_to(root)) if root.is_dir() else pdf.name
        print(f"  {rel:45s} pages={total:3d} suspected_covers(0-based)={dark}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    token = (args.token or os.environ.get("PADDLEOCR_TOKEN") or "").strip()
    if not token:
        print("Error: set PADDLEOCR_TOKEN environment variable or pass --token", file=sys.stderr)
        return 2
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    jobs: List[Dict[str, Any]] = manifest["jobs"] if isinstance(manifest, dict) else manifest
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {
            pool.submit(process_one_job, spec, out_dir, token, model=args.model, force=args.force): spec["id"]
            for spec in jobs
        }
        for fut in concurrent.futures.as_completed(futs):
            jid = futs[fut]
            try:
                results.append(fut.result())
            except Exception as exc:
                print(f"  [ERROR]  {jid}: {exc}", flush=True)
                errors.append({"id": jid, "error": str(exc)})

    summary_path = out_dir / "_batch_summary.json"
    summary_path.write_text(
        json.dumps({"completed": len(results), "errors": errors}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nBatch finished: {len(results)}/{len(jobs)} succeeded, {len(errors)} errors.")
    return 0 if not errors else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="PaddleOCR-VL-1.8 script PDF ingestion helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_insp = sub.add_parser("inspect", help="Scan PDFs and detect decorative cover pages")
    p_insp.add_argument("target", help="PDF file or directory")
    p_insp.add_argument("--luma", type=float, default=185.0, help="Mean brightness cutoff for dark covers")
    p_insp.set_defaults(func=cmd_inspect)

    p_run = sub.add_parser("run", help="Run batch OCR jobs from a JSON manifest")
    p_run.add_argument("--manifest", required=True, help="JSON manifest path")
    p_run.add_argument("--out-dir", required=True, help="Output directory")
    p_run.add_argument("--token", default="", help="API token (defaults to PADDLEOCR_TOKEN env)")
    p_run.add_argument("--model", default=DEFAULT_MODEL, help="PaddleOCR model name")
    p_run.add_argument("--workers", type=int, default=4, help="Concurrent PaddleOCR jobs")
    p_run.add_argument("--force", action="store_true", help="Re-run even if already cached")
    p_run.set_defaults(func=cmd_run)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
