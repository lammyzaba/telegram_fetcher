import os
import re
import glob
import shutil
import subprocess
import requests
import mimetypes
import asyncio
from urllib.parse import urlparse, parse_qs, unquote
from bs4 import BeautifulSoup

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    ChatAction,
)
from telegram.ext import (
    ApplicationBuilder,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)

# === CONFIGURATION ===
BOT_TOKEN = "YOUR_TELEGRAM_BOT_TOKEN"
INSTALOADER_CMD = "instaloader"
SESSION_DIR = "sessions"
DOWNLOAD_DIR = "downloaded_media"
PROGRESS_FILE = "progress.txt"
FAILED_FILE = "failed.txt"
HTML_FILE = "part5.html"

ACCOUNTS = [
    {"username": "your_ig_account_1", "password": "your_ig_pass_1"},
    {"username": "your_ig_account_2", "password": "your_ig_pass_2"},
]

# ========== HTML ENTRY PROCESSING ==========

def extract_entries(html_file):
    with open(html_file, "r", encoding="utf-8") as f:
        soup = BeautifulSoup(f, "html.parser")
    entries = []
    for entry in soup.select('.entry'):
        number_div = entry.select_one('.number')
        link_a = entry.select_one('.link a[href]')
        user_info_div = entry.select_one('.user-info')
        if number_div and link_a:
            number = number_div.text.strip().lstrip('#')
            url = link_a['href']
            user_info = user_info_div.text.strip() if user_info_div else ""
            entries.append((number, url, user_info))
    return entries

def read_progress(progress_file):
    if not os.path.exists(progress_file):
        with open(progress_file, "w") as f: pass
        return []
    with open(progress_file, "r") as f:
        return [line.strip() for line in f if line.strip().isdigit()]

def append_progress(progress_file, number):
    with open(progress_file, "a") as f:
        f.write(f"{number}\n")

def log_failed(failed_file, number, url):
    with open(failed_file, "a") as ff:
        ff.write(f"#{number} {url}\n")

def clear_folder(folder):
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder, exist_ok=True)

def get_media_files(folder):
    files = []
    for ext in ("*.mp4", "*.jpg", "*.jpeg", "*.png", "*.webp"):
        files.extend(sorted(glob.glob(os.path.join(folder, ext))))
    return files

# ========== INSTALOADER SESSION MANAGEMENT ==========

def ensure_session_dir():
    os.makedirs(SESSION_DIR, exist_ok=True)

def get_session_file(username):
    ensure_session_dir()
    return os.path.join(SESSION_DIR, f"{username}.session")

def download_with_session(url, download_dir, session_file):
    cmd = [
        INSTALOADER_CMD,
        '--dirname-pattern', download_dir,
        f'--sessionfile={session_file}',
        '--no-video-thumbnails',
        '--no-metadata-json',
        '--no-captions',
        '--no-compress-json',
        '--no-profile-pic',
        url
    ]
    result = subprocess.run(cmd)
    return result.returncode == 0

def create_new_session(account, session_file):
    print(f"[INFO] Creating session for {account['username']}")
    cmd = [
        INSTALOADER_CMD,
        '--login', account['username'],
        '--sessionfile', session_file,
        '--password', account['password'],
        '--no-video-thumbnails',
        '--no-metadata-json',
        '--no-captions',
        '--no-compress-json',
        '--no-profile-pic',
        "--",
    ]
    result = subprocess.run(cmd)
    return result.returncode == 0

def download_with_hardcore_login(url, download_dir, account):
    print(f"[INFO] Using hardcore login for {account['username']}")
    cmd = [
        INSTALOADER_CMD,
        '--login', account['username'],
        '--password', account['password'],
        '--dirname-pattern', download_dir,
        '--no-video-thumbnails',
        '--no-metadata-json',
        '--no-captions',
        '--no-compress-json',
        '--no-profile-pic',
        url
    ]
    result = subprocess.run(cmd)
    return result.returncode == 0

def download_with_multi_session(url, download_dir):
    ensure_session_dir()
    # Try sessions in order
    for account in ACCOUNTS:
        session_file = get_session_file(account['username'])
        if os.path.exists(session_file):
            if download_with_session(url, download_dir, session_file):
                return True
            else:
                # Session expired, delete and recreate
                print(f"[INFO] Session expired for {account['username']}, recreating...")
                os.remove(session_file)
                if create_new_session(account, session_file):
                    if download_with_session(url, download_dir, session_file):
                        return True
    # If all session logins failed, recreate all
    for account in ACCOUNTS:
        session_file = get_session_file(account['username'])
        if os.path.exists(session_file):
            os.remove(session_file)
        if create_new_session(account, session_file):
            if download_with_session(url, download_dir, session_file):
                return True
    # Fallback to hardcore login with first account
    return download_with_hardcore_login(url, download_dir, ACCOUNTS[0])

