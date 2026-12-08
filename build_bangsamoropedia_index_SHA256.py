#!/usr/bin/env python3
"""
Build data/articles.json for the BangsamoroPedia GitHub Pages archive.

Improvements over the previous version:
- Rebuilds the index from the current PDF source folder on every run.
- Uses SHA-256 hashes, not file timestamps, to identify content changes.
- Detects new files, renamed files with identical contents, changed contents,
  unchanged files, and files no longer present in the source folder.
- Preserves the original PDF files and does not automatically delete PDFs.
- Keeps the articles.json structure compatible with the existing archive app.js.
- Writes a detailed CSV processing report and a private build manifest.

This script does NOT perform OCR. PDFs needing OCR are listed in the report.
Requires: py -m pip install pymupdf
"""

from pathlib import Path
import csv
import hashlib
import json
import re
import shutil
import sys

try:
    import fitz  # PyMuPDF
except ImportError:
    print("Missing dependency. Install it with: py -m pip install pymupdf")
    sys.exit(1)


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ARCHIVE_DIR = SCRIPT_DIR
DEFAULT_SOURCE_DIR = DEFAULT_ARCHIVE_DIR / "pdf"


def ask_path(prompt, default):
    value = input(f"{prompt} [{default}]: ").strip().strip('"')
    return Path(value).expanduser() if value else default


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def list_pdfs(folder, recursive):
    iterator = folder.rglob("*") if recursive else folder.iterdir()
    return sorted(
        (p for p in iterator if p.is_file() and p.suffix.lower() == ".pdf"),
        key=lambda p: str(p).casefold()
    )


def unique_destination_name(original_name, used_names):
    """Preserve names where possible and avoid case-insensitive collisions."""
    candidate = original_name
    stem = Path(original_name).stem
    suffix = Path(original_name).suffix
    number = 2
    while candidate.casefold() in used_names:
        candidate = f"{stem} ({number}){suffix}"
        number += 1
    used_names.add(candidate.casefold())
    return candidate


def extract_pdf_text(path):
    doc = fitz.open(path)
    try:
        page_texts = []
        for page_number, page in enumerate(doc, 1):
            page_text = page.get_text("text").strip()
            if page_text:
                page_texts.append(f"PAGE {page_number}\n{page_text}")
        return "\n\n".join(page_texts), len(doc)
    finally:
        doc.close()


def load_manifest(path):
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("files", {})
    except Exception as exc:
        print(f"WARNING: Could not read prior manifest: {exc}")
        print("Change classifications will be treated as NEW for this run.")
        return {}


