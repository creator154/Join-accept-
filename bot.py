import io
import os
import asyncio
from pathlib import Path

from dotenv import load_dotenv
import pymupdf as fitz
from PIL import Image
from deep_translator import MyMemoryTranslator
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

load_dotenv()
BOT_TOKEN = os.environ["BOT_TOKEN"]

FONT_PATHS = [
    "/app/.apt/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
    "fonts/NotoSansDevanagari-Regular.ttf",
]

HINDI_FONT = None
for font_path in FONT_PATHS:
    if Path(font_path).exists():
        pdfmetrics.registerFont(TTFont("HindiFont", font_path))
        HINDI_FONT = "HindiFont"
        break

if HINDI_FONT is None:
    raise RuntimeError("Hindi font missing. Add Aptfile with fonts-noto-core.")


async def translate_text(text: str) -> str:
    if not text.strip():
        return ""

    chunks, current = [], ""
    for line in text.splitlines():
        if len(current) + len(line) > 450:
            if current.strip():
                chunks.append(current.strip())
            current = line
        else:
            current += "\n" + line
    if current.strip():
        chunks.append(current.strip())

    result = []
    for chunk in chunks:
        translated = ""
        for attempt in range(3):
            try:
                translator = MyMemoryTranslator(source="en", target="hi")
                translated = await asyncio.to_thread(translator.translate, chunk)
                if translated:
                    break
            except Exception as error:
                print(f"Translation retry {attempt + 1}: {error!r}")
                await asyncio.sleep(2 * (attempt + 1))
        result.append(translated or chunk)
        await asyncio.sleep(1.2)
    return "\n".join(result).strip()


def make_pdf(original_pdf: bytes, hindi_pages: list[str]) -> io.BytesIO:
    output = io.BytesIO()
    document = SimpleDocTemplate(
        output, pagesize=A4,
        leftMargin=10 * mm, rightMargin=10 * mm,
        topMargin=10 * mm, bottomMargin=10 * mm,
    )
    styles = getSampleStyleSheet()
    hindi_style = ParagraphStyle(
        "Hindi", parent=styles["BodyText"], fontName=HINDI_FONT,
        fontSize=8.5, leading=11.5, alignment=TA_LEFT,
        textColor=HexColor("#111111"),
    )

    source = fitz.open(stream=original_pdf, filetype="pdf")
    story = []

    for page_number, hindi_text in enumerate(hindi_pages):
        page = source[page_number]
        pixmap = page.get_pixmap(matrix=fitz.Matrix(1.25, 1.25), alpha=False)
        image = Image.open(io.BytesIO(pixmap.tobytes("png")))
        image.thumbnail((88 * mm, 260 * mm), Image.Resampling.LANCZOS)

        image_buffer = io.BytesIO()
        image.save(image_buffer, format="PNG")
        image_buffer.seek(0)

        from reportlab.platypus import Image as ReportLabImage
        english_page = ReportLabImage(
            image_buffer,
            width=88 * mm,
            height=88 * mm * image.height / image.width,
        )

        safe_text = (
            hindi_text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\n", "<br/>")
        )
        hindi_page = Paragraph(safe_text, hindi_style)

        table = Table(
            [[english_page, hindi_page]],
            colWidths=[91 * mm, 91 * mm], hAlign="CENTER",
        )
        table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LINEBEFORE", (1, 0), (1, 0), 0.6, HexColor("#999999")),
        ]))
        story.append(table)
        story.append(Spacer(1, 5))

    document.build(story)
    output.seek(0)
    return output


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "English PDF भेजें। Original English page के साथ natural Hindi side-by-side बनेगी।"
    )


async def handle_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    status = None
    try:
        document = update.message.document
        if not document.file_name.lower().endswith(".pdf"):
            await update.message.reply_text("कृपया केवल PDF भेजें।")
            return

        await update.message.chat.send_action(ChatAction.TYPING)
        status = await update.message.reply_text("PDF पढ़ रहा हूँ और Hindi translation बना रहा हूँ...")

        telegram_file = await document.get_file()
        pdf_buffer = io.BytesIO()
        await telegram_file.download_to_memory(pdf_buffer)
        original_pdf = pdf_buffer.getvalue()
        source = fitz.open(stream=original_pdf, filetype="pdf")

        hindi_pages = []
        for index, page in enumerate(source):
            await status.edit_text(f"Page {index + 1}/{len(source)} translate हो रहा है...")
            text = page.get_text("text").strip()
            if text:
                hindi_pages.append(await translate_text(text))
            else:
                hindi_pages.append("इस page में text नहीं मिला। Original page preserve है।")

        result = make_pdf(original_pdf, hindi_pages)
        await status.delete()
        await update.message.reply_document(
            document=result, filename="English-Hindi-Clean.pdf",
            caption="Clean English + Hindi PDF तैयार है।",
        )
    except Exception as error:
        print(f"PDF ERROR: {error!r}")
        if status:
            try:
                await status.edit_text(
                    "Translation service busy है। 1–2 मिनट बाद फिर try करें।"
                )
            except Exception:
                pass


def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.run_polling()


if __name__ == "__main__":
    main()
