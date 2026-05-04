"""Telegram bot entrypoint: Nobitex USDT/IRT price broadcasts to stored groups."""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import TYPE_CHECKING

import aiohttp
from telegram import Chat, Update
from telegram.constants import ChatMemberStatus, ChatType
from telegram.error import BadRequest, Forbidden, NetworkError, TelegramError, TimedOut
from telegram.ext import Application, ChatMemberHandler, CommandHandler, ContextTypes, Defaults

from config import Config, ConfigurationError
from formatter import format_price_message
from nobitex_client import DEFAULT_HEADERS, NobitexAPIError, NobitexClient
from storage import ChatStorage

if TYPE_CHECKING:
    pass

logging.basicConfig(
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    level=logging.INFO,
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)


def _persist_group(storage: ChatStorage, chat: Chat) -> None:
    title = chat.title
    storage.add_chat(chat.id, title, chat.type)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.message is None:
        return
    chat = update.effective_chat
    storage: ChatStorage = context.application.bot_data["storage"]

    if chat.type == ChatType.PRIVATE:
        await update.message.reply_text(
            "سلام! این ربات برای گروه‌هاست.\n\n"
            "ربات را به گروه یا سوپرگروه خود اضافه کنید تا هر "
            f"{context.application.bot_data['config'].send_interval_seconds} "
            "ثانیه قیمت لحظه‌ای تتر (USDT/IRT) از نوبیتکس ارسال شود.\n\n"
            "پس از اضافه کردن، می‌توانید در همان گروه دستور /start را بزنید تا "
            "گروه در لیست ارسال ثبت شود."
        )
        return

    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        _persist_group(storage, chat)
        await update.message.reply_text(
            "ربات فعال شد. این گروه برای ارسال خودکار قیمت ثبت شد."
        )
        return

    await update.message.reply_text("این چت پشتیبانی نمی‌شود.")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.message is None:
        return
    chat = update.effective_chat
    config: Config = context.application.bot_data["config"]
    storage: ChatStorage = context.application.bot_data["storage"]
    n = storage.count_chats()
    await update.message.reply_text(
        "📊 وضعیت ربات\n\n"
        f"شناسه چت فعلی: {chat.id}\n"
        f"تعداد گروه‌های ذخیره‌شده: {n}\n"
        f"فاصله ارسال (ثانیه): {config.send_interval_seconds}"
    )


async def cmd_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.message is None:
        return
    config: Config = context.application.bot_data["config"]
    client: NobitexClient = context.application.bot_data["nobitex"]
    try:
        ticker = await client.fetch_ticker(config.nobitex_symbol)
        text = format_price_message(ticker, config.timezone)
    except NobitexAPIError as exc:
        logger.error("Nobitex error on /price: %s", exc)
        await update.message.reply_text(
            "دریافت قیمت از نوبیتکس ناموفق بود. لحظاتی بعد دوباره تلاش کنید."
        )
        return
    await update.message.reply_text(text)


def _chat_member_status(value: ChatMemberStatus | str) -> str:
    return value if isinstance(value, str) else value.value


async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.my_chat_member is None or update.effective_chat is None:
        return
    chat = update.effective_chat
    if chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    storage: ChatStorage = context.application.bot_data["storage"]
    new = _chat_member_status(update.my_chat_member.new_chat_member.status)

    if new in (
        ChatMemberStatus.MEMBER.value,
        ChatMemberStatus.ADMINISTRATOR.value,
        ChatMemberStatus.RESTRICTED.value,
    ):
        _persist_group(storage, chat)
        logger.info("Bot added or present in chat_id=%s status=%s", chat.id, new)
        return

    if new in (
        ChatMemberStatus.LEFT.value,
        ChatMemberStatus.BANNED.value,
    ):
        storage.remove_chat(chat.id)
        logger.info("Bot removed from chat_id=%s status=%s", chat.id, new)


async def scheduled_broadcast(context: ContextTypes.DEFAULT_TYPE) -> None:
    application = context.application
    config: Config = application.bot_data["config"]
    storage: ChatStorage = application.bot_data["storage"]
    client: NobitexClient = application.bot_data["nobitex"]

    chat_ids = storage.list_chats()
    if not chat_ids:
        return

    try:
        ticker = await client.fetch_ticker(config.nobitex_symbol)
    except NobitexAPIError as exc:
        logger.error("Scheduled Nobitex fetch failed: %s", exc)
        return

    text = format_price_message(ticker, config.timezone)
    bot = application.bot

    for chat_id in chat_ids:
        try:
            await bot.send_message(chat_id=chat_id, text=text)
        except Forbidden as exc:
            logger.warning("Dropping chat_id=%s after Forbidden: %s", chat_id, exc)
            storage.remove_chat(chat_id)
        except BadRequest as exc:
            logger.warning("Dropping chat_id=%s after BadRequest: %s", chat_id, exc)
            storage.remove_chat(chat_id)
        except (NetworkError, TimedOut) as exc:
            logger.warning("Transient Telegram error to chat_id=%s: %s", chat_id, exc)
        except TelegramError as exc:
            logger.warning("Telegram error to chat_id=%s (not removing): %s", chat_id, exc)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Unhandled exception while processing update=%s", update, exc_info=context.error)


async def post_init(application: Application) -> None:
    config: Config = application.bot_data["config"]
    timeout = aiohttp.ClientTimeout(total=25, connect=10, sock_read=20)
    session = aiohttp.ClientSession(timeout=timeout, headers=dict(DEFAULT_HEADERS))
    application.bot_data["http_session"] = session
    application.bot_data["nobitex"] = NobitexClient(session, config.nobitex_orderbook_url_template)

    jq = application.job_queue
    if jq is None:
        logger.error("JobQueue is unavailable. Install with: pip install 'python-telegram-bot[job-queue]'")
        return
    jq.run_repeating(
        scheduled_broadcast,
        interval=config.send_interval_seconds,
        first=5.0,
        name="nobitex_broadcast",
    )
    logger.info("Repeating job started every %s seconds", config.send_interval_seconds)


async def post_shutdown(application: Application) -> None:
    session: aiohttp.ClientSession | None = application.bot_data.get("http_session")
    if session is not None and not session.closed:
        await session.close()
        logger.info("aiohttp session closed")


def build_application(config: Config, storage: ChatStorage) -> Application:
    application = (
        Application.builder()
        .token(config.bot_token)
        .defaults(Defaults(parse_mode=None))
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    application.bot_data["config"] = config
    application.bot_data["storage"] = storage

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("status", cmd_status))
    application.add_handler(CommandHandler("price", cmd_price))
    application.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    application.add_error_handler(error_handler)
    return application


def main() -> None:
    try:
        config = Config.from_env()
    except ConfigurationError as exc:
        logger.error("%s", exc)
        sys.exit(1)

    storage = ChatStorage(config.database_path)
    storage.init_db()

    application = build_application(config, storage)

    application.run_polling(
        allowed_updates=["message", "my_chat_member"],
        drop_pending_updates=True,
        close_loop=False,
    )


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_policy(asyncio.WindowsSelectorEventPolicy())
    main()
