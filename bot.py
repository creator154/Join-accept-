
import io
import os
import asyncio
from pathlib import Path

from dotenv import load_dotenv
from pypdf import PdfReader
import fitz
from PIL import Image
from deep_translator import GoogleTranslator
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

load_dotenv()
BOT_TOKEN = os.environ["BOT_TOKEN"]

FONT_PATH = "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf"
if Path(FONT_PATH).exists():
    pdfmetrics.registerFont(TTFont("NotoSansDevanagari", FONT_PATH))
else:
    local_font = Path("fonts/NotoSansDevanagari-Regular.ttf")
    if local_font.exists():
        pdfmetrics.registerFont(TTFont("NotoSansDevanagari", str(local_font)))
    else:
        raise RuntimeError("Hindi font missing. Install fonts-noto-core using Aptfile.")


async def translate_naturally(text: str) -> str:
    if not text.strip():
        return ""
    # Free Google Translate web backend; no API key or billing required.
    translator = GoogleTranslator(source="en", target="hi")
    chunks = []
    current = ""
    for paragraph in text.splitlines():
        if len(current) + len(paragraph) > 3800:
            if current.strip():
                chunks.append(current.strip())
            current = paragraph
        else:
            current += "\n" + paragraph
    if current.strip():
        chunks.append(current.strip())

    translated = []
    for chunk in chunks:
        value = await asyncio.to_thread(translator.translate, chunk)
        translated.append(value or "")
    return "\n".join(translated).strip()


def make_pdf(pairs: list[tuple[str, str]], original_pdf: bytes) -> io.BytesIO:
    output = io.BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, rightMargin=12*mm, leftMargin=12*mm,
                            topMargin=12*mm, bottomMargin=12*mm)
    styles = getSampleStyleSheet()
    english = ParagraphStyle("English", parent=styles["BodyText"], fontName="Helvetica",
                             fontSize=9.2, leading=12, textColor=HexColor("#222222"),
                             alignment=TA_LEFT, spaceAfter=4)
    hindi = ParagraphStyle("Hindi", parent=english, fontName="NotoSansDevanagari",
                           fontSize=9.2, leading=13, spaceAfter=4)
    story = []
    # Keep each original page as a real image on the left. This preserves
    # diagrams, question numbering, formulas and the authentic paper look.
    source = fitz.open(stream=original_pdf, filetype="pdf")
    for index, (en, hi) in enumerate(pairs):
        page = source[index]
        pix = page.get_pixmap(matrix=fitz.Matrix(1.25, 1.25), alpha=False)
        image_data = io.BytesIO(pix.tobytes("png"))
        image = Image.open(image_data)
        image.thumbnail((88*mm, 250*mm), Image.Resampling.LANCZOS)
        left = io.BytesIO()
        image.save(left, format="PNG")
        left.seek(0)
        from reportlab.platypus import Image as RLImage
        left_image = RLImage(left, width=88*mm, height=88*mm * image.height / image.width)
        right = Paragraph(hi.replace("\n", "<br/>") , hindi)
        table = Table([[left_image, right]], colWidths=[91*mm, 91*mm], hAlign="CENTER")
        table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LINEBELOW", (0, 0), (-1, -1), 0.25, HexColor("#dddddd")),
            ("LINEBEFORE", (1, 0), (1, 0), 0.6, HexColor("#c8c8c8")),
        ]))
        story.append(table)
    doc.build(story)
    output.seek(0)
    return output


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("English PDF भेजें। मैं natural Hindi translation के साथ clean side-by-side PDF बना दूँगा।")


async def handle_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    document = update.message.document
    if not document.file_name.lower().endswith(".pdf"):
        await update.message.reply_text("कृपया केवल PDF भेजें।")
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    status = await update.message.reply_text("PDF पढ़ रहा हूँ और natural Hindi तैयार कर रहा हूँ…")
    tg_file = await document.get_file()
    raw = io.BytesIO()
    await tg_file.download_to_memory(raw)
    raw.seek(0)
    source_pdf = fitz.open(stream=raw.getvalue(), filetype="pdf")
    pairs = []
    for page in source_pdf:
        text = page.get_text("text") or ""
        if text.strip():
            pairs.append((text.strip(), await translate_naturally(text.strip())))
        else:
            pairs.append(("", "इस page में text नहीं मिला। Original page preserve है।"))
    if not pairs:
        await status.edit_text("इस PDF में selectable text नहीं मिला। Scanned PDF के लिए OCR version चाहिए।")
        return
    result = make_pdf(pairs, raw.getvalue())
    await status.delete()
    await update.message.reply_document(result, filename="English-Hindi-Natural.pdf",
                                        caption="English + natural Hindi PDF तैयार है।")


def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.run_polling()


if __name__ == "__main__":
    main()
