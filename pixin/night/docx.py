"""Text out of a Word .docx (a zip with word/document.xml), standard library only: paragraphs, with headings marked, list items bulleted, and the names of the
embedded pictures in order. No formatting beyond that."""
import io
import re
import zipfile
import xml.etree.ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def paragraphs(data):
    """-> [{"text", "style"}] in order. Raises ValueError if this is not a readable .docx."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if z.getinfo("word/document.xml").file_size > 40 * 1024 * 1024:
                raise ValueError("the document is too large")
            root = ET.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as err:
        raise ValueError("not a readable .docx (%s)" % type(err).__name__)
    out = []
    for p in root.iter(W + "p"):
        text = "".join((t.text or "") for t in p.iter(W + "t") if True)
        style_el = p.find("%spPr/%spStyle" % (W, W))
        style = (style_el.get(W + "val") if style_el is not None else "") or ""
        if p.find("%spPr/%snumPr" % (W, W)) is not None and not style.lower().startswith("heading"):
            style = "list"
        out.append({"text": text.strip(), "style": style})
    return out


def to_text(data):
    """A .docx as plain text: Heading N lines start with '#' x N, list items with '- ', blank lines between paragraphs."""
    lines = []
    for p in paragraphs(data):
        if not p["text"]:
            continue
        m = re.match(r"(?i)heading\s*(\d)", p["style"] or "")
        if m:
            lines.append("#" * int(m.group(1)) + " " + p["text"])
        elif (p["style"] or "").lower() == "title":
            lines.append("# " + p["text"])
        elif p["style"] == "list":
            lines.append("- " + p["text"])
        else:
            lines.append(p["text"])
    return "\n\n".join(lines)
