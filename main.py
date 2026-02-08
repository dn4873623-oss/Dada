import logging
import asyncio
import time
import math
import string
import random
from aiohttp import ClientSession, ClientTimeout
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters, ContextTypes

# --- CONFIGURATION ---
BOT_TOKEN = "8516508205:AAFTFsbJczCYqJwJcA7cNhPPGBqiBSd8UMQ"  # Use Railway Env Variable
ADMIN_ID = 6582969543
API_BASE = "https://api.cavira.vip"

# Allowed Users
ALLOWED_USERS = {ADMIN_ID}

# Logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# --- GLOBAL DATA ---
accounts_queue = asyncio.Queue()
active_sessions = {}  # email: {password, token, start_time}
monitored_numbers = {}  # phone: {email, notified_24, notified_48, linked_at}

# --- HELPER FUNCTIONS ---

def generate_uuid(length=17):
    chars = string.ascii_lowercase + string.digits
    return ''.join(random.choice(chars) for _ in range(length))

def is_allowed(user_id):
    return user_id in ALLOWED_USERS

def format_duration(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m {s}s"

def get_headers(token=""):
    return {
        "Host": "api.cavira.vip",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Mobile Safari/537.36",
        "Origin": "https://cavira.vip",
        "Referer": "https://cavira.vip/",
        "h5-platform": "cavira.vip",
        "x-token": token if token else ""
    }

# --- BOT HANDLERS ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        await update.message.reply_text("⛔ **Access Denied.** Contact Admin.", parse_mode="Markdown")
        return

    keyboard = [
        [KeyboardButton("📂 Upload Account File"), KeyboardButton("📊 Status")],
        [KeyboardButton("🆔 Add User Access")]
    ]
    reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

    welcome_msg = (
        "👋 **Welcome, Admin!**\n\n"
        "🤖 **System Status:** `Online`\n"
        "🔄 **Cycle Mode:** `Auto-Login (Every 5 mins)`\n"
        "⏱️ **Monitoring Limit:** `50 Hours` per account\n\n"
        "📂 *Upload account file or check Status.*"
    )
    await update.message.reply_text(welcome_msg, reply_markup=reply_markup, parse_mode="Markdown")

    if not context.bot_data.get('monitor_started'):
        context.bot_data['monitor_started'] = True
        asyncio.create_task(monitor_accounts_loop(context.bot))

# --- STATUS HANDLER ---

async def show_status_page(update: Update, page=0):
    items_per_page = 10
    all_items = list(monitored_numbers.items())
    total_items = len(all_items)
    total_pages = max(1, math.ceil(total_items / items_per_page))

    if total_items == 0:
        text = "📭 **No numbers are currently being monitored.**"
        if update.callback_query:
            await update.callback_query.message.edit_text(text, parse_mode="Markdown")
        else:
            await update.message.reply_text(text, parse_mode="Markdown")
        return

    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    page_items = all_items[start_idx:end_idx]

    status_text = f"📊 **Live Monitoring Status (Page {page + 1}/{total_pages})**\n\n"
    current_time = time.time()
    for i, (phone, info) in enumerate(page_items, start=start_idx + 1):
        duration_str = format_duration(current_time - info.get('linked_at', current_time))
        email = info.get('email', 'Unknown')
        status_text += f"`{i}.)` {email} | `{phone}` | `{duration_str}`\n"

    buttons = []
    row = []
    if page > 0:
        row.append(InlineKeyboardButton("⬅️ Previous", callback_data=f"sts_prev_{page}"))
    row.append(InlineKeyboardButton("❌ Cancel", callback_data="sts_cancel"))
    if end_idx < total_items:
        row.append(InlineKeyboardButton("Next ➡️", callback_data=f"sts_next_{page}"))
    buttons.append(row)
    reply_markup = InlineKeyboardMarkup(buttons)

    if update.callback_query:
        await update.callback_query.message.edit_text(status_text, reply_markup=reply_markup, parse_mode="Markdown")
    else:
        await update.message.reply_text(status_text, reply_markup=reply_markup, parse_mode="Markdown")

async def status_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    if data == "sts_cancel":
        await query.message.delete()
        return
    if data.startswith("sts_next_"):
        current_page = int(data.split("_")[2])
        await show_status_page(update, page=current_page + 1)
    elif data.startswith("sts_prev_"):
        current_page = int(data.split("_")[2])
        await show_status_page(update, page=current_page - 1)

# --- MESSAGE & FILE HANDLERS ---

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = update.message.text
    if not is_allowed(user_id): return

    if text == "📊 Status":
        await show_status_page(update, page=0)
        return

    if text.startswith("/add "):
        try:
            new_id = int(text.split()[1])
            ALLOWED_USERS.add(new_id)
            await update.message.reply_text(f"✅ **User Added:** `{new_id}`", parse_mode="Markdown")
        except:
            await update.message.reply_text("❌ **Error:** Use format `/add 123456`", parse_mode="Markdown")
        return

    if text == "📂 Upload Account File":
        await update.message.reply_text(
            "📂 **Upload Accounts**\n\n"
            "Please send the `.txt` file containing accounts.\n"
            "Format:\n`Email`\n`Password`\n`Email`\n`Password`",
            parse_mode="Markdown"
        )
        return

    if context.user_data.get('waiting_for_phone'):
        await process_phone_submission(update, context, text.strip())
        return

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id): return

    file = await update.message.document.get_file()
    content = await file.download_as_bytearray()
    lines = content.decode('utf-8').splitlines()

    count = 0
    temp_email = None
    for line in lines:
        line = line.strip()
        if not line: continue
        if temp_email is None:
            temp_email = line
        else:
            await accounts_queue.put({'email': temp_email, 'password': line})
            temp_email = None
            count += 1

    await update.message.reply_text(
        f"✅ **File Loaded Successfully!**\n\n"
        f"📊 **Total Accounts:** `{count}`\n"
        f"🚀 *Starting the process now...*",
        parse_mode="Markdown"
    )
    asyncio.create_task(process_next_account(update, context))

