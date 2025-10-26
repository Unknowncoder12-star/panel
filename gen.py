import telegram
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton, ChatMember
from telegram.ext import Application, CommandHandler, ContextTypes, CallbackQueryHandler
import asyncio
import time
import datetime
import os
import json
from zipfile import ZipFile, ZIP_DEFLATED
import io
import re
import sqlite3
from apscheduler.schedulers.asyncio import AsyncIOScheduler
import pytz
import httpx # <--- নতুন ইম্পোর্ট করা হয়েছে API কলের জন্য

# --- CONFIGURATION (UPDATED WITH YOUR VALUES) ---
BOT_TOKEN = "7972299248:AAHju_NVSyicxxQukQzkQCSpzbaVJlr04Ns"
OWNER_ID = 6385818283
DB_NAME = "bbb_data.db"
ADMIN_LOG_CHAT_ID = -1002870692622
MAX_REQUEST_LIMIT = 100 # Maximum accounts per /gen command

# REQUIRED_CHANNELS: {username: channel_id} (UPDATED)
REQUIRED_CHANNELS = {
    "@DEVIL_FREE_MODS": -1003074460979,
    "@devil_likes_group": -1002638333670,
    "@api_and": -1002870692622,
    "@AIZEN_FREE_MODS": -1002377594964
}
DHAKA_TZ = pytz.timezone('Asia/Dhaka')
# --- END CONFIGURATION ---

# Initialize Scheduler
scheduler = AsyncIOScheduler()

# --- DATABASE SETUP AND INITIALIZATION (SQLite) ---

def init_db():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    # 1. Users Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            _id INTEGER PRIMARY KEY,
            tier TEXT DEFAULT 'free',
            gen_limit INTEGER,
            used INTEGER DEFAULT 0,
            vip_expiry REAL,
            last_reset TEXT
        )
    """)
    
    # 2. Config Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS config (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    
    # 3. Groups Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS groups (
            _id INTEGER PRIMARY KEY,
            expiry REAL
        )
    """)

    # Initialize default config values
    cursor.execute("INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)", ('bot_status', 'on'))
    cursor.execute("INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)", ('free_limit', '5'))
    cursor.execute("INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)", ('vip_limit', '50'))
    cursor.execute("INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)", ('admins', json.dumps([OWNER_ID])))
    
    conn.commit()
    conn.close()

# --- HELPER FUNCTIONS ---

def get_db_conn():
    return sqlite3.connect(DB_NAME)

def get_config(key, default=None):
    conn = get_db_conn()
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM config WHERE key=?", (key,))
    result = cursor.fetchone()
    conn.close()
    
    if result:
        if key == 'admins':
            return json.loads(result[0])
        return result[0]
    
    if default is not None and not (key == 'admins' and default == [OWNER_ID]):
        set_config(key, str(default))
    return default

def set_config(key, value):
    conn = get_db_conn()
    cursor = conn.cursor()
    
    if key == 'admins':
        value = json.dumps(value)
        
    cursor.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()

def is_owner(user_id):
    return user_id == OWNER_ID

def is_admin(user_id):
    admins = get_config('admins', default=[OWNER_ID])
    return user_id in admins

def get_user_data(user_id):
    conn = get_db_conn()
    cursor = conn.cursor()
    
    cursor.execute("SELECT * FROM users WHERE _id=?", (user_id,))
    data = cursor.fetchone()
    
    default_free_limit = int(get_config('free_limit', 5))
    
    if not data:
        current_date = datetime.datetime.now(DHAKA_TZ).date().isoformat()
        
        cursor.execute("""
            INSERT INTO users (_id, gen_limit, last_reset) 
            VALUES (?, ?, ?)
        """, (user_id, default_free_limit, current_date))
        conn.commit()
        
        cursor.execute("SELECT * FROM users WHERE _id=?", (user_id,))
        data = cursor.fetchone()
    
    columns = [desc[0] for desc in cursor.description]
    user_dict = dict(zip(columns, data))
    
    # Check for VIP expiry
    if user_dict.get('vip_expiry'):
        vip_expiry_dt = datetime.datetime.fromtimestamp(user_dict['vip_expiry'])
        
        if vip_expiry_dt < datetime.datetime.now():
            cursor.execute("""
                UPDATE users SET tier='free', gen_limit=?, vip_expiry=NULL
                WHERE _id=?
            """, (default_free_limit, user_id))
            conn.commit()
            
            user_dict['tier'] = 'free'
            user_dict['gen_limit'] = default_free_limit
            user_dict['vip_expiry'] = None
    
    conn.close()
    return user_dict

