def _pdf_escape(text: str) -> str:
    safe = (text or "").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    # Keep ASCII printable range for standard Type1 Helvetica font
    return safe.encode("ascii", "replace").decode("ascii")


def generate_medical_pdf(title: str, subtitle: str, lines: list[str]) -> bytes:
    """Generate a clean, valid PDF 1.4 document using pure Python (no external deps)."""
    wrapped_lines = []
    for raw in lines:
        for subline in str(raw).splitlines() or [""]:
            while len(subline) > 84:
                wrapped_lines.append(subline[:84])
                subline = "  " + subline[84:]
            wrapped_lines.append(subline)

    # Build PDF content stream
    commands = [
        "BT",
        "/F2 18 Tf",
        "50 785 Td",
        f"({_pdf_escape('MediVoice AI - Smart Healthcare')}) Tj",
        "/F1 11 Tf",
        "0 -18 Td",
        f"({_pdf_escape(subtitle)}) Tj",
        "ET",
        "0.03 0.50 0.55 RG 2 w 50 755 m 545 755 l S",
        "BT",
        "/F2 14 Tf",
        "50 732 Td",
        f"({_pdf_escape(title)}) Tj",
        "/F1 10.5 Tf",
        "0 -22 Td",
    ]

    y_pos = 710
    for ln in wrapped_lines:
        if y_pos < 60:
            break
        commands.append(f"({_pdf_escape(ln)}) Tj")
        commands.append("0 -15 Td")
        y_pos -= 15

    commands.append("ET")
    stream_data = "\n".join(commands).encode("latin-1", "replace")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode("ascii") + stream_data + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"6 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n",
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    pdf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)
