import ast
from urllib.parse import quote
import re
import html
import subprocess
import tempfile
from gtts import gTTS
import edge_tts
import json
import os
import asyncio
import base64
import logging
import httpx

from dotenv import load_dotenv
from telegram import Update
from telegram.error import Conflict
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters
)
from memory import load_memory, save_memory

load_dotenv()

def telegram_html(text):
    pattern = re.compile(r"```(?:[a-zA-Z0-9_+-]+)?[ \t]*\n(.*?)```", re.S)
    output = []
    last = 0

    for match in pattern.finditer(text):
        before = html.escape(text[last:match.start()])
        before = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", before, flags=re.S)
        output.append(before)

        code = html.escape(match.group(1).strip("\n"))
        output.append("<pre><code>" + code + "</code></pre>")
        last = match.end()

    tail = html.escape(text[last:])
    tail = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", tail, flags=re.S)
    output.append(tail)

    return "".join(output)


BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

MODEL = "gemini-3.5-flash-lite"

URL = (
    "https://generativelanguage.googleapis.com/"
    f"v1beta/models/{MODEL}:generateContent"
)

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
logging.getLogger("httpx").setLevel(logging.WARNING)

memory = load_memory()

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.setdefault("history", [])

    await update.message.reply_text(
        "Assalomu alaykum! 🇺🇿\n"
        "Men UZ AI BOTman! 🤖\n\n"
        "Savolingizni yozing, javob beraman!"
    )


async def send_reply(msg, text):
    """Telegramga javob yuborish: 4096 belgi limiti, HTML->oddiy matn fallback, to'liq log."""
    chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [text]
    for chunk in chunks:
        try:
            await msg.reply_text(chunk)
            logging.info("Telegramga matn yuborildi (%d belgi)", len(chunk))
        except Exception:
            logging.exception("Telegramga yuborish xatosi (chat_id=%s)", msg.chat_id)
            raise


async def on_error(update, context: ContextTypes.DEFAULT_TYPE):
    err = context.error
    if isinstance(err, Conflict):
        logging.error("TELEGRAM CONFLICT: boshqa bot nusxasi getUpdates qilyapti: %s", err)
    else:
        logging.error("Handler xatosi", exc_info=err)
    try:
        if isinstance(update, Update) and update.effective_message and not isinstance(err, Conflict):
            await update.effective_message.reply_text("Xatolik yuz berdi, qayta urinib ko'ring.")
    except Exception:
        logging.exception("Xato haqida xabar yuborilmadi")


async def post_init(app):
    await app.bot.delete_webhook(drop_pending_updates=True)
    me = await app.bot.get_me()
    logging.info("Bot ulandi: @%s", me.username)


