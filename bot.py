
import io
import os
import re
import signal
import asyncio
from pathlib import Path

from deep_translator import GoogleTranslator
from dotenv import load_dotenv
import pymupdf as fitz
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT, TA_JUSTIFY
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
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
    PDF se nikle tute hue lines ko jodta hai taki translation natural aur real paper jaisa ho.
    Questions (Q1, 1., (1), A.) ko nayi line par rakhta hai.
    """
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    cleaned_lines = []

    # Naye question ya option ke start hone ke patterns
    new_block_pattern = re.compile(
        r"^(\(?[0-9A-Da-d1-4]{1,3}[\)\.\:]|Q\.?\s*\d+|प्रश्न\s*\d+|Assertion|Reason|Statement|कथन|कारण)",
        re.IGNORECASE,
    )

    for line in lines:
        # Faltu watermark ya app links hatane ke liye (optional)
        if line in ["|", "Android App", "iOS App", "PW Website"]:
            continue

        if not cleaned_lines:
            cleaned_lines.append(line)
        elif new_block_pattern.match(line):
            cleaned_lines.append(line)
        else:
            # Pichli line ke saath jod dein taki pura sentence ek saath translate ho
            cleaned_lines[-1] += " " + line

    return "\n".join(cleaned_lines)


async def translate_text(text: str) -> str:
    cleaned = clean_pdf_text(text)
    if not cleaned:
        return ""

    # 3800 characters ke chunks banayein (Google Translate limit ke andar)
    chunks = []
    current = ""
    for line in cleaned.splitlines():
        if len(current) + len(line) > 3800:
            if current.strip():
                chunks.append(current.strip())
            current = line
        else:
            current += "\n" + line
    if current.strip():
        chunks.append(current.strip())

    translator = GoogleTranslator(source="en", target="hi")

    async def translate_chunk(chunk: str) -> str:
        async with TRANSLATION_SEMAPHORE:
            for attempt in range(3):
                try:
                    translated = await asyncio.to_thread(translator.translate, chunk)
                    await asyncio.sleep(0.5)
                    if translated:
                        return translated
                except Exception as error:
                    print(f"Retry {attempt + 1}: {error!r}")
                    await asyncio.sleep(2.0 * (attempt + 1))
            return chunk

    result = await asyncio.gather(*(translate_chunk(c) for c in chunks))
    return "\n".join(result).strip()


def format_hindi_html(hindi_text: str) -> str:
    """
    Hindi text ko real exam paper ki tarah format aur bold karta hai.
    """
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
        # Question numbers ko bold karein (jaise Q98, प्रश्न 98, 98.)
        line = re.sub(
            r"^(Q\.?\s*\d+|प्रश्न\s*\d+|\d+\.)\b",
            r"<b>\1</b>",
            line,
            flags=re.IGNORECASE,
        )
        # Options (1), (2), (3), (4) se pehle thoda gap dein
        if re.match(r"^\([1-4A-Da-d]\)", line):
            formatted_lines.append(f"&nbsp;&nbsp;{line}")
        else:
            formatted_lines.append(f"<br/>{line}" if formatted_lines else line)

    return "<br/>".join(formatted_lines)


def make_bilingual_pdf(original_pdf: bytes, hindi_pages: list[str]) -> io.BytesIO:
    output = io.BytesIO()
    # A4 Portrait me Left (English) aur Right (Hindi) side-by-side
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
        leading=13.5,  # Line spacing real exam paper jaisi
        alignment=TA_LEFT,
        textColor=HexColor("#000000"),
    )

    source = fitz.open(stream=original_pdf, filetype="pdf")
    story = []

    for page_number, hindi_text in enumerate(hindi_pages):
        page = source[page_number]
        # High quality image render (2.0x zoom) taki English side ekdam crisp dikhe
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

        # Side-by-Side Bilingual Table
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
                    # Beech ki vertical divider line (Real Bilingual Paper look)
                    ("LINEBEFORE", (1, 0), (1, 0), 0.8, HexColor("#222222")),
                    # Outer border (Optional: real test booklet look ke liye)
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
        "मैं Left Side में Original English और Right Side में शुद्ध Hindi वाला **Bilingual Exam Paper PDF** बना दूँगा।"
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

        await status.edit_text(f"🔄 {total_pages} पेज का Bilingual पेपर तैयार हो रहा है...")

        async def process_page(text: str) -> str:
            if text:
                return await translate_text(text)
            return "(इस पेज पर केवल चित्र/डायग्राम है)"

        hindi_pages = await asyncio.gather(*(process_page(t) for t in page_texts))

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