# --- ASYNC PROCESS LOGIC ---

async def api_post(session, url, json=None, token=""):
    try:
        timeout = ClientTimeout(total=15)
        async with session.post(url, json=json, headers=get_headers(token), timeout=timeout) as resp:
            return await resp.json()
    except Exception as e:
        logger.error(f"API POST Error: {e}")
        return {}

async def api_get(session, url, token=""):
    try:
        timeout = ClientTimeout(total=15)
        async with session.get(url, headers=get_headers(token), timeout=timeout) as resp:
            return await resp.json()
    except Exception as e:
        logger.error(f"API GET Error: {e}")
        return {}

async def process_next_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if accounts_queue.empty():
        await update.message.reply_text("🏁 **All Tasks Completed!** No more accounts in queue.", parse_mode="Markdown")
        return

    account = await accounts_queue.get()
    email, password = account['email'], account['password']
    msg = await update.message.reply_text(f"🔄 **Logging in...**\n📧 `{email}`", parse_mode="Markdown")

    async with ClientSession() as session:
        data = await api_post(session, f"{API_BASE}/h5/taskBase/login", {"email": email, "password": password})
        if data.get("code") == 0:
            token = data["data"]["token"]
            active_sessions[email] = {'password': password, 'token': token, 'start_time': time.time()}
            context.user_data['current_email'] = email
            context.user_data['waiting_for_phone'] = True
            await msg.edit_text(f"✅ **Login Successful!**\n\n👤 **Account:** `{email}`\n📱 *Please enter the phone number to link:*", parse_mode="Markdown")
        else:
            await msg.edit_text(f"❌ **Login Failed!**\nReason: `{data.get('msg')}`\n⏭️ *Skipping...*", parse_mode="Markdown")
            await process_next_account(update, context)

