import io
import json
import logging
import math
import os

import matplotlib
from google import genai
from google.genai import types
from PIL import Image
from pydantic import BaseModel, Field
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from quiz_stats import get_user_stats, init_db, record_answer

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

# --- CONFIGURATION ---
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "YOUR_GEMINI_API_KEY")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

client = genai.Client(api_key=GEMINI_API_KEY)

SUBJECT_PROMPTS = {
    "physics": (
        "You are an expert Physics tutor. Always identify known variables, unknown variables, "
        "relevant physical laws/formulas, check units (SI), and explain intuition before calculating. "
        "Guide the user step-by-step rather than just dumping the final number."
    ),
    "maths": (
        "You are an expert Mathematics tutor. Break problems down logically, explain why each "
        "algebraic or calculus step is valid, and offer a quick practice problem at the end."
    ),
    "chemistry": (
        "You are an expert Chemistry tutor. Balance chemical equations carefully, track stoichiometry, "
        "molar masses, and state symbols (s, l, g, aq), and explain reaction mechanisms clearly."
    ),
}

TOPIC_LESSON_PROMPTS = {
    "physics": (
        "Teach a comprehensive, structured lesson on the Physics topic '{topic}'. "
        "Cover:\n"
        "1. <b>Core Concept & Physical Intuition</b>\n"
        "2. <b>Key Definitions, Quantities & SI Units</b>\n"
        "3. <b>Governing Laws & Formulas</b>\n"
        "4. <b>Worked Example</b>\n"
        "5. <b>Common Pitfalls & Exam Tips</b>"
    ),
    "maths": (
        "Teach a comprehensive, structured lesson on the Mathematics topic '{topic}'. "
        "Cover:\n"
        "1. <b>Core Idea & Why It Matters</b>\n"
        "2. <b>Key Definitions, Theorems & Rules</b>\n"
        "3. <b>Step-by-Step Method / Procedure</b>\n"
        "4. <b>Worked Examples</b>\n"
        "5. <b>Common Mistakes & Quick Practice Problem</b>"
    ),
    "chemistry": (
        "Teach a comprehensive, structured lesson on the Chemistry topic '{topic}'. "
        "Cover:\n"
        "1. <b>Core Concept & Molecular/Macroscopic View</b>\n"
        "2. <b>Key Terms, Equations & Stoichiometry/Trends</b>\n"
        "3. <b>How It Works / Reaction Logic</b>\n"
        "4. <b>Worked Example</b>\n"
        "5. <b>Common Pitfalls & Key Takeaways</b>"
    ),
}

BASE_FORMAT_RULES = (
    "\n\nFORMATTING RULES FOR TELEGRAM:\n"
    "- Do NOT use LaTeX delimiters like $$ or \\( \\) because Telegram does not render LaTeX.\n"
    "- Use Unicode math/chemistry symbols instead (e.g., ×, ÷, √, ², ³, Δ, θ, π, →, ⇌, H₂O, CO₂).\n"
    "- Use clean HTML tags ONLY: <b>bold</b>, <i>italic</i>, and <code>code</code> for equations.\n"
    "- Always use your Python code execution tool to verify numerical calculations."
)


class QuizQuestion(BaseModel):
    question: str = Field(description="Concise STEM question using Unicode symbols, no LaTeX.")
    options: list[str] = Field(
        description="Exactly 4 answer choices without 'A.' prefixes.",
        min_length=4,
        max_length=4,
    )
    correct_index: int = Field(description="Index (0-3) of the right option.")
    explanation: str = Field(description="Short step-by-step explanation of the answer.")


# --- UI & SESSION HELPERS ---
def get_subject_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("⚛️ Physics", callback_data="subj_physics"),
                InlineKeyboardButton("📐 Maths", callback_data="subj_maths"),
                InlineKeyboardButton("🧪 Chemistry", callback_data="subj_chemistry"),
            ]
        ]
    )