def main():
    print("\nBangsamoroPedia PDF Index Builder")
    print("---------------------------------")
    source_dir = ask_path("Folder containing the PDFs", DEFAULT_SOURCE_DIR)
    archive_dir = ask_path("Local bangsamoropedia-archive repository folder",
                           DEFAULT_ARCHIVE_DIR)
    recursive_input = input("Include PDFs in subfolders too? (y/N): ").strip().lower()
    recursive = recursive_input in {"y", "yes"}

    if not source_dir.is_dir():
        print(f"ERROR: Source folder not found: {source_dir}")
        return 1
    if not archive_dir.is_dir():
        print(f"ERROR: Repository folder not found: {archive_dir}")
        return 1

    pdf_dir = archive_dir / "pdf"
    data_dir = archive_dir / "data"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    index_path = data_dir / "articles.json"
    report_path = archive_dir / "pdf_processing_report.csv"
    manifest_path = data_dir / ".pdf_manifest.json"

    pdf_files = list_pdfs(source_dir, recursive)
    if not pdf_files:
        print(f"No PDFs found in source folder: {source_dir}")
        print("The existing search index has not been changed.")
        return 1

    old_manifest = load_manifest(manifest_path)
    current_source_names = {p.name.casefold() for p in pdf_files}
    used_names = set()
    consumed_old_names = set()

    articles = []
    report_rows = []
    errors = []
    change_counts = {
        "NEW": 0,
        "RENAMED": 0,
        "CONTENT CHANGED": 0,
        "UNCHANGED": 0,
    }
    new_manifest = {}

    print(f"\nFound {len(pdf_files)} PDF files. Processing...\n")

    for number, src in enumerate(pdf_files, 1):
        dest_name = unique_destination_name(src.name, used_names)
        dest = pdf_dir / dest_name

        try:
            file_hash = sha256_file(src)
            file_size = src.stat().st_size

            # Compare by filename and content hash, never by timestamps.
            previous = old_manifest.get(dest_name)
            previous_filename = ""
            if previous and previous.get("sha256") == file_hash:
                change_status = "UNCHANGED"
                consumed_old_names.add(dest_name)
            elif previous:
                change_status = "CONTENT CHANGED"
                consumed_old_names.add(dest_name)
            else:
                rename_candidates = [
                    old_name for old_name, old_data in old_manifest.items()
                    if old_name.casefold() not in current_source_names
                    and old_name not in consumed_old_names
                    and old_data.get("sha256") == file_hash
                ]
                if len(rename_candidates) == 1:
                    previous_filename = rename_candidates[0]
                    change_status = "RENAMED"
                    consumed_old_names.add(previous_filename)
                else:
                    change_status = "NEW"

            # Copy only when source and destination differ, or destination
            # content differs. copy2 preserves the source timestamp, but the
            # SHA-256 comparison above does not depend on that timestamp.
            same_file = src.resolve() == dest.resolve()
            if not same_file:
                destination_needs_copy = (
                    not dest.exists() or sha256_file(dest) != file_hash
                )
                if destination_needs_copy:
                    shutil.copy2(src, dest)

            text, page_count = extract_pdf_text(src)
            extracted_chars = len(re.sub(r"\s+", "", text))
            text_status = "OK" if extracted_chars >= 80 else "NEEDS OCR / REVIEW"

            title = Path(dest_name).stem
            title = re.sub(r"[_]+", " ", title)
            title = re.sub(r"\s+", " ", title).strip()

            articles.append({
                "title": title,
                "filename": dest_name,
                "pages": page_count,
                "size_bytes": file_size,
                "text": text,
            })

            report_rows.append({
                "filename": src.name,
                "indexed_filename": dest_name,
                "title_from_filename": title,
                "pages": page_count,
                "size_bytes": file_size,
                "sha256": file_hash,
                "change_status": change_status,
                "previous_filename": previous_filename,
                "extracted_characters_no_whitespace": extracted_chars,
                "status": text_status,
                "source_path": str(src),
            })

            change_counts[change_status] += 1
            new_manifest[dest_name] = {
                "sha256": file_hash,
                "size_bytes": file_size,
            }
            print(
                f"[{number}/{len(pdf_files)}] {change_status} | "
                f"{text_status}: {src.name} "
                f"({page_count} pages, {extracted_chars} text characters)"
            )

        except Exception as exc:
            errors.append((str(src), str(exc)))
            report_rows.append({
                "filename": src.name,
                "indexed_filename": dest_name,
                "title_from_filename": Path(dest_name).stem,
                "pages": "",
                "size_bytes": src.stat().st_size if src.exists() else "",
                "sha256": "",
                "change_status": "ERROR",
                "previous_filename": "",
                "extracted_characters_no_whitespace": "",
                "status": f"ERROR: {exc}",
                "source_path": str(src),
            })
            print(f"[{number}/{len(pdf_files)}] ERROR: {src.name}: {exc}")

    # Report prior files that are no longer in the source folder. Nothing is
    # automatically deleted from the repository.
    missing_rows = []
    for old_name, old_data in old_manifest.items():
        if old_name not in consumed_old_names and old_name.casefold() not in current_source_names:
            missing_rows.append({
                "filename": old_name,
                "indexed_filename": "",
                "title_from_filename": Path(old_name).stem,
                "pages": "",
                "size_bytes": old_data.get("size_bytes", ""),
                "sha256": old_data.get("sha256", ""),
                "change_status": "MISSING FROM SOURCE",
                "previous_filename": old_name,
                "extracted_characters_no_whitespace": "",
                "status": "NOT PROCESSED",
                "source_path": "",
            })

    report_rows.extend(missing_rows)

    # Sort by title for predictable alphabetical browsing.
    articles.sort(key=lambda item: item["title"].casefold())

    # Do not replace a previously valid index if every PDF failed.
    if not articles:
        print("\nERROR: No articles could be indexed. Existing articles.json was preserved.")
    else:
        index_path.write_text(
            json.dumps(articles, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

    fieldnames = [
        "filename",
        "indexed_filename",
        "title_from_filename",
        "pages",
        "size_bytes",
        "sha256",
        "change_status",
        "previous_filename",
        "extracted_characters_no_whitespace",
        "status",
        "source_path",
    ]
    with report_path.open("w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(report_rows)

    # Update the manifest only when every PDF was processed successfully.
    # This prevents a temporary read error from being recorded as a clean build.
    if not errors and articles:
        manifest_data = {
            "version": 1,
            "files": new_manifest,
        }
        manifest_path.write_text(
            json.dumps(manifest_data, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
    elif errors:
        print("\nWARNING: Manifest was not updated because processing errors occurred.")

    needs_ocr = sum(1 for row in report_rows if row["status"] == "NEEDS OCR / REVIEW")

    print("\nDONE")
    print(f"PDFs found:             {len(pdf_files)}")
    print(f"Articles indexed:       {len(articles)}")
    print(f"New files:              {change_counts['NEW']}")
    print(f"Renamed files:          {change_counts['RENAMED']}")
    print(f"Content changed:        {change_counts['CONTENT CHANGED']}")
    print(f"Unchanged files:        {change_counts['UNCHANGED']}")
    print(f"Missing from source:    {len(missing_rows)}")
    print(f"Needs OCR/review:       {needs_ocr}")
    print(f"Processing errors:      {len(errors)}")
    print(f"Search index:           {index_path}")
    print(f"Processing report:      {report_path}")
    print(f"Change manifest:        {manifest_path}")
    print(f"PDF destination folder: {pdf_dir}")
    print("\nIMPORTANT:")
    print("- Review pdf_processing_report.csv before publishing.")
    print("- Missing PDFs are reported but are NOT automatically deleted.")
    print("- This script extracts selectable text only. OCR remains a separate step.")
    print("- The first run with this version will classify existing PDFs as NEW,")
    print("  because no SHA-256 manifest exists yet.")

    return 0 if not errors and articles else 2


if __name__ == "__main__":
    raise SystemExit(main())