async def process_phone_submission(update: Update, context: ContextTypes.DEFAULT_TYPE, phone):
    email = context.user_data.get('current_email')
    if not email or email not in active_sessions: return
    token = active_sessions[email]['token']
    uuid = generate_uuid()
    msg = await update.message.reply_text("🔄 **Requesting Verification Code...**", parse_mode="Markdown")

    async with ClientSession() as session:
        data = await api_post(session, f"{API_BASE}/h5/taskUser/phoneCode", {"uuid": uuid, "phone": phone, "type": 2}, token)
        if data.get("code") == 0:
            code = data["data"]["phone_code"]
            await msg.edit_text(f"📟 **VERIFICATION CODE RECEIVED**\n🔢 **Code:** `{code}`\n📞 **Phone:** `{phone}`\n⏳ *Waiting for scan...*", parse_mode="Markdown")
            asyncio.create_task(check_link_success(update, context, token, uuid, email))
            context.user_data['waiting_for_phone'] = False
        else:
            await msg.edit_text(f"❌ **Failed:** `{data.get('msg')}`\n*Enter a valid number:*", parse_mode="Markdown")

async def check_link_success(update, context, token, uuid, email):
    async with ClientSession() as session:
        for _ in range(60):
            await asyncio.sleep(5)
            data = await api_post(session, f"{API_BASE}/h5/taskUser/scanCodeResult", {"uuid": uuid}, token)
            if data.get("code") == 0 and data.get("data"):
                number = str(data['data'])
                monitored_numbers[number] = {'email': email, 'notified_24': False, 'notified_48': False, 'linked_at': time.time()}
                await context.bot.send_message(update.effective_chat.id, f"🎉 **LINKING SUCCESSFUL!**\n✅ **Number:** `{number}`\n📧 **Account:** `{email}`\n🔄 *Next account...*", parse_mode="Markdown")
                await process_next_account(update, context)
                return
    await context.bot.send_message(update.effective_chat.id, "⚠️ **Timeout!** Moving to next account...", parse_mode="Markdown")
    await process_next_account(update, context)

# --- MONITORING LOOP ---

async def monitor_accounts_loop(bot):
    while True:
        await asyncio.sleep(300)
        if not active_sessions:
            continue
        current_time = time.time()
        TIME_LIMIT = 50 * 3600

        async with ClientSession() as session:
            for email in list(active_sessions.keys()):
                session_data = active_sessions.get(email)
                if not session_data: continue
                if current_time - session_data['start_time'] > TIME_LIMIT:
                    await bot.send_message(ADMIN_ID, f"🛑 **50H Limit:** `{email}` monitoring ended.", parse_mode="Markdown")
                    del active_sessions[email]
                    to_remove = [p for p, info in monitored_numbers.items() if info['email'] == email]
                    for n in to_remove: del monitored_numbers[n]
                    continue

                data = await api_post(session, f"{API_BASE}/h5/taskBase/login", {"email": email, "password": session_data['password']})
                if data.get("code") != 0:
                    del active_sessions[email]
                    continue
                new_token = data["data"]["token"]
                active_sessions[email]['token'] = new_token

                list_data = await api_get(session, f"{API_BASE}/h5/taskUser/bindWsList", new_token)
                if list_data.get("code") != 0: continue
                online_list = list_data.get("data", [])
                active_phones_now = [str(item['phone']) for item in online_list]

                for mon_phone, info in list(monitored_numbers.items()):
                    if info['email'] == email and mon_phone not in active_phones_now:
                        await bot.send_message(ADMIN_ID, f"🚨 **REMOVED!**\n📞 `{mon_phone}`\n📧 `{email}`", parse_mode="Markdown")
                        del monitored_numbers[mon_phone]

                for item in online_list:
                    phone = str(item['phone'])
                    on_time = item.get('online_time', 0)
                    if phone in monitored_numbers:
                        if on_time >= 86400 and not monitored_numbers[phone]['notified_24']:
                            await bot.send_message(ADMIN_ID, f"✅ **24 HOURS**\n📞 `{phone}`\n📧 `{email}`", parse_mode="Markdown")
                            monitored_numbers[phone]['notified_24'] = True
                        if on_time >= 172800 and not monitored_numbers[phone]['notified_48']:
                            await bot.send_message(ADMIN_ID, f"🔥 **48 HOURS**\n📞 `{phone}`\n📧 `{email}`", parse_mode="Markdown")
                            monitored_numbers[phone]['notified_48'] = True

# --- MAIN ---

def main():
    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(MessageHandler(filters.Document.MimeType("text/plain"), handle_document))
    application.add_handler(CallbackQueryHandler(status_callback_handler))
    application.add_handler(MessageHandler(filters.TEXT, handle_message))
    print("Bot Started...")
    application.run_polling()