async def check_membership(context: ContextTypes.DEFAULT_TYPE, user_id):
    """Checks user membership status for required channels."""
    status = {}
    for username, chat_id in REQUIRED_CHANNELS.items():
        try:
            member = await context.bot.get_chat_member(chat_id, user_id)
            if member.status in [ChatMember.MEMBER, ChatMember.OWNER, ChatMember.ADMINISTRATOR]:
                status[username] = '✅'
            else:
                status[username] = '❌'
        except telegram.error.BadRequest as e:
            status[username] = '⚠️'
        except Exception:
             status[username] = '⚠️'
             
    return status

def get_verification_keyboard(status):
    """Generates the dynamic verification keyboard."""
    keyboard = []
    for username, check in status.items():
        if check in ['❌', '⚠️']:
            keyboard.append([InlineKeyboardButton(f"{check} Join {username}", url=f"https://t.me/{username.strip('@')}")])
        else:
             keyboard.append([InlineKeyboardButton(f"{check} {username}", callback_data="NO_ACTION")])

    keyboard.append([InlineKeyboardButton("✅ Verify Membership", callback_data="verify_join")])
    return InlineKeyboardMarkup(keyboard)

def format_duration(duration_str):
    """Converts duration string (e.g., 30d, 1y) to datetime object timestamp."""
    match = re.match(r'(\d+)([dmyhs])', duration_str)
    if not match:
        raise ValueError("Invalid duration format. Use e.g., 30d, 1y, 5h.")
    
    amount = int(match.group(1))
    unit = match.group(2)
    
    delta = None
    if unit == 's': delta = datetime.timedelta(seconds=amount)
    elif unit == 'h': delta = datetime.timedelta(hours=amount)
    elif unit == 'd': delta = datetime.timedelta(days=amount)
    elif unit == 'm': delta = datetime.timedelta(days=amount * 30)
    elif unit == 'y': delta = datetime.timedelta(days=amount * 365)
    
    if delta:
        future_dt = datetime.datetime.now() + delta
        return future_dt.timestamp()
    return None

def is_group_chat(chat_type):
    """Checks if the chat is a group or supergroup."""
    return chat_type in ["group", "supergroup"]