def get_quiz_keyboard(options: list[str]) -> InlineKeyboardMarkup:
    labels = ["A", "B", "C", "D"]
    rows = [
        [
            InlineKeyboardButton(f"{labels[0]}. {options[0][:28]}", callback_data="quiz_ans_0"),
            InlineKeyboardButton(f"{labels[1]}. {options[1][:28]}", callback_data="quiz_ans_1"),
        ],
        [
            InlineKeyboardButton(f"{labels[2]}. {options[2][:28]}", callback_data="quiz_ans_2"),
            InlineKeyboardButton(f"{labels[3]}. {options[3][:28]}", callback_data="quiz_ans_3"),
        ],
    ]
    return InlineKeyboardMarkup(rows)


def get_or_create_chat(context: ContextTypes.DEFAULT_TYPE, subject: str):
    if "chats" not in context.user_data:
        context.user_data["chats"] = {}

    if subject not in context.user_data["chats"]:
        system_instruction = SUBJECT_PROMPTS[subject] + BASE_FORMAT_RULES
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=[types.Tool(code_execution=types.ToolCodeExecution())],
            temperature=0.4,
        )
        context.user_data["chats"][subject] = client.chats.create(
            model="gemini-2.5-flash",
            config=config,
        )

    return context.user_data["chats"][subject]


async def send_chunked_html(
    update: Update,
    text: str,
    last_markup: InlineKeyboardMarkup | None = None,
) -> None:
    chunks = [text[i : i + 4000] for i in range(0, len(text), 4000)] or [""]
    for idx, chunk in enumerate(chunks):
        markup = last_markup if idx == len(chunks) - 1 else None
        try:
            await update.message.reply_text(chunk, parse_mode="HTML", reply_markup=markup)
        except Exception:
            await update.message.reply_text(chunk, reply_markup=markup)


# --- COMMAND HANDLERS ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["subject"] = "physics"
    context.user_data["awaiting_topic"] = False
    await update.message.reply_text(
        "👋 <b>Welcome to your STEM Tutor Bot!</b>\n\n"
        "• Switch subjects below or send any question / photo.\n"
        "• /topic — Get a detailed lesson on a topic, then quiz yourself.\n"
        "• /quiz [topic] — Practice multiple-choice questions.\n"
        "• /plot [description] — Generate a graph or diagram.\n"
        "• /stats — View your quiz accuracy and streaks.\n"
        "• /clear — Reset chat memory for your current subject.",
        parse_mode="HTML",
        reply_markup=get_subject_keyboard(),
    )


async def subject_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Choose which subject you want to study:",
        reply_markup=get_subject_keyboard(),
    )


async def clear_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    subject = context.user_data.get("subject", "physics")
    context.user_data["awaiting_topic"] = False
    if "chats" in context.user_data and subject in context.user_data["chats"]:
        del context.user_data["chats"][subject]
    await update.message.reply_text(
        f"🧹 Cleared your <b>{subject.capitalize()}</b> conversation history.",
        parse_mode="HTML",
    )


async def topic_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    subject = context.user_data.get("subject", "physics")
    context.user_data["awaiting_topic"] = True
    await update.message.reply_text(
        f"📚 <b>{subject.capitalize()} Deep-Dive Topic</b>\n\n"
        f"Type the <b>{subject}</b> topic you want me to teach you in detail.",
        parse_mode="HTML",
    )


async def send_quiz_question(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    target_message=None,
    topic: str | None = None,
):
    subject = context.user_data.get("subject", "physics")
    msg = target_message or update.message
    await context.bot.send_chat_action(chat_id=msg.chat_id, action="typing")

    topic_clause = f" specifically on the topic '{topic}'" if topic else " on a core topic"
    prompt = (
        f"Create one clear, challenging {subject} multiple-choice question{topic_clause}. "
        "Use Unicode math/chemistry symbols instead of LaTeX. "
        "Provide answer choice text only (do not include 'A.' or '1.' prefixes in option strings)."
    )

    try:
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=QuizQuestion,
                temperature=0.6,
            ),
        )
        quiz_data = json.loads(response.text)
        quiz_data["subject"] = subject
        quiz_data["topic"] = topic
        quiz_data["answered"] = False
        context.user_data["active_quiz"] = quiz_data

        topic_badge = f" • <i>{topic}</i>" if topic else ""
        option_lines = "\n".join(
            f"<b>{chr(65 + idx)}.</b> {opt}" for idx, opt in enumerate(quiz_data["options"])
        )
        text = (
            f"📝 <b>{subject.capitalize()} Quiz</b>{topic_badge}\n\n"
            f"{quiz_data['question']}\n\n"
            f"{option_lines}"
        )
        await msg.reply_text(
            text,
            parse_mode="HTML",
            reply_markup=get_quiz_keyboard(quiz_data["options"]),
        )
    except Exception as e:
        logging.error(f"Quiz generation error: {e}")
        await msg.reply_text("⚠️ Could not generate a quiz question right now. Try /quiz again.")