if __name__ == "__main__":
    main()import logging
import asyncio
import time
import math
import string
import random
from aiohttp import ClientSession, ClientTimeout
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters, ContextTypes

# --- CONFIGURATION ---
BOT_TOKEN = "YOUR_BOT_TOKEN"  # Use Railway Env Variable
ADMIN_ID = 8018233985
API_BASE = "https://api.cavira.vip"

# Allowed Users
ALLOWED_USERS = {ADMIN_ID}

# Logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# --- GLOBAL DATA ---
accounts_queue = asyncio.Queue()
active_sessions = {}  # email: {password, token, start_time}
monitored_numbers = {}  # phone: {email, notified_24, notified_48, linked_at}

# --- HELPER FUNCTIONS ---

def generate_uuid(length=17):
    chars = string.ascii_lowercase + string.digits
    return ''.join(random.choice(chars) for _ in range(length))

def is_allowed(user_id):
    return user_id in ALLOWED_USERS

def format_duration(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m {s}s"

def get_headers(token=""):
    return {
        "Host": "api.cavira.vip",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Mobile Safari/537.36",
        "Origin": "https://cavira.vip",
        "Referer": "https://cavira.vip/",
        "h5-platform": "cavira.vip",
        "x-token": token if token else ""
    }

# --- BOT HANDLERS ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        await update.message.reply_text("⛔ **Access Denied.** Contact Admin.", parse_mode="Markdown")
        return

    keyboard = [
        [KeyboardButton("📂 Upload Account File"), KeyboardButton("📊 Status")],
        [KeyboardButton("🆔 Add User Access")]
    ]
    reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

    welcome_msg = (
        "👋 **Welcome, Admin!**\n\n"
        "🤖 **System Status:** `Online`\n"
        "🔄 **Cycle Mode:** `Auto-Login (Every 5 mins)`\n"
        "⏱️ **Monitoring Limit:** `50 Hours` per account\n\n"
        "📂 *Upload account file or check Status.*"
    )
    await update.message.reply_text(welcome_msg, reply_markup=reply_markup, parse_mode="Markdown")

    if not context.bot_data.get('monitor_started'):
        context.bot_data['monitor_started'] = True
        asyncio.create_task(monitor_accounts_loop(context.bot))

# --- STATUS HANDLER ---

async def show_status_page(update: Update, page=0):
    items_per_page = 10
    all_items = list(monitored_numbers.items())
    total_items = len(all_items)
    total_pages = max(1, math.ceil(total_items / items_per_page))

    if total_items == 0:
        text = "📭 **No numbers are currently being monitored.**"
        if update.callback_query:
            await update.callback_query.message.edit_text(text, parse_mode="Markdown")
        else:
            await update.message.reply_text(text, parse_mode="Markdown")
        return

    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    page_items = all_items[start_idx:end_idx]

    status_text = f"📊 **Live Monitoring Status (Page {page + 1}/{total_pages})**\n\n"
    current_time = time.time()
    for i, (phone, info) in enumerate(page_items, start=start_idx + 1):
        duration_str = format_duration(current_time - info.get('linked_at', current_time))
        email = info.get('email', 'Unknown')
        status_text += f"`{i}.)` {email} | `{phone}` | `{duration_str}`\n"

    buttons = []
    row = []
    if page > 0:
        row.append(InlineKeyboardButton("⬅️ Previous", callback_data=f"sts_prev_{page}"))
    row.append(InlineKeyboardButton("❌ Cancel", callback_data="sts_cancel"))
    if end_idx < total_items:
        row.append(InlineKeyboardButton("Next ➡️", callback_data=f"sts_next_{page}"))
    buttons.append(row)
    reply_markup = InlineKeyboardMarkup(buttons)

    if update.callback_query:
        await update.callback_query.message.edit_text(status_text, reply_markup=reply_markup, parse_mode="Markdown")
    else:
        await update.message.reply_text(status_text, reply_markup=reply_markup, parse_mode="Markdown")

async def status_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    if data == "sts_cancel":
        await query.message.delete()
        return
    if data.startswith("sts_next_"):
        current_page = int(data.split("_")[2])
        await show_status_page(update, page=current_page + 1)
    elif data.startswith("sts_prev_"):
        current_page = int(data.split("_")[2])
        await show_status_page(update, page=current_page - 1)

# --- MESSAGE & FILE HANDLERS ---

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = update.message.text
    if not is_allowed(user_id): return

    if text == "📊 Status":
        await show_status_page(update, page=0)
        return

    if text.startswith("/add "):
        try:
            new_id = int(text.split()[1])
            ALLOWED_USERS.add(new_id)
            await update.message.reply_text(f"✅ **User Added:** `{new_id}`", parse_mode="Markdown")
        except:
            await update.message.reply_text("❌ **Error:** Use format `/add 123456`", parse_mode="Markdown")
        return

    if text == "📂 Upload Account File":
        await update.message.reply_text(
            "📂 **Upload Accounts**\n\n"
            "Please send the `.txt` file containing accounts.\n"
            "Format:\n`Email`\n`Password`\n`Email`\n`Password`",
            parse_mode="Markdown"
        )
        return

    if context.user_data.get('waiting_for_phone'):
        await process_phone_submission(update, context, text.strip())
        return

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id): return

    file = await update.message.document.get_file()
    content = await file.download_as_bytearray()
    lines = content.decode('utf-8').splitlines()

    count = 0
    temp_email = None
    for line in lines:
        line = line.strip()
        if not line: continue
        if temp_email is None:
            temp_email = line
        else:
            await accounts_queue.put({'email': temp_email, 'password': line})
            temp_email = None
            count += 1

    await update.message.reply_text(
        f"✅ **File Loaded Successfully!**\n\n"
        f"📊 **Total Accounts:** `{count}`\n"
        f"🚀 *Starting the process now...*",
        parse_mode="Markdown"
    )
    asyncio.create_task(process_next_account(update, context))

