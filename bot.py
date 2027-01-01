import logging
import os

from telegram import Update
from telegram.ext import (
    Application,
    ChatJoinRequestHandler,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

logger = logging.getLogger(__name__)

# Default: ON
autojoin_status = {}


def is_enabled(chat_id):
    return autojoin_status.get(chat_id, True)


async def approve_join_request(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    request = update.chat_join_request

    if not request:
        return

    chat_id = request.chat.id

    if not is_enabled(chat_id):
        logger.info("Auto join is OFF in %s", chat_id)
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


async def autojoin_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    message = update.effective_message
    chat = update.effective_chat

    if not message or not chat:
        return

    # Command arguments: on, off, status
    args = context.args

    if not args:
        await message.reply_text(
            "Use:\n"
            "/autojoin on\n"
            "/autojoin off\n"
            "/autojoin status"
        )
        return

    action = args[0].lower()

    if action == "on":
        autojoin_status[chat.id] = True
        await message.reply_text(
            "✅ Auto Join ON\n"
            "नई join requests automatically approve होंगी।"
        )

    elif action == "off":
        autojoin_status[chat.id] = False
        await message.reply_text(
            "⛔ Auto Join OFF"
        )

    elif action == "status":
        status = "ON ✅" if is_enabled(chat.id) else "OFF ⛔"
        await message.reply_text(
            f"Auto Join Status: {status}"
        )

    else:
        await message.reply_text(
            "गलत command। Use:\n"
            "/autojoin on\n"
            "/autojoin off\n"
            "/autojoin status"
        )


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

    # Join request auto-approval
    app.add_handler(
        ChatJoinRequestHandler(approve_join_request)
    )

    # Private/group command
    app.add_handler(
        CommandHandler("autojoin", autojoin_command)
    )

    # Channel command
    app.add_handler(
        MessageHandler(
            filters.ChatType.CHANNEL & filters.COMMAND,
            autojoin_command
        )
    )

    app.add_error_handler(error_handler)

    logger.info("Auto Join Approver is running")

    app.run_polling(
        allowed_updates=[
            "chat_join_request",
            "message",
            "channel_post"
        ],
        drop_pending_updates=False
    )


if __name__ == "__main__":
    main()
