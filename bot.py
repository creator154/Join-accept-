import logging
import os

from telegram import Update
from telegram.ext import (
    Application,
    ChatJoinRequestHandler,
    ContextTypes,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

logger = logging.getLogger(__name__)


def allowed_chat_ids():
    raw = os.getenv("ALLOWED_CHAT_IDS", "").strip()

    if not raw:
        return None

    return {
        int(chat_id.strip())
        for chat_id in raw.split(",")
        if chat_id.strip()
    }


async def approve_join_request(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    request = update.chat_join_request

    if not request:
        return

    allowed = allowed_chat_ids()

    if allowed is not None and request.chat.id not in allowed:
        logger.warning("Ignored request from: %s", request.chat.id)
        return

    try:
        await request.approve()

        logger.info(
            "Approved user %s in %s",
            request.from_user.id,
            request.chat.title
        )

    except Exception:
        logger.exception("Could not approve join request")


async def error_handler(
    update: object,
    context: ContextTypes.DEFAULT_TYPE
):
    logger.error("Error: %s", context.error)


def main():
    token = os.getenv("BOT_TOKEN")

    if not token:
        raise RuntimeError("BOT_TOKEN environment variable is missing")

    app = Application.builder().token(token).build()

    app.add_handler(
        ChatJoinRequestHandler(approve_join_request)
    )

    app.add_error_handler(error_handler)

    logger.info("Auto Join Approver is running")

    app.run_polling(
        allowed_updates=["chat_join_request"],
        drop_pending_updates=False
    )


if __name__ == "__main__":
    main()