async def answer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    print("ANSWER FUNKSIYASI ISHLADI", flush=True)
    msg = update.effective_message
    if msg is None or update.effective_user is None:
        return
    text_in = msg.text or msg.caption
    if not (text_in or msg.photo or msg.voice):
        return
    question = text_in or (
        "Ovozli xabarni tingla, mazmunini tushun va foydalanuvchi tilida javob ber."
        if msg.voice else "Rasmni tahlil qiling."
    )

    user_id = str(update.effective_user.id)
    history = memory.setdefault(user_id, [])
    parts = [{"text": question}]
    if msg.photo:
        photo = msg.photo[-1]
        image_file = await context.bot.get_file(photo.file_id)
        image_bytes = await image_file.download_as_bytearray()
        parts.append({
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(image_bytes).decode("utf-8")
            }
        })

    if msg.voice:
        voice_file = await context.bot.get_file(msg.voice.file_id)
        voice_bytes = await voice_file.download_as_bytearray()

        async with httpx.AsyncClient(timeout=120) as client:
            transcription = await client.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                data={"model": "whisper-large-v3-turbo"},
                files={"file": ("voice.ogg", bytes(voice_bytes), "audio/ogg")}
            )

        transcription.raise_for_status()
        question = transcription.json()["text"]
        parts[0]["text"] = question

    messages = [
        {
            "role": "system",
            "content": (
                "Sen UZ AI BOT nomli aqlli yordamchisan. "
                "Foydalanuvchiga xushmuomala va aniq javob ber. "
                "O'zbek, rus va ingliz tillarini tushun. "
                "Foydalanuvchi qaysi tilda yozsa, shu tilda javob ber."
"Python, C++, JavaScript, HTML, CSS va SQL bo‘yicha kod yoz, xatolarni top va tuzat, kodni sodda tushuntir."
            )
        }
    ]

    for item in history[-40:]:
        role = "assistant" if item.get("role") == "model" else item.get("role")
        text = " ".join(
            part.get("text", "")
            for part in item.get("parts", [])
            if isinstance(part, dict)
        )
        if text and role in ("user", "assistant"):
            messages.append({"role": role, "content": text})

    if msg.photo:
            image_b64 = base64.b64encode(image_bytes).decode("utf-8")
            messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": question},
                    {"type": "image_url", "image_url": {
                        "url": f"data:image/jpeg;base64,{image_b64}"
                    }}
                ]
            })
    else:
        messages.append({"role": "user", "content": question})

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }

    payload = {
        "model": "qwen/qwen3.8-27b",
        "messages": messages,
        "max_tokens": 700
    }

    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers=headers,
            json=payload
        )
        print("GROQ HTTP:", response.status_code, flush=True)
        if response.is_error:
            logging.error("Groq API xatosi: %s", response.text)
            response.raise_for_status()

        data = response.json()
        reply = data["choices"][0]["message"].get("content") or ""
        reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S).strip()
        if not reply:
            logging.error("Groq bo'sh javob qaytardi: %s", json.dumps(data)[:1000])
            reply = "Kechirasiz, hozir javob tayyorlay olmadim. Qayta urinib ko'ring."
        print("GROQ JAVOBI OLINDI:", repr(reply[:200]), flush=True)
    code_match = re.search(r"```(?:python|py)?\s*(.*?)```", reply, re.S | re.I)
    if code_match:
        try:
            ast.parse(code_match.group(1))
            reply += "\n\n✅ Python kodi tekshirildi: sintaksis xatosi yo'q."
        except SyntaxError as err:
            reply += f"\n\n⚠️ Sintaksis xatosi: {err.msg}, qator: {err.lineno}."


        history.append(
            {"role": "user", "parts": [{"text": question}]}
        )
        history.append(
            {"role": "model", "parts": [{"text": reply}]}
            )
    
        memory[user_id] = history[-100:]
        save_memory(memory)
        await send_reply(msg, reply)
        audio_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix='.mp3', delete=False) as tmp:
                audio_path = tmp.name
            await edge_tts.Communicate(text=reply, voice="uz-UZ-SardorNeural").save(audio_path)
            with open(audio_path, 'rb') as audio_file:
                await msg.reply_voice(voice=audio_file)
        except Exception:
            logging.exception('Ovozli javob yuborilmadi')
        finally:
            if audio_path and os.path.exists(audio_path):
                os.remove(audio_path)



async def search_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = " ".join(context.args)
    if not query:
        await update.message.reply_text("Qidirish uchun: /search Toshkent")
        return

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(
                "https://uz.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srlimit": 5,
                        "srsearch": query,
                    "format": "json"
                },
                headers={"User-Agent": "UZ-AI-BOT/1.0 (Telegram bot)"}
            )
            r.raise_for_status()
            data = r.json()
        if "query" not in data:
            raise ValueError(data.get("error", {}).get("info", "Wikipedia javobi noto'g'ri"))
        results = data["query"]["search"]
        words = query.lower().split()
        results.sort(key=lambda item: (
            item.get("title", "").lower() != query.lower(),
            not item.get("title", "").lower().startswith(query.lower()),
            -sum(w in item.get("title", "").lower() for w in words)
        ))

        if not results:
            await update.message.reply_text("Ma'lumot topilmadi.")
            return

        answer = "Wikipedia natijalari:\n\n"
        for i, item in enumerate(results[:3], 1):
            snippet = item.get("snippet", "")
            snippet = re.sub(r"<.*?>", "", snippet)
            snippet = html.unescape(snippet)
        url = "https://uz.wikipedia.org/wiki/" + quote(item.get("title", "").replace(" ", "_"))
        answer += f"{i}. {item.get('title', '')}\n{snippet}\nMaqola: {url}\n\n"

        await update.message.reply_text(answer[:4000])

    except Exception:
        logging.exception("Qidiruv xatosi")
        await update.message.reply_text("Qidiruvda xatolik yuz berdi.")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "UZ AI BOT buyruqlari:\n"
        "/start — botni boshlash\n"
        "/help — yordam\n"
        "/clear — suhbat xotirasini tozalash"
    )

async def clear_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = str(update.effective_user.id)
    memory.pop(user_id, None)
    save_memory(memory)
    context.user_data["history"] = []
    await update.message.reply_text("Suhbat xotirasi tozalandi! 🧹")


def main():
    if not BOT_TOKEN or not GROQ_API_KEY:
        raise ValueError("API kalitlari .env faylida topilmadi!")

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_error_handler(on_error)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("clear", clear_command))
    app.add_handler(CommandHandler("search", search_command))
    app.add_handler(
        MessageHandler((filters.TEXT | filters.PHOTO | filters.VOICE) & ~filters.COMMAND, answer)
    )

    print("UZ AI BOT ishga tushdi!")

    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

