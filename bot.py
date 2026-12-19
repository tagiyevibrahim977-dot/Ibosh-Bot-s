import os
import random
from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters
)

BOT_NAME = "Ibosh Bots"
TOKEN = os.environ["BOT_TOKEN"]

jokes = [
    "Telefon niyə yatmır? Çünki daim enerjiyə ehtiyacı var! 😂",
    "Proqramçı niyə çay içir? Çünki Java sevir! ☕",
    "Musiqiçi niyə xoşbəxtdir? Çünki həyatı ritmlidir! 🎵"
]

songs = [
    "The Weeknd - Blinding Lights",
    "Imagine Dragons - Believer",
    "Alan Walker - Faded"
]

keyboard = [
    ["😂 Zarafat", "🎵 Musiqi tövsiyəsi"],
    ["🧠 Viktorina", "ℹ️ Haqqında"],
    ["👋 Çıxış"]
]

menu = ReplyKeyboardMarkup(
    keyboard,
    resize_keyboard=True
)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["quiz"] = False
    name = update.effective_user.first_name
    await update.message.reply_text(
        f"🔥 {BOT_NAME}\n\n"
        f"Salam, {name}! 👋\n"
        "Əyləncə dünyasına xoş gəlmisən!\n\n"
        "Aşağıdakı menyudan seçim et.",
        reply_markup=menu
    )

async def message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()

    if text == "😂 Zarafat":
        context.user_data["quiz"] = False
        await update.message.reply_text(random.choice(jokes))

    elif text == "🎵 Musiqi tövsiyəsi":
        context.user_data["quiz"] = False
        await update.message.reply_text(
            "🎧 Sənin üçün musiqi:\n\n" + random.choice(songs)
        )

    elif text == "🧠 Viktorina":
        context.user_data["quiz"] = True
        await update.message.reply_text(
            "🧠 Viktorina başladı!\n\n"
            "Hansı musiqi aləti 6 simə malikdir?"
        )

    elif text == "ℹ️ Haqqında":
        context.user_data["quiz"] = False
        await update.message.reply_text(
            "🔥 Ibosh Bots\n\n"
            "🎵 Music & Entertainment\n"
            "🤖 @iboshsh_bot\n"
            "🚀 Versiya: 1.0"
        )

    elif text == "👋 Çıxış":
        context.user_data["quiz"] = False
        await update.message.reply_text(
            "Görüşənədək! ❤️\n"
            "Yenidən başlamaq üçün /start yaz."
        )

    elif context.user_data.get("quiz"):
        if text.lower() in ["gitara", "gitar"]:
            context.user_data["quiz"] = False
            await update.message.reply_text("Düz tapdın! 🎉")
        else:
            await update.message.reply_text("Bir də cəhd et! 😊")

    else:
        await update.message.reply_text(
            "Zəhmət olmasa, menyudan seçim et.",
            reply_markup=menu
        )

def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, message)
    )
    print("Ibosh Bots aktivdir!")
    app.run_polling()

if __name__ == "__main__":
    main()