async def quiz_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    topic = " ".join(context.args).strip() or None
    await send_quiz_question(update, context, topic=topic)


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    rows = get_user_stats(user_id)

    if not rows:
        await update.message.reply_text(
            "📊 No quiz stats recorded yet. Run <code>/quiz</code> or <code>/topic</code> to start!",
            parse_mode="HTML",
        )
        return

    lines = ["📊 <b>Your Quiz Stats</b>\n"]
    total_attempts = 0
    total_correct = 0

    for r in rows:
        total_attempts += r["attempts"]
        total_correct += r["correct"]
        lines.append(
            f"• <b>{r['subject'].capitalize()}:</b> "
            f"{r['correct']}/{r['attempts']} ({r['accuracy']:.1f}%) | "
            f"Streak: {r['streak']} (Best: {r['best_streak']})"
        )

    overall_acc = (total_correct / total_attempts * 100.0) if total_attempts else 0.0
    lines.append(f"\n<b>Overall:</b> {total_correct}/{total_attempts} ({overall_acc:.1f}%)")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


def _run_matplotlib_code(code: str) -> io.BytesIO:
    plt.close("all")
    safe_globals = {
        "__builtins__": {
            "range": range,
            "len": len,
            "min": min,
            "max": max,
            "abs": abs,
            "sum": sum,
            "round": round,
            "enumerate": enumerate,
            "zip": zip,
            "list": list,
            "dict": dict,
            "float": float,
            "int": int,
        },
        "plt": plt,
        "np": np,
        "math": math,
    }
    exec(code, safe_globals, {})
    fig = plt.gcf()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight")
    buf.seek(0)
    plt.close("all")
    return buf


