import asyncio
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
        return

    try:
        await request.approve()

        logger.info(
            "Approved new request: %s",
            request.from_user.id
        )

    except Exception:
        logger.exception("Could not approve new join request")


async def approve_old_requests(application: Application):
    chat_id = os.getenv("TARGET_CHAT_ID", "").strip()

    if not chat_id:
        logger.info("TARGET_CHAT_ID not set. Skipping old requests.")
        return

    chat_id = int(chat_id)
    total = 0

    logger.info("Starting approval of old pending requests...")

    while True:
        pending_requests = await application.bot.get_chat_join_requests(
            chat_id=chat_id,
            limit=100
        )

        if not pending_requests:
            break

        semaphore = asyncio.Semaphore(15)

        async def approve_one(request):
            nonlocal total

            async with semaphore:
                try:
                    await application.bot.approve_chat_join_request(
                        chat_id=chat_id,
                        user_id=request.user_chat_id
                    )

                    total += 1

                except Exception as error:
                    logger.warning(
                        "Failed for user %s: %s",
                        request.user_chat_id,
                        error
                    )

        await asyncio.gather(
            *(approve_one(request) for request in pending_requests)
        )

        logger.info(
            "Approved %s old requests so far",
            total
        )

        await asyncio.sleep(1)

    logger.info(
        "Finished. Total old requests approved: %s",
        total
    )


async def post_init(application: Application):
    await approve_old_requests(application)


async def error_handler(
    update: object,
    context: ContextTypes.DEFAULT_TYPE
):
    logger.error(
        "Unhandled error: %s",
        context.error
    )


def main():
    token = os.getenv("BOT_TOKEN")

    if not token:
        raise RuntimeError(
            "BOT_TOKEN environment variable is missing"
        )

    application = (
        Application.builder()
        .token(token)
        .post_init(post_init)
        .build()
    )

    application.add_handler(
        ChatJoinRequestHandler(approve_join_request)
    )

    application.add_error_handler(error_handler)

    logger.info("Auto Join Approver is running...")

    application.run_polling(
        allowed_updates=["chat_join_request"],
        drop_pending_updates=False
    )


if __name__ == "__main__":
    main()
