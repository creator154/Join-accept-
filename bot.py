import io
import os
import re
import signal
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
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Table,
    TableStyle,
    PageBreak,
    Image as ReportLabImage,
)
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

load_dotenv()
BOT_TOKEN = os.environ["BOT_TOKEN"]
TRANSLATION_SEMAPHORE = asyncio.Semaphore(2)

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
    raise RuntimeError("Hindi font missing! Heroku par Aptfile me 'fonts-noto-core' add karein.")


def clean_pdf_text(raw_text: str) -> str:
    """
    PDF ki bikhri hui lines ko jodta hai taki translation natural aur real paper jaisa ho.
    """
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    cleaned_lines = []

    new_block_pattern = re.compile(
        r"^(\(?[0-9A-Da-d1-4]{1,3}[\)\.\:]|Q\.?\s*\d+|प्रश्न\s*\d+|Assertion|Reason|Statement|कथन|कारण)",
        re.IGNORECASE,
    )

    for line in lines:
        if line in ["|", "Android App", "iOS App", "PW Website"]:
            continue

        if not cleaned_lines:
            cleaned_lines.append(line)
        elif new_block_pattern.match(line):
            cleaned_lines.append(line)
        else:
            cleaned_lines[-1] += " " + line

    return "\n".join(cleaned_lines)


def curl_google_translate(text: str) -> str:
    """
    Sahi Google Translate GTX endpoint (POST request taaki lamba text bhi bina error translate ho).
    """
    url = "https://googleapis.com"
    params = {
        "client": "gtx",
        "sl": "en",
        "tl": "hi",
        "dt": "t",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Content-Type": "application/x-www-form-urlencoded;charset=utf-8",
    }
    response = requests.post(url, params=params, data={"q": text}, headers=headers, timeout=25)
    response.raise_for_status()
    data = response.json()

    translated_parts = [item[0] for item in data[0] if item and item[0]]
    return "".join(translated_parts)


async def translate_text(text: str) -> str:
    cleaned = clean_pdf_text(text)
    if not cleaned:
        return "(इस पेज पर केवल चित्र/डायग्राम है)"

    # Agar page par sirf Answer Key hai (jaise Q63 (1) Q64 (2)...), to translate na karein
    english_words = re.findall(r"[A-Za-z]{3,}", cleaned)
    if len(english_words) < 4:
        return cleaned

    chunks = []
    current = ""
    for line in cleaned.splitlines():
        if len(current) + len(line) > 3500:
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
                    translated = await asyncio.to_thread(curl_google_translate, chunk)
                    await asyncio.sleep(0.4)
                    if translated:
                        return translated
                except Exception as error:
                    print(f"Curl Translate Retry {attempt + 1}: {error!r}")
                    await asyncio.sleep(2.0 * (attempt + 1))
            return chunk

    result = await asyncio.gather(*(translate_chunk(c) for c in chunks))
    return "\n".join(result).strip()