# ========== LINK FETCH LOGIC ==========

def extract_url(text):
    match = re.search(r'(https?://[^\s]+)', text)
    return match.group(1) if match else None

def sanitize_filename(name):
    name = unquote(name)
    name = name.replace(" ", "_")
    name = re.sub(r'[^A-Za-z0-9.\-_]', '_', name)
    return name[:150]

def get_filename_from_url(url):
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    filename = query.get('filename', ['media'])[0]
    filename = filename.split('?')[0].split('#')[0]
    filename = sanitize_filename(filename)
    if not any(filename.lower().endswith(ext) for ext in ['.mp4', '.jpg', '.jpeg', '.png', '.webp']):
        ext = mimetypes.guess_extension(
            requests.head(url, allow_redirects=True).headers.get("Content-Type", "")
        ) or ".bin"
        filename += ext
    return filename

def convert_mobile_to_pc(url):
    if "media.sf-converter.com" in url or "media.igram.world" in url:
        url = url.replace("?sig=", "?__sig=").replace("&sig=", "&__sig=")
        url = url.replace("&expires=", "&__expires=")
    return url

def fetch_and_store_media_from_link(text, target_folder=DOWNLOAD_DIR):
    os.makedirs(target_folder, exist_ok=True)
    url = extract_url(text)
    if not url:
        return False, "❌ No valid URL found in your message."
    url = convert_mobile_to_pc(url)
    try:
        filename = get_filename_from_url(url)
        file_path = os.path.join(target_folder, filename)
        response = requests.get(url, stream=True, timeout=30)
        response.raise_for_status()
        with open(file_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
        return True, file_path
    except Exception as e:
        return False, f"❌ Failed to download media:\n{e}"

# ========== TELEGRAM BOT LOGIC ==========

state = {
    "status": "running",
    "current_entry": None,
    "after_fail_message": False,
    "received_link": False,
    "received_text": False,
    "received_media": False,
    "waiting_for_command": False,
    "last_fail_message_id": None,
    "manual_progress": [],
}

ENTRIES = extract_entries(HTML_FILE)
PROGRESS_NUMBERS = read_progress(PROGRESS_FILE)
PROCESSED_SET = set(PROGRESS_NUMBERS)
ENTRY_QUEUE = [e for e in ENTRIES if e[0] not in PROCESSED_SET]
ENTRY_IDX = 0

def get_next_entry():
    global ENTRY_IDX
    if ENTRY_IDX < len(ENTRY_QUEUE):
        entry = ENTRY_QUEUE[ENTRY_IDX]
        ENTRY_IDX += 1
        return entry
    else:
        return None

async def send_fail_message_with_buttons(context, chat_id, entry_number, url, user_info):
    msg = (
        f"❗️ Look, this is private\n"
        f"#{entry_number} {url} {user_info}\n"
        f"Send media links or /enter to skip."
    )
    keyboard = [
        [
            InlineKeyboardButton("Done", callback_data="done"),
            InlineKeyboardButton("Enter", callback_data="enter"),
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    message = await context.bot.send_message(
        chat_id=chat_id,
        text=msg,
        reply_markup=reply_markup
    )
    state["last_fail_message_id"] = message.message_id
    return message

async def send_media_in_chunks(context, chat_id, folder=DOWNLOAD_DIR):
    files = get_media_files(folder)
    if not files:
        return False
    CHUNK_SIZE = 10
    for i in range(0, len(files), CHUNK_SIZE):
        chunk = files[i:i+CHUNK_SIZE]
        media_group = []
        for file in chunk:
            if file.lower().endswith((".mp4", ".mov", ".webm")):
                media_group.append(InputMediaVideo(open(file, "rb")))
            elif file.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                media_group.append(InputMediaPhoto(open(file, "rb")))
            else:
                continue
        if media_group:
            await context.bot.send_chat_action(chat_id, ChatAction.UPLOAD_PHOTO)
            await context.bot.send_media_group(chat_id=chat_id, media=media_group)
        for m in media_group:
            m.media.close()
    for f in files:
        try:
            os.remove(f)
        except Exception:
            pass
    return True

async def process_entry(context, chat_id):
    state["after_fail_message"] = False
    state["received_link"] = False
    state["received_text"] = False
    state["received_media"] = False
    state["waiting_for_command"] = False
    clear_folder(DOWNLOAD_DIR)
    entry = get_next_entry()
    if not entry:
        await context.bot.send_message(chat_id, "✅ All entries processed.")
        return
    number, url, user_info = entry
    state["current_entry"] = entry
    # Try instaloader multi-session
    success = download_with_multi_session(url, DOWNLOAD_DIR)
    media_files = get_media_files(DOWNLOAD_DIR)
    if success and media_files:
        await send_media_in_chunks(context, chat_id)
        clear_folder(DOWNLOAD_DIR)
        append_progress(PROGRESS_FILE, number)
        await context.bot.send_message(chat_id, "✅ Media received. Send /start or y to continue.")
        await process_entry(context, chat_id)
        return
    else:
        clear_folder(DOWNLOAD_DIR)
        state["after_fail_message"] = True
        state["waiting_for_command"] = True
        await send_fail_message_with_buttons(context, chat_id, number, url, user_info)

# ========== HANDLERS ==========

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if state["status"] == "paused":
        return
    if state["status"] == "stopped":
        await context.bot.send_message(update.effective_chat.id, "⏹️ Stopped")
        return
    chat_id = update.effective_chat.id
    text = update.message.text or ""
    text_lower = text.lower().strip()
    # Global commands:
    if text_lower == "/pause":
        state["status"] = "paused"
        await context.bot.send_message(chat_id, "⏸️ Paused")
        return
    elif text_lower == "/start":
        state["status"] = "running"
        await context.bot.send_message(chat_id, "▶️ Resumed")
        return
    elif text_lower == "/stop":
        state["status"] = "stopped"
        await context.bot.send_message(chat_id, "⏹️ Stopped")
        return

    # Only handle manual mode if waiting for command after fail
    if state["waiting_for_command"]:
        number, url, user_info = state["current_entry"]
        if extract_url(text):
            # Link received, try to fetch and store (but stay in waiting mode)
            loading_msg = await context.bot.send_message(chat_id, "⏳ Fetching media, please wait...")
            result, msg = fetch_and_store_media_from_link(text)
            try:
                await context.bot.delete_message(chat_id, loading_msg.message_id)
            except:
                pass
            if result:
                await context.bot.send_message(chat_id, f"Media saved: {msg}")
                state["received_link"] = True
            else:
                err_msg = await context.bot.send_message(chat_id, msg)
                await asyncio.sleep(5)
                try:
                    await context.bot.delete_message(chat_id, err_msg.message_id)
                except:
                    pass
            return
        elif text.strip():
            # Any other text/media
            state["received_text"] = True
            return

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if state["status"] == "paused":
        await update.callback_query.answer()
        return
    if state["status"] == "stopped":
        await update.callback_query.answer()
        await context.bot.send_message(update.effective_chat.id, "⏹️ Stopped")
        return
    query = update.callback_query
    await query.answer()
    data = query.data
    chat_id = query.message.chat.id
    number, url, user_info = state["current_entry"]
    # Remove buttons after press
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except:
        pass
    # Only accept if in waiting mode
    if not state["waiting_for_command"]:
        return
    if data == "done":
        # If received link, send media and success move
        media_files = get_media_files(DOWNLOAD_DIR)
        if state["received_link"] and media_files:
            await send_media_in_chunks(context, chat_id)
            clear_folder(DOWNLOAD_DIR)
            append_progress(PROGRESS_FILE, number)
            await context.bot.send_message(chat_id, "✅ Media received. Send /start or y to continue.")
            state["waiting_for_command"] = False
            await process_entry(context, chat_id)
        else:
            append_progress(PROGRESS_FILE, number)
            await context.bot.send_message(chat_id, "✅ Media received. Send /start or y to continue.")
            state["waiting_for_command"] = False
            await process_entry(context, chat_id)
    elif data == "enter":
        # Only works if nothing received after fail message
        if not (state["received_link"] or state["received_text"] or state["received_media"]):
            log_failed(FAILED_FILE, number, url)
            append_progress(PROGRESS_FILE, number)
            await context.bot.send_message(chat_id, "⛔ Skipped and logged.")
            await context.bot.send_message(chat_id, "❌ Media not received. Send /start or y to continue.")
            state["waiting_for_command"] = False
            await process_entry(context, chat_id)
        else:
            return

# ========== MAIN BOT ==========

async def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(button_callback))
    # Start with first entry
    await app.initialize()
    await app.start()
    await process_entry(app, chat_id=YOUR_TELEGRAM_USER_ID)  # Replace with your admin/user chat_id
    await app.updater.start_polling()
    await app.idle()

if __name__ == "__main__":
    asyncio.run(main())