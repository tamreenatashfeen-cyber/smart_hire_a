"""PDF applicant reports (step 8), built in memory with ReportLab. No temp files.
Imported only when a PDF is requested, so the app still starts if ReportLab is missing.

Fonts: only ReportLab's built-in Helvetica. It draws Western European characters (the Windows-1252
set: accents, ligatures, euro sign). A character outside that set (Arabic or Urdu script, Chinese,
emoji, ...) cannot be drawn: it is replaced by its plain-letter form when it has one (an accented
letter that Helvetica lacks), otherwise by '?'. The CSV export keeps every character."""
import unicodedata
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.services import export_service

FOOTER = "AI analysis is advice only. The recruiter makes every decision."
PRIMARY = colors.HexColor("#0B5563")
TEXT = colors.HexColor("#12292F")
MUTED = colors.HexColor("#5C7078")
BORDER = colors.HexColor("#D9E2E2")
STRIPE = colors.HexColor("#F4F7F7")
BAND_COLOURS = {"high": "#1A7F46", "low": "#C62A47"}
COLUMN_WIDTHS = (14 * mm, 70 * mm, 38 * mm, 24 * mm, 34 * mm)
ALL_JOBS_COLUMN_WIDTHS = (12 * mm, 38 * mm, 48 * mm, 28 * mm, 26 * mm, 28 * mm)
MAX_TEXT = 200  # longest name or job title drawn; a much taller table cell cannot be split over pages


def drawable(value):
    """Text Helvetica can draw. Line breaks and tabs become spaces, other control characters are
    dropped, characters outside Windows-1252 become their ASCII base letter or '?'."""
    out = []
    for char in "" if value is None else str(value):
        if char in "\r\n\t":
            out.append(" ")
        elif ord(char) < 32 or ord(char) == 127:
            continue
        else:
            try:
                char.encode("cp1252")
                out.append(char)
            except UnicodeEncodeError:
                base = unicodedata.normalize("NFKD", char).encode("ascii", "ignore").decode("ascii")
                out.append(base or "?")
    return "".join(out)


def _clip(value):
    """At most MAX_TEXT characters, ending in '...' when something was cut."""
    text = drawable(value)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 3] + "..."


def _text(value):
    """Safe for a Paragraph: drawable, then XML-escaped (a name like 'A & <b>' is just text)."""
    return escape(drawable(value))


class _NumberedCanvas(canvas.Canvas):
    """Draws the footer and 'Page n of N' on every page once the total is known."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_pages = []

    def showPage(self):
        self._saved_pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved_pages)
        for state in self._saved_pages:
            self.__dict__.update(state)
            self.setFont("Helvetica", 8)
            self.setFillColor(MUTED)
            self.drawString(15 * mm, 10 * mm, FOOTER)
            self.drawRightString(A4[0] - 15 * mm, 10 * mm, f"Page {self._pageNumber} of {total}")
            super().showPage()
        super().save()


def build_pdf(report):
    """The PDF as bytes."""
    base = ParagraphStyle("base", fontName="Helvetica", fontSize=9, leading=12, textColor=TEXT)
    cell = ParagraphStyle("cell", parent=base)
    head = ParagraphStyle("head", parent=base, fontName="Helvetica-Bold", textColor=colors.white)
    title = ParagraphStyle("title", parent=base, fontName="Helvetica-Bold", fontSize=20, leading=24,
                           textColor=PRIMARY, spaceAfter=4)
    sub = ParagraphStyle("sub", parent=base, fontSize=10, leading=14, textColor=MUTED)

    story = [
        Paragraph("Ranked applicants", title),
        Paragraph(f"<b>{escape(_clip(report['job_title']))}</b>", ParagraphStyle("job", parent=base, fontSize=12, leading=16)),
        Paragraph(f"Generated {report['generated'].isoformat()}", sub),
        Paragraph("Filters: " + (_text("; ".join(report["filters"])) if report["filters"]
                                 else "none (all applicants)"), sub),
        Paragraph(f"{len(report['rows'])} applicant{'s' if len(report['rows']) != 1 else ''} listed", sub),
    ]
    summary = report.get("summary")
    if summary:
        story.append(Paragraph(
            f"Applicants: {summary['applicants']} | "
            f"Analysed: {summary['analysed']} | "
            f"Average score: {escape(str(summary['average_score']))} | "
            f"Shortlisted: {summary['shortlisted']}",
            sub,
        ))
    if report["truncated"]:
        story.append(Paragraph(f"<b>{_text(export_service.cap_note(report))}</b>", sub))
    story.append(Spacer(1, 6 * mm))

    if not report["rows"]:
        story.append(Paragraph("No applicants match these filters.", base))
    else:
        if report.get("include_job"):
            headers = ("Rank", "Applicant", "Job title", "Match score", "Experience", "Status")
            widths = ALL_JOBS_COLUMN_WIDTHS
        else:
            headers = ("Rank", "Applicant", "Match score", "Experience", "Status")
            widths = COLUMN_WIDTHS
        data = [[Paragraph(label, head) for label in headers]]
        for row in report["rows"]:
            if row["score"] is None:
                score = export_service.NOT_ANALYSED
            else:
                band = export_service.band_for(row["score"])
                if band["key"] == "medium":
                    label = f"<font backColor=\"#D9A404\" color=\"#12292F\">{band['label']}</font>"
                else:
                    label = f"<font color=\"{BAND_COLOURS[band['key']]}\">{band['label']}</font>"
                score = f"<font color=\"#6D3FD6\">{row['score']}</font> - {label}"
            years = "-" if row["years"] is None else f"{row['years']:g} yr" + ("" if row["years"] == 1 else "s")
            cells = [
                Paragraph("-" if row["rank"] is None else f"#{row['rank']}", cell),
                Paragraph(escape(_clip(row["name"])), cell),
            ]
            if report.get("include_job"):
                cells.append(Paragraph(escape(_clip(row["job_title"])), cell))
            cells.extend([
                Paragraph(score, cell),
                Paragraph(years, cell),
                Paragraph(_text(row["status"]), cell),
            ])
            data.append(cells)
        table = Table(data, colWidths=widths, repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), PRIMARY),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, STRIPE]),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, BORDER),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(table)

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
        bottomMargin=18 * mm, title="Ranked applicants", author="SmartHire", pageCompression=0)
    doc.build(story, canvasmaker=_NumberedCanvas)
    return buffer.getvalue()
