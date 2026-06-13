"""
МАСТЕРОК — маркетплейс строительных и ремонтных услуг.
Модель: мастера платят подписку, клиенты — бесплатно.

Что исправлено по сравнению с исходным MVP и что добавлено — см. README.md.
Главное:
  • реальные платежи: Telegram Payments (ЮKassa, рубли) + Telegram Stars (XTR);
  • исправлен баг с телефоном (мастеру слали его собственный номер);
  • исправлено сравнение дат подписки (ISO-формат, единый сепаратор);
  • убраны «мёртвые» кнопки, добавлены недостающие обработчики;
  • триал больше не выдаётся бесконечно;
  • курсор читается до закрытия соединения.
"""

import asyncio
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from typing import Optional

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, LabeledPrice, PreCheckoutQuery,
    ReplyKeyboardMarkup, ReplyKeyboardRemove,
)

import config

# ==================== ЛОГИРОВАНИЕ ====================
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# ==================== БАЗА ДАННЫХ ====================
class Database:
    def __init__(self, db_path: str = config.DB_PATH):
        self.db_path = db_path
        self.init_db()

    def get_conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row  # позволяет обращаться по имени столбца
        return conn

    @staticmethod
    def _row_to_dict(row) -> Optional[dict]:
        return dict(row) if row is not None else None

    @staticmethod
    def _rows_to_list(rows) -> list:
        return [dict(r) for r in rows]

    def init_db(self):
        conn = self.get_conn()
        cur = conn.cursor()

        cur.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                phone TEXT,
                role TEXT DEFAULT 'client',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cur.execute('''
            CREATE TABLE IF NOT EXISTS masters (
                user_id INTEGER PRIMARY KEY,
                specialization TEXT,
                city TEXT,
                description TEXT,
                portfolio_photos TEXT,
                price_range TEXT,
                phone TEXT,
                is_verified INTEGER DEFAULT 0,
                rating REAL DEFAULT 0,
                reviews_count INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        ''')

        cur.execute('''
            CREATE TABLE IF NOT EXISTS subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                plan_type TEXT,
                start_date TEXT,
                end_date TEXT,
                is_active INTEGER DEFAULT 1,
                is_trial INTEGER DEFAULT 0,
                trial_used INTEGER DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        ''')

        cur.execute('''
            CREATE TABLE IF NOT EXISTS subscription_declines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                plan_type TEXT,
                declined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                discount_used INTEGER DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        ''')

        cur.execute('''
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                plan_type TEXT,
                method TEXT,
                amount INTEGER,
                currency TEXT,
                telegram_charge_id TEXT,
                provider_charge_id TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        ''')

        cur.execute('''
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id INTEGER,
                title TEXT,
                description TEXT,
                specialization TEXT,
                city TEXT,
                budget TEXT,
                timeframe TEXT,
                photos TEXT,
                status TEXT DEFAULT 'open',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (client_id) REFERENCES users(user_id)
            )
        ''')

        cur.execute('''
            CREATE TABLE IF NOT EXISTS responses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER,
                master_id INTEGER,
                price TEXT,
                comment TEXT,
                status TEXT DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (order_id) REFERENCES orders(id),
                FOREIGN KEY (master_id) REFERENCES users(user_id)
            )
        ''')

        cur.execute('''
            CREATE TABLE IF NOT EXISTS reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER,
                client_id INTEGER,
                master_id INTEGER,
                rating INTEGER,
                text TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (order_id) REFERENCES orders(id)
            )
        ''')

        conn.commit()
        conn.close()
        logger.info("Database initialized")

    # ---------- пользователи ----------
    def get_user(self, user_id: int) -> Optional[dict]:
        conn = self.get_conn()
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        conn.close()
        return self._row_to_dict(row)

    def create_user(self, user_id: int, username: str, full_name: str, role: str = 'client'):
        conn = self.get_conn()
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id, username, full_name, role) VALUES (?, ?, ?, ?)",
            (user_id, username, full_name, role),
        )
        conn.commit()
        conn.close()

    def update_user_role(self, user_id: int, role: str):
        conn = self.get_conn()
        conn.execute("UPDATE users SET role = ? WHERE user_id = ?", (role, user_id))
        conn.commit()
        conn.close()

    # ---------- мастера ----------
    def create_master(self, user_id, specialization, city, description, portfolio, price_range, phone):
        conn = self.get_conn()
        conn.execute('''
            INSERT OR REPLACE INTO masters
            (user_id, specialization, city, description, portfolio_photos, price_range, phone)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (user_id, specialization, city, description, portfolio, price_range, phone))
        conn.commit()
        conn.close()

    def get_master(self, user_id: int) -> Optional[dict]:
        conn = self.get_conn()
        row = conn.execute("SELECT * FROM masters WHERE user_id = ?", (user_id,)).fetchone()
        conn.close()
        return self._row_to_dict(row)

    def get_masters_by_city_and_spec(self, city: str, specialization: str) -> list:
        conn = self.get_conn()
        rows = conn.execute('''
            SELECT m.*, u.username, u.full_name
            FROM masters m
            JOIN users u ON m.user_id = u.user_id
            WHERE m.city = ? AND m.specialization = ? AND m.status = 'active'
        ''', (city, specialization)).fetchall()
        conn.close()
        return self._rows_to_list(rows)

    # ---------- подписки ----------
    def create_subscription(self, user_id: int, plan_type: str, is_trial: bool = False, days: int = 30):
        conn = self.get_conn()
        start = datetime.now()
        end = start + timedelta(days=days)
        # деактивируем прежние подписки, чтобы активной была только одна
        conn.execute("UPDATE subscriptions SET is_active = 0 WHERE user_id = ?", (user_id,))
        conn.execute('''
            INSERT INTO subscriptions (user_id, plan_type, start_date, end_date, is_active, is_trial, trial_used)
            VALUES (?, ?, ?, ?, 1, ?, ?)
        ''', (user_id, plan_type, start.isoformat(), end.isoformat(), int(is_trial), int(is_trial)))
        conn.commit()
        conn.close()

    def get_active_subscription(self, user_id: int) -> Optional[dict]:
        conn = self.get_conn()
        now = datetime.now().isoformat()
        row = conn.execute('''
            SELECT * FROM subscriptions
            WHERE user_id = ? AND is_active = 1 AND end_date > ?
            ORDER BY end_date DESC LIMIT 1
        ''', (user_id, now)).fetchone()
        conn.close()
        return self._row_to_dict(row)

    def has_used_trial(self, user_id: int) -> bool:
        conn = self.get_conn()
        n = conn.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE user_id = ? AND trial_used = 1", (user_id,)
        ).fetchone()[0]
        conn.close()
        return n > 0

    def has_declined(self, user_id: int) -> bool:
        conn = self.get_conn()
        n = conn.execute(
            "SELECT COUNT(*) FROM subscription_declines WHERE user_id = ? AND discount_used = 0", (user_id,)
        ).fetchone()[0]
        conn.close()
        return n > 0

    def use_discount(self, user_id: int):
        conn = self.get_conn()
        conn.execute("UPDATE subscription_declines SET discount_used = 1 WHERE user_id = ?", (user_id,))
        conn.commit()
        conn.close()

    def record_decline(self, user_id: int, plan_type: str = "unknown"):
        conn = self.get_conn()
        # не плодим записи: одна незакрытая запись на пользователя
        existing = conn.execute(
            "SELECT COUNT(*) FROM subscription_declines WHERE user_id = ? AND discount_used = 0", (user_id,)
        ).fetchone()[0]
        if existing == 0:
            conn.execute(
                "INSERT INTO subscription_declines (user_id, plan_type) VALUES (?, ?)", (user_id, plan_type)
            )
            conn.commit()
        conn.close()

    # ---------- платежи ----------
    def record_payment(self, user_id, plan_type, method, amount, currency, tg_charge_id, provider_charge_id):
        conn = self.get_conn()
        conn.execute('''
            INSERT INTO payments (user_id, plan_type, method, amount, currency,
                                  telegram_charge_id, provider_charge_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (user_id, plan_type, method, amount, currency, tg_charge_id, provider_charge_id))
        conn.commit()
        conn.close()

    # ---------- заявки ----------
    def create_order(self, client_id, title, description, specialization, city, budget, timeframe, photos='[]') -> int:
        conn = self.get_conn()
        cur = conn.execute('''
            INSERT INTO orders (client_id, title, description, specialization, city, budget, timeframe, photos)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (client_id, title, description, specialization, city, budget, timeframe, photos))
        order_id = cur.lastrowid
        conn.commit()
        conn.close()
        return order_id

    def get_order(self, order_id: int) -> Optional[dict]:
        conn = self.get_conn()
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        conn.close()
        return self._row_to_dict(row)

    def get_open_orders_for_master(self, city: str, specialization: str) -> list:
        conn = self.get_conn()
        rows = conn.execute('''
            SELECT o.*, u.username, u.full_name AS client_name
            FROM orders o
            JOIN users u ON o.client_id = u.user_id
            WHERE o.city = ? AND o.specialization = ? AND o.status = 'open'
            ORDER BY o.created_at DESC
        ''', (city, specialization)).fetchall()
        conn.close()
        return self._rows_to_list(rows)

    def create_response(self, order_id, master_id, price, comment):
        conn = self.get_conn()
        conn.execute('''
            INSERT INTO responses (order_id, master_id, price, comment) VALUES (?, ?, ?, ?)
        ''', (order_id, master_id, price, comment))
        conn.commit()
        conn.close()

    def get_responses_for_order(self, order_id: int) -> list:
        conn = self.get_conn()
        rows = conn.execute('''
            SELECT r.*, u.username, u.full_name, m.rating, m.reviews_count
            FROM responses r
            JOIN users u ON r.master_id = u.user_id
            JOIN masters m ON r.master_id = m.user_id
            WHERE r.order_id = ?
            ORDER BY r.created_at
        ''', (order_id,)).fetchall()
        conn.close()
        return self._rows_to_list(rows)

    def accept_response(self, response_id: int) -> Optional[dict]:
        conn = self.get_conn()
        conn.execute("UPDATE responses SET status = 'accepted' WHERE id = ?", (response_id,))
        conn.execute('''
            UPDATE orders SET status = 'in_progress'
            WHERE id = (SELECT order_id FROM responses WHERE id = ?)
        ''', (response_id,))
        # сразу достаём все контакты в одном соединении (исправление бага с телефоном)
        row = conn.execute('''
            SELECT r.master_id, r.order_id, o.client_id,
                   mu.full_name AS master_name, m.phone AS master_phone, mu.username AS master_username,
                   cu.full_name AS client_name, cu.username AS client_username, cu.phone AS client_phone
            FROM responses r
            JOIN orders o ON r.order_id = o.id
            JOIN users mu ON r.master_id = mu.user_id
            JOIN masters m ON r.master_id = m.user_id
            JOIN users cu ON o.client_id = cu.user_id
            WHERE r.id = ?
        ''', (response_id,)).fetchone()
        conn.commit()
        conn.close()
        return self._row_to_dict(row)

    # ---------- отзывы ----------
    def create_review(self, order_id, client_id, master_id, rating, text):
        conn = self.get_conn()
        conn.execute('''
            INSERT INTO reviews (order_id, client_id, master_id, rating, text)
            VALUES (?, ?, ?, ?, ?)
        ''', (order_id, client_id, master_id, rating, text))
        conn.execute('''
            UPDATE masters SET
                rating = (SELECT AVG(rating) FROM reviews WHERE master_id = ?),
                reviews_count = (SELECT COUNT(*) FROM reviews WHERE master_id = ?)
            WHERE user_id = ?
        ''', (master_id, master_id, master_id))
        conn.commit()
        conn.close()

    def get_master_reviews(self, master_id: int, limit: int = 10) -> list:
        conn = self.get_conn()
        rows = conn.execute('''
            SELECT r.rating, r.text, r.created_at, u.full_name
            FROM reviews r
            JOIN users u ON r.client_id = u.user_id
            WHERE r.master_id = ?
            ORDER BY r.created_at DESC LIMIT ?
        ''', (master_id, limit)).fetchall()
        conn.close()
        return self._rows_to_list(rows)

    def get_master_response_stats(self, master_id: int) -> tuple:
        conn = self.get_conn()
        total = conn.execute(
            "SELECT COUNT(*) FROM responses WHERE master_id = ?", (master_id,)).fetchone()[0]
        accepted = conn.execute(
            "SELECT COUNT(*) FROM responses WHERE master_id = ? AND status = 'accepted'", (master_id,)
        ).fetchone()[0]
        conn.close()
        return total, accepted

    def get_client_orders(self, client_id: int, limit: int = 5) -> list:
        conn = self.get_conn()
        rows = conn.execute('''
            SELECT id, title, city, status, created_at FROM orders
            WHERE client_id = ? ORDER BY created_at DESC LIMIT ?
        ''', (client_id, limit)).fetchall()
        conn.close()
        return self._rows_to_list(rows)

    # ---------- админка ----------
    def get_stats(self) -> dict:
        conn = self.get_conn()
        s = {}
        s['clients'] = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'client'").fetchone()[0]
        s['masters'] = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'master'").fetchone()[0]
        s['orders'] = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        s['open_orders'] = conn.execute("SELECT COUNT(*) FROM orders WHERE status = 'open'").fetchone()[0]
        now = datetime.now().isoformat()
        s['active_subscriptions'] = conn.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE is_active = 1 AND end_date > ?", (now,)
        ).fetchone()[0]
        s['trial_users'] = conn.execute(
            "SELECT COUNT(DISTINCT user_id) FROM subscriptions WHERE is_trial = 1").fetchone()[0]
        s['revenue'] = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE currency = 'RUB'").fetchone()[0]
        conn.close()
        return s

    def get_recent_users(self, limit: int = 20) -> list:
        conn = self.get_conn()
        rows = conn.execute(
            "SELECT user_id, full_name, role, created_at FROM users ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        conn.close()
        return self._rows_to_list(rows)

    def get_recent_orders(self, limit: int = 10) -> list:
        conn = self.get_conn()
        rows = conn.execute('''
            SELECT o.id, o.title, o.city, o.status, u.full_name AS client
            FROM orders o JOIN users u ON o.client_id = u.user_id
            ORDER BY o.created_at DESC LIMIT ?
        ''', (limit,)).fetchall()
        conn.close()
        return self._rows_to_list(rows)


db = Database()


# ==================== FSM ====================
class Registration(StatesGroup):
    role = State()


class MasterProfile(StatesGroup):
    specialization = State()
    city = State()
    description = State()
    price_range = State()
    phone = State()
    portfolio = State()
    confirm = State()


class OrderCreate(StatesGroup):
    specialization = State()
    city = State()
    title = State()
    description = State()
    budget = State()
    timeframe = State()
    photos = State()


class ResponseCreate(StatesGroup):
    price = State()
    comment = State()


class ReviewCreate(StatesGroup):
    rating = State()
    text = State()


# ==================== КЛАВИАТУРЫ ====================
def main_menu_client():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🔍 Найти мастера")],
        [KeyboardButton(text="📋 Мои заявки"), KeyboardButton(text="👤 Профиль")],
        [KeyboardButton(text="❓ Помощь")],
    ], resize_keyboard=True)


def main_menu_master():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📥 Новые заявки")],
        [KeyboardButton(text="📊 Моя статистика"), KeyboardButton(text="⭐ Мои отзывы")],
        [KeyboardButton(text="👤 Профиль"), KeyboardButton(text="💳 Подписка")],
    ], resize_keyboard=True)


def main_menu_admin():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📊 Статистика")],
        [KeyboardButton(text="👥 Пользователи"), KeyboardButton(text="📋 Заявки")],
    ], resize_keyboard=True)


def role_keyboard():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🔨 Я мастер (ищу заказы)")],
        [KeyboardButton(text="🏠 Я клиент (ищу мастера)")],
    ], resize_keyboard=True, one_time_keyboard=True)


def cities_keyboard():
    kb = [[KeyboardButton(text=c)] for c in config.CITIES]
    kb.append([KeyboardButton(text="◀️ Назад")])
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def specs_keyboard():
    kb = []
    for i in range(0, len(config.SPECIALIZATIONS), 2):
        row = [KeyboardButton(text=config.SPECIALIZATIONS[i])]
        if i + 1 < len(config.SPECIALIZATIONS):
            row.append(KeyboardButton(text=config.SPECIALIZATIONS[i + 1]))
        kb.append(row)
    kb.append([KeyboardButton(text="◀️ Назад")])
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def subscription_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"📅 Месяц — {config.PRICE_MONTHLY}₽", callback_data="sub_monthly")],
        [InlineKeyboardButton(text=f"🗓 Год — {config.PRICE_YEARLY}₽", callback_data="sub_yearly")],
        [InlineKeyboardButton(text="❓ Подробнее о тарифах", callback_data="sub_info")],
    ])


def discount_subscription_keyboard():
    d = (100 - config.DISCOUNT_PERCENT) / 100
    pm, py = int(config.PRICE_MONTHLY * d), int(config.PRICE_YEARLY * d)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🔥 Месяц — {pm}₽ (-{config.DISCOUNT_PERCENT}%)",
                              callback_data="sub_monthly_discount")],
        [InlineKeyboardButton(text=f"🔥 Год — {py}₽ (-{config.DISCOUNT_PERCENT}%)",
                              callback_data="sub_yearly_discount")],
        [InlineKeyboardButton(text="❓ Подробнее о тарифах", callback_data="sub_info")],
    ])


def payment_method_keyboard(plan: str, discount: bool = False):
    suffix = "_discount" if discount else ""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 Картой (ЮKassa)", callback_data=f"pay_card_{plan}{suffix}")],
        [InlineKeyboardButton(text="⭐ Telegram Stars", callback_data=f"pay_stars_{plan}{suffix}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="pay_back")],
    ])


def yes_no_keyboard():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="✅ Да"), KeyboardButton(text="❌ Нет")]],
                               resize_keyboard=True, one_time_keyboard=True)


def rating_keyboard():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="⭐"), KeyboardButton(text="⭐⭐")],
        [KeyboardButton(text="⭐⭐⭐"), KeyboardButton(text="⭐⭐⭐⭐")],
        [KeyboardButton(text="⭐⭐⭐⭐⭐")],
    ], resize_keyboard=True, one_time_keyboard=True)


# ==================== БОТ ====================
bot = Bot(
    token=config.BOT_TOKEN,
    proxy="socks5://51.83.140.52:1080"
)
dp = Dispatcher(storage=MemoryStorage())


# ==================== ПЛАТЕЖИ (логика) ====================
def _plan_days(plan: str) -> int:
    return 365 if plan == "yearly" else 30


def _plan_price_rub(plan: str, discount: bool) -> int:
    base = config.PRICE_YEARLY if plan == "yearly" else config.PRICE_MONTHLY
    if discount:
        base = int(base * (100 - config.DISCOUNT_PERCENT) / 100)
    return base


def _plan_price_stars(plan: str, discount: bool) -> int:
    base = config.PRICE_YEARLY_STARS if plan == "yearly" else config.PRICE_MONTHLY_STARS
    if discount:
        base = int(base * (100 - config.DISCOUNT_PERCENT) / 100)
    return max(1, base)


def _plan_name(plan: str) -> str:
    return "Годовая" if plan == "yearly" else "Месячная"


async def send_subscription_invoice(chat_id: int, method: str, plan: str, discount: bool):
    """method: 'card' (ЮKassa, RUB) или 'stars' (XTR)."""
    disc_tag = "disc" if discount else "full"
    payload = f"sub:{plan}:{method}:{disc_tag}"
    title = f"Подписка «Мастерок» — {_plan_name(plan)}"
    description = (
        "Доступ к заявкам клиентов, безлимитные отклики, профиль в каталоге. "
        f"Срок: {_plan_days(plan)} дн."
    )

    if method == "card":
        if not config.YOOKASSA_PROVIDER_TOKEN:
            await bot.send_message(
                chat_id,
                "💳 Оплата картой пока не настроена администратором. "
                "Попробуйте оплату через ⭐ Telegram Stars.",
            )
            return
        amount = _plan_price_rub(plan, discount)
        await bot.send_invoice(
            chat_id=chat_id,
            title=title,
            description=description,
            payload=payload,
            provider_token=config.YOOKASSA_PROVIDER_TOKEN,
            currency=config.CURRENCY,
            prices=[LabeledPrice(label=f"{_plan_name(plan)} подписка", amount=amount * 100)],  # в копейках
        )
    else:  # stars
        amount = _plan_price_stars(plan, discount)
        await bot.send_invoice(
            chat_id=chat_id,
            title=title,
            description=description,
            payload=payload,
            provider_token="",          # для Stars токен пустой
            currency="XTR",             # валюта Telegram Stars
            prices=[LabeledPrice(label=f"{_plan_name(plan)} подписка", amount=amount)],
        )


# ==================== /start ====================
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    user = db.get_user(message.from_user.id)

    if not user:
        db.create_user(message.from_user.id, message.from_user.username or "", message.from_user.full_name)
        await message.answer(
            "👋 Добро пожаловать в *Мастерок*!\n\n"
            "Здесь клиенты находят проверенных мастеров, "
            "а мастера — стабильный поток заказов.\n\nКто вы?",
            parse_mode="Markdown", reply_markup=role_keyboard(),
        )
        await state.set_state(Registration.role)
        return

    if user['role'] == 'master':
        master = db.get_master(message.from_user.id)
        if not master:
            await message.answer("👋 Продолжим регистрацию мастера!\n\nВыберите специализацию:",
                                 reply_markup=specs_keyboard())
            await state.set_state(MasterProfile.specialization)
            return

        sub = db.get_active_subscription(message.from_user.id)
        if sub:
            await message.answer(
                f"👋 С возвращением, мастер!\n\n"
                f"📅 Тариф: {_plan_name(sub['plan_type'])}\n"
                f"Активна до: {sub['end_date'][:10]}",
                reply_markup=main_menu_master(),
            )
        elif not db.has_used_trial(message.from_user.id):
            await message.answer(
                f"🎁 *Первый месяц бесплатно!*\n\n"
                f"Активируем пробный период на {config.TRIAL_DAYS} дней?",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🎁 Активировать пробный период", callback_data="activate_trial")],
                ]),
            )
        elif db.has_declined(message.from_user.id):
            await message.answer(
                "👋 С возвращением!\n\n🔥 *Специальное предложение!*\n"
                f"Получите скидку *{config.DISCOUNT_PERCENT}%* на следующую подписку!\n\nВыберите тариф:",
                parse_mode="Markdown", reply_markup=discount_subscription_keyboard(),
            )
        else:
            db.record_decline(message.from_user.id)  # зафиксируем — в следующий раз будет скидка
            await message.answer(
                "👋 С возвращением!\n\n⏰ Ваша подписка истекла. "
                "Чтобы продолжить получать заявки, выберите тариф:",
                reply_markup=subscription_keyboard(),
            )
    else:
        await message.answer("👋 С возвращением!\n\nЧем могу помочь?", reply_markup=main_menu_client())


@dp.message(Registration.role)
async def process_role(message: types.Message, state: FSMContext):
    if message.text == "🔨 Я мастер (ищу заказы)":
        db.update_user_role(message.from_user.id, 'master')
        await message.answer("Отлично! Давайте создадим ваш профиль.\n\nВыберите специализацию:",
                             reply_markup=specs_keyboard())
        await state.set_state(MasterProfile.specialization)
    elif message.text == "🏠 Я клиент (ищу мастера)":
        db.update_user_role(message.from_user.id, 'client')
        await message.answer(
            "Отлично! Теперь вы можете:\n"
            "• Создавать заявки на работы\n• Получать отклики от мастеров\n"
            "• Сравнивать цены и выбирать лучших\n\nЧем могу помочь?",
            reply_markup=main_menu_client(),
        )
        await state.clear()
    else:
        await message.answer("Пожалуйста, выберите вариант из меню.")


# ==================== РЕГИСТРАЦИЯ МАСТЕРА ====================
@dp.message(MasterProfile.specialization)
async def process_spec(message: types.Message, state: FSMContext):
    if message.text == "◀️ Назад":
        await message.answer("Кто вы?", reply_markup=role_keyboard())
        await state.set_state(Registration.role)
        return
    if message.text not in config.SPECIALIZATIONS:
        await message.answer("Пожалуйста, выберите специализацию из списка.")
        return
    await state.update_data(specialization=message.text)
    await message.answer("Выберите ваш основной город работы:", reply_markup=cities_keyboard())
    await state.set_state(MasterProfile.city)


@dp.message(MasterProfile.city)
async def process_city(message: types.Message, state: FSMContext):
    if message.text == "◀️ Назад":
        await message.answer("Выберите специализацию:", reply_markup=specs_keyboard())
        await state.set_state(MasterProfile.specialization)
        return
    if message.text not in config.CITIES:
        await message.answer("Пожалуйста, выберите город из списка.")
        return
    await state.update_data(city=message.text)
    await message.answer("Расскажите о себе (опыт, навыки, что делаете лучше всего):",
                         reply_markup=ReplyKeyboardRemove())
    await state.set_state(MasterProfile.description)


@dp.message(MasterProfile.description)
async def process_description(message: types.Message, state: FSMContext):
    if not message.text or len(message.text) < 20:
        await message.answer("Описание слишком короткое. Расскажите подробнее (минимум 20 символов).")
        return
    await state.update_data(description=message.text)
    await message.answer("Укажите диапазон цен (например: «от 1000₽ до 5000₽ за услугу»):")
    await state.set_state(MasterProfile.price_range)


@dp.message(MasterProfile.price_range)
async def process_price_range(message: types.Message, state: FSMContext):
    await state.update_data(price_range=message.text)
    await message.answer("Введите ваш номер телефона (для связи с клиентами):")
    await state.set_state(MasterProfile.phone)


@dp.message(MasterProfile.phone)
async def process_phone(message: types.Message, state: FSMContext):
    phone = (message.text or "").strip()
    if len(phone) < 10:
        await message.answer("Номер телефона слишком короткий. Введите корректный номер.")
        return
    await state.update_data(phone=phone, portfolio_photos=[])
    await message.answer("Отправьте фото ваших работ (до 5 шт.). Когда закончите — напишите «Готово»:")
    await state.set_state(MasterProfile.portfolio)


@dp.message(MasterProfile.portfolio, F.photo)
async def process_portfolio_photo(message: types.Message, state: FSMContext):
    data = await state.get_data()
    photos = data.get('portfolio_photos', [])
    if len(photos) >= 5:
        await message.answer("Максимум 5 фото. Напишите «Готово» для завершения.")
        return
    photos.append(message.photo[-1].file_id)
    await state.update_data(portfolio_photos=photos)
    await message.answer(f"Фото {len(photos)}/5 добавлено. Отправьте ещё или напишите «Готово».")


@dp.message(MasterProfile.portfolio, F.text)
async def process_portfolio_done(message: types.Message, state: FSMContext):
    if message.text.lower() != "готово":
        await message.answer("Отправьте фото или напишите «Готово».")
        return
    data = await state.get_data()
    await message.answer(
        "📋 *Проверьте ваш профиль:*\n\n"
        f"Специализация: {data['specialization']}\n"
        f"Город: {data['city']}\n"
        f"Описание: {data['description']}\n"
        f"Цены: {data['price_range']}\n"
        f"Телефон: {data['phone']}\n"
        f"Фото работ: {len(data.get('portfolio_photos', []))} шт.\n\nВсё верно?",
        parse_mode="Markdown", reply_markup=yes_no_keyboard(),
    )
    await state.set_state(MasterProfile.confirm)


@dp.message(MasterProfile.confirm)
async def process_confirm(message: types.Message, state: FSMContext):
    if message.text == "✅ Да":
        data = await state.get_data()
        db.create_master(
            message.from_user.id, data['specialization'], data['city'], data['description'],
            json.dumps(data.get('portfolio_photos', [])), data['price_range'], data['phone'],
        )
        if db.has_used_trial(message.from_user.id):
            await message.answer("✅ Профиль обновлён!", reply_markup=main_menu_master())
        else:
            await message.answer(
                "✅ Профиль создан!\n\n"
                f"🎁 *Первый месяц бесплатно!*\nАктивируем пробный период на {config.TRIAL_DAYS} дней?",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🎁 Активировать пробный период", callback_data="activate_trial")],
                ]),
            )
        await state.clear()
    elif message.text == "❌ Нет":
        await message.answer("Начнём заново. Выберите специализацию:", reply_markup=specs_keyboard())
        await state.set_state(MasterProfile.specialization)
    else:
        await message.answer("Пожалуйста, выберите «Да» или «Нет».")


# ==================== ПОДПИСКА: ВЫБОР ТАРИФА -> ВЫБОР ОПЛАТЫ ====================
@dp.callback_query(F.data == "activate_trial")
async def activate_trial(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    if db.has_used_trial(user_id):
        await callback.answer("Пробный период уже был использован.", show_alert=True)
        return
    db.create_subscription(user_id, 'monthly', is_trial=True, days=config.TRIAL_DAYS)
    await callback.message.edit_text(
        "🎉 *Пробный период активирован!*\n\n"
        f"🎁 {config.TRIAL_DAYS} дней бесплатно.\n"
        "Теперь вы будете получать заявки от клиентов!",
        parse_mode="Markdown",
    )
    await callback.message.answer("Главное меню мастера:", reply_markup=main_menu_master())
    await callback.answer()


@dp.callback_query(F.data == "sub_monthly")
async def sub_monthly(callback: types.CallbackQuery):
    await callback.message.edit_text("Выберите способ оплаты *месячной* подписки:",
                                     parse_mode="Markdown",
                                     reply_markup=payment_method_keyboard("monthly"))
    await callback.answer()


@dp.callback_query(F.data == "sub_yearly")
async def sub_yearly(callback: types.CallbackQuery):
    await callback.message.edit_text("Выберите способ оплаты *годовой* подписки:",
                                     parse_mode="Markdown",
                                     reply_markup=payment_method_keyboard("yearly"))
    await callback.answer()


@dp.callback_query(F.data == "sub_monthly_discount")
async def sub_monthly_discount(callback: types.CallbackQuery):
    await callback.message.edit_text("Выберите способ оплаты (скидка применится):",
                                     reply_markup=payment_method_keyboard("monthly", discount=True))
    await callback.answer()


@dp.callback_query(F.data == "sub_yearly_discount")
async def sub_yearly_discount(callback: types.CallbackQuery):
    await callback.message.edit_text("Выберите способ оплаты (скидка применится):",
                                     reply_markup=payment_method_keyboard("yearly", discount=True))
    await callback.answer()


@dp.callback_query(F.data == "pay_back")
async def pay_back(callback: types.CallbackQuery):
    await callback.message.edit_text("Выберите тариф:", reply_markup=subscription_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "sub_info")
async def sub_info(callback: types.CallbackQuery):
    economy = config.PRICE_MONTHLY * 12 - config.PRICE_YEARLY
    await callback.message.edit_text(
        "📋 *Тарифы подписки:*\n\n"
        f"📅 *Месячная* — {config.PRICE_MONTHLY}₽\n"
        "• Полный доступ к заявкам\n• Безлимитные отклики\n• Профиль в каталоге\n\n"
        f"🗓 *Годовая* — {config.PRICE_YEARLY}₽\n"
        f"• Всё из месячной\n• 💰 Экономия {economy}₽ в год\n• Приоритет в показе клиентам\n\n"
        f"🎁 *Первый месяц бесплатно* для новых мастеров!\n"
        "💳 Оплата картой (ЮKassa) или ⭐ Telegram Stars.",
        parse_mode="Markdown", reply_markup=subscription_keyboard(),
    )
    await callback.answer()


# ==================== ПЛАТЕЖИ: ВЫСТАВЛЕНИЕ СЧЁТА ====================
@dp.callback_query(F.data.startswith("pay_"))
async def pay_dispatch(callback: types.CallbackQuery):
    # формат: pay_<method>_<plan>[_discount]
    parts = callback.data.split("_")
    if parts[1] == "back":
        return  # обработано отдельно
    method = parts[1]                 # card | stars
    plan = parts[2]                   # monthly | yearly
    discount = len(parts) > 3 and parts[3] == "discount"
    await callback.answer()
    await send_subscription_invoice(callback.from_user.id, method, plan, discount)


@dp.pre_checkout_query()
async def pre_checkout(pre_q: PreCheckoutQuery):
    # обязательный шаг: подтверждаем готовность принять платёж
    await pre_q.answer(ok=True)


@dp.message(F.successful_payment)
async def on_successful_payment(message: types.Message):
    sp = message.successful_payment
    try:
        _, plan, method, disc_tag = sp.invoice_payload.split(":")
    except ValueError:
        plan, method, disc_tag = "monthly", "card", "full"
    discount = disc_tag == "disc"

    db.create_subscription(message.from_user.id, plan, is_trial=False, days=_plan_days(plan))
    if discount:
        db.use_discount(message.from_user.id)
    db.record_payment(
        message.from_user.id, plan, method, sp.total_amount, sp.currency,
        sp.telegram_payment_charge_id, sp.provider_payment_charge_id,
    )

    if sp.currency == "XTR":
        price_str = f"{sp.total_amount} ⭐"
    else:
        price_str = f"{sp.total_amount // 100}₽"

    await message.answer(
        "🎉 *Оплата прошла успешно!*\n\n"
        f"📅 Тариф: {_plan_name(plan)}\n"
        f"💰 Оплачено: {price_str}\n"
        f"⏰ Подписка активна {_plan_days(plan)} дн.\n\n"
        "Теперь вы будете получать заявки от клиентов!",
        parse_mode="Markdown", reply_markup=main_menu_master(),
    )


# ==================== КЛИЕНТ: СОЗДАНИЕ ЗАЯВКИ ====================
@dp.message(F.text == "🔍 Найти мастера")
async def find_master(message: types.Message, state: FSMContext):
    await message.answer("Выберите тип работы:", reply_markup=specs_keyboard())
    await state.set_state(OrderCreate.specialization)


@dp.message(OrderCreate.specialization)
async def order_spec(message: types.Message, state: FSMContext):
    if message.text == "◀️ Назад":
        await message.answer("Главное меню:", reply_markup=main_menu_client())
        await state.clear()
        return
    if message.text not in config.SPECIALIZATIONS:
        await message.answer("Пожалуйста, выберите из списка.")
        return
    await state.update_data(specialization=message.text)
    await message.answer("В каком городе нужен мастер?", reply_markup=cities_keyboard())
    await state.set_state(OrderCreate.city)


@dp.message(OrderCreate.city)
async def order_city(message: types.Message, state: FSMContext):
    if message.text == "◀️ Назад":
        await message.answer("Выберите тип работы:", reply_markup=specs_keyboard())
        await state.set_state(OrderCreate.specialization)
        return
    if message.text not in config.CITIES:
        await message.answer("Пожалуйста, выберите город из списка.")
        return
    await state.update_data(city=message.text)
    await message.answer("Кратко опишите, что нужно сделать (например: «Протекает кран в ванной»):",
                         reply_markup=ReplyKeyboardRemove())
    await state.set_state(OrderCreate.title)


@dp.message(OrderCreate.title)
async def order_title(message: types.Message, state: FSMContext):
    if not message.text or len(message.text) < 5:
        await message.answer("Слишком коротко. Опишите подробнее.")
        return
    await state.update_data(title=message.text)
    await message.answer("Опишите детали (что входит в работу, материалы, пожелания):")
    await state.set_state(OrderCreate.description)


@dp.message(OrderCreate.description)
async def order_description(message: types.Message, state: FSMContext):
    await state.update_data(description=message.text)
    await message.answer("Какой бюджет? (например: «до 5000₽», «10000-15000₽», «договорная»):")
    await state.set_state(OrderCreate.budget)


@dp.message(OrderCreate.budget)
async def order_budget(message: types.Message, state: FSMContext):
    await state.update_data(budget=message.text)
    await message.answer("В какие сроки нужно сделать? (например: «срочно», «в течение недели»):")
    await state.set_state(OrderCreate.timeframe)


@dp.message(OrderCreate.timeframe)
async def order_timeframe(message: types.Message, state: FSMContext):
    await state.update_data(timeframe=message.text, photos=[])
    await message.answer("Отправьте фото (если есть, до 5 шт.). Когда закончите — напишите «Готово»:")
    await state.set_state(OrderCreate.photos)


@dp.message(OrderCreate.photos, F.photo)
async def order_photo(message: types.Message, state: FSMContext):
    data = await state.get_data()
    photos = data.get('photos', [])
    if len(photos) >= 5:
        await message.answer("Максимум 5 фото. Напишите «Готово».")
        return
    photos.append(message.photo[-1].file_id)
    await state.update_data(photos=photos)
    await message.answer(f"Фото {len(photos)}/5. Ещё или «Готово».")


@dp.message(OrderCreate.photos, F.text)
async def order_photos_done(message: types.Message, state: FSMContext):
    if message.text.lower() != "готово":
        await message.answer("Отправьте фото или напишите «Готово».")
        return
    data = await state.get_data()
    order_id = db.create_order(
        message.from_user.id, data['title'], data['description'], data['specialization'],
        data['city'], data['budget'], data['timeframe'], json.dumps(data.get('photos', [])),
    )

    masters = db.get_masters_by_city_and_spec(data['city'], data['specialization'])
    sent = 0
    for m in masters:
        if not db.get_active_subscription(m['user_id']):
            continue
        try:
            await bot.send_message(
                m['user_id'],
                f"🔔 *Новая заявка!*\n\n"
                f"📍 Город: {data['city']}\n🔨 Работа: {data['title']}\n"
                f"💰 Бюджет: {data['budget']}\n⏰ Сроки: {data['timeframe']}\n\n"
                "Нажмите «Откликнуться», чтобы предложить цену.",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="✏️ Откликнуться", callback_data=f"respond_{order_id}")],
                    [InlineKeyboardButton(text="❌ Пропустить", callback_data=f"skip_{order_id}")],
                ]),
            )
            sent += 1
        except Exception as e:
            logger.error(f"Failed to notify master {m['user_id']}: {e}")

    await message.answer(
        f"✅ Заявка #{order_id} создана!\n\n📨 Разослана {sent} мастерам\n⏳ Ожидайте откликов...",
        reply_markup=main_menu_client(),
    )
    await state.clear()


# ==================== МАСТЕР: ОТКЛИК ====================
@dp.callback_query(F.data.startswith("skip_"))
async def skip_order(callback: types.CallbackQuery):
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.answer("Заявка пропущена.")


@dp.callback_query(F.data.startswith("respond_"))
async def respond_to_order(callback: types.CallbackQuery, state: FSMContext):
    order_id = int(callback.data.split("_")[1])
    order = db.get_order(order_id)
    if not order or order['status'] != 'open':
        await callback.answer("Заявка уже закрыта или не существует.", show_alert=True)
        return
    if not db.get_active_subscription(callback.from_user.id):
        await callback.answer("Требуется активная подписка!", show_alert=True)
        await callback.message.answer("Ваша подписка истекла. Выберите тариф:",
                                      reply_markup=subscription_keyboard())
        return
    await state.update_data(order_id=order_id)
    await callback.message.answer(f"💰 Укажите вашу цену для заявки #{order_id}:")
    await state.set_state(ResponseCreate.price)
    await callback.answer()


@dp.message(ResponseCreate.price)
async def response_price(message: types.Message, state: FSMContext):
    await state.update_data(price=message.text)
    await message.answer("📝 Напишите комментарий клиенту (почему вы подходите, опыт, сроки):")
    await state.set_state(ResponseCreate.comment)


@dp.message(ResponseCreate.comment)
async def response_comment(message: types.Message, state: FSMContext):
    data = await state.get_data()
    order_id = data['order_id']
    db.create_response(order_id, message.from_user.id, data['price'], message.text)

    order = db.get_order(order_id)
    master = db.get_master(message.from_user.id)
    try:
        await bot.send_message(
            order['client_id'],
            f"🔔 *Новый отклик на заявку #{order_id}*\n\n"
            f"👤 Мастер: {master['specialization']}\n"
            f"⭐ Рейтинг: {master['rating'] or 'новичок'} ({master['reviews_count']} отзывов)\n"
            f"💰 Цена: {data['price']}\n💬 Комментарий: {message.text}\n\n"
            "Нажмите, чтобы посмотреть все отклики:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="📋 Все отклики", callback_data=f"view_responses_{order_id}")],
            ]),
        )
    except Exception as e:
        logger.error(f"Failed to notify client: {e}")

    await message.answer("✅ Отклик отправлен! Ожидайте решения клиента.", reply_markup=main_menu_master())
    await state.clear()


# ==================== КЛИЕНТ: ПРОСМОТР ОТКЛИКОВ ====================
@dp.callback_query(F.data.startswith("view_responses_"))
async def view_responses(callback: types.CallbackQuery):
    order_id = int(callback.data.split("_")[2])
    responses = db.get_responses_for_order(order_id)
    if not responses:
        await callback.answer("Пока нет откликов.", show_alert=True)
        return
    text = f"📋 *Отклики на заявку #{order_id}:*\n\n"
    kb = []
    for i, r in enumerate(responses, 1):
        text += (f"{i}. 👤 {r['full_name']}\n"
                 f"   ⭐ {r['rating'] or 'новичок'} ({r['reviews_count']} отзывов)\n"
                 f"   💰 {r['price']}\n   💬 {(r['comment'] or '')[:100]}\n\n")
        kb.append([InlineKeyboardButton(text=f"✅ Выбрать #{i}", callback_data=f"accept_{r['id']}")])
    await callback.message.edit_text(text, parse_mode="Markdown",
                                     reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await callback.answer()


@dp.callback_query(F.data.startswith("accept_"))
async def accept_response(callback: types.CallbackQuery):
    response_id = int(callback.data.split("_")[1])
    info = db.accept_response(response_id)
    if not info:
        await callback.answer("Не удалось найти отклик.", show_alert=True)
        return

    # Уведомляем мастера и передаём ему контакт КЛИЕНТА (исправление бага)
    client_contact = (f"@{info['client_username']}" if info['client_username']
                      else info['client_name'])
    try:
        await bot.send_message(
            info['master_id'],
            f"🎉 *Вас выбрали!*\n\n"
            f"Заявка #{info['order_id']}\n"
            f"👤 Клиент: {info['client_name']}\n"
            f"📨 Связь с клиентом: {client_contact}\n"
            "Напишите ему, чтобы уточнить детали.",
            parse_mode="Markdown",
        )
    except Exception as e:
        logger.error(f"Failed to notify master: {e}")

    # Клиенту показываем телефон мастера (корректно)
    await callback.message.edit_text(
        f"✅ Вы выбрали мастера {info['master_name']}!\n\n"
        f"📞 Телефон мастера: {info['master_phone']}\n"
        "Свяжитесь с ним для начала работы.\n\n"
        "После завершения работы оставьте отзыв — это поможет другим клиентам.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⭐ Оставить отзыв",
                                  callback_data=f"review_{info['order_id']}_{info['master_id']}")],
        ]),
    )
    await callback.answer()


# ==================== ОТЗЫВЫ ====================
@dp.callback_query(F.data.startswith("review_"))
async def start_review(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    await state.update_data(order_id=int(parts[1]), master_id=int(parts[2]))
    await callback.message.answer("⭐ Оцените работу мастера (от 1 до 5 звёзд):", reply_markup=rating_keyboard())
    await state.set_state(ReviewCreate.rating)
    await callback.answer()


@dp.message(ReviewCreate.rating)
async def review_rating(message: types.Message, state: FSMContext):
    rating_map = {"⭐": 1, "⭐⭐": 2, "⭐⭐⭐": 3, "⭐⭐⭐⭐": 4, "⭐⭐⭐⭐⭐": 5}
    rating = rating_map.get(message.text)
    if not rating:
        await message.answer("Пожалуйста, выберите оценку из меню.")
        return
    await state.update_data(rating=rating)
    await message.answer("📝 Напишите текст отзыва (что понравилось, что можно улучшить):",
                         reply_markup=ReplyKeyboardRemove())
    await state.set_state(ReviewCreate.text)


@dp.message(ReviewCreate.text)
async def review_text(message: types.Message, state: FSMContext):
    data = await state.get_data()
    db.create_review(data['order_id'], message.from_user.id, data['master_id'], data['rating'], message.text)
    await message.answer("✅ Отзыв сохранён! Спасибо за обратную связь.", reply_markup=main_menu_client())
    await state.clear()


# ==================== МАСТЕР: МЕНЮ ====================
@dp.message(F.text == "📥 Новые заявки")
async def new_orders(message: types.Message):
    master = db.get_master(message.from_user.id)
    if not master:
        await message.answer("Профиль не найден.")
        return
    if not db.get_active_subscription(message.from_user.id):
        await message.answer("Требуется подписка. Выберите тариф:", reply_markup=subscription_keyboard())
        return
    orders = db.get_open_orders_for_master(master['city'], master['specialization'])
    if not orders:
        await message.answer("📭 Пока нет новых заявок в вашем городе и специализации.\n"
                             "Мы уведомим вас, когда появится подходящая работа!",
                             reply_markup=main_menu_master())
        return
    for o in orders[:5]:
        await message.answer(
            f"📋 Заявка #{o['id']}\n📍 {o['city']}\n🔨 {o['title']}\n"
            f"💰 {o['budget']}\n⏰ {o['timeframe']}\n📅 {str(o['created_at'])[:10]}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✏️ Откликнуться", callback_data=f"respond_{o['id']}")],
            ]),
        )


@dp.message(F.text == "📊 Моя статистика")
async def master_stats(message: types.Message):
    master = db.get_master(message.from_user.id)
    if not master:
        await message.answer("Профиль не найден.")
        return
    total, accepted = db.get_master_response_stats(message.from_user.id)
    sub = db.get_active_subscription(message.from_user.id)
    sub_text = f"Активна до {sub['end_date'][:10]}" if sub else "Неактивна"
    conv = (accepted / total * 100) if total else 0
    await message.answer(
        f"📊 *Ваша статистика:*\n\n"
        f"⭐ Рейтинг: {master['rating'] or 'новичок'}\n"
        f"📝 Отзывов: {master['reviews_count']}\n"
        f"📨 Всего откликов: {total}\n✅ Принятых: {accepted}\n"
        f"💳 Подписка: {sub_text}\n\nКонверсия: {conv:.1f}%",
        parse_mode="Markdown", reply_markup=main_menu_master(),
    )


@dp.message(F.text == "⭐ Мои отзывы")
async def master_reviews(message: types.Message):
    rows = db.get_master_reviews(message.from_user.id)
    if not rows:
        await message.answer("Пока нет отзывов. Выполняйте работы качественно — и они появятся!")
        return
    text = "⭐ *Ваши отзывы:*\n\n"
    for r in rows:
        text += f"{'⭐' * r['rating']} от {r['full_name']}\n_{(r['text'] or '')[:200]}_\n\n"
    await message.answer(text, parse_mode="Markdown", reply_markup=main_menu_master())


@dp.message(F.text == "💳 Подписка")
async def my_subscription(message: types.Message):
    sub = db.get_active_subscription(message.from_user.id)
    if sub:
        await message.answer(
            f"💳 *Ваша подписка:*\n\n"
            f"Тариф: {_plan_name(sub['plan_type'])}\n"
            f"Активна до: {sub['end_date'][:10]}\n"
            f"Пробный период: {'Да' if sub['is_trial'] else 'Нет'}\n\nХотите продлить или сменить тариф?",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Продлить / сменить тариф", callback_data="renew_sub")],
            ]),
        )
    else:
        await message.answer("⏰ Подписка неактивна.\n\nВыберите тариф для продолжения:",
                             reply_markup=subscription_keyboard())


@dp.callback_query(F.data.in_({"renew_sub", "change_sub"}))
async def renew_sub(callback: types.CallbackQuery):
    await callback.message.answer("Выберите тариф:", reply_markup=subscription_keyboard())
    await callback.answer()


# ==================== КЛИЕНТ: МЕНЮ ====================
@dp.message(F.text == "📋 Мои заявки")
async def my_orders(message: types.Message):
    rows = db.get_client_orders(message.from_user.id)
    if not rows:
        await message.answer("У вас пока нет заявок. Создайте первую!", reply_markup=main_menu_client())
        return
    status_emoji = {"open": "🟢", "in_progress": "🟡", "completed": "✅", "cancelled": "❌"}
    for o in rows:
        await message.answer(
            f"{status_emoji.get(o['status'], '⚪')} Заявка #{o['id']}\n{o['title']}\n"
            f"📍 {o['city']}\n📅 {str(o['created_at'])[:10]}"
        )


@dp.message(F.text == "👤 Профиль")
async def show_profile(message: types.Message):
    user = db.get_user(message.from_user.id)
    if not user:
        await message.answer("Профиль не найден. Нажмите /start.")
        return
    if user['role'] == 'master':
        master = db.get_master(message.from_user.id)
        if master:
            await message.answer(
                f"👤 *Ваш профиль:*\n\n"
                f"Специализация: {master['specialization']}\nГород: {master['city']}\n"
                f"Цены: {master['price_range']}\nТелефон: {master['phone']}\n"
                f"Рейтинг: {master['rating'] or 'новичок'} ({master['reviews_count']} отзывов)",
                parse_mode="Markdown",
            )
        else:
            await message.answer("Профиль не заполнен. Нажмите /start.")
    else:
        await message.answer(
            f"👤 *Ваш профиль:*\n\nИмя: {user['full_name']}\nРоль: Клиент\n\n"
            "Создайте заявку, чтобы найти мастера!",
            parse_mode="Markdown",
        )


@dp.message(F.text == "❓ Помощь")
async def help_command(message: types.Message):
    await message.answer(
        "📚 *Справка:*\n\n"
        "*Для клиентов:*\n• Нажмите «Найти мастера» и создайте заявку\n"
        "• Получите отклики с ценами\n• Выберите лучшего по рейтингу и отзывам\n\n"
        "*Для мастеров:*\n• Зарегистрируйтесь и заполните профиль\n"
        "• Получите 1 месяц бесплатно\n• Откликайтесь на заявки и зарабатывайте\n\n"
        "Оплата: 💳 ЮKassa или ⭐ Telegram Stars.",
        parse_mode="Markdown",
    )


# ==================== АДМИНКА ====================
@dp.message(Command("admin"))
async def admin_panel(message: types.Message):
    if message.from_user.id not in config.ADMIN_IDS:
        await message.answer("⛔ Доступ запрещён.")
        return
    s = db.get_stats()
    await message.answer(
        f"📊 *Статистика бота:*\n\n"
        f"👥 Клиентов: {s['clients']}\n🔨 Мастеров: {s['masters']}\n"
        f"📋 Всего заявок: {s['orders']}\n🟢 Открытых: {s['open_orders']}\n"
        f"💳 Активных подписок: {s['active_subscriptions']}\n"
        f"🎁 Пробных периодов: {s['trial_users']}\n"
        f"💰 Выручка (₽): {s['revenue'] // 100}",
        parse_mode="Markdown", reply_markup=main_menu_admin(),
    )


@dp.message(F.text == "📊 Статистика", F.from_user.id.in_(config.ADMIN_IDS))
async def admin_stats_btn(message: types.Message):
    await admin_panel(message)


@dp.message(F.text == "👥 Пользователи", F.from_user.id.in_(config.ADMIN_IDS))
async def admin_users(message: types.Message):
    rows = db.get_recent_users()
    text = "👥 *Последние пользователи:*\n\n"
    for u in rows:
        text += f"{'🔨' if u['role'] == 'master' else '🏠'} {u['full_name']} ({u['role']})\n"
    await message.answer(text, parse_mode="Markdown")


@dp.message(F.text == "📋 Заявки", F.from_user.id.in_(config.ADMIN_IDS))
async def admin_orders(message: types.Message):
    rows = db.get_recent_orders()
    emoji = {"open": "🟢", "in_progress": "🟡", "completed": "✅"}
    text = "📋 *Последние заявки:*\n\n"
    for o in rows:
        text += f"{emoji.get(o['status'], '⚪')} #{o['id']}: {o['title']} ({o['city']}) — {o['client']}\n"
    await message.answer(text, parse_mode="Markdown")


# ==================== ЗАПУСК ====================
async def main():
    if not config.BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN не задан. Укажите его в .env (см. README.md).")
    logger.info("Starting bot «Мастерок»...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
