import io
import os
from pathlib import Path

import fitz
from PIL import Image
from dotenv import load_dotenv
from openai import AsyncOpenAI
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as RLImage
)
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    ContextTypes, filters
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
MODEL = os.getenv("TRANSLATION_MODEL", "gpt-4o-mini")

if not BOT_TOKEN or not OPENAI_API_KEY:
    raise RuntimeError("BOT_TOKEN और OPENAI_API_KEY Config Vars में डालें।")

client = AsyncOpenAI(api_key=OPENAI_API_KEY)

# Hindi font खोजें—font न मिले तो bot crash नहीं होगा
font_paths = [
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
    "/app/fonts/NotoSansDevanagari-Regular.ttf",
    "fonts/NotoSansDevanagari-Regular.ttf",
    "NotoSansDevanagari-Regular.ttf",
]

HINDI_FONT = "Helvetica"

for font_path in font_paths:
    if Path(font_path).exists():
        pdfmetrics.registerFont(TTFont("HindiFont", font_path))
        HINDI_FONT = "HindiFont"
        break


async def translate_naturally(text: str) -> str:
    if not text.strip():
        return ""

    prompt = f"""
Translate this English educational content into natural, fluent Hindi.

Rules:
- Hindi should sound like a real Indian teacher wrote it.
- Do not translate word-by-word.
- Preserve question numbers, options, formulas, values and technical meaning.
- Keep important technical terms in English brackets when useful.
- Do not add explanations or extra content.
- Return only the Hindi translation.

TEXT:
{text}
"""

    response = await client.chat.completions.create(
        model=MODEL,
        temperature=0.2,
        messages=[
            {
                "role": "user",
                "content": prompt
            }
        ]
    )

    return response.choices[0].message.content.strip()


def create_output_pdf(original_pdf: bytes, translations: list[str]) -> io.BytesIO:
    output = io.BytesIO()

    document = SimpleDocTemplate(
        output,
        pagesize=A4,
        rightMargin=10 * mm,
        leftMargin=10 * mm,
        topMargin=10 * mm,
        bottomMargin=10 * mm
    )

    styles = getSampleStyleSheet()

    hindi_style = ParagraphStyle(
        "HindiStyle",
        parent=styles["BodyText"],
        fontName=HINDI_FONT,
        fontSize=8.5,
        leading=11.5,
        alignment=TA_LEFT,
        textColor=HexColor("#111111"),
        spaceAfter=3
    )

    source_pdf = fitz.open(stream=original_pdf, filetype="pdf")
    story = []

    for page_number, hindi_text in enumerate(translations):
        if page_number >= len(source_pdf):
            break

        source_page = source_pdf[page_number]

        # Original English page को image की तरह preserve करना
        pixmap = source_page.get_pixmap(
            matrix=fitz.Matrix(1.35, 1.35),
            alpha=False
        )

        image_bytes = io.BytesIO(pixmap.tobytes("png"))
        original_image = Image.open(image_bytes)

        original_image.thumbnail(
            (88 * mm, 260 * mm),
            Image.Resampling.LANCZOS
        )

        final_image = io.BytesIO()
        original_image.save(final_image, format="PNG")
        final_image.seek(0)

        english_page = RLImage(
            final_image,
            width=88 * mm,
            height=88 * mm * original_image.height / original_image.width
        )

        clean_hindi = hindi_text.replace("&", "&amp;")
        clean_hindi = clean_hindi.replace("<", "&lt;")
        clean_hindi = clean_hindi.replace(">", "&gt;")
        clean_hindi = clean_hindi.replace("\n", "<br/>")

        hindi_page = Paragraph(clean_hindi, hindi_style)

        table = Table(
            [[english_page, hindi_page]],
            colWidths=[91 * mm, 91 * mm],
            hAlign="CENTER"
        )

        table.setStyle(
            TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LINEBEFORE", (1, 0), (1, 0), 0.6, HexColor("#999999")),
            ])
        )

        story.append(table)
        story.append(Spacer(1, 5))

    document.build(story)
    output.seek(0)
    return output


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "English PDF भेजें।\n\n"
        "मैं original English page को preserve करके "
        "natural Hindi translation side-by-side PDF में दूँगा।"
    )


async def handle_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    document = update.message.document

    if not document.file_name.lower().endswith(".pdf"):
        await update.message.reply_text("कृपया केवल PDF file भेजें।")
        return

    await update.message.chat.send_action(ChatAction.TYPING)

    status = await update.message.reply_text(
        "PDF पढ़ रहा हूँ और natural Hindi तैयार कर रहा हूँ..."
    )

    try:
        telegram_file = await document.get_file()

        pdf_buffer = io.BytesIO()
        await telegram_file.download_to_memory(pdf_buffer)

        original_pdf = pdf_buffer.getvalue()
        source_pdf = fitz.open(stream=original_pdf, filetype="pdf")

        translations = []

        for page_number, page in enumerate(source_pdf):
            english_text = page.get_text("text").strip()

            if not english_text:
                translations.append(
                    "इस page में text नहीं मिला। Original page left side पर preserve है।"
                )
                continue

            await status.edit_text(
                f"Page {page_number + 1}/{len(source_pdf)} translate हो रहा है..."
            )

            hindi_text = await translate_naturally(english_text)
            translations.append(hindi_text)

        result_pdf = create_output_pdf(
            original_pdf,
            translations
        )

        await status.delete()

        await update.message.reply_document(
            document=result_pdf,
            filename="English-Hindi-Clean.pdf",
            caption="Clean English + Natural Hindi PDF तैयार है।"
        )

    except Exception as error:
        print("PDF ERROR:", repr(error))

        await status.edit_text(
            "PDF बनाते समय error आया। कृपया छोटी PDF से दोबारा try करें।"
        )


def main():
    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(
        CommandHandler("start", start)
    )

    application.add_handler(
        MessageHandler(filters.Document.PDF, handle_pdf)
    )

    print("Bot started successfully")
    application.run_polling()


if __name__ == "__main__":
    main()
