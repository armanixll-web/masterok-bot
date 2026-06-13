"""
Конфигурация бота «Мастерок».
Все секреты берутся из переменных окружения (.env). См. README.md.
"""

import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    # python-dotenv не обязателен, если переменные заданы в окружении
    pass


def _int_list(value: str) -> list:
    return [int(x) for x in value.replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()]


# ==================== ОСНОВНОЕ ====================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")            # @BotFather
ADMIN_IDS = _int_list(os.getenv("ADMIN_IDS", ""))  # ваш Telegram ID, через запятую
DB_PATH = os.getenv("DB_PATH", "masterok.db")

# ==================== ЦЕНЫ ПОДПИСКИ ====================
PRICE_MONTHLY = int(os.getenv("PRICE_MONTHLY", "490"))    # ₽/мес
PRICE_YEARLY = int(os.getenv("PRICE_YEARLY", "1990"))     # ₽/год
DISCOUNT_PERCENT = int(os.getenv("DISCOUNT_PERCENT", "20"))
TRIAL_DAYS = int(os.getenv("TRIAL_DAYS", "30"))

# ==================== ПЛАТЕЖИ ====================
# Telegram Payments через провайдера ЮKassa.
# Токен выдаёт @BotFather: /mybots -> Payments -> подключить ЮKassa.
YOOKASSA_PROVIDER_TOKEN = os.getenv("YOOKASSA_PROVIDER_TOKEN", "")
CURRENCY = os.getenv("CURRENCY", "RUB")

# Telegram Stars (XTR) — для цифровых услуг, провайдер не нужен.
# Цена указывается в звёздах (целое число).
PRICE_MONTHLY_STARS = int(os.getenv("PRICE_MONTHLY_STARS", "150"))
PRICE_YEARLY_STARS = int(os.getenv("PRICE_YEARLY_STARS", "600"))

# ==================== СПРАВОЧНИКИ ====================
CITIES = [
    "Новомосковск", "Тула", "Рязань", "Калуга", "Орёл",
    "Москва", "Санкт-Петербург", "Екатеринбург", "Новосибирск",
]

SPECIALIZATIONS = [
    "Сантехник", "Электрик", "Маляр", "Плиточник",
    "Штукатур", "Мебельщик", "Плотник", "Кровельщик",
    "Мастер по ремонту (универсал)", "Дизайнер интерьера",
    "Электромонтажник", "Сварщик", "Установщик окон/дверей",
    "Бригада (комплексный ремонт)", "Отопление/водоснабжение",
]
