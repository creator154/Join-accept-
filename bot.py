import io
import os
import asyncio
from pathlib import Path

from deep_translator import GoogleTranslator
from dotenv import load_dotenv
import pymupdf as fitz
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as ReportLabImage
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

load_dotenv()
BOT_TOKEN = os.environ["BOT_TOKEN"]

# Keep concurrency low (2) to prevent rate limits
TRANSLATION_SEMAPHORE = asyncio.Semaphore(2)

FONT_PATHS = [
    "/app/.apt/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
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

    # GoogleTranslator supports up to ~4500 chars per request (10x fewer requests than MyMemory)
    chunks = []
    current = ""
    for line in text.splitlines():
        if len(current) + len(line) > 4000:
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
                    await asyncio.sleep(0.4)  # Gentle pacing to avoid 429 errors
                    if translated:
                        return translated
                    raise RuntimeError("Empty translation returned")
                except Exception as error:
                    print(f"Translation retry {attempt + 1}: {error!r}")
                    await asyncio.sleep(2.0 * (attempt + 1))
            return chunk

    result = await asyncio.gather(*(translate_chunk(chunk) for chunk in chunks))
    return "\n".join(result).strip()