# --- ASYNC PROCESS LOGIC ---

async def api_post(session, url, json=None, token=""):
    try:
        timeout = ClientTimeout(total=15)
        async with session.post(url, json=json, headers=get_headers(token), timeout=timeout) as resp:
            return await resp.json()
    except Exception as e:
        logger.error(f"API POST Error: {e}")
        return {}

async def api_get(session, url, token=""):
    try:
        timeout = ClientTimeout(total=15)
        async with session.get(url, headers=get_headers(token), timeout=timeout) as resp:
            return await resp.json()
    except Exception as e:
        logger.error(f"API GET Error: {e}")
        return {}

async def process_next_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if accounts_queue.empty():
        await update.message.reply_text("🏁 **All Tasks Completed!** No more accounts in queue.", parse_mode="Markdown")
        return

    account = await accounts_queue.get()
    email, password = account['email'], account['password']
    msg = await update.message.reply_text(f"🔄 **Logging in...**\n📧 `{email}`", parse_mode="Markdown")

    async with ClientSession() as session:
        data = await api_post(session, f"{API_BASE}/h5/taskBase/login", {"email": email, "password": password})
        if data.get("code") == 0:
            token = data["data"]["token"]
            active_sessions[email] = {'password': password, 'token': token, 'start_time': time.time()}
            context.user_data['current_email'] = email
            context.user_data['waiting_for_phone'] = True
            await msg.edit_text(f"✅ **Login Successful!**\n\n👤 **Account:** `{email}`\n📱 *Please enter the phone number to link:*", parse_mode="Markdown")
        else:
            await msg.edit_text(f"❌ **Login Failed!**\nReason: `{data.get('msg')}`\n⏭️ *Skipping...*", parse_mode="Markdown")
            await process_next_account(update, context)

async def process_phone_submission(update: Update, context: ContextTypes.DEFAULT_TYPE, phone):
    email = context.user_data.get('current_email')
    if not email or email not in active_sessions: return
    token = active_sessions[email]['token']
    uuid = generate_uuid()
    msg = await update.message.reply_text("🔄 **Requesting Verification Code...**", parse_mode="Markdown")

    async with ClientSession() as session:
        data = await api_post(session, f"{API_BASE}/h5/taskUser/phoneCode", {"uuid": uuid, "phone": phone, "type": 2}, token)
        if data.get("code") == 0:
            code = data["data"]["phone_code"]
            await msg.edit_text(f"📟 **VERIFICATION CODE RECEIVED**\n🔢 **Code:** `{code}`\n📞 **Phone:** `{phone}`\n⏳ *Waiting for scan...*", parse_mode="Markdown")
            asyncio.create_task(check_link_success(update, context, token, uuid, email))
            context.user_data['waiting_for_phone'] = False
        else:
            await msg.edit_text(f"❌ **Failed:** `{data.get('msg')}`\n*Enter a valid number:*", parse_mode="Markdown")