async def plot_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    topic = " ".join(context.args).strip()
    if not topic:
        await update.message.reply_text(
            "📈 Usage: <code>/plot projectile motion y(x) for v0=20 m/s, angle=45 deg</code>",
            parse_mode="HTML",
        )
        return

    subject = context.user_data.get("subject", "physics")
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="upload_photo")

    code_prompt = (
        f"Write Python code using matplotlib and numpy to plot: {topic} (context: {subject}). "
        "Requirements:\n"
        "- Return ONLY raw Python code (no markdown fences, no explanations).\n"
        "- Include clear axis labels with units, a title, gridlines, and a legend if multiple curves exist.\n"
        "- Do NOT call plt.show() or save to disk; just build the figure on plt."
    )

    try:
        res = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=code_prompt,
            config=types.GenerateContentConfig(temperature=0.2),
        )
        raw_code = (res.text or "").strip()
        if raw_code.startswith("```"):
            lines = raw_code.splitlines()[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            raw_code = "\n".join(lines)

        image_buf = _run_matplotlib_code(raw_code)
        await update.message.reply_photo(photo=image_buf, caption=f"📊 {topic[:200]}")
    except Exception as e:
        logging.error(f"Plot generation error: {e}")
        await update.message.reply_text(
            "⚠️ Failed to render that graph. Try rephrasing the parameters with /plot."
        )


# --- CALLBACK & MESSAGE HANDLERS ---
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data.startswith("subj_"):
        subject = data.split("_")[1]
        context.user_data["subject"] = subject
        context.user_data["awaiting_topic"] = False
        await query.edit_message_text(
            text=f"✅ Switched mode to <b>{subject.capitalize()}</b>.\nSend a question, photo, /topic, /quiz, or /plot.",
            parse_mode="HTML",
            reply_markup=get_subject_keyboard(),
        )

    elif data == "quiz_last_topic":
        last = context.user_data.get("last_topic")
        if not last:
            await query.message.reply_text("No recent topic found. Use /topic first or run /quiz <topic>.")
            return
        context.user_data["subject"] = last["subject"]
        await send_quiz_question(update, context, target_message=query.message, topic=last["topic"])

    elif data.startswith("quiz_ans_"):
        chosen_idx = int(data.split("_")[-1])
        quiz = context.user_data.get("active_quiz")
        if not quiz:
            await query.message.reply_text("This quiz expired. Run /quiz for a new one.")
            return
        if quiz.get("answered"):
            await query.message.reply_text(
                "You already answered this question. Tap <b>Next Question</b> or run /quiz.",
                parse_mode="HTML",
            )
            return

        quiz["answered"] = True
        quiz_subject = quiz.get("subject", context.user_data.get("subject", "physics"))
        correct_idx = quiz["correct_index"]
        is_correct = chosen_idx == correct_idx

        stats = record_answer(query.from_user.id, quiz_subject, is_correct)
        chosen_label = chr(65 + chosen_idx)
        correct_label = chr(65 + correct_idx)

        verdict = (
            f"✅ <b>Correct!</b> (Streak: {stats['streak']})"
            if is_correct
            else f"❌ <b>Not quite</b> (you picked {chosen_label}; answer is <b>{correct_label}</b>)."
        )
        score_line = (
            f"📈 <b>{quiz_subject.capitalize()} Score:</b> "
            f"{stats['correct']}/{stats['attempts']} ({stats['accuracy']:.1f}%)"
        )
        next_btn = InlineKeyboardMarkup(
            [[InlineKeyboardButton("➡️ Next Question", callback_data="quiz_next")]]
        )
        await query.message.reply_text(
            f"{verdict}\n{score_line}\n\n{quiz['explanation']}",
            parse_mode="HTML",
            reply_markup=next_btn,
        )

    elif data == "quiz_next":
        prev_topic = (context.user_data.get("active_quiz") or {}).get("topic")
        await send_quiz_question(update, context, target_message=query.message, topic=prev_topic)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    subject = context.user_data.get("subject", "physics")

    if context.user_data.get("awaiting_topic") and update.message.text:
        topic_name = update.message.text.strip()
        context.user_data["awaiting_topic"] = False

        if not topic_name:
            await update.message.reply_text("Please type a valid topic name.")
            return

        context.user_data["last_topic"] = {"subject": subject, "topic": topic_name}
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")

        lesson_prompt = TOPIC_LESSON_PROMPTS[subject].format(topic=topic_name) + BASE_FORMAT_RULES
        try:
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=lesson_prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(code_execution=types.ToolCodeExecution())],
                    temperature=0.4,
                ),
            )
            reply_text = response.text or "Could not generate that topic lesson. Try again."
            quiz_button = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            f"📝 Quiz Me on {topic_name[:22]}",
                            callback_data="quiz_last_topic",
                        )
                    ]
                ]
            )
            await send_chunked_html(update, reply_text, last_markup=quiz_button)
        except Exception as e:
            logging.error(f"Topic lesson error: {e}")
            await update.message.reply_text("⚠️ Something went wrong teaching that topic. Try /topic again.")
        return

    chat = get_or_create_chat(context, subject)
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")

    contents = []
    if update.message.photo:
        photo_file = await update.message.photo[-1].get_file()
        byte_stream = io.BytesIO()
        await photo_file.download_to_memory(byte_stream)
        byte_stream.seek(0)
        contents.append(Image.open(byte_stream))
        caption = update.message.caption or f"Solve and explain this {subject} problem step-by-step."
        contents.append(caption)
    elif update.message.text:
        contents.append(update.message.text)
    else:
        return

    try:
        response = chat.send_message(contents)
        reply_text = response.text or "I solved it, but couldn't format a text response. Try asking again."
        await send_chunked_html(update, reply_text)
    except Exception as e:
        logging.error(f"Error generating response: {e}")
        await update.message.reply_text(
            "⚠️ Something went wrong processing that request. Try /clear or resend your question."
        )


def main():
    init_db()
    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("subject", subject_command))
    app.add_handler(CommandHandler("clear", clear_command))
    app.add_handler(CommandHandler("topic", topic_command))
    app.add_handler(CommandHandler("quiz", quiz_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("plot", plot_command))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(
        MessageHandler((filters.TEXT | filters.PHOTO) & ~filters.COMMAND, handle_message)
    )

    print("STEM Tutor Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