async def check_group_allowance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Checks if the current group is whitelisted and not expired (for admin commands)."""
    group_id = update.effective_chat.id
    
    if is_owner(update.effective_user.id):
        return True # Owner bypasses all checks

    conn = get_db_conn()
    cursor = conn.cursor()
    cursor.execute("SELECT expiry FROM groups WHERE _id=?", (group_id,))
    group_data = cursor.fetchone()
    conn.close()

    if not group_data:
        await update.message.reply_text(f"<blockquote>❌ This group is not whitelisted. The bot cannot be used here.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        return False
        
    expiry_ts = group_data[0]
    if expiry_ts and datetime.datetime.fromtimestamp(expiry_ts) < datetime.datetime.now():
        await update.message.reply_text(f"<blockquote>❌ The allowance duration for this group has expired. Contact the bot owner.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        return False

    return True

# --- DAILY RESET LOGIC ---

async def daily_limit_reset(context: ContextTypes.DEFAULT_TYPE):
    """Resets daily usage for all users whose last_reset date is not today."""
    conn = get_db_conn()
    cursor = conn.cursor()
    
    today_date = datetime.datetime.now(DHAKA_TZ).date().isoformat()
    
    cursor.execute("""
        UPDATE users SET used=0, last_reset=?
        WHERE last_reset != ? OR last_reset IS NULL
    """, (today_date, today_date))
    
    conn.commit()
    print(f"Daily reset executed. Users updated: {cursor.rowcount}")
    conn.close()
    
# --- HANDLERS (COMMANDS) ---

# /start
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "Welcome to the bot! 🌟\n\n"
        "Use this command to generate accounts:\n"
        "<code>/gen &lt;region&gt; &lt;amount&gt;</code> (Ex: <code>/gen BD 10</code>)\n\n"
        "Use <code>/help</code> to see all available commands."
    )
    await update.message.reply_text(f"<blockquote>{text}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

# /help
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    is_adm = is_admin(user_id)
    is_own = is_owner(user_id)
    
    help_text = "✨ USER COMMANDS:\n"
    help_text += "<code>/gen &lt;region&gt; &lt;amount&gt;</code> - Generates accounts.\n"
    help_text += "<code>/status</code> - Check your status and limit.\n"
    help_text += "<code>/help</code> - Show this help message.\n\n"

    if is_adm or is_own:
        help_text += "👑 ADMIN COMMANDS (Must be used in a group):\n"
        help_text += "<code>/addadmin &lt;user_id&gt;</code>\n"
        help_text += "<code>/removeadmin &lt;user_id&gt;</code>\n"
        help_text += "<code>/alladmin</code>\n"
        help_text += "<code>/userinfo &lt;user_id&gt;</code> (Or Reply)\n"
        help_text += "<code>/addvip &lt;user_id&gt; &lt;duration&gt;</code> (Ex: <code>/addvip 123456 30d</code>)\n"
        help_text += "<code>/removevip &lt;user_id&gt;</code>\n"
        help_text += "<code>/allvip</code>\n"
        help_text += "<code>/setlimit &lt;tier&gt; &lt;amount&gt;</code> (Ex: <code>/setlimit free 10</code>)\n"
        help_text += "<code>/groupallow &lt;group_id&gt; &lt;duration&gt;</code>\n"
        help_text += "<code>/botstatus &lt;on|off&gt;</code>\n"
    
    await update.message.reply_text(f"<blockquote>{help_text}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

# /gen command
async def gen_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    
    # 1. Bot On/Off Check
    if get_config('bot_status', 'on') != 'on' and not is_owner(user_id):
        return await update.message.reply_text(f"<blockquote>❌ The bot is currently turned OFF. Please try again later.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

    # 2. Group Whitelist Check (Only if in a group)
    if is_group_chat(update.effective_chat.type):
        if not await check_group_allowance(update, context):
            return

    # 3. Channel Join Check
    status = await check_membership(context, user_id)
    missing_channels = [k for k, v in status.items() if v != '✅']

    if missing_channels:
        keyboard = get_verification_keyboard(status)
        channel_list = "\n".join(f"{v} {k}" for k, v in status.items())
        
        return await update.message.reply_text(
            f"<blockquote>🛑 Verification Required\n"
            f"You must join the following channels to use the command:\n"
            f"{channel_list}\n"
            f"Please join and click '✅ Verify Membership'.</blockquote>",
            reply_markup=keyboard,
            parse_mode=telegram.constants.ParseMode.HTML
        )

    # 4. Input and Limit Check
    try:
        if len(context.args) < 2:
            return await update.message.reply_text(f"<blockquote>❌ Usage: <code>/gen &lt;region&gt; &lt;amount&gt;</code> (Ex: <code>/gen BD 10</code>)</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

        region = context.args[0].upper()
        amount = int(context.args[1])
        
        if amount <= 0 or amount > MAX_REQUEST_LIMIT:
            return await update.message.reply_text(f"<blockquote>❌ Amount must be between 1 and {MAX_REQUEST_LIMIT}.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

        user_data = get_user_data(user_id)
        
        if is_owner(user_id) or is_admin(user_id):
            remaining = 'Unlimited'
        else:
            remaining = user_data['gen_limit'] - user_data['used']
            if amount > remaining:
                await update.message.reply_text(
                    f"<blockquote>❌ Limit Reached! Your remaining limit: {remaining}. "
                    f"The limit resets daily at 5:00 AM (Asia/Dhaka). "
                    f"To generate more accounts, please get VIP.</blockquote>", 
                    parse_mode=telegram.constants.ParseMode.HTML
                )
                return

    except ValueError:
        return await update.message.reply_text(f"<blockquote>❌ Invalid amount. Please use an integer.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    except Exception as e:
        return await update.message.reply_text(f"<blockquote>❌ An error occurred: {e}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    
    # 5. Start Generation (Async Task)
    
    initial_msg_text = (
        f"⏳ Generating Accounts... (0/{amount})\n"
        f"Region: <code>{region}</code>\n"
        f"Estimated Time: Calculating..."
    )
    progress_message = await update.message.reply_text(f"<blockquote>{initial_msg_text}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    
    context.application.create_task(
        generate_accounts_and_send(
            update, context, region, amount, user_id, progress_message.message_id
        )
    )

async def generate_accounts_and_send(update: Update, context: ContextTypes.DEFAULT_TYPE, region: str, amount: int, user_id: int, message_id: int):
    """Handles the async generation, tracking, and sending of results."""
    start_time = time.time()
    generated_data = []
    
    # API URL
    base_url = "https://guest-account-6sah.vercel.app/"
    params = {
        "key": "JOY100K",
        "region": region,
        "amount": 1 # We will call the API 1 by 1 to show progress
    }
    
    async with httpx.AsyncClient() as client:
        for i in range(1, amount + 1):
            
            try:
                # --- LIVE API CALL ---
                response = await client.get(base_url, params=params, timeout=30.0)
                response.raise_for_status() # Raise error for 4xx/5xx
                
                account_data = response.json()
                
                # API might return a list for amount=1, or just one object.
                if isinstance(account_data, list):
                    generated_data.extend(account_data)
                else:
                    generated_data.append(account_data)
                # --- END LIVE API CALL ---

            except httpx.HTTPStatusError as e:
                error_msg = f"❌ API Error: Server returned status <code>{e.response.status_code}</code>."
                await context.bot.edit_message_text(chat_id=update.effective_chat.id, message_id=message_id, text=f"<blockquote>{error_msg}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
                return # Stop the generation
            except httpx.RequestError as e:
                error_msg = f"❌ Network Error: Could not connect to API. (Timeout or Connection Error)"
                await context.bot.edit_message_text(chat_id=update.effective_chat.id, message_id=message_id, text=f"<blockquote>{error_msg}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
                return # Stop the generation
            except json.JSONDecodeError:
                error_msg = "❌ API Error: Invalid data (not JSON) received from API."
                await context.bot.edit_message_text(chat_id=update.effective_chat.id, message_id=message_id, text=f"<blockquote>{error_msg}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
                return # Stop the generation
            
            # --- Progress Update ---
            elapsed_time = time.time() - start_time
            if elapsed_time > 0:
                estimated_total_time = (elapsed_time / i) * amount
            else:
                estimated_total_time = 0.5 * amount # Initial guess
            
            remaining_time = estimated_total_time - elapsed_time

            progress_msg_text = (
                f"⏳ Generating Accounts... ({i}/{amount})\n"
                f"Region: <code>{region}</code>\n"
                f"Elapsed Time: <code>{elapsed_time:.1f}s</code>\n"
                f"Estimated Total: <code>{estimated_total_time:.1f}s</code>\n"
                f"Estimated Remaining: <code>{remaining_time:.1f}s</code>"
            )
            
            try:
                await context.bot.edit_message_text(
                    chat_id=update.effective_chat.id, 
                    message_id=message_id, 
                    text=f"<blockquote>{progress_msg_text}</blockquote>", 
                    parse_mode=telegram.constants.ParseMode.HTML
                )
            except telegram.error.BadRequest:
                pass # Ignore if message is not modified (e.g., too fast)

    # --- Generation Loop Finished ---
    try:
        end_time = time.time()
        total_time = end_time - start_time
        
        # Create ZIP file in memory
        zip_buffer = io.BytesIO()
        with ZipFile(zip_buffer, 'w', ZIP_DEFLATED) as zipf:
            json_filename = f"accounts_{region}_{amount}_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}.json"
            zipf.writestr(json_filename, json.dumps(generated_data, indent=4))
        zip_buffer.seek(0)

        # 6. Send results
        caption = (
            f"✅ Generation Complete! \n\n"
            f"Region: <code>{region}</code>\n"
            f"Accounts Generated: <code>{amount}/{amount}</code>\n"
            f"Total Time Taken: <code>{total_time:.2f} seconds</code>"
        )

        await update.effective_chat.send_document(
            document=zip_buffer,
            filename=f"accounts_{region}_{amount}.zip",
            caption=f"<blockquote>{caption}</blockquote>",
            parse_mode=telegram.constants.ParseMode.HTML,
            reply_to_message_id=update.message.message_id
        )
        
        # 7. Update User Limit (if not admin/owner)
        if not is_admin(user_id) and not is_owner(user_id):
            conn = get_db_conn()
            conn.execute("UPDATE users SET used = used + ? WHERE _id=?", (amount, user_id))
            conn.commit()
            conn.close()

        # 8. Admin Notification
        user = update.effective_user
        admin_log_msg = (
            f"🔔 New Generation Log\n"
            f"User: <code>{user.first_name}</code> (@{user.username or 'N/A'})\n"
            f"User ID: <code>{user_id}</code>\n"
            f"Chat ID: <code>{update.effective_chat.id}</code>\n"
            f"Generated: <code>{amount}</code> accounts in region <code>{region}</code>.\n"
            f"Total Time: <code>{total_time:.2f}s</code>\n"
            f"Time: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        )
        await context.bot.send_message(chat_id=ADMIN_LOG_CHAT_ID, text=f"<blockquote>{admin_log_msg}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

    except Exception as e:
        error_msg = f"❌ Error during final processing: {e}"
        print(error_msg)
        await context.bot.edit_message_text(
            chat_id=update.effective_chat.id, 
            message_id=message_id, 
            text=f"<blockquote>{error_msg}</blockquote>", 
            parse_mode=telegram.constants.ParseMode.HTML
        )
        await context.bot.send_message(chat_id=ADMIN_LOG_CHAT_ID, text=f"<blockquote>❌ Error Log:\n{error_msg}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

# /status command
async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Removed group-only check. This command now works in PM.
    
    user_id = update.effective_user.id
    user_data = get_user_data(user_id)
    
    status_text = f"👤 Your Status\n"
    status_text += f"Tier: <code>{user_data['tier'].upper()}</code>"
    
    if user_data['tier'] == 'vip' and user_data.get('vip_expiry'):
        expiry_dt = datetime.datetime.fromtimestamp(user_data['vip_expiry'])
        expiry_date = expiry_dt.strftime('%Y-%m-%d %H:%M:%S')
        status_text += f" (Expiry: <code>{expiry_date}</code>)"
    
    if is_owner(user_id) or is_admin(user_id):
        remaining_status = "✨ Unlimited"
    else:
        remaining = user_data['gen_limit'] - user_data['used']
        remaining_status = f"{remaining}/{user_data['gen_limit']} (Used: {user_data['used']})"
        
    status_text += f"\nRemaining Gen: <code>{remaining_status}</code>"
    status_text += f"\nLimit Reset: Daily at 5:00 AM (Dhaka)"
    
    if user_data['tier'] == 'free':
        status_text += "\n\n🚀 Get VIP for a higher limit."
        
    await update.message.reply_text(f"<blockquote>{status_text}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

# --- CALLBACK QUERY HANDLER ---

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id

    if query.data == "verify_join":
        status = await check_membership(context, user_id)
        missing_channels = [k for k, v in status.items() if v != '✅']

        if not missing_channels:
            await query.edit_message_text(
                "🎉 Verification Successful! 🎉\nYou have joined all channels. You can now use the <code>/gen</code> command.", 
                parse_mode=telegram.constants.ParseMode.HTML
            )
        else:
            keyboard = get_verification_keyboard(status)
            channel_list = "\n".join(f"{v} {k}" for k, v in status.items())
            
            await query.edit_message_text(
                f"<blockquote>❌ Verification Failed\n"
                f"You are still missing the following channels:\n"
                f"{channel_list}\n"
                f"Please join them and click '✅ Verify Membership' again.</blockquote>",
                reply_markup=keyboard,
                parse_mode=telegram.constants.ParseMode.HTML
            )
    elif query.data == "NO_ACTION":
        pass

# --- ADMIN/OWNER HANDLERS ---
# Note: Admin commands are restricted to groups to prevent PM spam.

async def admin_management(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_owner(user_id):
        return await update.message.reply_text(f"<blockquote>❌ You are not the owner to use this command.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    
    if not is_group_chat(update.effective_chat.type):
        return await update.message.reply_text(f"<blockquote>❌ Admin commands must be used in a group or supergroup.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

    try:
        command = update.effective_message.text.split()[0]
        action = command[1:] 
        
        admins = get_config('admins', default=[OWNER_ID])
        
        if action == 'alladmin':
            admin_list = "\n".join(f"- {uid}" for uid in admins)
            return await update.message.reply_text(f"<blockquote>👑 Admin List:\n{admin_list}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

        if len(context.args) < 1:
            return await update.message.reply_text(f"<blockquote>❌ Usage: <code>/{action} &lt;user_id&gt;</code></blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        
        target_id = int(context.args[0])

        if action == 'addadmin':
            if target_id not in admins:
                admins.append(target_id)
                set_config('admins', admins)
                await update.message.reply_text(f"<blockquote>✅ User ID <code>{target_id}</code> added as Admin.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
            else:
                await update.message.reply_text(f"<blockquote>❌ User ID <code>{target_id}</code> is already an Admin.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        
        elif action == 'removeadmin':
            if target_id in admins and target_id != OWNER_ID:
                admins.remove(target_id)
                set_config('admins', admins)
                await update.message.reply_text(f"<blockquote>✅ User ID <code>{target_id}</code> removed from Admin.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
            elif target_id == OWNER_ID:
                 await update.message.reply_text(f"<blockquote>❌ Cannot remove the Owner.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
            else:
                await update.message.reply_text(f"<blockquote>❌ User ID <code>{target_id}</code> is not an Admin.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

    except (IndexError, ValueError):
        await update.message.reply_text(f"<blockquote>❌ Invalid command or User ID.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    except Exception as e:
        await update.message.reply_text(f"<blockquote>❌ Error: {e}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

async def vip_management(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return await update.message.reply_text(f"<blockquote>❌ You are not an admin to use this command.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    
    if not is_group_chat(update.effective_chat.type):
        return await update.message.reply_text(f"<blockquote>❌ Admin commands must be used in a group or supergroup.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

    try:
        command = update.effective_message.text.split()[0]
        action = command[1:] 

        conn = get_db_conn()
        
        if action == 'allvip':
            cursor = conn.cursor()
            cursor.execute("SELECT _id, vip_expiry FROM users WHERE tier='vip'")
            vip_users = cursor.fetchall()
            conn.close()
            
            vip_list = []
            for user in vip_users:
                user_id, expiry_ts = user
                expiry_text = datetime.datetime.fromtimestamp(expiry_ts).strftime('%Y-%m-%d') if expiry_ts else 'N/A'
                vip_list.append(f"- ID: <code>{user_id}</code> (Expiry: <code>{expiry_text}</code>)")
            
            list_text = "\n".join(vip_list) if vip_list else "No VIP Users found."
            return await update.message.reply_text(f"<blockquote>👑 VIP User List:\n{list_text}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

        if len(context.args) < 1:
            return await update.message.reply_text(f"<blockquote>❌ Usage: <code>/{action} &lt;user_id&gt; [duration]</code> (Duration for addvip: 30d, 1y)</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        
        target_id = int(context.args[0])

        if action == 'addvip':
            if len(context.args) < 2:
                return await update.message.reply_text(f"<blockquote>❌ Usage: <code>/addvip &lt;user_id&gt; &lt;duration&gt;</code> (Ex: 30d, 1y)</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
            
            duration_str = context.args[1]
            expiry_ts = format_duration(duration_str)
            
            vip_limit = int(get_config('vip_limit', 50)) 

            conn.execute(
                """INSERT OR REPLACE INTO users (_id, tier, gen_limit, used, vip_expiry, last_reset)
                   VALUES (?, 'vip', ?, 0, ?, (SELECT last_reset FROM users WHERE _id=?)) 
                """, (target_id, vip_limit, expiry_ts, target_id)
            )
            
            expiry_dt = datetime.datetime.fromtimestamp(expiry_ts)
            await update.message.reply_text(f"<blockquote>✅ User ID <code>{target_id}</code> set to VIP, expiry: {expiry_dt.strftime('%Y-%m-%d')}.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        
        elif action == 'removevip':
            free_limit = int(get_config('free_limit', 5))
            conn.execute(
                """UPDATE users SET tier='free', gen_limit=?, vip_expiry=NULL
                   WHERE _id=?
                """, (free_limit, target_id)
            )
            await update.message.reply_text(f"<blockquote>✅ User ID <code>{target_id}</code> removed from VIP.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        
        conn.commit()
        conn.close()

    except ValueError as e:
        await update.message.reply_text(f"<blockquote>❌ Invalid User ID or Duration format: {e}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    except Exception as e:
        await update.message.reply_text(f"<blockquote>❌ Error: {e}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)


async def set_limit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return await update.message.reply_text(f"<blockquote>❌ You are not an admin to use this command.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    
    if not is_group_chat(update.effective_chat.type):
        return await update.message.reply_text(f"<blockquote>❌ Admin commands must be used in a group or supergroup.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

    try:
        if len(context.args) < 2:
            return await update.message.reply_text(f"<blockquote>❌ Usage: <code>/setlimit &lt;free|vip&gt; &lt;amount&gt;</code> (Ex: <code>/setlimit free 10</code>)</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        
        tier = context.args[0].lower()
        amount = int(context.args[1])
        
        if tier not in ['free', 'vip']:
             return await update.message.reply_text(f"<blockquote>❌ Tier must be 'free' or 'vip'.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        
        # Update global config for default limits
        set_config(f'{tier}_limit', amount)
        
        # Update current users of that tier
        conn = get_db_conn()
        conn.execute("UPDATE users SET gen_limit=? WHERE tier=?", (amount, tier))
        conn.commit()
        conn.close()
        
        await update.message.reply_text(f"<blockquote>✅ Limit for tier <code>{tier}</code> set to <code>{amount}</code>.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        
    except ValueError:
        await update.message.reply_text(f"<blockquote>❌ Invalid amount. Please use an integer.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

async def group_allow_management(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_owner(user_id):
        return await update.message.reply_text(f"<blockquote>❌ You are not the owner to use this command.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    
    if not is_group_chat(update.effective_chat.type):
        return await update.message.reply_text(f"<blockquote>❌ Admin commands must be used in a group or supergroup.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

    try:
        if len(context.args) < 2:
            return await update.message.reply_text(f"<blockquote>❌ Usage: <code>/groupallow &lt;group_id&gt; &lt;duration&gt;</code> (Ex: <code>/groupallow -100123456789 30d</code>)</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        
        group_id = int(context.args[0])
        duration_str = context.args[1]
        
        expiry_ts = format_duration(duration_str)
        expiry_dt = datetime.datetime.fromtimestamp(expiry_ts)
        
        conn = get_db_conn()
        conn.execute("INSERT OR REPLACE INTO groups (_id, expiry) VALUES (?, ?)", (group_id, expiry_ts))
        conn.commit()
        conn.close()
        
        await update.message.reply_text(f"<blockquote>✅ Group ID <code>{group_id}</code> allowed, expiry: {expiry_dt.strftime('%Y-%m-%d %H:%M:%S')}.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

    except ValueError as e:
        await update.message.reply_text(f"<blockquote>❌ Invalid Group ID or Duration format: {e}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    except Exception as e:
        await update.message.reply_text(f"<blockquote>❌ Error: {e}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)


async def bot_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_owner(user_id):
        return await update.message.reply_text(f"<blockquote>❌ You are not the owner to use this command.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    
    if not is_group_chat(update.effective_chat.type):
        return await update.message.reply_text(f"<blockquote>❌ Admin commands must be used in a group or supergroup.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    
    try:
        if len(context.args) < 1:
            current_status = get_config('bot_status', 'on')
            return await update.message.reply_text(f"<blockquote>💡 Bot Status: <code>{current_status.upper()}</code>\nUsage: <code>/botstatus &lt;on|off&gt;</code></blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

        status = context.args[0].lower()
        if status in ['on', 'off']:
            set_config('bot_status', status)
            await update.message.reply_text(f"<blockquote>✅ Bot set to <code>{status.upper()}</code>.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
        else:
            await update.message.reply_text(f"<blockquote>❌ Status must be 'on' or 'off'.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    except Exception as e:
        await update.message.reply_text(f"<blockquote>❌ Error: {e}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

# --- INFO HANDLERS ---

async def get_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return await update.message.reply_text(f"<blockquote>❌ You are not an admin to use this command.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    
    target_user_id = None
    target_user = update.effective_user
    
    # Determine target user
    if update.message.reply_to_message:
        target_user = update.message.reply_to_message.from_user
        target_user_id = target_user.id
    elif context.args:
        try:
            target_user_id = int(context.args[0])
            target_user = await context.bot.get_chat(target_user_id)
        except (ValueError, telegram.error.BadRequest):
            return await update.message.reply_text(f"<blockquote>❌ Invalid target User ID.</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)
    else:
        target_user_id = user_id
        target_user = update.effective_user

    info_text = ""
    
    # Group Info (Only show if in a group)
    if is_group_chat(update.effective_chat.type):
        chat_info = update.effective_chat
        conn = get_db_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT expiry FROM groups WHERE _id=?", (chat_info.id,))
        group_expiry_data = cursor.fetchone()
        conn.close()
        
        expiry_text = "N/A"
        if group_expiry_data and group_expiry_data[0]:
            expiry_dt = datetime.datetime.fromtimestamp(group_expiry_data[0])
            expiry_text = expiry_dt.strftime('%Y-%m-%d %H:%M:%S')

        info_text += f"🌍 Group Info:\n"
        info_text += f"Name: <code>{chat_info.title}</code>\n"
        info_text += f"ID: <code>{chat_info.id}</code>\n"
        info_text += f"Allow Expiry: <code>{expiry_text}</code>\n\n"
    
    # Owner Info (Bot Owner)
    owner_chat = await context.bot.get_chat(OWNER_ID)
    info_text += f"👑 Bot Owner Info:\n"
    info_text += f"ID: <code>{owner_chat.id}</code>\n"
    info_text += f"Username: @<code>{owner_chat.username or 'N/A'}</code>\n\n"

    # Target User Info (ENHANCED)
    user_data = get_user_data(target_user_id)
    info_text += f"👤 Target User Info:\n"
    info_text += f"Full Name: <code>{target_user.full_name}</code>\n"
    info_text += f"User ID: <code>{target_user_id}</code>\n"
    info_text += f"Username: @<code>{target_user.username or 'N/A'}</code>\n"
    info_text += f"Tier: <code>{user_data['tier'].upper()}</code>\n"
    
    if is_owner(target_user_id) or is_admin(target_user_id):
        remaining_status = "✨ Unlimited"
    else:
        remaining = user_data['gen_limit'] - user_data['used']
        remaining_status = f"{remaining}/{user_data['gen_limit']} (Used: {user_data['used']})"

    info_text += f"Remaining Gen: <code>{remaining_status}</code>"
    
    await update.message.reply_text(f"<blockquote>{info_text}</blockquote>", parse_mode=telegram.constants.ParseMode.HTML)

# --- SCHEDULER STARTUP FUNCTION ---

async def startup_scheduler(application: Application):
    """Initializes and starts the APScheduler once the event loop is running."""
    
    # 3. Setup Scheduler for Daily Reset (5:00 AM Dhaka Time)
    scheduler.add_job(
        daily_limit_reset, 
        'cron', 
        hour=5, 
        minute=0, 
        timezone=DHAKA_TZ, 
        args=[application]
    )
    
    # Start the scheduler now that we are in the application's event loop
    scheduler.start()
    print("Scheduler started for daily limit reset at 5:00 AM Dhaka time.")


# --- MAIN APPLICATION SETUP ---

def main() -> None:
    # 1. Initialize Database
    init_db()
    
    # 2. Initialize Application
    application = Application.builder().token(BOT_TOKEN).post_init(startup_scheduler).build()

    # 3. Add Handlers

    # User Commands
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("gen", gen_command))
    application.add_handler(CommandHandler("status", status_command))

    # Admin/Owner Commands
    application.add_handler(CommandHandler("addadmin", admin_management))
    application.add_handler(CommandHandler("removeadmin", admin_management))
    application.add_handler(CommandHandler("alladmin", admin_management))
    application.add_handler(CommandHandler("addvip", vip_management))
    application.add_handler(CommandHandler("removevip", vip_management))
    application.add_handler(CommandHandler("allvip", vip_management))
    application.add_handler(CommandHandler("setlimit", set_limit))
    application.add_handler(CommandHandler("botstatus", bot_status))
    application.add_handler(CommandHandler("userinfo", get_info))
    application.add_handler(CommandHandler("id", get_info)) # Alias for /userinfo
    application.add_handler(CommandHandler("groupallow", group_allow_management))

    # Callback Handler
    application.add_handler(CallbackQueryHandler(button_callback))
    
    # 4. Start Bot
    print("Bot started...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"FATAL ERROR: {e}")