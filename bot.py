import os
import sqlite3
import random
import time
import asyncio
import logging
from datetime import datetime, timedelta

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ChatPermissions
)

from telegram.constants import ChatMemberStatus

from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ChatMemberHandler,
    ContextTypes,
    filters
)

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.DEBUG
)

logger = logging.getLogger(__name__)

TOKEN = os.getenv("BOT_TOKEN")

# DATABASE

db = sqlite3.connect("bot.db", check_same_thread=False)
cursor = db.cursor()

cursor.execute(
    "CREATE TABLE IF NOT EXISTS users("
    "chat_id INTEGER, "
    "user_id INTEGER, "
    "username TEXT, "
    "PRIMARY KEY (chat_id, user_id))"
)

cursor.execute(
    "CREATE TABLE IF NOT EXISTS invite_links("
    "chat_id INTEGER, "
    "inviter_id INTEGER, "
    "invite_link TEXT UNIQUE, "
    "created_at INTEGER)"
)

cursor.execute(
    "CREATE TABLE IF NOT EXISTS pending_invites("
    "chat_id INTEGER, "
    "user_id INTEGER, "
    "invite_link TEXT, "
    "joined_at INTEGER, "
    "PRIMARY KEY (chat_id, user_id))"
)

cursor.execute(
    "CREATE TABLE IF NOT EXISTS verified_users("
    "chat_id INTEGER, "
    "user_id INTEGER, "
    "inviter_id INTEGER, "
    "verified_at INTEGER, "
    "PRIMARY KEY (chat_id, user_id))"
)

db.commit()

captcha = {}

# INVITE COMMAND

async def invite(update: Update, context: ContextTypes.DEFAULT_TYPE):

    chat = update.effective_chat
    user = update.effective_user

    try:
        link = await context.bot.create_chat_invite_link(chat.id)

        invite_url = link.invite_link

    except Exception as e:

        await update.message.reply_text("Failed to create invite link.")
        return

    cursor.execute(
        "INSERT INTO invite_links VALUES (?,?,?,?)",
        (chat.id, user.id, invite_url, int(time.time()))
    )

    db.commit()

    await update.message.reply_text(
        f"Invite link created:\n{invite_url}"
    )


# LEADERBOARD

async def leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE):

    chat = update.effective_chat

    cursor.execute(
        "SELECT inviter_id, COUNT(*) FROM verified_users WHERE chat_id=? GROUP BY inviter_id ORDER BY COUNT(*) DESC",
        (chat.id,)
    )

    rows = cursor.fetchall()

    if not rows:

        await update.message.reply_text("No verified members yet.")
        return

    text = "Leaderboard:\n\n"

    for inviter_id, count in rows:

        if inviter_id == 0:
            name = "Direct Joins"

        else:

            cursor.execute(
                "SELECT username FROM users WHERE chat_id=? AND user_id=?",
                (chat.id, inviter_id)
            )

            user = cursor.fetchone()

            if user and user[0]:
                name = "@" + user[0]
            else:
                name = str(inviter_id)

        text += f"{name}: {count}\n"

    await update.message.reply_text(text)


# INVITE TRACKING (FIXED)

async def track_join(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not update.chat_member:
        return

    cmu = update.chat_member

    old_status = cmu.old_chat_member.status
    new_status = cmu.new_chat_member.status

    if old_status in [ChatMemberStatus.LEFT, ChatMemberStatus.KICKED] and new_status == ChatMemberStatus.MEMBER:

        user = cmu.new_chat_member.user
        chat = cmu.chat

        invite_link = None

        if cmu.invite_link:
            invite_link = cmu.invite_link.invite_link

        joined_at = int(time.time())

        logger.info(f"JOIN DETECTED user={user.id} invite={invite_link}")

        if invite_link:

            cursor.execute(
                "INSERT OR REPLACE INTO pending_invites VALUES (?,?,?,?)",
                (chat.id, user.id, invite_link, joined_at)
            )

            db.commit()


# VERIFIED USER

def add_verified_user(chat_id, user_id):

    cursor.execute(
        "SELECT invite_link FROM pending_invites WHERE chat_id=? AND user_id=?",
        (chat_id, user_id)
    )

    row = cursor.fetchone()

    if row:

        invite_link = row[0]

        cursor.execute(
            "SELECT inviter_id FROM invite_links WHERE invite_link=?",
            (invite_link,)
        )

        inviter = cursor.fetchone()

        if inviter:
            inviter_id = inviter[0]
        else:
            inviter_id = 0

        cursor.execute(
            "DELETE FROM pending_invites WHERE chat_id=? AND user_id=?",
            (chat_id, user_id)
        )

    else:

        inviter_id = 0

    cursor.execute(
        "INSERT OR REPLACE INTO verified_users VALUES (?,?,?,?)",
        (chat_id, user_id, inviter_id, int(time.time()))
    )

    db.commit()


# CAPTCHA

async def captcha_button(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query

    await query.answer()

    data = query.data.split("_")

    uid = int(data[1])

    ans = int(data[2])

    user_data = captcha.get(uid)

    if not user_data:
        return

    if user_data['answer'] == ans:

        await context.bot.restrict_chat_member(
            user_data['chat_id'],
            uid,
            ChatPermissions(can_send_messages=True)
        )

        await query.edit_message_text("Verification successful")

        user_data['task'].cancel()

        captcha.pop(uid)

        add_verified_user(user_data['chat_id'], uid)

    else:

        await query.answer("Wrong answer", show_alert=True)


# NEW MEMBER CAPTCHA

async def new_member(update: Update, context: ContextTypes.DEFAULT_TYPE):

    chat = update.effective_chat

    for user in update.message.new_chat_members:

        a = random.randint(1, 9)
        b = random.randint(1, 9)

        answer = a + b

        buttons = [[
            InlineKeyboardButton(str(answer), callback_data=f"cap_{user.id}_{answer}"),
            InlineKeyboardButton(str(answer+1), callback_data=f"cap_{user.id}_{answer+1}"),
            InlineKeyboardButton(str(answer-1), callback_data=f"cap_{user.id}_{answer-1}")
        ]]

        await context.bot.restrict_chat_member(
            chat.id,
            user.id,
            ChatPermissions(can_send_messages=False)
        )

        msg = await context.bot.send_message(
            chat.id,
            f"{user.first_name} solve {a}+{b}",
            reply_markup=InlineKeyboardMarkup(buttons)
        )

        task = asyncio.create_task(captcha_timeout(chat.id, user.id, context))

        captcha[user.id] = {
            "answer": answer,
            "chat_id": chat.id,
            "task": task,
            "message_id": msg.message_id
        }


async def captcha_timeout(chat_id, user_id, context):

    await asyncio.sleep(60)

    if user_id in captcha:

        await context.bot.ban_chat_member(chat_id, user_id)
        await context.bot.unban_chat_member(chat_id, user_id)

        captcha.pop(user_id)

        cursor.execute(
            "DELETE FROM pending_invites WHERE chat_id=? AND user_id=?",
            (chat_id, user_id)
        )

        db.commit()


# MAIN

def main():

    app = ApplicationBuilder().token(TOKEN).build()

    app.add_handler(CommandHandler("invite", invite))
    app.add_handler(CommandHandler("leaderboard", leaderboard))

    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, new_member))

    app.add_handler(ChatMemberHandler(track_join, ChatMemberHandler.CHAT_MEMBER))

    app.add_handler(CallbackQueryHandler(captcha_button, pattern="cap_"))

    logger.info("Bot started")

    app.run_polling()


if __name__ == "__main__":
    main()