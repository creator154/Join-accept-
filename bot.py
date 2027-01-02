import io
import os
import asyncio
from pathlib import Path

from dotenv import load_dotenv
import pymupdf as fitz
from PIL import Image
import requests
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
TRANSLATION_SEMAPHORE = asyncio.Semaphore(8)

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

    chunks = []
    current = ""
    for line in text.splitlines():
        if len(current) + len(line) > 450:
            if current.strip():
                chunks.append(current.strip())
            current = line
        else:
            current += "\n" + line
    if current.strip():
        chunks.append(current.strip())

    async def translate_chunk(chunk: str) -> str:
        async with TRANSLATION_SEMAPHORE:
            for attempt in range(3):
                try:
                    response = await asyncio.to_thread(
                        requests.get,
                        "https://api.mymemory.translated.net/get",
                        params={"q": chunk, "langpair": "en|hi"},
                        timeout=30,
                    )
                    response.raise_for_status()
                    data = response.json()
                    translated = data.get("responseData", {}).get("translatedText", "")
                    if translated:
                        return translated
                    raise RuntimeError(data.get("responseDetails", "Empty translation"))
                except Exception as error:
                    print(f"Translation retry {attempt + 1}: {error!r}")
                    await asyncio.sleep(1.5 * (attempt + 1))
            return chunk

    result = await asyncio.gather(*(translate_chunk(chunk) for chunk in chunks))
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
        table = Table(
            [[english_page, Paragraph(safe_text, hindi_style)]],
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
        page_texts = [page.get_text("text").strip() for page in source]

        async def translate_page(text: str) -> str:
            if text:
                return await translate_text(text)
            return "इस page में text नहीं मिला। Original page preserve है।"

        await status.edit_text(
            f"{len(page_texts)} pages fast mode में translate हो रहे हैं..."
        )
        hindi_pages = await asyncio.gather(
            *(translate_page(text) for text in page_texts)
        )

        result = make_pdf(original_pdf, hindi_pages)
        await status.delete()
        await update.message.reply_document(
            document=result,
            filename="English-Hindi-Clean.pdf",
            caption="Clean English + Hindi PDF तैयार है।",
        )
    except Exception as error:
        print(f"PDF ERROR: {error!r}")
        if status:
            try:
                await status.edit_text("Translation service busy है। थोड़ी देर बाद try करें।")
            except Exception:
                pass


def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.run_polling()


if __name__ == "__main__":
    main()
