from datetime import date
from textwrap import wrap


def _pdf_literal(value: object) -> bytes:
    text = str(value).encode("ascii", "replace").decode("ascii")
    text = " ".join(text.split())
    text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return text.encode("ascii")


def render_statement_pdf(start_date: date, end_date: date, rows: list[dict], *, title: str = "PaySplit Account Statement") -> bytes:
    """Render a small, dependency-free, paginated PDF statement."""
    report_lines = [
        title,
        f"Period: {start_date.isoformat()} to {end_date.isoformat()} (UTC)",
        "Amounts are shown in NGN kobo.",
        "ID | DATE (UTC) | TYPE | AMOUNT | STATUS | SOURCE -> DESTINATION | REFERENCE",
        "-" * 90,
    ]
    for row in rows:
        report_lines.append(
            f"{row['id']} | {row['created_at']} | {row['direction']} | {row['amount_kobo']} | "
            f"{row['status']} | {row['source_name'] or '-'} -> {row['destination_name'] or '-'} | "
            f"{row['provider_reference'] or '-'}"
        )
    if not rows:
        report_lines.append("No transactions in this period.")

    page_capacity = 50
    expanded_lines = [part for line in report_lines for part in (wrap(line, width=90) or [""])]
    chunks = [expanded_lines[i:i + page_capacity] for i in range(0, len(expanded_lines), page_capacity)]
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    }
    page_ids = []
    for page_index, lines in enumerate(chunks):
        page_id = 4 + page_index * 2
        content_id = page_id + 1
        page_ids.append(page_id)
        content = bytearray(b"BT\n/F1 9 Tf\n50 790 Td\n")
        for line_index, line in enumerate(lines):
            if line_index:
                content.extend(b"0 -14 Td\n")
            content.extend(b"(" + _pdf_literal(line) + b") Tj\n")
        content.extend(b"ET\n")
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("ascii")
        objects[content_id] = (
            f"<< /Length {len(content)} >>\nstream\n".encode("ascii")
            + bytes(content) + b"endstream"
        )
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    pdf = bytearray(b"%PDF-1.4\n%ASCII\n")
    offsets = [0] * (max(objects) + 1)
    for object_id in sorted(objects):
        offsets[object_id] = len(pdf)
        pdf.extend(f"{object_id} 0 obj\n".encode("ascii"))
        pdf.extend(objects[object_id])
        pdf.extend(b"\nendobj\n")
    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for object_id in range(1, len(offsets)):
        pdf.extend(f"{offsets[object_id]:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)
