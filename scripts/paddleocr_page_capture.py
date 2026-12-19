"""Run the configured PaddleOCR MCP server while retaining its page texts.

The normal MCP response and tool schema remain unchanged. This adapter copies
the already returned SDK page Markdown before the server joins the pages.
It does not rewrite OCR, edit installed packages, or store credentials.
"""
import hashlib
import json
import os
from pathlib import Path

from paddleocr_mcp.inference.paddleocr_vl.aistudio import PaddleOCRVLAIStudioInference
from paddleocr_mcp.__main__ import main


original_parse = PaddleOCRVLAIStudioInference._parse_result


def capture_pages(self, result):
    converted = original_parse(self, result)
    directory = Path(os.environ["JUBEN_OCR_PAGE_CAPTURE_DIR"])
    directory.mkdir(parents=True, exist_ok=True)
    pages = []
    for number, page in enumerate(result.pages, 1):
        pruned = page.pruned_result if isinstance(page.pruned_result, dict) else {}
        pages.append({"page": number, "api_page_index": pruned.get("page_index"),
                      "markdown": page.markdown_text})
    digest = hashlib.sha256(converted.markdown.encode("utf-8")).hexdigest()
    (directory / f"{digest}.json").write_text(
        json.dumps({"job_id": result.job_id, "pages": pages},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return converted


PaddleOCRVLAIStudioInference._parse_result = capture_pages

if __name__ == "__main__":
    main()