def format_hindi_html(hindi_text: str) -> str:
    escaped = (
        hindi_text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    formatted_lines = []
    for line in escaped.splitlines():
        line = line.strip()
        if not line:
            continue
        line = re.sub(
            r"^(Q\.?\s*\d+|प्रश्न\s*\d+|\d+\.)\b",
            r"<b>\1</b>",
            line,
            flags=re.IGNORECASE,
        )
        if re.match(r"^\([1-4A-Da-d]\)", line):
            formatted_lines.append(f"&nbsp;&nbsp;{line}")
        else:
            formatted_lines.append(f"<br/>{line}" if formatted_lines else line)

    return "<br/>".join(formatted_lines)


def make_bilingual_pdf(original_pdf: bytes, hindi_pages: list[str]) -> io.BytesIO:
    output = io.BytesIO()
    document = SimpleDocTemplate(
        output,
        pagesize=A4,
        leftMargin=7 * mm,
        rightMargin=7 * mm,
        topMargin=8 * mm,
        bottomMargin=8 * mm,
    )

    styles = getSampleStyleSheet()
    hindi_style = ParagraphStyle(
        "ExamHindi",
        parent=styles["BodyText"],
        fontName=HINDI_FONT,
        fontSize=9.0,
        leading=13.5,
        alignment=TA_LEFT,
        textColor=HexColor("#000000"),
    )

    source = fitz.open(stream=original_pdf, filetype="pdf")
    story = []

    for page_number, hindi_text in enumerate(hindi_pages):
        page = source[page_number]
        pixmap = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
        image = Image.open(io.BytesIO(pixmap.tobytes("png")))

        col_width = 96 * mm
        max_height = 275 * mm
        image.thumbnail((int(col_width * 3), int(max_height * 3)), Image.Resampling.LANCZOS)

        img_w, img_h = image.size
        aspect = img_h / img_w
        display_w = col_width
        display_h = col_width * aspect
        if display_h > max_height:
            display_h = max_height
            display_w = max_height / aspect

        image_buffer = io.BytesIO()
        image.save(image_buffer, format="PNG", optimize=True)
        image_buffer.seek(0)

        english_col = ReportLabImage(image_buffer, width=display_w, height=display_h)
        hindi_html = format_hindi_html(hindi_text)
        hindi_col = Paragraph(hindi_html, hindi_style)

        table = Table(
            [[english_col, hindi_col]],
            colWidths=[98 * mm, 98 * mm],
            hAlign="CENTER",
        )
        table.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (0, 0), 2),
                    ("RIGHTPADDING", (0, 0), (0, 0), 5),
                    ("LEFTPADDING", (1, 0), (1, 0), 6),
                    ("RIGHTPADDING", (1, 0), (1, 0), 2),
                    ("TOPPADDING", (0, 0), (-1, -1), 2),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                    ("LINEBEFORE", (1, 0), (1, 0), 0.8, HexColor("#222222")),
                    ("BOX", (0, 0), (-1, -1), 0.5, HexColor("#CCCCCC")),
                ]
            )
        )

        story.append(table)
        if page_number < len(hindi_pages) - 1:
            story.append(PageBreak())

    document.build(story)
    output.seek(0)
    return output


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📄 कोई भी English PDF भेजें।\n"
        "मैं Left Side में Original English और Right Side में शुद्ध Hindi वाला Bilingual Exam Paper PDF बना दूँगा।"
    )


async def handle_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    status = None
    try:
        document = update.message.document
        if not document.file_name.lower().endswith(".pdf"):
            await update.message.reply_text("कृपया केवल PDF फ़ाइल भेजें।")
            return

        await update.message.chat.send_action(ChatAction.TYPING)
        status = await update.message.reply_text("⏳ PDF प्रोसेस हो रही है...")

        telegram_file = await document.get_file()
        pdf_buffer = io.BytesIO()
        await telegram_file.download_to_memory(pdf_buffer)
        original_pdf = pdf_buffer.getvalue()

        source = fitz.open(stream=original_pdf, filetype="pdf")
        total_pages = len(source)
        page_texts = [page.get_text("text").strip() for page in source]

        await status.edit_text(f"🔄 {total_pages} पेज का Bilingual पेपर बन रहा है...")

        hindi_pages = await asyncio.gather(*(translate_text(t) for t in page_texts))

        await status.edit_text("📑 फाइनल Bilingual PDF जनरेट की जा रही है...")
        result_pdf = make_bilingual_pdf(original_pdf, hindi_pages)

        orig_name = Path(document.file_name).stem
        await status.delete()
        await update.message.reply_document(
            document=result_pdf,
            filename=f"{orig_name}_Bilingual.pdf",
            caption="✅ आपका Bilingual (English + Hindi) पेपर तैयार है!",
        )
    except Exception as error:
        print(f"PDF ERROR: {error!r}")
        if status:
            try:
                await status.edit_text("❌ कुछ तकनीकी समस्या आई है। कृपया थोड़ी देर बाद पुनः प्रयास करें।")
            except Exception:
                pass


def main():
    app = Application.builder().token(BOT_TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        stop_signals=(signal.SIGINT, signal.SIGTERM),
    )


