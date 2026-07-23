from __future__ import annotations

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app import models


def build_pdf_report(
    dataset: models.Dataset,
    profiles: list[models.ColumnProfile],
    insights: list[models.Insight],
) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        topMargin=0.75 * inch,
        bottomMargin=0.75 * inch,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleCustom", parent=styles["Title"], fontSize=20, spaceAfter=6
    )
    h2 = ParagraphStyle("H2Custom", parent=styles["Heading2"], spaceBefore=14, spaceAfter=6)
    body = styles["BodyText"]
    small = ParagraphStyle("Small", parent=styles["BodyText"], fontSize=9, textColor=colors.grey)

    story = []
    story.append(Paragraph("Data Explainer — Insight Report", title_style))
    story.append(Paragraph(dataset.file_name, small))
    story.append(
        Paragraph(
            f"{dataset.row_count:,} rows &middot; {dataset.column_count} columns &middot; "
            f"uploaded {dataset.uploaded_at.strftime('%B %d, %Y')}",
            small,
        )
    )
    story.append(Spacer(1, 16))

    story.append(Paragraph("AI-Generated Insights", h2))
    if not insights:
        story.append(Paragraph("No insights were generated for this dataset.", body))
    for insight in insights:
        label = insight.type.replace("_", " ").title()
        pct = round(insight.confidence_score * 100)
        story.append(
            Paragraph(f"<b>{label}</b> &nbsp;&middot;&nbsp; {pct}% confidence", body)
        )
        story.append(Paragraph(insight.narrative_text, body))
        if insight.supporting_columns:
            story.append(
                Paragraph(
                    f"<i>Based on: {', '.join(insight.supporting_columns)}</i>", small
                )
            )
        story.append(Spacer(1, 10))

    story.append(Paragraph("Data Summary", h2))
    table_data = [["Column", "Type", "Nulls", "Unique", "Min", "Max", "Mean"]]
    for p in profiles:
        table_data.append(
            [
                p.column_name,
                p.inferred_type,
                str(p.null_count),
                str(p.unique_count),
                f"{p.min:,.2f}" if p.min is not None else "—",
                f"{p.max:,.2f}" if p.max is not None else "—",
                f"{p.mean:,.2f}" if p.mean is not None else "—",
            ]
        )

    table = Table(table_data, repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4B5BFF")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#DDDDDD")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7F8FC")]),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(table)

    doc.build(story)
    return buffer.getvalue()