async def check_link_success(update, context, token, uuid, email):
    async with ClientSession() as session:
        for _ in range(60):
            await asyncio.sleep(5)
            data = await api_post(session, f"{API_BASE}/h5/taskUser/scanCodeResult", {"uuid": uuid}, token)
            if data.get("code") == 0 and data.get("data"):
                number = str(data['data'])
                monitored_numbers[number] = {'email': email, 'notified_24': False, 'notified_48': False, 'linked_at': time.time()}
                await context.bot.send_message(update.effective_chat.id, f"🎉 **LINKING SUCCESSFUL!**\n✅ **Number:** `{number}`\n📧 **Account:** `{email}`\n🔄 *Next account...*", parse_mode="Markdown")
                await process_next_account(update, context)
                return
    await context.bot.send_message(update.effective_chat.id, "⚠️ **Timeout!** Moving to next account...", parse_mode="Markdown")
    await process_next_account(update, context)

# --- MONITORING LOOP ---

async def monitor_accounts_loop(bot):
    while True:
        await asyncio.sleep(300)
        if not active_sessions:
            continue
        current_time = time.time()
        TIME_LIMIT = 50 * 3600

        async with ClientSession() as session:
            for email in list(active_sessions.keys()):
                session_data = active_sessions.get(email)
                if not session_data: continue
                if current_time - session_data['start_time'] > TIME_LIMIT:
                    await bot.send_message(ADMIN_ID, f"🛑 **50H Limit:** `{email}` monitoring ended.", parse_mode="Markdown")
                    del active_sessions[email]
                    to_remove = [p for p, info in monitored_numbers.items() if info['email'] == email]
                    for n in to_remove: del monitored_numbers[n]
                    continue

                data = await api_post(session, f"{API_BASE}/h5/taskBase/login", {"email": email, "password": session_data['password']})
                if data.get("code") != 0:
                    del active_sessions[email]
                    continue
                new_token = data["data"]["token"]
                active_sessions[email]['token'] = new_token

                list_data = await api_get(session, f"{API_BASE}/h5/taskUser/bindWsList", new_token)
                if list_data.get("code") != 0: continue
                online_list = list_data.get("data", [])
                active_phones_now = [str(item['phone']) for item in online_list]

                for mon_phone, info in list(monitored_numbers.items()):
                    if info['email'] == email and mon_phone not in active_phones_now:
                        await bot.send_message(ADMIN_ID, f"🚨 **REMOVED!**\n📞 `{mon_phone}`\n📧 `{email}`", parse_mode="Markdown")
                        del monitored_numbers[mon_phone]

                for item in online_list:
                    phone = str(item['phone'])
                    on_time = item.get('online_time', 0)
                    if phone in monitored_numbers:
                        if on_time >= 86400 and not monitored_numbers[phone]['notified_24']:
                            await bot.send_message(ADMIN_ID, f"✅ **24 HOURS**\n📞 `{phone}`\n📧 `{email}`", parse_mode="Markdown")
                            monitored_numbers[phone]['notified_24'] = True
                        if on_time >= 172800 and not monitored_numbers[phone]['notified_48']:
                            await bot.send_message(ADMIN_ID, f"🔥 **48 HOURS**\n📞 `{phone}`\n📧 `{email}`", parse_mode="Markdown")
                            monitored_numbers[phone]['notified_48'] = True

# --- MAIN ---

def main():
    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(MessageHandler(filters.Document.MimeType("text/plain"), handle_document))
    application.add_handler(CallbackQueryHandler(status_callback_handler))
    application.add_handler(MessageHandler(filters.TEXT, handle_message))
    print("Bot Started...")
    application.run_polling()

if __name__ == "__main__":
    main()