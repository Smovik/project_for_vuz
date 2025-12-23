import logging
import sqlite3
from datetime import datetime
from typing import Optional, List, Tuple

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)



TOKEN = "8335912775:AAGMdQ845OO5OUDXCd0S-QGIEL6ndzDPfTM"
DB_PATH = "perfume.db"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


(
    # Сканирование партии тут и по всем дальше
    SCAN_BATCH_NUMBER,
    NEW_BATCH_PRODUCT,
    NEW_BATCH_QTY,

    # Выявление брака
    DEFECT_PICK_BATCH,
    DEFECT_PICK_TYPE,
    DEFECT_INPUT_QTY,
    DEFECT_WAIT_PHOTO,

    # Одобрение партии
    APPROVE_PICK_BATCH,

    # Возврат на доработку
    REWORK_PICK_BATCH,
    REWORK_INPUT_REASON,

    # Приложить фото брака
    PHOTO_PICK_BATCH,
    PHOTO_WAIT_PHOTO,

    # Изменить статус
    STATUS_PICK_BATCH,
    STATUS_PICK_NEW,
) = range(14)

#бдшка тут
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(drop: bool = True) -> None:
    conn = db()
    c = conn.cursor()

    if drop:
        c.execute("DROP TABLE IF EXISTS batches")
        c.execute("DROP TABLE IF EXISTS defects")
        c.execute("DROP TABLE IF EXISTS operations")

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_number TEXT UNIQUE NOT NULL,
            product_name TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            supplier TEXT,
            arrival_date TEXT NOT NULL,
            status TEXT DEFAULT 'На проверке',
            inspector_id INTEGER,
            inspection_date TEXT,
            notes TEXT
        )
        """
    )

    # фоточка
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS defects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL,
            defect_type TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            reason TEXT,
            photo_file_id TEXT,
            inspector_id INTEGER NOT NULL,
            detection_date TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (batch_id) REFERENCES batches (id)
        )
        """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL,
            operation_type TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            details TEXT,
            operation_date TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (batch_id) REFERENCES batches (id)
        )
        """
    )

    conn.commit()
    conn.close()
    print("✅ База данных инициализирована")


def seed_test_data() -> None:
    conn = db()
    c = conn.cursor()

    c.execute("SELECT COUNT(*) AS cnt FROM batches")
    if c.fetchone()["cnt"] > 0:
        conn.close()
        return

    test_batches = [
        ("P-2024-001", "Туалетная вода Chanel №5 100 мл", 100, "Chanel France", "2024-01-15", "Одобрено", 1, "2024-01-16", "Партия принята"),
        ("P-2024-002", "Парфюм Dior J'adore 50 мл", 75, "Dior", "2024-01-18", "На проверке", None, None, None),
        ("P-2024-003", "Туалетная вода Gucci Bloom 75 мл", 120, "Gucci", "2024-01-20", "Брак", 1, "2024-01-21", "Выявлен брак"),
        ("P-2024-004", "Парфюм YSL Black Opium 90 мл", 85, "Yves Saint Laurent", "2024-01-22", "Одобрено", 2, "2024-01-23", "Качество отличное"),
        ("P-2024-005", "Туалетная вода Armani Si 60 мл", 95, "Giorgio Armani", "2024-01-25", "На доработке", 1, "2024-01-26", "Требует переупаковки"),
    ]

    c.executemany(
        """
        INSERT INTO batches (batch_number, product_name, quantity, supplier, arrival_date, status, inspector_id, inspection_date, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        test_batches,
    )

    c.execute("SELECT id FROM batches WHERE batch_number='P-2024-003'")
    batch_id = c.fetchone()["id"]

    test_defects = [
        (batch_id, "Разбитый флакон", 5, "Повреждение при транспортировке", None, 1),
        (batch_id, "Несоответствие этикетки", 3, "Ошибка маркировки", None, 1),
    ]

    c.executemany(
        """
        INSERT INTO defects (batch_id, defect_type, quantity, reason, photo_file_id, inspector_id)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        test_defects,
    )

    conn.commit()
    conn.close()


def insert_operation(batch_id: int, op_type: str, user_id: int, details: str = "") -> None:
    conn = db()
    c = conn.cursor()
    c.execute(
        "INSERT INTO operations (batch_id, operation_type, user_id, details) VALUES (?, ?, ?, ?)",
        (batch_id, op_type, user_id, details),
    )
    conn.commit()
    conn.close()


def get_stats() -> dict:
    conn = db()
    c = conn.cursor()

    c.execute("SELECT COUNT(*) AS total FROM batches")
    total = c.fetchone()["total"]

    c.execute("SELECT COUNT(*) AS pending FROM batches WHERE status='На проверке'")
    pending = c.fetchone()["pending"]

    c.execute("SELECT COALESCE(SUM(quantity), 0) AS defects FROM defects")
    defects = c.fetchone()["defects"]

    conn.close()
    return {"total": total, "pending": pending, "defects": defects}


def get_batch_by_number(batch_number: str) -> Optional[sqlite3.Row]:
    conn = db()
    c = conn.cursor()
    c.execute("SELECT * FROM batches WHERE batch_number=?", (batch_number,))
    row = c.fetchone()
    conn.close()
    return row


def list_batches_by_status(statuses: Tuple[str, ...], limit: int = 8) -> List[sqlite3.Row]:
    conn = db()
    c = conn.cursor()
    placeholders = ",".join(["?"] * len(statuses))
    c.execute(
        f"""
        SELECT id, batch_number, product_name, status
        FROM batches
        WHERE status IN ({placeholders})
        ORDER BY arrival_date DESC, id DESC
        LIMIT ?
        """,
        (*statuses, limit),
    )
    rows = c.fetchall()
    conn.close()
    return rows


def list_batches_with_defects(limit: int = 8) -> List[sqlite3.Row]:
    conn = db()
    c = conn.cursor()
    c.execute(
        """
        SELECT DISTINCT b.id, b.batch_number, b.product_name, b.status
        FROM batches b
        JOIN defects d ON d.batch_id = b.id
        WHERE b.status='Брак'
        ORDER BY b.arrival_date DESC, b.id DESC
        LIMIT ?
        """,
        (limit,),
    )
    rows = c.fetchall()
    conn.close()
    return rows


def list_recent_batches(limit: int = 5) -> List[sqlite3.Row]:
    conn = db()
    c = conn.cursor()
    c.execute(
        """
        SELECT id, batch_number, product_name, status
        FROM batches
        ORDER BY arrival_date DESC, id DESC
        LIMIT ?
        """,
        (limit,),
    )
    rows = c.fetchall()
    conn.close()
    return rows




def menu_kb() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("📷 Сканировать партию", callback_data="scan")],
        [InlineKeyboardButton("⚠️ Выявить брак", callback_data="defect")],
        [InlineKeyboardButton("✅ Одобрить партию", callback_data="approve")],
        [InlineKeyboardButton("📸 Приложить фото брака", callback_data="photo")],
        [InlineKeyboardButton("📒 Журнал брака", callback_data="log")],
        [InlineKeyboardButton("📊 Статистика по браку", callback_data="stats")],
        [InlineKeyboardButton("🔁 Вернуть на доработку", callback_data="rework")],
        [InlineKeyboardButton("🛠 Изменить статус", callback_data="status")],
    ]
    return InlineKeyboardMarkup(buttons)



def menu_only_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Меню", callback_data="menu")]])


def cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Отмена", callback_data="menu")]])


async def main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    stats = get_stats()
    text = (
        "ЕЖЕДНЕВНАЯ РАБОТА ИНСПЕКТОРА\n"
        "Парфюмерный магазин «Аромат Люкс»\n\n"
        f"Статистика:\n"
        f"- Всего партий: {stats['total']}\n"
        f"- На проверке: {stats['pending']}\n"
        f"- Всего брака: {stats['defects']} ед.\n\n"
        "Выберите действие:"
    )

    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(text=text, reply_markup=menu_kb())
    else:
        await update.message.reply_text(text=text, reply_markup=menu_kb())

    context.user_data.clear()
    return ConversationHandler.END


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await main_menu(update, context)




async def scan_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()
    await q.edit_message_text(
        "СКАНИРОВАНИЕ ПАРТИИ\n\nВведите номер партии:",
        reply_markup=cancel_kb(),
    )
    return SCAN_BATCH_NUMBER


async def scan_process_number(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    batch_num = update.message.text.strip().upper()
    if len(batch_num) < 3:
        await update.message.reply_text("Введите корректный номер партии:", reply_markup=cancel_kb())
        return SCAN_BATCH_NUMBER

    batch = get_batch_by_number(batch_num)
    if batch:
        text = (
            f"НАЙДЕНА ПАРТИЯ\n\n"
            f"Номер: {batch['batch_number']}\n"
            f"Товар: {batch['product_name']}\n"
            f"Количество: {batch['quantity']} ед.\n"
            f"Статус: {batch['status']}"
        )
        await update.message.reply_text(text, reply_markup=menu_only_kb())
        context.user_data.clear()
        return ConversationHandler.END

    context.user_data["batch_num"] = batch_num
    await update.message.reply_text(
        f"НОВАЯ ПАРТИЯ: {batch_num}\n\nВведите наименование товара:",
        reply_markup=cancel_kb(),
    )
    return NEW_BATCH_PRODUCT


async def scan_new_product(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    product = update.message.text.strip()
    if len(product) < 3:
        await update.message.reply_text("Минимум 3 символа. Введите ещё раз:", reply_markup=cancel_kb())
        return NEW_BATCH_PRODUCT

    context.user_data["product"] = product
    await update.message.reply_text("Введите количество (1-10000):", reply_markup=cancel_kb())
    return NEW_BATCH_QTY


async def scan_new_qty(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    txt = update.message.text.strip()
    try:
        qty = int(txt)
        if qty < 1 or qty > 10000:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Введите целое число от 1 до 10000:", reply_markup=cancel_kb())
        return NEW_BATCH_QTY

    batch_num = context.user_data["batch_num"]
    product = context.user_data["product"]

    conn = db()
    c = conn.cursor()
    try:
        c.execute(
            """
            INSERT INTO batches (batch_number, product_name, quantity, arrival_date, status)
            VALUES (?, ?, ?, ?, 'На проверке')
            """,
            (batch_num, product, qty, datetime.now().strftime("%Y-%m-%d")),
        )
        conn.commit()

        c.execute("SELECT id FROM batches WHERE batch_number=?", (batch_num,))
        batch_id = c.fetchone()["id"]
        insert_operation(batch_id, "CREATE_BATCH", update.effective_user.id, f"qty={qty}")

        text = (
            "СОЗДАНА НОВАЯ ПАРТИЯ\n\n"
            f"Номер: {batch_num}\n"
            f"Товар: {product}\n"
            f"Количество: {qty} ед.\n"
            "Статус: На проверке"
        )
    except sqlite3.IntegrityError:
        text = "Партия уже существует."
    finally:
        conn.close()

    await update.message.reply_text(text, reply_markup=menu_only_kb())
    context.user_data.clear()
    return ConversationHandler.END




DEFECT_TYPES = [
    "Разбитый флакон",
    "Несоответствие этикетки",
    "Утечка жидкости",
]


async def defect_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    batches = list_batches_by_status(("На проверке", "На доработке"), limit=8)
    if not batches:
        await q.edit_message_text("Нет партий для проверки.", reply_markup=menu_only_kb())
        return ConversationHandler.END

    context.user_data["def_batches"] = [(b["id"], b["batch_number"], b["product_name"]) for b in batches]

    buttons = []
    for i, (_, bn, pn) in enumerate(context.user_data["def_batches"]):
        short = pn[:20] + ("..." if len(pn) > 20 else "")
        buttons.append([InlineKeyboardButton(f"{bn}: {short}", callback_data=f"defpick:{i}")])
    buttons.append([InlineKeyboardButton("Меню", callback_data="menu")])

    await q.edit_message_text("ВЫЯВЛЕНИЕ БРАКА\n\nВыберите партию:", reply_markup=InlineKeyboardMarkup(buttons))
    return DEFECT_PICK_BATCH


async def defect_pick_batch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    idx = int(q.data.split(":")[1])
    batch_id, batch_num, product_name = context.user_data["def_batches"][idx]
    context.user_data["def_batch_id"] = batch_id
    context.user_data["def_batch_num"] = batch_num
    context.user_data["def_product_name"] = product_name

    buttons = [[InlineKeyboardButton(t, callback_data=f"dtype:{t}")] for t in DEFECT_TYPES]
    buttons.append([InlineKeyboardButton("Назад", callback_data="defect")])

    await q.edit_message_text(
        f"Партия: {batch_num}\nТовар: {product_name}\n\nВыберите тип брака:",
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    return DEFECT_PICK_TYPE


async def defect_pick_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    defect_type = q.data.split(":", 1)[1]
    context.user_data["defect_type"] = defect_type

    await q.edit_message_text(f"Тип брака: {defect_type}\n\nВведите количество бракованных единиц:")
    return DEFECT_INPUT_QTY


async def defect_input_qty(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        qty = int(update.message.text.strip())
        if qty < 1:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Введите положительное целое число:")
        return DEFECT_INPUT_QTY

    context.user_data["defect_qty"] = qty

    buttons = [
        [InlineKeyboardButton("Пропустить фото", callback_data="defskipphoto")],
        [InlineKeyboardButton("Отмена", callback_data="menu")],
    ]
    await update.message.reply_text(
        "Отправьте фотографию дефекта или нажмите «Пропустить фото».",
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    return DEFECT_WAIT_PHOTO


def _save_defect(batch_id: int, defect_type: str, defect_qty: int, inspector_id: int, photo_file_id: Optional[str]) -> None:
    conn = db()
    c = conn.cursor()

    c.execute(
        """
        INSERT INTO defects (batch_id, defect_type, quantity, inspector_id, photo_file_id)
        VALUES (?, ?, ?, ?, ?)
        """,
        (batch_id, defect_type, defect_qty, inspector_id, photo_file_id),
    )
    c.execute("UPDATE batches SET status='Брак' WHERE id=?", (batch_id,))
    conn.commit()
    conn.close()


async def defect_receive_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    photo_file_id = update.message.photo[-1].file_id if update.message.photo else None

    batch_id = context.user_data["def_batch_id"]
    batch_num = context.user_data["def_batch_num"]
    defect_type = context.user_data["defect_type"]
    defect_qty = context.user_data["defect_qty"]

    _save_defect(batch_id, defect_type, defect_qty, update.effective_user.id, photo_file_id)
    insert_operation(batch_id, "ADD_DEFECT", update.effective_user.id, f"type={defect_type};qty={defect_qty}")

    await update.message.reply_text(
        "Брак зафиксирован.\n\n"
        f"Партия: {batch_num}\n"
        f"Тип: {defect_type}\n"
        f"Количество: {defect_qty} ед.\n"
        f"Фото: {'приложено' if photo_file_id else 'не приложено'}",
        reply_markup=menu_only_kb(),
    )
    context.user_data.clear()
    return ConversationHandler.END


async def defect_skip_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    batch_id = context.user_data["def_batch_id"]
    batch_num = context.user_data["def_batch_num"]
    defect_type = context.user_data["defect_type"]
    defect_qty = context.user_data["defect_qty"]

    _save_defect(batch_id, defect_type, defect_qty, update.effective_user.id, None)
    insert_operation(batch_id, "ADD_DEFECT", update.effective_user.id, f"type={defect_type};qty={defect_qty}")

    await q.edit_message_text(
        "Брак зафиксирован.\n\n"
        f"Партия: {batch_num}\n"
        f"Тип: {defect_type}\n"
        f"Количество: {defect_qty} ед.\n"
        "Фото: не приложено",
        reply_markup=menu_only_kb(),
    )
    context.user_data.clear()
    return ConversationHandler.END


async def approve_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    batches = list_batches_by_status(("На проверке",), limit=8)
    if not batches:
        await q.edit_message_text("Нет партий на проверке.", reply_markup=menu_only_kb())
        return ConversationHandler.END

    context.user_data["app_batches"] = [(b["id"], b["batch_number"], b["product_name"]) for b in batches]

    buttons = []
    for i, (_, bn, pn) in enumerate(context.user_data["app_batches"]):
        short = pn[:20] + ("..." if len(pn) > 20 else "")
        buttons.append([InlineKeyboardButton(f"{bn}: {short}", callback_data=f"app:{i}")])
    buttons.append([InlineKeyboardButton("Меню", callback_data="menu")])

    await q.edit_message_text("ОДОБРЕНИЕ\n\nВыберите партию:", reply_markup=InlineKeyboardMarkup(buttons))
    return APPROVE_PICK_BATCH


async def approve_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    idx = int(q.data.split(":")[1])
    batch_id, bn, pn = context.user_data["app_batches"][idx]

    conn = db()
    c = conn.cursor()
    c.execute(
        "UPDATE batches SET status='Одобрено', inspector_id=?, inspection_date=? WHERE id=?",
        (update.effective_user.id, datetime.now().strftime("%Y-%m-%d"), batch_id),
    )
    conn.commit()
    conn.close()

    insert_operation(batch_id, "APPROVE", update.effective_user.id, "")

    await q.edit_message_text(
        f"Партия одобрена.\n\nНомер: {bn}\nТовар: {pn}\nСтатус: Одобрено",
        reply_markup=menu_only_kb(),
    )
    context.user_data.clear()
    return ConversationHandler.END



async def defect_log(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    conn = db()
    c = conn.cursor()
    c.execute(
        """
        SELECT d.defect_type, d.quantity, d.detection_date, b.batch_number
        FROM defects d
        JOIN batches b ON d.batch_id = b.id
        ORDER BY d.detection_date DESC, d.id DESC
        LIMIT 10
        """
    )
    rows = c.fetchall()
    conn.close()

    if not rows:
        text = "Журнал брака пуст."
    else:
        text = "Журнал брака (последние 10):\n"
        for r in rows:
            text += f"- {r['batch_number']}: {r['defect_type']} — {r['quantity']} ед. ({r['detection_date']})\n"

    await q.edit_message_text(text, reply_markup=menu_only_kb())
    return ConversationHandler.END



async def defect_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    conn = db()
    c = conn.cursor()

    c.execute("SELECT COALESCE(SUM(quantity),0) AS total FROM defects")
    total = c.fetchone()["total"]

    c.execute(
        """
        SELECT defect_type, SUM(quantity) AS qty
        FROM defects
        GROUP BY defect_type
        ORDER BY qty DESC
        LIMIT 5
        """
    )
    top = c.fetchall()
    conn.close()

    text = f"Статистика по браку\n\nВсего брака: {total} ед.\n\n"
    if top:
        text += "Топ-5 типов брака:\n"
        for i, r in enumerate(top, 1):
            text += f"{i}. {r['defect_type']}: {r['qty']} ед.\n"

    await q.edit_message_text(text, reply_markup=menu_only_kb())
    return ConversationHandler.END



async def rework_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    batches = list_batches_by_status(("На проверке",), limit=8)
    if not batches:
        await q.edit_message_text("Нет партий для возврата.", reply_markup=menu_only_kb())
        return ConversationHandler.END

    context.user_data["rw_batches"] = [(b["id"], b["batch_number"], b["product_name"]) for b in batches]

    buttons = []
    for i, (_, bn, pn) in enumerate(context.user_data["rw_batches"]):
        short = pn[:20] + ("..." if len(pn) > 20 else "")
        buttons.append([InlineKeyboardButton(f"{bn}: {short}", callback_data=f"rw:{i}")])
    buttons.append([InlineKeyboardButton("Меню", callback_data="menu")])

    await q.edit_message_text("ВЕРНУТЬ НА ДОРАБОТКУ\n\nВыберите партию:", reply_markup=InlineKeyboardMarkup(buttons))
    return REWORK_PICK_BATCH


async def rework_pick_batch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    idx = int(q.data.split(":")[1])
    batch_id, bn, pn = context.user_data["rw_batches"][idx]
    context.user_data["rw_batch_id"] = batch_id
    context.user_data["rw_batch_num"] = bn
    context.user_data["rw_product_name"] = pn

    await q.edit_message_text(
        f"Партия: {bn}\nТовар: {pn}\n\nВведите причину возврата:",
        reply_markup=cancel_kb(),
    )
    return REWORK_INPUT_REASON


async def rework_input_reason(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    reason = update.message.text.strip()
    if len(reason) < 3:
        await update.message.reply_text("Введите причину (минимум 3 символа):", reply_markup=cancel_kb())
        return REWORK_INPUT_REASON

    batch_id = context.user_data["rw_batch_id"]
    bn = context.user_data["rw_batch_num"]
    pn = context.user_data["rw_product_name"]

    conn = db()
    c = conn.cursor()
    c.execute(
        "UPDATE batches SET status='На доработке', notes=?, inspector_id=?, inspection_date=? WHERE id=?",
        (reason, update.effective_user.id, datetime.now().strftime("%Y-%m-%d"), batch_id),
    )
    conn.commit()
    conn.close()

    insert_operation(batch_id, "REWORK", update.effective_user.id, reason)

    await update.message.reply_text(
        f"Партия возвращена на доработку.\n\nНомер: {bn}\nТовар: {pn}\nПричина: {reason}",
        reply_markup=menu_only_kb(),
    )
    context.user_data.clear()
    return ConversationHandler.END



async def photo_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    batches = list_batches_with_defects(limit=8)
    if not batches:
        await q.edit_message_text("Нет партий с зафиксированным браком.", reply_markup=menu_only_kb())
        return ConversationHandler.END

    context.user_data["ph_batches"] = [(b["id"], b["batch_number"], b["product_name"]) for b in batches]

    buttons = []
    for i, (_, bn, pn) in enumerate(context.user_data["ph_batches"]):
        short = pn[:20] + ("..." if len(pn) > 20 else "")
        buttons.append([InlineKeyboardButton(f"{bn}: {short}", callback_data=f"ph:{i}")])
    buttons.append([InlineKeyboardButton("Меню", callback_data="menu")])

    await q.edit_message_text("ПРИЛОЖИТЬ ФОТО БРАКА\n\nВыберите партию:", reply_markup=InlineKeyboardMarkup(buttons))
    return PHOTO_PICK_BATCH


async def photo_pick_batch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    idx = int(q.data.split(":")[1])
    batch_id, bn, pn = context.user_data["ph_batches"][idx]
    context.user_data["ph_batch_id"] = batch_id
    context.user_data["ph_batch_num"] = bn

    await q.edit_message_text(
        f"Партия: {bn}\nТовар: {pn}\n\nОтправьте фотографию:",
        reply_markup=cancel_kb(),
    )
    return PHOTO_WAIT_PHOTO


async def photo_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message.photo:
        await update.message.reply_text("Отправьте фотографию (не текст).", reply_markup=cancel_kb())
        return PHOTO_WAIT_PHOTO

    photo_file_id = update.message.photo[-1].file_id
    batch_id = context.user_data["ph_batch_id"]
    bn = context.user_data["ph_batch_num"]

    # Привяжем к последнему дефекту партии
    conn = db()
    c = conn.cursor()
    c.execute(
        """
        SELECT id FROM defects
        WHERE batch_id=?
        ORDER BY detection_date DESC, id DESC
        LIMIT 1
        """,
        (batch_id,),
    )
    row = c.fetchone()
    if row:
        defect_id = row["id"]
        c.execute("UPDATE defects SET photo_file_id=? WHERE id=?", (photo_file_id, defect_id))
        conn.commit()
        insert_operation(batch_id, "ATTACH_PHOTO", update.effective_user.id, f"defect_id={defect_id}")
        msg = f"Фото сохранено и прикреплено к партии {bn}."
    else:
        msg = f"У партии {bn} нет записей о дефектах. Сначала зафиксируйте брак."

    conn.close()

    await update.message.reply_text(msg, reply_markup=menu_only_kb())
    context.user_data.clear()
    return ConversationHandler.END


STATUS_CODES = [
    ("pending", "На проверке"),
    ("approved", "Одобрено"),
    ("defect", "Брак"),
    ("rework", "На доработке"),
]
CODE_TO_LABEL = {c: l for c, l in STATUS_CODES}


async def status_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    batches = list_recent_batches(limit=5)
    if not batches:
        await q.edit_message_text("Нет партий.", reply_markup=menu_only_kb())
        return ConversationHandler.END

    context.user_data["st_batches"] = [(b["id"], b["batch_number"], b["status"]) for b in batches]

    buttons = []
    for i, (_, bn, st) in enumerate(context.user_data["st_batches"]):
        buttons.append([InlineKeyboardButton(f"{bn} ({st})", callback_data=f"st:{i}")])
    buttons.append([InlineKeyboardButton("Меню", callback_data="menu")])

    await q.edit_message_text("ИЗМЕНИТЬ СТАТУС\n\nВыберите партию:", reply_markup=InlineKeyboardMarkup(buttons))
    return STATUS_PICK_BATCH


async def status_pick_batch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    idx = int(q.data.split(":")[1])
    batch_id, bn, st = context.user_data["st_batches"][idx]
    context.user_data["st_batch_id"] = batch_id
    context.user_data["st_batch_num"] = bn

    buttons = [[InlineKeyboardButton(label, callback_data=f"stnew:{code}")] for code, label in STATUS_CODES]
    buttons.append([InlineKeyboardButton("Меню", callback_data="menu")])

    await q.edit_message_text(
        f"Партия: {bn}\nТекущий статус: {st}\n\nВыберите новый статус:",
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    return STATUS_PICK_NEW


async def status_pick_new(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    await q.answer()

    code = q.data.split(":")[1]
    new_status = CODE_TO_LABEL.get(code)
    if not new_status:
        await q.edit_message_text("Некорректный статус.", reply_markup=menu_only_kb())
        return ConversationHandler.END

    batch_id = context.user_data["st_batch_id"]
    bn = context.user_data["st_batch_num"]

    conn = db()
    c = conn.cursor()
    c.execute("UPDATE batches SET status=? WHERE id=?", (new_status, batch_id))
    conn.commit()
    conn.close()

    insert_operation(batch_id, "CHANGE_STATUS", update.effective_user.id, f"status={new_status}")

    await q.edit_message_text(
        f"Статус изменён.\n\nПартия: {bn}\nНовый статус: {new_status}",
        reply_markup=menu_only_kb(),
    )
    context.user_data.clear()
    return ConversationHandler.END

#callbacking емае

async def go_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await main_menu(update, context)


def build_app() -> Application:
    app = Application.builder().token(TOKEN).build()

    conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(scan_start, pattern="^scan$"),
            CallbackQueryHandler(defect_start, pattern="^defect$"),
            CallbackQueryHandler(approve_start, pattern="^approve$"),
            CallbackQueryHandler(rework_start, pattern="^rework$"),
            CallbackQueryHandler(photo_start, pattern="^photo$"),
            CallbackQueryHandler(defect_log, pattern="^log$"),
            CallbackQueryHandler(defect_stats, pattern="^stats$"),
            CallbackQueryHandler(status_start, pattern="^status$"),
        ],
        states={
            # scan
            SCAN_BATCH_NUMBER: [MessageHandler(filters.TEXT & ~filters.COMMAND, scan_process_number)],
            NEW_BATCH_PRODUCT: [MessageHandler(filters.TEXT & ~filters.COMMAND, scan_new_product)],
            NEW_BATCH_QTY: [MessageHandler(filters.TEXT & ~filters.COMMAND, scan_new_qty)],

            # defect
            DEFECT_PICK_BATCH: [
                CallbackQueryHandler(defect_pick_batch, pattern=r"^defpick:\d+$"),
                CallbackQueryHandler(defect_start, pattern="^defect$"),
            ],
            DEFECT_PICK_TYPE: [
                CallbackQueryHandler(defect_pick_type, pattern=r"^dtype:"),
                CallbackQueryHandler(defect_start, pattern="^defect$"),
            ],
            DEFECT_INPUT_QTY: [MessageHandler(filters.TEXT & ~filters.COMMAND, defect_input_qty)],
            DEFECT_WAIT_PHOTO: [
                MessageHandler(filters.PHOTO, defect_receive_photo),
                CallbackQueryHandler(defect_skip_photo, pattern="^defskipphoto$"),
            ],

            # approve
            APPROVE_PICK_BATCH: [CallbackQueryHandler(approve_process, pattern=r"^app:\d+$")],

            # rework
            REWORK_PICK_BATCH: [CallbackQueryHandler(rework_pick_batch, pattern=r"^rw:\d+$")],
            REWORK_INPUT_REASON: [MessageHandler(filters.TEXT & ~filters.COMMAND, rework_input_reason)],

            # photo attach
            PHOTO_PICK_BATCH: [CallbackQueryHandler(photo_pick_batch, pattern=r"^ph:\d+$")],
            PHOTO_WAIT_PHOTO: [MessageHandler(filters.PHOTO, photo_receive)],

            # status
            STATUS_PICK_BATCH: [CallbackQueryHandler(status_pick_batch, pattern=r"^st:\d+$")],
            STATUS_PICK_NEW: [CallbackQueryHandler(status_pick_new, pattern=r"^stnew:")],
        },
        fallbacks=[
            CallbackQueryHandler(go_menu, pattern="^menu$"),
            CommandHandler("start", start),
        ],
        allow_reentry=True,
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(conv)
    app.add_handler(CallbackQueryHandler(go_menu, pattern="^menu$"))
    return app


if __name__ == "__main__":

    init_db(drop=True)
    seed_test_data()

    application = build_app()
    application.run_polling()
