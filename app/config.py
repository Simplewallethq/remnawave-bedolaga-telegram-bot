import hashlib
import hmac
import json
import logging
import math
import os
import re
import html
from collections import defaultdict
from datetime import time, datetime, timezone as dt_timezone
from typing import Any, Dict, List, Optional, Union
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
from pydantic_settings import BaseSettings
from pydantic import field_validator, Field
from pathlib import Path


DEFAULT_DISPLAY_NAME_BANNED_KEYWORDS = [
    "tme",
    "joingroup",
]

USER_TAG_PATTERN = re.compile(r"^[A-Z0-9_]{1,16}$")

# Наше приложение для Apple-платформ (используется вместо Happ в iOS-флоу)
DEFAULT_INCY_APP_DOWNLOAD_LINK_IOS = "https://apps.apple.com/ru/app/incy/id6756943388"
# Happ для iPhone/Mac. В российском App Store Happ сейчас нет (Happ Lite id6799917773
# удалён), поэтому ведём на международную карточку для всех.
HAPP_APP_DOWNLOAD_LINK_IOS = "https://apps.apple.com/us/app/happ-proxy-utility/id6504287215"


logger = logging.getLogger(__name__)


class Settings(BaseSettings):

    BOT_TOKEN: str
    BOT_USERNAME: Optional[str] = None
    ADMIN_IDS: str = ""
    SUPPORT_USERNAME: str = "@support"
    SUPPORT_EMAIL: str = ""
    SUPPORT_MENU_ENABLED: bool = True
    SUPPORT_SYSTEM_MODE: str = "both"  # one of: tickets, contact, both
    SUPPORT_MENU_ENABLED: bool = True
    # SLA for support tickets
    SUPPORT_TICKET_SLA_ENABLED: bool = True
    SUPPORT_TICKET_SLA_MINUTES: int = 5
    SUPPORT_TICKET_SLA_CHECK_INTERVAL_SECONDS: int = 60
    SUPPORT_TICKET_SLA_REMINDER_COOLDOWN_MINUTES: int = 15

    ADMIN_NOTIFICATIONS_ENABLED: bool = False
    ADMIN_NOTIFICATIONS_CHAT_ID: Optional[str] = None
    ADMIN_NOTIFICATIONS_TOPIC_ID: Optional[int] = None
    ADMIN_NOTIFICATIONS_TICKET_TOPIC_ID: Optional[int] = None

    ADMIN_REPORTS_ENABLED: bool = False
    ADMIN_REPORTS_CHAT_ID: Optional[str] = None
    ADMIN_REPORTS_TOPIC_ID: Optional[int] = None
    ADMIN_REPORTS_SEND_TIME: Optional[str] = None

    CHANNEL_SUB_ID: Optional[str] = None
    # Новостной канал основного бренда (ссылка в главном меню). Копикеты его не
    # наследуют — у них свой channel_link в mirror_bots.yaml.
    CHANNEL_LINK: Optional[str] = "https://t.me/vpnleto"
    CHANNEL_IS_REQUIRED_SUB: bool = False
    CHANNEL_DISABLE_TRIAL_ON_UNSUBSCRIBE: bool = True
    
    DATABASE_URL: Optional[str] = None
    
    POSTGRES_HOST: str = "postgres"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "remnawave_bot"
    POSTGRES_USER: str = "remnawave_user" 
    POSTGRES_PASSWORD: str = "secure_password_123"
    
    SQLITE_PATH: str = "./data/bot.db"
    LOCALES_PATH: str = "./locales"

    TIMEZONE: str = Field(default_factory=lambda: os.getenv("TZ", "UTC"))
    
    DATABASE_MODE: str = "auto"
    
    REDIS_URL: str = "redis://localhost:6379/0"
    
    REMNAWAVE_API_URL: Optional[str] = None
    REMNAWAVE_API_KEY: Optional[str] = None
    REMNAWAVE_SECRET_KEY: Optional[str] = None

    PARTNER_LINK_SECRET: str = ""
    PARTNER_LINK_SECRET_PREVIOUS: str = ""

    REMNAWAVE_USERNAME: Optional[str] = None
    REMNAWAVE_PASSWORD: Optional[str] = None
    REMNAWAVE_CADDY_TOKEN: Optional[str] = None
    REMNAWAVE_AUTH_TYPE: str = "api_key"  # api_key, basic, bearer, cookies, caddy

    IS_ARTEM: bool = False

    REMNAWAVE_USER_DESCRIPTION_TEMPLATE: str = "Bot user: {full_name} {username}"
    REMNAWAVE_USER_USERNAME_TEMPLATE: str = "user_{telegram_id}"
    REMNAWAVE_USER_DELETE_MODE: str = "delete"  # "delete" или "disable"
    REMNAWAVE_AUTO_SYNC_ENABLED: bool = False
    REMNAWAVE_AUTO_SYNC_TIMES: str = "03:00"
    
    TRIAL_DURATION_DAYS: int = 3
    TRIAL_TRAFFIC_LIMIT_GB: int = 10
    TRIAL_DEVICE_LIMIT: int = 2
    TRIAL_ADD_REMAINING_DAYS_TO_PAID: bool = False
    TRIAL_PAYMENT_ENABLED: bool = False
    TRIAL_ACTIVATION_PRICE: int = 0
    TRIAL_USER_TAG: Optional[str] = None
    # HMAC-ключ хешей устройств и Telegram id стёртых аккаунтов (trial_usage_hashes).
    # Обязателен для POST /api/users/{id}/erase; не менять — смена сбрасывает защиту.
    TRIAL_HASH_SECRET: str = ""
    # A/B-тест «доступ за 1 ₽ вместо триала» (только Telegram-бот). Новый
    # пользователь с вероятностью TRIAL_PAID_OFFER_PERCENT попадает в вариант
    # paid_trial: вместо бесплатного триала — «гейт»: символическая оплата
    # TRIAL_PAID_OFFER_PRICE_KOPEKS по СБП (1Payment, с привязкой) даёт
    # TRIAL_PAID_OFFER_ACCESS_DAYS дней тарифа TRIAL_PAID_OFFER_PLAN_CODE;
    # подписке пишется период продления
    # TRIAL_PAID_OFFER_RENEWAL_PERIOD_DAYS, по которому дальше идёт рекуррент.
    # Настраивать в админке, в .env НЕ класть — заморозится (ENV_OVERRIDE_KEYS).
    TRIAL_PAID_OFFER_ENABLED: bool = False
    TRIAL_PAID_OFFER_PERCENT: int = 0
    TRIAL_PAID_OFFER_PRICE_KOPEKS: int = 100
    TRIAL_PAID_OFFER_ACCESS_DAYS: int = 3
    TRIAL_PAID_OFFER_PLAN_CODE: str = "solo"
    TRIAL_PAID_OFFER_RENEWAL_PERIOD_DAYS: int = 30
    TRIAL_PAID_OFFER_RECURRING_HOURS_BEFORE: int = 1
    TRIAL_PAID_OFFER_FALLBACK_TRIAL_MINUTES: int = 0
    TRIAL_PAID_OFFER_FALLBACK_MAX_AGE_HOURS: int = 24
    # A/B «год вместо месяца» (только Telegram-бот). Новый пользователь с
    # вероятностью YEAR_UPSELL_PERCENT попадает в группу year_screen: при
    # нажатии «1 мес» вместо счёта ему предлагают год со скидкой
    # (year_upsell_service.YEAR_PRICES_KOPEKS). Выключение прячет экран всем и
    # перестаёт делить новых; уже выставленные счета на год оплачиваются по скидке.
    YEAR_UPSELL_ENABLED: bool = True
    YEAR_UPSELL_PERCENT: int = 50
    # A/B «автоплатеж Platega на продлении» (Trello #159, только Leto-бот).
    # При продлении на 1 или 3 месяца продлевающий с вероятностью
    # RENEWAL_AUTOPAY_PERCENT попадает в группу autopay (иначе control); группа
    # липкая, в users.renewal_autopay_variant. Группе autopay на счёте рядом с
    # разовой оплатой — «Автоплатеж» со скидкой (renewal_autopay_service).
    # Выключение прячет кнопку и перестаёт делить; подключённые автоплатежи
    # продолжают списываться, их отключают в «Автоплатеж».
    RENEWAL_AUTOPAY_ENABLED: bool = True
    RENEWAL_AUTOPAY_PERCENT: int = 50
    DEFAULT_TRAFFIC_LIMIT_GB: int = 100
    DEFAULT_DEVICE_LIMIT: int = 1
    DEFAULT_TRAFFIC_RESET_STRATEGY: str = "MONTH"
    RESET_TRAFFIC_ON_PAYMENT: bool = False
    MAX_DEVICES_LIMIT: int = 20
    
    TRIAL_WARNING_HOURS: int = 2 
    ENABLE_NOTIFICATIONS: bool = True 
    NOTIFICATION_RETRY_ATTEMPTS: int = 3 
    
    MONITORING_LOGS_RETENTION_DAYS: int = 30
    NOTIFICATION_CACHE_HOURS: int = 24

    SERVER_STATUS_MODE: str = "disabled"
    SERVER_STATUS_EXTERNAL_URL: Optional[str] = None
    SERVER_STATUS_METRICS_URL: Optional[str] = None
    SERVER_STATUS_METRICS_USERNAME: Optional[str] = None
    SERVER_STATUS_METRICS_PASSWORD: Optional[str] = None
    SERVER_STATUS_METRICS_VERIFY_SSL: bool = True
    SERVER_STATUS_REQUEST_TIMEOUT: int = 10
    SERVER_STATUS_ITEMS_PER_PAGE: int = 10
    
    BASE_SUBSCRIPTION_PRICE: int = 50000
    AVAILABLE_SUBSCRIPTION_PERIODS: str = "1,14,30,60,90,180,360"
    AVAILABLE_RENEWAL_PERIODS: str = "1,30,90,180"
    PRICE_1_DAYS: int = 5000
    PRICE_5_DAYS: int = 0
    PRICE_14_DAYS: int = 50000
    PRICE_15_DAYS: int = 0
    PRICE_30_DAYS: int = 99000
    PRICE_60_DAYS: int = 189000
    PRICE_90_DAYS: int = 269000
    PRICE_180_DAYS: int = 499000
    PRICE_360_DAYS: int = 899000
    PAID_SUBSCRIPTION_USER_TAG: Optional[str] = None
    # Внутренний сквад панели, который получает каждая не-триальная подписка
    # (поверх connected_squads). Пусто — сквад не добавляется.
    PAID_INTERNAL_SQUAD_UUID: Optional[str] = None
    # Внутренний сквад панели для всех пользователей основного бренда (Leto и его
    # копии, триал и платные) — у копикетов его нет. Пусто — сквад не добавляется.
    PRIMARY_BRAND_INTERNAL_SQUAD_UUID: Optional[str] = None

    # Выделенный IP — допродажа к платной тарифной подписке (только основной бренд).
    # Пул адресов — таблица dedicated_ip_slots (scripts/seed_dedicated_ips.py).
    DEDICATED_IP_ENABLED: bool = False
    DEDICATED_IP_PRICE_KOPEKS: int = 29000  # за 30 дней
    DEDICATED_IP_COUNTRY: str = "🇳🇱 Нидерланды"
    DEDICATED_IP_HOLD_DAYS: int = 7
    # Предупредить админов, когда свободных слотов осталось столько или меньше.
    DEDICATED_IP_LOW_STOCK_THRESHOLD: int = 3
    # Пока фича в тесте — показывать только админам.
    DEDICATED_IP_ADMINS_ONLY: bool = False

    PRICE_TRAFFIC_5GB: int = 2000
    PRICE_TRAFFIC_10GB: int = 3500
    PRICE_TRAFFIC_25GB: int = 7000
    PRICE_TRAFFIC_50GB: int = 11000
    PRICE_TRAFFIC_100GB: int = 15000
    PRICE_TRAFFIC_250GB: int = 17000
    PRICE_TRAFFIC_500GB: int = 19000
    PRICE_TRAFFIC_1000GB: int = 19500
    PRICE_TRAFFIC_UNLIMITED: int = 20000

    TRAFFIC_PACKAGES_CONFIG: str = ""

    PRICE_PER_DEVICE: int = 5000
    DEVICES_SELECTION_ENABLED: bool = True
    DEVICES_SELECTION_DISABLED_AMOUNT: Optional[int] = None

    BASE_PROMO_GROUP_PERIOD_DISCOUNTS_ENABLED: bool = False
    BASE_PROMO_GROUP_PERIOD_DISCOUNTS: str = ""

    TRAFFIC_SELECTION_MODE: str = "selectable"
    FIXED_TRAFFIC_LIMIT_GB: int = 100
    BUY_TRAFFIC_BUTTON_VISIBLE: bool = True 
    
    REFERRAL_COMMISSION_PERCENT: int = 50
    PARTNER_REFERRAL_COMMISSION_PERCENT: int = 60

    REFERRAL_PROGRAM_ENABLED: bool = True
    REFERRAL_NOTIFICATIONS_ENABLED: bool = True
    REFERRAL_NOTIFICATION_RETRY_ATTEMPTS: int = 3

    # Лучи (реферальные баллы) — начисляются рефереру за реферала, купившего
    # подписку на длительный срок. Тиры по порогам периода (в днях): берётся
    # высший тир, которому период удовлетворяет. Значения можно менять.
    RAYS_PROGRAM_ENABLED: bool = True
    RAYS_TIER_1_MIN_DAYS: int = 90
    RAYS_TIER_1_AMOUNT: int = 1
    RAYS_TIER_2_MIN_DAYS: int = 360
    RAYS_TIER_2_AMOUNT: int = 3
    RAYS_TIER_3_MIN_DAYS: int = 720
    RAYS_TIER_3_AMOUNT: int = 5

    # Магазин Наград — обмен лучей на призы (подписки и техника по заявке).
    RAYS_SHOP_ENABLED: bool = True
    # HTTP(S) URL баннера (мозаика призов) для rich-экранов магазина.
    # Rich-медиа Bot API принимает только URL — без него экраны идут без баннера.
    RAYS_SHOP_BANNER_URL: Optional[str] = None
    # Страница с полными условиями реферальной программы (telegraph и т.п.).
    REFERRAL_TERMS_URL: Optional[str] = None
    # Порог вывода реферальных денег на карту, ₽ (упоминается в текстах экрана).
    REFERRAL_WITHDRAWAL_MIN_RUBLES: int = 3000
    # Вывод реферальных рублей через кабинет сайта (заявка → ручная выплата админом).
    REFERRAL_WITHDRAWAL_ENABLED: bool = True

    # Конкурсы (глобальный флаг, будет расширяться под разные типы)
    CONTESTS_ENABLED: bool = False
    CONTESTS_BUTTON_VISIBLE: bool = False
    # Для обратной совместимости со старыми конфигами
    REFERRAL_CONTESTS_ENABLED: bool = False

    # Розыгрыш с билетами (красная кнопка в главном меню основного бренда).
    # Кнопка видна с START_AT до END_AT; друзья и их оплаты считаются только внутри
    # этого окна. Даты — ISO 8601 со смещением.
    GIVEAWAY_ENABLED: bool = True
    GIVEAWAY_CODE: str = "gta6_2026"
    GIVEAWAY_START_AT: str = "2026-10-03T00:00:00+03:00"
    GIVEAWAY_END_AT: str = "2026-10-20T23:59:59+03:00"
    # Бот должен быть админом канала, иначе Telegram не отдаёт статус участника.
    GIVEAWAY_CHANNEL: str = "@vpnleto"
    GIVEAWAY_CHANNEL_URL: str = "https://t.me/vpnleto"
    # Оплата друга засчитывается от этой суммы: отсекает «доступ за 1 ₽» и копеечные докупки.
    GIVEAWAY_MIN_FRIEND_PAYMENT_KOPEKS: int = 10000
    # Баннер rich-экрана: медиа rich-сообщений Bot API берёт только по HTTP(S).
    # Пусто — miniapp/giveaway.jpg со статики бота ({WEBHOOK_URL}/miniapp/static/).
    GIVEAWAY_BANNER_URL: Optional[str] = None

    BLACKLIST_CHECK_ENABLED: bool = False
    BLACKLIST_GITHUB_URL: Optional[str] = None
    BLACKLIST_UPDATE_INTERVAL_HOURS: int = 24
    BLACKLIST_IGNORE_ADMINS: bool = True

    # Тарифная система (App/Solo/Plus/Pro).
    # true  — тарифы для всех.
    # false — legacy для старых юзеров до TARIFFS_LEGACY_CUTOFF без plan_id.
    #         Тарифы остаются для тех, кто уже на тарифе (plan_id задан), и для всех,
    #         кто зарегался после отсечки.
    TARIFFS_ENABLED: bool = True

    # Дата обновления (момент ввода тарифов) в UTC, ISO-формат. Юзеры, зарегавшиеся
    # начиная с этого момента, считаются «новыми» и получают тарифы даже при
    # TARIFFS_ENABLED=false. created_at в БД хранится в наивном UTC.
    # 2026-05-26T12:00:00 UTC = 2026-05-26 15:00 МСК.
    TARIFFS_LEGACY_CUTOFF: str = "2026-05-26T12:00:00"

    # Момент смены цен на 1-месячный период. Пользователи, зарегавшиеся начиная
    # с этого момента, видят НОВЫЕ цены (Solo 320 / Plus 490 / Pro 690) и не видят
    # 180-дневный период; зарегавшиеся раньше сохраняют старые цены и 6 мес.
    # created_at в БД хранится в наивном UTC.
    # 2026-06-09T12:00:00 UTC = 2026-06-09 15:00 МСК.
    TARIFFS_NEW_PRICING_CUTOFF: str = "2026-06-09T12:00:00"
    # Подсветка акционных периодов в боте: «🔥» и бейдж скидки на кнопках.
    # Формат "дни:процент", напр. "360:40,720:50". Гаснет сама после
    # TARIFF_SALE_UNTIL (ISO, naive = UTC). Юзерам со старыми ценами не видна.
    TARIFF_SALE_PERIODS: str = "360:40,720:50"
    TARIFF_SALE_UNTIL: Optional[str] = "2026-11-28T21:00:00"  # конец субботы 28.11 по МСК
    TARIFF_SALE_TITLE: str = "🖤 <b>Чёрная пятница:</b> −40% на год и −50% на два года"
    # Кибер-понедельник (app/services/cyber_monday_service.py): 3 месяца = 6 для
    # юзеров без платной подписки в Лето, зеркалах и копикетах. Окно [FROM, UNTIL), ISO, naive = UTC;
    # пустой UNTIL — выключено. 2026-11-30T20:59:00 UTC = 23:59 МСК.
    CYBER_MONDAY_FROM: Optional[str] = None
    CYBER_MONDAY_UNTIL: Optional[str] = "2026-11-30T20:59:00"

    # Чёрная пятница для юзеров приложения и сайта (app/services/email_sale_service.py):
    # юзерам без Telegram из когорты new отдаются цены схемы EMAIL_SALE_SCHEME.
    # Окно [FROM, UNTIL), ISO, naive = UTC; пустая схема или UNTIL — выключено.
    # 2026-12-01T21:00:00 UTC = 00:00 МСК среды (до 23:59 вторника включительно).
    EMAIL_SALE_SCHEME: Optional[str] = "email-bf-2026-12-01"
    EMAIL_SALE_FROM: Optional[str] = None
    EMAIL_SALE_UNTIL: Optional[str] = "2026-12-01T21:00:00"

    # Разовый перевод легаси-подписок (plan_id IS NULL) на тарифы при старте бота.
    # off   — выключено (по умолчанию; чужие инсталляции не должны мигрировать внезапно)
    # dry   — только отчёт в логах, БД и панель не трогаем
    # apply — выполнить перевод
    LEGACY_TARIFF_MIGRATION_MODE: str = "off"
    # Необязательный пилот: CSV telegram_id, ограничивающий выборку миграции.
    LEGACY_TARIFF_MIGRATION_TELEGRAM_IDS: str = ""

    # Настройки простой покупки
    SIMPLE_SUBSCRIPTION_ENABLED: bool = True
    SIMPLE_SUBSCRIPTION_PERIOD_DAYS: int = 30
    SIMPLE_SUBSCRIPTION_DEVICE_LIMIT: int = 1
    SIMPLE_SUBSCRIPTION_TRAFFIC_GB: int = 0  # 0 означает безлимит
    SIMPLE_SUBSCRIPTION_SQUAD_UUID: Optional[str] = None

    # Настройки конструктора меню (API)
    MENU_LAYOUT_ENABLED: bool = False  # Включить управление меню через API

    # Настройки мониторинга трафика
    TRAFFIC_MONITORING_ENABLED: bool = False
    TRAFFIC_THRESHOLD_GB_PER_DAY: float = 10.0  # Порог трафика в ГБ за сутки
    TRAFFIC_MONITORING_INTERVAL_HOURS: int = 24  # Интервал проверки в часах (по умолчанию - раз в сутки)
    SUSPICIOUS_NOTIFICATIONS_TOPIC_ID: Optional[int] = None

    AUTOPAY_WARNING_DAYS: str = "3,1"

    ENABLE_AUTOPAY: bool = True
    # Не слать «подписка заканчивается» тем, у кого продление спишется само
    # (привязка СБП 1Payment, подписка Platega, автоплатёж с баланса): такое
    # напоминание подталкивает отключить автоплатёж и роняет конверсию.
    AUTOPAY_SILENT_BEFORE_CHARGE: bool = True

    DEFAULT_AUTOPAY_ENABLED: bool = True
    DEFAULT_AUTOPAY_DAYS_BEFORE: int = 1
    MIN_BALANCE_FOR_AUTOPAY_KOPEKS: int = 10000

    # Сообщения пользователю в бот по итогу автоплатежа.
    # Неудача уведомляется не чаще раза на биллинговый период подписки.
    AUTOPAY_NOTIFY_FAILED: bool = True
    AUTOPAY_NOTIFY_SUCCESS: bool = False

    SUBSCRIPTION_RENEWAL_BALANCE_THRESHOLD_KOPEKS: int = 20000  
    
    MONITORING_INTERVAL: int = 60
    INACTIVE_USER_DELETE_MONTHS: int = 3

    MAINTENANCE_MODE: bool = False
    MAINTENANCE_CHECK_INTERVAL: int = 30
    MAINTENANCE_AUTO_ENABLE: bool = True
    MAINTENANCE_MONITORING_ENABLED: bool = True
    MAINTENANCE_RETRY_ATTEMPTS: int = 1
    MAINTENANCE_MESSAGE: str = "🔧 Ведутся технические работы. Сервис временно недоступен. Попробуйте позже."
    
    TELEGRAM_STARS_ENABLED: bool = True
    TELEGRAM_STARS_RATE_RUB: float = 1.3
    
    TRIBUTE_ENABLED: bool = False
    TRIBUTE_API_KEY: Optional[str] = None
    TRIBUTE_DONATE_LINK: Optional[str] = None
    TRIBUTE_WEBHOOK_PATH: str = "/tribute-webhook"
    TRIBUTE_WEBHOOK_HOST: str = "0.0.0.0"
    TRIBUTE_WEBHOOK_PORT: int = 8081

    YOOKASSA_ENABLED: bool = False
    YOOKASSA_SHOP_ID: Optional[str] = None
    YOOKASSA_SECRET_KEY: Optional[str] = None
    YOOKASSA_RETURN_URL: Optional[str] = None
    YOOKASSA_DEFAULT_RECEIPT_EMAIL: Optional[str] = None
    YOOKASSA_SEND_RECEIPT: bool = True
    YOOKASSA_VAT_CODE: int = 1
    YOOKASSA_SBP_ENABLED: bool = False 
    YOOKASSA_PAYMENT_MODE: str = "full_payment"
    YOOKASSA_PAYMENT_SUBJECT: str = "service"
    YOOKASSA_WEBHOOK_PATH: str = "/yookassa-webhook"
    YOOKASSA_WEBHOOK_HOST: str = "0.0.0.0"
    YOOKASSA_WEBHOOK_PORT: int = 8082
    YOOKASSA_TRUSTED_PROXY_NETWORKS: str = ""
    YOOKASSA_MIN_AMOUNT_KOPEKS: int = 5000
    YOOKASSA_MAX_AMOUNT_KOPEKS: int = 1000000
    YOOKASSA_QUICK_AMOUNT_SELECTION_ENABLED: bool = False
    DISABLE_TOPUP_BUTTONS: bool = False
    SUPPORT_TOPUP_ENABLED: bool = True
    PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED: bool = False
    PAYMENT_VERIFICATION_AUTO_CHECK_INTERVAL_MINUTES: int = 10

    NALOGO_ENABLED: bool = False
    NALOGO_RECEIPTS_ENABLED: bool = False
    NALOGO_INN: Optional[str] = None
    NALOGO_PASSWORD: Optional[str] = None
    NALOGO_DEVICE_ID: Optional[str] = None
    NALOGO_STORAGE_PATH: str = "./nalogo_tokens.json"

    AUTO_PURCHASE_AFTER_TOPUP_ENABLED: bool = False

    # Отключение превью ссылок в сообщениях бота
    DISABLE_WEB_PAGE_PREVIEW: bool = False
    ACTIVATE_BUTTON_VISIBLE: bool = False
    ACTIVATE_BUTTON_TEXT: str = "активировать"
    PAYMENT_BALANCE_DESCRIPTION: str = "Пополнение баланса"
    PAYMENT_SUBSCRIPTION_DESCRIPTION: str = "Оплата подписки"
    PAYMENT_SERVICE_NAME: str = "Интернет-сервис"
    PAYMENT_BALANCE_TEMPLATE: str = "{service_name} - {description}"
    PAYMENT_SUBSCRIPTION_TEMPLATE: str = "{service_name} - {description}"

    CRYPTOBOT_ENABLED: bool = False
    CRYPTOBOT_API_TOKEN: Optional[str] = None
    CRYPTOBOT_WEBHOOK_SECRET: Optional[str] = None
    CRYPTOBOT_BASE_URL: str = "https://pay.crypt.bot"
    CRYPTOBOT_TESTNET: bool = False
    CRYPTOBOT_WEBHOOK_PATH: str = "/cryptobot-webhook"
    CRYPTOBOT_WEBHOOK_PORT: int = 8083
    CRYPTOBOT_DEFAULT_ASSET: str = "USDT"
    CRYPTOBOT_ASSETS: str = "USDT,TON,BTC,ETH"
    CRYPTOBOT_INVOICE_EXPIRES_HOURS: int = 24
    CRYPTOBOT_MIN_AMOUNT: int = 100
    CRYPTOBOT_MIN_AMOUNT_USD: float = 1.0

    # HELEKET_ENABLED controls Telegram-bot payment surfaces.  The cabinet has
    # its own switch so the provider can be rolled out there without changing
    # the bot's keyboards or handlers.
    HELEKET_ENABLED: bool = False
    HELEKET_CABINET_ENABLED: bool = False
    HELEKET_MERCHANT_ID: Optional[str] = None
    HELEKET_API_KEY: Optional[str] = None
    HELEKET_BASE_URL: str = "https://api.heleket.com/v1"
    HELEKET_DEFAULT_CURRENCY: str = "USDT"
    HELEKET_DEFAULT_NETWORK: Optional[str] = None
    HELEKET_INVOICE_LIFETIME: int = 3600
    HELEKET_MARKUP_PERCENT: float = 0.0
    HELEKET_WEBHOOK_PATH: str = "/heleket-webhook"
    HELEKET_WEBHOOK_HOST: str = "0.0.0.0"
    HELEKET_WEBHOOK_PORT: int = 8086
    HELEKET_CALLBACK_URL: Optional[str] = None
    HELEKET_RETURN_URL: Optional[str] = None
    HELEKET_SUCCESS_URL: Optional[str] = None

    MULENPAY_ENABLED: bool = False
    MULENPAY_API_KEY: Optional[str] = None
    MULENPAY_SECRET_KEY: Optional[str] = None
    MULENPAY_SHOP_ID: Optional[int] = None
    MULENPAY_BASE_URL: str = "https://mulenpay.ru/api"
    MULENPAY_WEBHOOK_PATH: str = "/mulenpay-webhook"
    MULENPAY_DISPLAY_NAME: str = "Mulen Pay"
    MULENPAY_DESCRIPTION: str = "Пополнение баланса"
    MULENPAY_LANGUAGE: str = "ru"
    MULENPAY_VAT_CODE: int = 0

    DISPLAY_NAME_BANNED_KEYWORDS: str = "\n".join(
        DEFAULT_DISPLAY_NAME_BANNED_KEYWORDS
    )
    MULENPAY_PAYMENT_SUBJECT: int = 4
    MULENPAY_PAYMENT_MODE: int = 4
    MULENPAY_MIN_AMOUNT_KOPEKS: int = 10000
    MULENPAY_MAX_AMOUNT_KOPEKS: int = 10000000
    MULENPAY_IFRAME_EXPECTED_ORIGIN: Optional[str] = None

    PAL24_ENABLED: bool = False
    PAL24_API_TOKEN: Optional[str] = None
    PAL24_SHOP_ID: Optional[str] = None
    PAL24_SIGNATURE_TOKEN: Optional[str] = None
    PAL24_BASE_URL: str = "https://pal24.pro/api/v1/"
    PAL24_WEBHOOK_PATH: str = "/pal24-webhook"
    PAL24_WEBHOOK_PORT: int = 8084
    PAL24_PAYMENT_DESCRIPTION: str = "Пополнение баланса"
    PAL24_MIN_AMOUNT_KOPEKS: int = 10000
    PAL24_MAX_AMOUNT_KOPEKS: int = 100000000
    PAL24_REQUEST_TIMEOUT: int = 30
    PAL24_SBP_BUTTON_TEXT: Optional[str] = None
    PAL24_CARD_BUTTON_TEXT: Optional[str] = None
    PAL24_SBP_BUTTON_VISIBLE: bool = True
    PAL24_CARD_BUTTON_VISIBLE: bool = True

    PLATEGA_ENABLED: bool = False
    PLATEGA_MERCHANT_ID: Optional[str] = None
    PLATEGA_SECRET: Optional[str] = None
    PLATEGA_DISPLAY_NAME: str = "Platega"
    PLATEGA_BASE_URL: str = "https://app.platega.io"
    PLATEGA_RETURN_URL: Optional[str] = None
    PLATEGA_FAILED_URL: Optional[str] = None
    PLATEGA_CURRENCY: str = "RUB"
    PLATEGA_ACTIVE_METHODS: str = "2,10,11,12,13"
    PLATEGA_MIN_AMOUNT_KOPEKS: int = 10000
    PLATEGA_MAX_AMOUNT_KOPEKS: int = 100000000
    PLATEGA_WEBHOOK_PATH: str = "/platega-webhook"
    PLATEGA_WEBHOOK_HOST: str = "0.0.0.0"
    PLATEGA_WEBHOOK_PORT: int = 8086
    PLATEGA_UNIVERSAL_ENABLED: bool = False

    WATA_ENABLED: bool = False
    WATA_BASE_URL: str = "https://api.wata.pro/api/h2h"
    WATA_ACCESS_TOKEN: Optional[str] = None
    WATA_TERMINAL_PUBLIC_ID: Optional[str] = None
    WATA_PAYMENT_DESCRIPTION: str = "Пополнение баланса"
    WATA_PAYMENT_TYPE: str = "OneTime"
    WATA_SUCCESS_REDIRECT_URL: Optional[str] = None
    WATA_FAIL_REDIRECT_URL: Optional[str] = None
    WATA_LINK_TTL_MINUTES: Optional[int] = None
    WATA_MIN_AMOUNT_KOPEKS: int = 10000
    WATA_MAX_AMOUNT_KOPEKS: int = 100000000
    WATA_REQUEST_TIMEOUT: int = 30
    WATA_WEBHOOK_PATH: str = "/wata-webhook"
    WATA_WEBHOOK_HOST: str = "0.0.0.0"
    WATA_WEBHOOK_PORT: int = 8085
    WATA_PUBLIC_KEY_URL: Optional[str] = None
    WATA_PUBLIC_KEY_CACHE_SECONDS: int = 3600
    # Отдельные терминалы витрин, JSON: {"quattra": {"access_token": "…",
    # "terminal_public_id": "…", "success_url": "…", "fail_url": "…"}}
    # (редиректы необязательны). Бот привязывается к терминалу через
    # scripts.copycats set BOT wata_terminal=quattra, без привязки — терминал выше.
    # Вебхук общий: подпись одним ключом WATA, платёж находим по orderId.
    WATA_EXTRA_TERMINALS: Optional[str] = None

    # --- 1Payment (СБП с рекуррентами по токену) ---
    # Подключается ТОЛЬКО через роутер платежей и только на поверхностях оплаты
    # тарифа (ONEPAYMENT_ROUTER_SOURCES). Пополнение баланса не трогает.
    ONEPAYMENT_ENABLED: bool = False
    ONEPAYMENT_PARTNER_ID: Optional[str] = None
    ONEPAYMENT_PROJECT_ID: Optional[str] = None
    ONEPAYMENT_API_KEY: Optional[str] = None
    ONEPAYMENT_BASE_URL: str = "https://api.1payment.com"
    ONEPAYMENT_SHOP_URL: Optional[str] = None
    ONEPAYMENT_DISPLAY_NAME: str = "1Payment"
    # form — init_form (хостед-страница выбора банка), gate — init_payment (прямая ссылка СБП)
    ONEPAYMENT_INIT_METHOD: str = "form"
    ONEPAYMENT_SUCCESS_URL: Optional[str] = None
    ONEPAYMENT_FAILURE_URL: Optional[str] = None
    ONEPAYMENT_MIN_AMOUNT_KOPEKS: int = 10000
    ONEPAYMENT_MAX_AMOUNT_KOPEKS: int = 100000000
    ONEPAYMENT_REQUEST_TIMEOUT: int = 30
    ONEPAYMENT_WEBHOOK_PATH: str = "/onepayment-webhook"
    ONEPAYMENT_WEBHOOK_HOST: str = "0.0.0.0"
    ONEPAYMENT_WEBHOOK_PORT: int = 8088
    ONEPAYMENT_ACCEPT_TEST_PAYMENTS: bool = False
    ONEPAYMENT_ROUTER_SOURCES: str = "subscription_cart,tariff_partial,simple_pay"
    # Рубильник автосписаний. Как и PAYMENT_ROUTER_*, НЕ класть в .env — иначе
    # значение заморозится и админка перестанет его переключать.
    ONEPAYMENT_RECURRING_ENABLED: bool = True
    ONEPAYMENT_RECURRING_DAYS_BEFORE: int = 1
    ONEPAYMENT_RECURRING_MAX_ATTEMPTS: int = 3
    # Кнопка «СБП или картой, разово» на СБП-счёте 1Payment: ведёт на
    # универсальную страницу Platega.
    ONEPAYMENT_CARD_BUTTON_ENABLED: bool = True

    # Smerch: СБП, только явно разрешённые витрины.
    SMERCH_ENABLED: bool = False
    SMERCH_API_KEY: Optional[str] = None
    SMERCH_MERCHANT_ID: Optional[str] = None
    SMERCH_WEBHOOK_SECRET: Optional[str] = None
    SMERCH_BASE_URL: str = "https://api.smerch.io/api/v1"
    SMERCH_ALLOWED_BOT_IDS: str = ""
    SMERCH_MIN_AMOUNT_KOPEKS: int = 1000
    SMERCH_MAX_AMOUNT_KOPEKS: int = 10000000
    SMERCH_REQUEST_TIMEOUT: int = 30
    SMERCH_WEBHOOK_PATH: str = "/smerch-webhook"
    PAYMENT_ROUTER_WEIGHT_SMERCH: int = 0

    def is_smerch_configured(self) -> bool:
        secret = self.SMERCH_WEBHOOK_SECRET or ""
        return bool(self.SMERCH_API_KEY and secret and "*" not in secret and "…" not in secret)

    def is_smerch_enabled(self) -> bool:
        return bool(self.SMERCH_ENABLED) and self.is_smerch_configured()

    def is_smerch_bot_allowed(self, bot_id: Optional[int]) -> bool:
        allowed = {part.strip() for part in self.SMERCH_ALLOWED_BOT_IDS.split(",") if part.strip()}
        return bot_id is not None and str(bot_id) in allowed

    def get_smerch_display_name(self) -> str:
        return "Smerch"

    def get_smerch_webhook_url(self) -> Optional[str]:
        if self.WEBHOOK_URL:
            return f"{self.WEBHOOK_URL.rstrip('/')}{self.SMERCH_WEBHOOK_PATH}"
        return None

    # --- AuraPay (карта / СБП на странице кассы) ---
    # Подключается только через роутер платежей. Глобальный вес 0: шлюз
    # выпадает лишь там, где его вес задан у витрины или её группы
    # (scripts.copycats weights BOT aurapay=1).
    AURAPAY_ENABLED: bool = False
    AURAPAY_SHOP_ID: Optional[str] = None
    AURAPAY_API_KEY: Optional[str] = None
    # Секретный ключ #2 из настроек кассы — им подписаны вебхуки
    AURAPAY_SECRET_KEY: Optional[str] = None
    AURAPAY_BASE_URL: str = "https://app.aurapay.tech"
    AURAPAY_DISPLAY_NAME: str = "AuraPay"
    AURAPAY_MIN_AMOUNT_KOPEKS: int = 1000
    AURAPAY_MAX_AMOUNT_KOPEKS: int = 10000000
    AURAPAY_INVOICE_LIFETIME_MINUTES: int = 60
    AURAPAY_REQUEST_TIMEOUT: int = 30
    AURAPAY_WEBHOOK_PATH: str = "/aurapay-webhook"
    # Отдельные кассы витрин, JSON: {"mig": {"shop_id": "…", "api_key": "…",
    # "secret_key": "…"}}. Бот привязывается к кассе через
    # scripts.copycats set BOT aurapay_shop=mig, без привязки — касса выше.
    # Вебхук общий: кассу узнаём по shop_id в теле.
    AURAPAY_EXTRA_SHOPS: Optional[str] = None

    # --- Роутер платежей: единая кнопка «Оплатить» со взвешенным выбором шлюза ---
    # ВАЖНО: эти ключи НЕ должны попадать в .env — иначе BotConfigurationService
    # перестанет их применять (ENV_OVERRIDE_KEYS) и рубильник «замёрзнет».
    PAYMENT_ROUTER_ENABLED: bool = False
    PAYMENT_ROUTER_SURFACES: str = (
        "balance_topup,subscription_cart,tariff_partial,simple_pay,cabinet,miniapp"
    )
    PAYMENT_ROUTER_WEIGHT_PLATEGA: int = 1
    PAYMENT_ROUTER_WEIGHT_WATA: int = 0
    PAYMENT_ROUTER_WEIGHT_YOOKASSA: int = 0
    PAYMENT_ROUTER_WEIGHT_ONEPAYMENT: int = 0
    PAYMENT_ROUTER_WEIGHT_AURAPAY: int = 0
    PAYMENT_ROUTER_FALLBACK_ENABLED: bool = True
    PAYMENT_ROUTER_LOG_ENABLED: bool = True

    # CloudPayments
    CLOUDPAYMENTS_ENABLED: bool = False
    CLOUDPAYMENTS_PUBLIC_ID: Optional[str] = None
    CLOUDPAYMENTS_API_SECRET: Optional[str] = None
    CLOUDPAYMENTS_API_URL: str = "https://api.cloudpayments.ru"
    CLOUDPAYMENTS_WIDGET_URL: str = "https://widget.cloudpayments.ru/show"
    CLOUDPAYMENTS_DESCRIPTION: str = "Пополнение баланса"
    CLOUDPAYMENTS_CURRENCY: str = "RUB"
    CLOUDPAYMENTS_MIN_AMOUNT_KOPEKS: int = 5000
    CLOUDPAYMENTS_MAX_AMOUNT_KOPEKS: int = 10000000
    CLOUDPAYMENTS_WEBHOOK_PATH: str = "/cloudpayments-webhook"
    CLOUDPAYMENTS_WEBHOOK_HOST: str = "0.0.0.0"
    CLOUDPAYMENTS_WEBHOOK_PORT: int = 8087
    CLOUDPAYMENTS_RETURN_URL: Optional[str] = None
    CLOUDPAYMENTS_SKIN: str = "mini"  # mini, classic, modern
    CLOUDPAYMENTS_REQUIRE_EMAIL: bool = False
    CLOUDPAYMENTS_TEST_MODE: bool = False

    # Apple In-App Purchase (StoreKit 2 server-side verification)
    APPLE_IAP_BUNDLE_ID: Optional[str] = "com.letovpn.ios"
    # App Store Connect numeric app id — required by SignedDataVerifier for the
    # Production environment only (raises ValueError otherwise); Sandbox works without it.
    APPLE_IAP_APP_APPLE_ID: Optional[int] = None
    APPLE_IAP_PRODUCTS: str = (
        '{"com.letovpn.ios.subscription.monthly": {"plan_code": "solo", "period_days": 30}, '
        '"com.letovpn.ios.subscription.yearly": {"plan_code": "solo", "period_days": 365}}'
    )

    MAIN_MENU_MODE: str = "default"
    CONNECT_BUTTON_MODE: str = "guide"
    MINIAPP_CUSTOM_URL: str = ""
    MINIAPP_STATIC_PATH: str = "miniapp"
    MINIAPP_PURCHASE_URL: str = ""
    MINIAPP_SERVICE_NAME_EN: str = "Bedolaga VPN"
    MINIAPP_SERVICE_NAME_RU: str = "Bedolaga VPN"
    MINIAPP_SERVICE_DESCRIPTION_EN: str = "Secure & Fast Connection"
    MINIAPP_SERVICE_DESCRIPTION_RU: str = "Безопасное и быстрое подключение"
    CONNECT_BUTTON_HAPP_DOWNLOAD_ENABLED: bool = False
    HAPP_CRYPTOLINK_REDIRECT_TEMPLATE: Optional[str] = None
    HAPP_DOWNLOAD_LINK_IOS: Optional[str] = None
    HAPP_DOWNLOAD_LINK_ANDROID: Optional[str] = None
    HAPP_DOWNLOAD_LINK_MACOS: Optional[str] = None
    HAPP_DOWNLOAD_LINK_WINDOWS: Optional[str] = None
    HAPP_DOWNLOAD_LINK_PC: Optional[str] = None
    # Наше iOS/macOS-приложение Incy — заменяет Happ во всём Apple-флоу
    INCY_APP_DOWNLOAD_LINK_IOS: str = DEFAULT_INCY_APP_DOWNLOAD_LINK_IOS
    LETO_APP_DOWNLOAD_LINK_ANDROID: Optional[str] = None
    LETO_APP_DOWNLOAD_LINK_ANDROID_APK: Optional[str] = None
    LETO_APP_DOWNLOAD_LINK_IOS: Optional[str] = None
    LETO_APP_DOWNLOAD_LINK_WINDOWS: Optional[str] = None
    LETO_APP_DOWNLOAD_LINK_MACOS: Optional[str] = None
    # Android TV ships a separate build, installed from Google Play.
    LETO_APP_DOWNLOAD_LINK_ANDROID_TV: Optional[str] = None

    # --- Бренд копикэта -------------------------------------------------
    # Один код обслуживает несколько витрин. Имя приложения нигде не
    # захардкожено: тексты пишутся с "Leto", а подстановка на лету меняет
    # его на бренд конкретного бота. Пустое значение = остаёмся Leto.
    VPN_BRAND_NAME: str = ""
    # Витрина без собственного приложения показывает только Happ/Incy.
    BRAND_HAS_OWN_APP: bool = True
    # Канал: пустое значение убирает блок "подпишись" целиком.
    BRAND_CHANNEL_ENABLED: bool = True
    # Лучи и магазин наград: у копикэта остаётся голая рефка.
    BRAND_RAYS_ENABLED: bool = True
    # Юридические страницы основного бренда. У копикетов — COPYCAT_* ниже или своё в mirror_bots.yaml.
    PRIVACY_POLICY_URL: str = "https://telegra.ph/Politika-konfidencialnosti-07-20-101"
    TERMS_URL: str = "https://telegra.ph/Polzovatelskoe-soglashenie-07-20-32"
    # Общие значения для всех копикетов: заполняются, когда в записи бота
    # ничего не задано. Саппорт — общий бот поддержки витрин, домен — нейтральный
    # хост ключ-ссылки (прокси на ту же панель).
    COPYCAT_SUPPORT_USERNAME: str = "@vpnsupporthq_bot"
    COPYCAT_SUBSCRIPTION_DOMAIN: str = "sbs.newagetechnologies.live"
    COPYCAT_PRIVACY_POLICY_URL: str = "https://telegra.ph/Politika-konfidencialnosti-09-24-106"
    COPYCAT_TERMS_URL: str = "https://telegra.ph/Polzovatelskoe-soglashenie-09-24-52"
    # Страница-переход в Happ (Telegram не пускает happ:// в кнопку). У витрин
    # она живёт на их домене, иначе кнопка «Подключиться» показывала бы адрес
    # основного бренда.
    COPYCAT_HAPP_REDIRECT_TEMPLATE: str = "https://sbs.newagetechnologies.live/redirect/?redirect_to="

    # Автообновление десктопного приложения (публичный манифест /cabinet/app/update).
    # Правится в админке: релиз = смена версии/ссылки/хеша без редеплоя.
    APP_UPDATE_WINDOWS_ENABLED: bool = False
    APP_UPDATE_WINDOWS_VERSION: Optional[str] = None
    APP_UPDATE_WINDOWS_URL: Optional[str] = None
    # Запасные ссылки через запятую (напр. зеркало на GitHub Releases):
    # апдейтер идёт по списку сверху вниз, если основная недоступна.
    APP_UPDATE_WINDOWS_MIRRORS: Optional[str] = None
    # SHA-256 установщика: без него апдейтер не может проверить, что скачал
    # именно наш файл (подмена зеркала = запуск чужого exe у пользователя).
    APP_UPDATE_WINDOWS_SHA256: Optional[str] = None
    # Версия, ниже которой обновление обязательное.
    APP_UPDATE_WINDOWS_MIN_VERSION: Optional[str] = None
    APP_UPDATE_WINDOWS_NOTES: Optional[str] = None

    # Страница «Поделиться доступом» (/s/{token} на сайте)
    SHARE_SITE_BASE_URL: str = ""  # напр. https://info.letovpn.com
    SHARE_MAX_ACTIVATIONS: int = 10
    # Метод подключения на share-странице: "leto_code" | "incy_link" | "happ_link".
    # Релиз нашего приложения на платформе = флип значения, без изменений кода.
    SHARE_PLATFORM_ANDROID: str = "leto_code"
    SHARE_PLATFORM_IOS: str = "happ_link"
    SHARE_PLATFORM_WINDOWS: str = "happ_link"
    SHARE_PLATFORM_MACOS: str = "happ_link"
    HIDE_SUBSCRIPTION_LINK: bool = False
    ENABLE_LOGO_MODE: bool = True
    LOGO_FILE: str = "vpn_logo.png"
    # Копикеты живут в БД (copycat_bots/copycat_groups). Эти два источника
    # читаются только для первичного импорта в пустую таблицу.
    MIRROR_BOTS: str = "[]"
    MIRROR_BOTS_FILE: str = "mirror_bots.yaml"
    # Как часто бот перечитывает копикетов из БД: новые поднимаются, выключенные
    # гасятся, правки бренда и весов роутера подхватываются без рестарта.
    COPYCAT_SYNC_INTERVAL_SECONDS: int = 60
    BOT_IMAGES_DIR: str = "bot_images"

    # Платформа для владельцев витрин: в этом боте (Telegram id) любой может
    # подключить своего VPN-бота. 0 — платформа выключена.
    OWNER_PLATFORM_BOT_ID: int = 0
    # Группа копикетов, в которую попадают боты владельцев.
    OWNER_BOTS_GROUP: str = "owners"
    # Куда сохраняются картинки ботов владельцев (каталог должен быть
    # доступен на запись — в докере смонтирован ./data).
    OWNER_BOT_IMAGES_DIR: str = "data/bot_logos"
    OWNER_MAX_BOTS: int = 10
    OWNER_DEFAULT_REVSHARE_PERCENT: int = 60
    # Минимальная цена Solo за месяц, ₽ — поверх минимальных цен для покупателей.
    OWNER_PRICE_MIN_SOLO_RUB: int = 120
    # Схема с минимальными ценами для покупателей ботов владельцев: ниже них
    # владелец цену не поставит. Нет такой схемы — минимум = текущие цены
    # основного бота для новых пользователей.
    OWNER_PRICE_FLOOR_SCHEME: str = "owner-floor"
    # Цены на 3 мес / 1 год / 2 года из месячной цены владельца: "дней:множитель".
    OWNER_PRICE_PERIOD_MULTIPLIERS: str = "90:1.78,360:4.875,720:6.75"
    # Ссылки в меню владельца. Пусто — ссылки бренда бота-платформы.
    OWNER_TERMS_URL: str = ""
    OWNER_PRIVACY_URL: str = ""
    # Вывод заработка: продажи старше N дней, курс ЦБ + наценка, комиссия сети.
    OWNER_PAYOUT_HOLD_DAYS: int = 7
    OWNER_PAYOUT_RATE_MARKUP_PERCENT: float = 7.0
    OWNER_PAYOUT_FEE_USDT: float = 3.0

    # Конструктор VPN-ботов: отдельный Telegram-бот (app/constructor) поверх той
    # же платформы владельцев. В боте — быстрый старт и мастер создания, всё
    # управление — в мини-аппе. Пустой токен — конструктор выключен.
    CONSTRUCTOR_BOT_TOKEN: str = ""
    # HTTPS-адрес мини-аппа конструктора (кнопки «Открыть приложение»).
    CONSTRUCTOR_WEBAPP_URL: str = ""
    # Живой пример VPN-бота для кнопки «Пример». Пусто — кнопки нет.
    CONSTRUCTOR_EXAMPLE_BOT_URL: str = ""
    # Поддержка самого конструктора (кнопка «Поддержка» в боте и мини-аппе).
    CONSTRUCTOR_SUPPORT_USERNAME: str = "@letosupportbot"
    # Правовые документы Leto VPN, под которыми работает конструктор.
    CONSTRUCTOR_PRIVACY_URL: str = "https://info.letovpn.com/privacy"
    CONSTRUCTOR_TERMS_URL: str = "https://info.letovpn.com/terms"
    CONSTRUCTOR_REQUISITES_URL: str = "https://info.letovpn.com/requisites"
    # Собранный фронтенд мини-аппа; веб-сервер отдаёт его по /constructor/.
    CONSTRUCTOR_WEBAPP_STATIC_PATH: str = "constructor_web/dist"
    # Сколько мини-апп принимает подпись Telegram (initData), с. Telegram Desktop
    # кэширует её и подолгу отдаёт старый auth_date (tdesktop#28303), поэтому
    # по умолчанию — год, а не сутки.
    CONSTRUCTOR_INIT_DATA_MAX_AGE_SECONDS: int = 365 * 24 * 3600
    # true — «Создать VPN бота» в боте-платформе ведёт в конструктор, а не во
    # встроенный мастер. Включать, когда конструктор проверен.
    OWNER_PLATFORM_REDIRECT_TO_CONSTRUCTOR: bool = False
    # Продвижение конструктора в Leto (основной бот и зеркала, не копикеты):
    # блок и кнопка на экране рефералки, строка в уведомлении о реферальном
    # доходе, авто-рассылки платящим (14-й день) и бесплатникам (4-й день после
    # триала). Включать, когда в конструкторе станет 70%.
    CONSTRUCTOR_PROMO_ENABLED: bool = False
    # Username конструктора для ссылок, если сам бот конструктора в этом
    # процессе не поднят.
    CONSTRUCTOR_PROMO_BOT_USERNAME: str = "VPNConstructorApp"
    # Разовая досылка рассылок про конструктор старой базе (у кого день
    # рассылки уже прошёл): сколько человек в день на каждую рассылку, в 19:00
    # МСК вместе с авто-рассылкой. 0 — досылки нет.
    CONSTRUCTOR_PROMO_BULK_DAILY_LIMIT: int = 0

    # Админка копикетов: отдельный Telegram-бот (app/copycat_admin) со сводкой,
    # списком витрин и добавлением новых. Пустой токен — выключена.
    COPYCAT_ADMIN_BOT_TOKEN: str = ""
    # Telegram id через запятую, кому бот отвечает. Пусто — никому.
    COPYCAT_ADMIN_USER_IDS: str = ""
    SKIP_RULES_ACCEPT: bool = False
    SKIP_REFERRAL_CODE: bool = False

    DEFAULT_LANGUAGE: str = "ru"
    AVAILABLE_LANGUAGES: str = "ru,en"
    LANGUAGE_SELECTION_ENABLED: bool = True
    
    LOG_LEVEL: str = "INFO"
    LOG_FILE: str = "logs/bot.log"
    
    DEBUG: bool = False
    WEBHOOK_URL: Optional[str] = None
    WEBHOOK_PATH: str = "/webhook"
    WEBHOOK_SECRET_TOKEN: Optional[str] = None
    WEBHOOK_DROP_PENDING_UPDATES: bool = True
    WEBHOOK_MAX_QUEUE_SIZE: int = 1024
    WEBHOOK_WORKERS: int = 4
    WEBHOOK_ENQUEUE_TIMEOUT: float = 0.1
    WEBHOOK_WORKER_SHUTDOWN_TIMEOUT: float = 30.0
    BOT_RUN_MODE: str = "polling"

    WEB_API_ENABLED: bool = False
    WEB_API_HOST: str = "0.0.0.0"
    WEB_API_PORT: int = 8080
    WEB_API_WORKERS: int = 1
    WEB_API_ALLOWED_ORIGINS: str = "*"
    WEB_API_DOCS_ENABLED: bool = False
    WEB_API_TITLE: str = "Remnawave Bot Admin API"
    WEB_API_VERSION: str = "1.0.0"
    WEB_API_DEFAULT_TOKEN: Optional[str] = None
    WEB_API_DEFAULT_TOKEN_NAME: str = "Bootstrap Token"
    WEB_API_TOKEN_HASH_ALGORITHM: str = "sha256"
    WEB_API_REQUEST_LOGGING: bool = True
    # Подпись действий поддержки (ChatSupport): начисление баланса, тариф, сброс
    # устройств через /cabinet/internal/support. Пусто — действия выключены.
    SUPPORT_ACTIONS_SECRET: Optional[str] = None

    # Личный кабинет (веб-аутентификация без Telegram)
    CABINET_ENABLED: bool = True
    CABINET_JWT_SECRET: Optional[str] = None  # если пусто — выводится из BOT_TOKEN
    CABINET_JWT_TTL_HOURS: int = 720
    CABINET_BASE_URL: str = ""  # для реф-ссылок и return_url оплат
    CABINET_EMAIL_VERIFICATION: bool = False
    CABINET_OTP_TTL_MINUTES: int = 10
    CABINET_OTP_RESEND_SECONDS: int = 60  # минимальный интервал между отправками кода
    CABINET_OTP_MAX_ATTEMPTS: int = 5

    # Вход в кабинет через внешние аккаунты (регистрация + вход одной кнопкой).
    # Redirect URI у провайдера: {CABINET_OAUTH_REDIRECT_BASE}/app/auth/oauth/<provider>,
    # где provider = yandex | vk. Пусто — берётся CABINET_BASE_URL.
    CABINET_OAUTH_REDIRECT_BASE: str = ""
    # Дополнительные разрешённые базы redirect URI через запятую (например,
    # http://localhost:5173 для локальной отладки).
    CABINET_OAUTH_EXTRA_REDIRECT_BASES: str = ""
    CABINET_OAUTH_HTTP_TIMEOUT_SECONDS: int = 15

    # Резервный вход «почта + пароль». Пароль кабинет просит задать после входа
    # через Яндекс/VK/MAX, но сам вход по паролю включаем, только если провайдер
    # нас заблокирует. false — кнопки на сайте нет, /cabinet/auth/login отвечает 403.
    CABINET_PASSWORD_LOGIN_ENABLED: bool = False
    # Ключ шифрования копии пароля для сверки поддержкой (Fernet-ключ или любая
    # длинная строка). Пусто — выводится из CABINET_JWT_SECRET. Смена ключа делает
    # старые копии нечитаемыми (сверка вернёт available=false), вход не ломается.
    CABINET_PASSWORD_ESCROW_KEY: str = ""

    # Яндекс ID: https://oauth.yandex.ru/client/new (платформа «Веб-сервисы»,
    # доступы login:info и login:email).
    YANDEX_OAUTH_ENABLED: bool = False
    YANDEX_OAUTH_CLIENT_ID: str = ""
    YANDEX_OAUTH_CLIENT_SECRET: str = ""
    YANDEX_OAUTH_AUTHORIZE_URL: str = "https://oauth.yandex.ru/authorize"
    YANDEX_OAUTH_TOKEN_URL: str = "https://oauth.yandex.ru/token"
    YANDEX_OAUTH_USERINFO_URL: str = "https://login.yandex.ru/info"

    # VK ID: https://id.vk.com/about/business/go (приложение типа «Веб»).
    VK_ID_ENABLED: bool = False
    VK_ID_CLIENT_ID: str = ""
    VK_ID_SCOPE: str = "vkid.personal_info email"
    VK_ID_AUTHORIZE_URL: str = "https://id.vk.com/authorize"
    VK_ID_TOKEN_URL: str = "https://id.vk.com/oauth2/auth"
    VK_ID_USERINFO_URL: str = "https://id.vk.com/oauth2/user_info"

    # MAX: у мессенджера нет OAuth, вход идёт через бота по deep link
    # https://max.ru/<MAX_BOT_USERNAME>?start=cabinet — бот присылает ссылку входа.
    # Апдейты бот получает webhook'ом (MAX_WEBHOOK_URL) или long polling'ом.
    MAX_AUTH_ENABLED: bool = False
    MAX_BOT_TOKEN: str = ""
    MAX_BOT_USERNAME: str = ""
    MAX_API_URL: str = "https://platform-api2.max.ru"
    # Публичный URL вебхука: https://<cabinetapi>/cabinet/auth/max/webhook.
    # Пусто — бот работает long polling'ом (удобно локально).
    MAX_WEBHOOK_URL: str = ""
    MAX_WEBHOOK_SECRET: str = ""

    # Аккаунт для проверяющих в App Store и Google Play. Вход у нас без пароля,
    # код приходит письмом — проверяющий такой почты не читает. Для одного этого
    # адреса код постоянный и письмо не отправляется; его указывают в форме подачи.
    # Пустой REVIEW_ACCOUNT_EMAIL полностью выключает механизм.
    # Код ровно шесть цифр: столько принимают поля ввода в приложении и на /tv.
    REVIEW_ACCOUNT_EMAIL: str = "googleplay.review@letovpn.com"
    REVIEW_ACCOUNT_OTP_CODE: str = "481902"

    # Уведомления кабинета (лента + SSE)
    CABINET_NOTIFICATIONS_ENABLED: bool = True
    CABINET_NOTIFICATIONS_RETENTION_DAYS: int = 90
    CABINET_NOTIFICATIONS_MAX_PER_USER: int = 200
    CABINET_NOTIFICATIONS_SSE_MAX_CONNECTIONS: int = 5  # одновременных SSE-стримов на пользователя
    CABINET_NOTIFICATIONS_SSE_TICKET_TTL_SECONDS: int = 300
    CABINET_NOTIFICATIONS_HEARTBEAT_SECONDS: int = 25

    # Push-уведомления приложений: webhook в teleVpn-бэкенд, который шлёт FCM.
    # Достаточно задать APP_PUSH_WEBHOOK_URL — ключ по умолчанию совпадает с
    # дефолтом PUSH_INBOUND_API_KEY бэкенда (оба репо приватные).
    APP_PUSH_ENABLED: bool = True
    APP_PUSH_WEBHOOK_URL: str = ""  # напр. https://backend.example.com/internal/v1/push/notify
    APP_PUSH_API_KEY: str = (
        "49b98d0ceb54381d80cd51c2ec19c64918cb12ad3092258696e9b09d6bc1bf09"
    )
    APP_PUSH_TIMEOUT_SECONDS: int = 10

    # Подключение телевизора из Telegram: вебхук в тот же teleVpn-бэкенд.
    # Ключ и таймаут общие с APP_PUSH_* — это тот же доверенный канал.
    # Пусто → кнопка «Войти через Telegram» на letovpn.com/tv работать не будет.
    APP_TV_PAIRING_WEBHOOK_URL: str = ""  # напр. https://m-app.letovpn.com/internal/v1/tv/pairing/telegram

    # SendGrid (письма кабинета: коды подтверждения)
    SENDGRID_API_KEY: Optional[str] = None
    SENDGRID_FROM_EMAIL: Optional[str] = None
    SENDGRID_FROM_NAME: str = "LetoVPN"
    SENDGRID_MOCK: bool = False  # true: код пишется в лог вместо отправки письма

    # hCaptcha (защита email-входа/регистрации кабинета)
    HCAPTCHA_ENABLED: bool = False
    HCAPTCHA_SECRET_KEY: Optional[str] = None

    APP_CONFIG_PATH: str = "app-config.json"
    ENABLE_DEEP_LINKS: bool = True
    APP_CONFIG_CACHE_TTL: int = 3600 

    VERSION_CHECK_ENABLED: bool = True
    VERSION_CHECK_REPO: str = "fr1ngg/remnawave-bedolaga-telegram-bot"
    VERSION_CHECK_INTERVAL_HOURS: int = 1

    BACKUP_AUTO_ENABLED: bool = True
    BACKUP_INTERVAL_HOURS: int = 24
    BACKUP_TIME: str = "03:00"
    BACKUP_MAX_KEEP: int = 7
    BACKUP_COMPRESSION: bool = True
    BACKUP_INCLUDE_LOGS: bool = False
    BACKUP_LOCATION: str = "/app/data/backups"
    BACKUP_SEND_ENABLED: bool = False
    BACKUP_SEND_CHAT_ID: Optional[str] = None
    BACKUP_SEND_TOPIC_ID: Optional[int] = None

    EXTERNAL_ADMIN_TOKEN: Optional[str] = None
    EXTERNAL_ADMIN_TOKEN_BOT_ID: Optional[int] = None

    @field_validator('MAIN_MENU_MODE', mode='before')
    @classmethod
    def normalize_main_menu_mode(cls, value: Optional[str]) -> str:
        if not value:
            return "default"

        normalized = str(value).strip().lower()
        aliases = {
            "classic": "default",
            "default": "default",
            "full": "default",
            "standard": "default",
            "text": "text",
            "text_only": "text",
            "textual": "text",
            "minimal": "text",
        }

        mode = aliases.get(normalized, normalized)
        if mode not in {"default", "text"}:
            raise ValueError("MAIN_MENU_MODE must be one of: default, text")
        return mode

    @field_validator('SERVER_STATUS_MODE', mode='before')
    @classmethod
    def normalize_server_status_mode(cls, value: Optional[str]) -> str:
        if not value:
            return "disabled"

        normalized = str(value).strip().lower()
        aliases = {
            "off": "disabled",
            "none": "disabled",
            "disabled": "disabled",
            "external": "external_link",
            "link": "external_link",
            "url": "external_link",
            "external_link": "external_link",
            "miniapp": "external_link_miniapp",
            "mini_app": "external_link_miniapp",
            "mini-app": "external_link_miniapp",
            "webapp": "external_link_miniapp",
            "web_app": "external_link_miniapp",
            "web-app": "external_link_miniapp",
            "external_link_miniapp": "external_link_miniapp",
            "xray": "xray",
            "xraychecker": "xray",
            "xray_metrics": "xray",
            "metrics": "xray",
        }

        mode = aliases.get(normalized, normalized)
        if mode not in {"disabled", "external_link", "external_link_miniapp", "xray"}:
            raise ValueError(
                "SERVER_STATUS_MODE must be one of: disabled, external_link, external_link_miniapp, xray"
            )
        return mode

    @field_validator('SERVER_STATUS_ITEMS_PER_PAGE', mode='before')
    @classmethod
    def ensure_positive_server_status_page_size(cls, value: Optional[int]) -> int:
        try:
            if value is None:
                return 10
            value_int = int(value)
            return max(1, value_int)
        except (TypeError, ValueError):
            return 10

    @field_validator('SERVER_STATUS_REQUEST_TIMEOUT', mode='before')
    @classmethod
    def ensure_positive_server_status_timeout(cls, value: Optional[int]) -> int:
        try:
            if value is None:
                return 10
            value_int = int(value)
            return max(1, value_int)
        except (TypeError, ValueError):
            return 10
    
    @field_validator('LOG_FILE', mode='before')
    @classmethod
    def ensure_log_dir(cls, v):
        log_path = Path(v)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        return str(log_path)
    
    def get_database_url(self) -> str:
        if self.DATABASE_URL and self.DATABASE_URL.strip():
            return self.DATABASE_URL
            
        mode = self.DATABASE_MODE.lower()
        
        if mode == "sqlite":
            return self._get_sqlite_url()
        elif mode == "postgresql":
            return self._get_postgresql_url()
        elif mode == "auto":
            if os.getenv("DOCKER_ENV") == "true" or os.path.exists("/.dockerenv"):
                return self._get_postgresql_url()
            else:
                return self._get_sqlite_url()
        else:
            return self._get_auto_database_url()
    
    def _get_sqlite_url(self) -> str:
        sqlite_path = Path(self.SQLITE_PATH)
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite+aiosqlite:///{sqlite_path.absolute()}"
    
    def _get_postgresql_url(self) -> str:
        return (f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
                f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}")
    
    def _get_auto_database_url(self) -> str:
        if (os.getenv("DOCKER_ENV") == "true" or 
            os.path.exists("/.dockerenv")):
            return self._get_postgresql_url()
        else:
            return self._get_sqlite_url()
    
    def is_postgresql(self) -> bool:
        """Проверяет, используется ли PostgreSQL"""
        return "postgresql" in self.get_database_url()
    
    def is_sqlite(self) -> bool:
        """Проверяет, используется ли SQLite"""
        return "sqlite" in self.get_database_url()
    
    def is_admin(self, user_id: int) -> bool:
        return user_id in self.get_admin_ids()
    
    def get_admin_ids(self) -> List[int]:
        try:
            admin_ids = self.ADMIN_IDS
            
            if isinstance(admin_ids, str):
                if not admin_ids.strip():
                    return []
                return [int(x.strip()) for x in admin_ids.split(',') if x.strip()]
            
            return []
            
        except (ValueError, AttributeError):
            return []

    def get_remnawave_auth_params(self) -> Dict[str, Optional[str]]:
        return {
            "base_url": self.REMNAWAVE_API_URL,
            "api_key": self.REMNAWAVE_API_KEY,
            "secret_key": self.REMNAWAVE_SECRET_KEY,
            "username": self.REMNAWAVE_USERNAME,
            "password": self.REMNAWAVE_PASSWORD,
            "caddy_token": self.REMNAWAVE_CADDY_TOKEN,
            "auth_type": self.REMNAWAVE_AUTH_TYPE
        }

    def get_pal24_sbp_button_text(self, fallback: str) -> str:
        value = (self.PAL24_SBP_BUTTON_TEXT or "").strip()
        return value or fallback

    def get_pal24_card_button_text(self, fallback: str) -> str:
        value = (self.PAL24_CARD_BUTTON_TEXT or "").strip()
        return value or fallback
    
    def is_pal24_sbp_button_visible(self) -> bool:
        return self.PAL24_SBP_BUTTON_VISIBLE
    
    def is_pal24_card_button_visible(self) -> bool:
        return self.PAL24_CARD_BUTTON_VISIBLE
    
    def get_remnawave_user_delete_mode(self) -> str:
        """Возвращает режим удаления пользователей: 'delete' или 'disable'"""
        mode = self.REMNAWAVE_USER_DELETE_MODE.lower().strip()
        return mode if mode in ["delete", "disable"] else "delete"

    def format_remnawave_user_description(
        self,
        *,
        full_name: str,
        username: Optional[str],
        telegram_id: int,
        bot_id: Optional[int] = None,
    ) -> str:
        template = self.REMNAWAVE_USER_DESCRIPTION_TEMPLATE or "Bot user: {full_name} {username}"
        template_for_formatting = template.replace("@{username}", "{username}")

        username_clean = (username or "").lstrip("@")
        values = defaultdict(str, {
            "full_name": full_name,
            "username": f"@{username_clean}" if username_clean else "",
            "username_clean": username_clean,
            "telegram_id": str(telegram_id)
        })

        description = template_for_formatting.format_map(values)

        if not username_clean:
            description = re.sub(r'@(?=\W|$)', '', description)
            description = re.sub(r'\(\s*\)', '', description)

        description = re.sub(r'\s+', ' ', description).strip()
        if bot_id:
            description = f"{description} | bot {bot_id}".lstrip(" |")
        return description

    def format_remnawave_username(
        self,
        *,
        full_name: str,
        username: Optional[str],
        telegram_id: int
    ) -> str:
        template = self.REMNAWAVE_USER_USERNAME_TEMPLATE or "user_{telegram_id}"

        username_clean = (username or "").lstrip("@")
        full_name_value = full_name or ""

        values = defaultdict(str, {
            "full_name": full_name_value,
            "username": username_clean,
            "username_clean": username_clean,
            "telegram_id": str(telegram_id),
        })

        raw_username = template.format_map(values).strip()
        sanitized_username = re.sub(r"[^0-9A-Za-z._-]+", "_", raw_username)
        sanitized_username = re.sub(r"_+", "_", sanitized_username).strip("._-")

        if not sanitized_username:
            sanitized_username = f"user_{telegram_id}"

        return sanitized_username[:64]

    @staticmethod
    def parse_daily_time_list(raw_value: Optional[str]) -> List[time]:
        if not raw_value:
            return []

        segments = re.split(r"[\s,;]+", raw_value.strip())
        seen: set[tuple[int, int]] = set()
        parsed: List[time] = []

        for segment in segments:
            if not segment:
                continue

            try:
                hours_str, minutes_str = segment.split(":", 1)
                hours = int(hours_str)
                minutes = int(minutes_str)
            except (ValueError, AttributeError):
                continue

            if not (0 <= hours < 24 and 0 <= minutes < 60):
                continue

            key = (hours, minutes)
            if key in seen:
                continue

            seen.add(key)
            parsed.append(time(hour=hours, minute=minutes))

        parsed.sort()
        return parsed

    def get_remnawave_auto_sync_times(self) -> List[time]:
        return self.parse_daily_time_list(self.REMNAWAVE_AUTO_SYNC_TIMES)

    def get_display_name_banned_keywords(self) -> List[str]:
        raw_value = self.DISPLAY_NAME_BANNED_KEYWORDS
        if raw_value is None:
            return []

        if isinstance(raw_value, str):
            candidates = re.split(r"[\n,]+", raw_value)
        else:
            candidates = list(raw_value)

        unique: List[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            normalized = str(candidate).strip().lower()
            if not normalized:
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            unique.append(normalized)

        return unique
    
    def get_autopay_warning_days(self) -> List[int]:
        try:
            days = self.AUTOPAY_WARNING_DAYS
            if isinstance(days, str):
                if not days.strip():
                    return [3, 1]
                return [int(x.strip()) for x in days.split(',') if x.strip()]
            return [3, 1]
        except (ValueError, AttributeError):
            return [3, 1]

    def is_autopay_enabled_by_default(self) -> bool:
        value = getattr(self, "DEFAULT_AUTOPAY_ENABLED", True)

        if isinstance(value, str):
            normalized = value.strip().lower()
            return normalized in {"1", "true", "yes", "on"}

        return bool(value)

    def get_tariffs_legacy_cutoff(self) -> Optional[datetime]:
        """Naive-UTC datetime of the tariffs rollout. Users registered at/after this
        moment are treated as 'new' and keep tariffs even when TARIFFS_ENABLED=false."""
        raw = getattr(self, "TARIFFS_LEGACY_CUTOFF", None)
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(str(raw))
        except (ValueError, TypeError):
            return None
        # Normalize to naive UTC to compare with naive-UTC created_at.
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(dt_timezone.utc).replace(tzinfo=None)
        return parsed

    def get_tariffs_new_pricing_cutoff(self) -> Optional[datetime]:
        """Naive-UTC datetime of the price update. Users registered at/after this
        moment get the new prices (Solo 320 / Plus 490 / Pro 690) and lose the
        180-day period; earlier users keep the old prices and 6 months."""
        raw = getattr(self, "TARIFFS_NEW_PRICING_CUTOFF", None)
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(str(raw))
        except (ValueError, TypeError):
            return None
        # Normalize to naive UTC to compare with naive-UTC created_at.
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(dt_timezone.utc).replace(tzinfo=None)
        return parsed

    def get_tariff_sale_discounts(self, now: Optional[datetime] = None) -> Dict[int, int]:
        """{period_days: percent} акции на периоды; пусто, если акция кончилась."""
        until_raw = getattr(self, "TARIFF_SALE_UNTIL", None)
        if until_raw:
            try:
                until = datetime.fromisoformat(str(until_raw))
            except (ValueError, TypeError):
                return {}
            if until.tzinfo is not None:
                until = until.astimezone(dt_timezone.utc).replace(tzinfo=None)
            if (now or datetime.utcnow()) >= until:
                return {}
        discounts: Dict[int, int] = {}
        for part in str(getattr(self, "TARIFF_SALE_PERIODS", "") or "").split(","):
            days, _, percent = part.strip().partition(":")
            try:
                discounts[int(days)] = int(percent or 0)
            except ValueError:
                continue
        return discounts

    def get_legacy_tariff_migration_mode(self) -> str:
        """Normalized mode of the one-off legacy→tariff migration: off | dry | apply."""
        raw = str(getattr(self, "LEGACY_TARIFF_MIGRATION_MODE", "off") or "off").strip().lower()
        return raw if raw in {"off", "dry", "apply"} else "off"

    def get_legacy_tariff_migration_telegram_ids(self) -> List[int]:
        """Optional pilot allow-list for the legacy→tariff migration. Empty = everyone."""
        raw = str(getattr(self, "LEGACY_TARIFF_MIGRATION_TELEGRAM_IDS", "") or "")
        ids: List[int] = []
        for chunk in raw.replace(";", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                ids.append(int(chunk))
            except ValueError:
                continue
        return ids

    def is_auto_purchase_after_topup_enabled(self) -> bool:
        value = getattr(self, "AUTO_PURCHASE_AFTER_TOPUP_ENABLED", False)

        if isinstance(value, str):
            normalized = value.strip().lower()
            return normalized in {"1", "true", "yes", "on"}

        return bool(value)
    
    def get_available_languages(self) -> List[str]:
        defaults = ["ru", "en", "ua", "zh"]

        try:
            langs = self.AVAILABLE_LANGUAGES
        except AttributeError:
            return defaults

        candidates: List[str]

        if isinstance(langs, str):
            if not langs.strip():
                return defaults
            candidates = [chunk.strip() for chunk in langs.split(',')]
        elif isinstance(langs, (list, tuple, set)):
            candidates = [str(item).strip() for item in langs]
        else:
            return defaults

        cleaned: List[str] = []
        seen: set[str] = set()

        for code in candidates:
            if not code:
                continue

            normalized = code.lower()

            if normalized in seen:
                continue

            seen.add(normalized)
            cleaned.append(code)

        return cleaned or defaults

    def is_language_selection_enabled(self) -> bool:
        return bool(getattr(self, "LANGUAGE_SELECTION_ENABLED", True))

    def format_price(self, price_kopeks: int) -> str:
        sign = "-" if price_kopeks < 0 else ""
        rubles, kopeks = divmod(abs(price_kopeks), 100)

        if kopeks:
            value = f"{sign}{rubles}.{kopeks:02d}".rstrip("0").rstrip(".")
            return f"{value} ₽"

        return f"{sign}{rubles} ₽"

    def get_reports_chat_id(self) -> Optional[str]:
        if self.ADMIN_REPORTS_CHAT_ID:
            return self.ADMIN_REPORTS_CHAT_ID
        return self.ADMIN_NOTIFICATIONS_CHAT_ID

    def get_reports_topic_id(self) -> Optional[int]:
        return self.ADMIN_REPORTS_TOPIC_ID or None

    def get_reports_send_time(self) -> Optional[time]:
        value = self.ADMIN_REPORTS_SEND_TIME
        if not value:
            return None

        try:
            hours_str, minutes_str = value.strip().split(":", 1)
            hours = int(hours_str)
            minutes = int(minutes_str)
            if not (0 <= hours <= 23 and 0 <= minutes <= 59):
                raise ValueError
            return time(hour=hours, minute=minutes)
        except (ValueError, AttributeError):
            logging.getLogger(__name__).warning(
                "Некорректное значение ADMIN_REPORTS_SEND_TIME: %s", value
            )
            return None
    
    def kopeks_to_rubles(self, kopeks: int) -> float:
        return kopeks / 100

    def rubles_to_kopeks(self, rubles: float) -> int:
        return int(rubles * 100)

    @staticmethod
    def _normalize_user_tag(value: Optional[str], setting_name: str) -> Optional[str]:
        if value is None:
            return None

        cleaned = str(value).strip().upper()
        if not cleaned:
            return None

        if len(cleaned) > 16:
            logger.warning(
                "Некорректная длина %s: максимум 16 символов, получено %s",
                setting_name,
                len(cleaned),
            )
            return None

        if not USER_TAG_PATTERN.fullmatch(cleaned):
            logger.warning(
                "Некорректный формат %s: допустимы только A-Z, 0-9 и подчёркивание",
                setting_name,
            )
            return None

        return cleaned

    def get_trial_warning_hours(self) -> int:
        return self.TRIAL_WARNING_HOURS

    def get_trial_user_tag(self) -> Optional[str]:
        return self._normalize_user_tag(self.TRIAL_USER_TAG, "TRIAL_USER_TAG")

    def get_paid_subscription_user_tag(self) -> Optional[str]:
        return self._normalize_user_tag(
            self.PAID_SUBSCRIPTION_USER_TAG,
            "PAID_SUBSCRIPTION_USER_TAG",
        )

    def get_paid_internal_squad_uuid(self) -> Optional[str]:
        value = self.PAID_INTERNAL_SQUAD_UUID
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    def get_primary_brand_internal_squad_uuid(self) -> Optional[str]:
        value = self.PRIMARY_BRAND_INTERNAL_SQUAD_UUID
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    def get_bot_username(self) -> Optional[str]:
        username = getattr(self, "BOT_USERNAME", None)
        if not username:
            return None
        normalized = str(username).strip().lstrip("@")
        return normalized or None

    def is_notifications_enabled(self) -> bool:
        return self.ENABLE_NOTIFICATIONS

    def get_main_menu_mode(self) -> str:
        return getattr(self, "MAIN_MENU_MODE", "default")

    def is_text_main_menu_mode(self) -> bool:
        return self.get_main_menu_mode() == "text"

    def get_main_menu_miniapp_url(self) -> Optional[str]:
        for candidate in [self.MINIAPP_CUSTOM_URL, self.MINIAPP_PURCHASE_URL]:
            value = (candidate or "").strip()
            if value:
                return value
        return None
    
    def get_app_config_path(self) -> str:
        if os.path.isabs(self.APP_CONFIG_PATH):
            return self.APP_CONFIG_PATH
        
        project_root = Path(__file__).parent.parent
        return str(project_root / self.APP_CONFIG_PATH)
    
    def is_deep_links_enabled(self) -> bool:
        return self.ENABLE_DEEP_LINKS

    def get_miniapp_branding(self) -> Dict[str, Dict[str, Optional[str]]]:
        def _clean(value: Optional[str]) -> Optional[str]:
            if value is None:
                return None
            value_str = str(value).strip()
            return value_str or None

        name_en = _clean(self.MINIAPP_SERVICE_NAME_EN)
        name_ru = _clean(self.MINIAPP_SERVICE_NAME_RU)
        desc_en = _clean(self.MINIAPP_SERVICE_DESCRIPTION_EN)
        desc_ru = _clean(self.MINIAPP_SERVICE_DESCRIPTION_RU)

        default_name = name_en or name_ru or "RemnaWave VPN"
        default_description = desc_en or desc_ru or "Secure & Fast Connection"

        return {
            "service_name": {
                "default": default_name,
                "en": name_en,
                "ru": name_ru,
            },
            "service_description": {
                "default": default_description,
                "en": desc_en,
                "ru": desc_ru,
            },
        }
    
    def get_app_config_cache_ttl(self) -> int:
        return self.APP_CONFIG_CACHE_TTL

    def build_external_admin_token(self, bot_username: str) -> str:
        """Генерирует детерминированный и криптографически стойкий токен внешней админки."""
        normalized = (bot_username or "").strip().lstrip("@").lower()
        if not normalized:
            raise ValueError("Bot username is required to build external admin token")

        secret = (self.BOT_TOKEN or "").strip()
        if not secret:
            raise ValueError("Bot token is required to build external admin token")

        digest = hmac.new(
            key=secret.encode("utf-8"),
            msg=f"remnawave.external_admin::{normalized}".encode("utf-8"),
            digestmod=hashlib.sha256,
        ).hexdigest()
        return digest[:48]

    def get_external_admin_token(self) -> Optional[str]:
        token = (self.EXTERNAL_ADMIN_TOKEN or "").strip()
        return token or None

    def get_external_admin_bot_id(self) -> Optional[int]:
        try:
            return int(self.EXTERNAL_ADMIN_TOKEN_BOT_ID) if self.EXTERNAL_ADMIN_TOKEN_BOT_ID else None
        except (TypeError, ValueError):  # pragma: no cover - защитная ветка для некорректных значений
            logging.getLogger(__name__).warning(
                "Некорректный идентификатор бота для внешней админки: %s",
                self.EXTERNAL_ADMIN_TOKEN_BOT_ID,
            )
            return None
    
    def is_traffic_selectable(self) -> bool:
        return self.TRAFFIC_SELECTION_MODE.lower() == "selectable"
    
    def is_traffic_fixed(self) -> bool:
        return self.TRAFFIC_SELECTION_MODE.lower() == "fixed"

    def get_fixed_traffic_limit(self) -> int:
        return self.FIXED_TRAFFIC_LIMIT_GB

    def is_devices_selection_enabled(self) -> bool:
        return self.DEVICES_SELECTION_ENABLED

    def get_devices_selection_disabled_amount(self) -> Optional[int]:
        raw_value = self.DEVICES_SELECTION_DISABLED_AMOUNT

        if raw_value in (None, ""):
            return None

        try:
            value = int(raw_value)
        except (TypeError, ValueError):
            logger.warning(
                "Некорректное значение DEVICES_SELECTION_DISABLED_AMOUNT: %s",
                raw_value,
            )
            return None

        if value < 0:
            return 0

        return value

    def get_disabled_mode_device_limit(self) -> Optional[int]:
        return self.get_devices_selection_disabled_amount()

    def is_trial_paid_activation_enabled(self) -> bool:
        return bool(self.TRIAL_PAYMENT_ENABLED)

    def get_trial_activation_price(self) -> int:
        try:
            value = int(self.TRIAL_ACTIVATION_PRICE)
        except (TypeError, ValueError):
            logger.warning(
                "Некорректное значение TRIAL_ACTIVATION_PRICE: %s",
                self.TRIAL_ACTIVATION_PRICE,
            )
            return 0

        if value < 0:
            return 0

        return value

    # --- A/B «доступ за 1 ₽ вместо триала» ---

    @staticmethod
    def _int_or_default(value: Any, default: int, *, minimum: int = 0, maximum: Optional[int] = None) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        if parsed < minimum:
            return minimum
        if maximum is not None and parsed > maximum:
            return maximum
        return parsed

    def is_trial_paid_offer_enabled(self) -> bool:
        """Тест включён и есть чем выставить счёт: без 1Payment оффер бессмыслен."""
        return bool(self.TRIAL_PAID_OFFER_ENABLED) and self.is_onepayment_enabled()

    def get_trial_paid_offer_percent(self) -> int:
        return self._int_or_default(self.TRIAL_PAID_OFFER_PERCENT, 0, minimum=0, maximum=100)

    def get_trial_paid_offer_price_kopeks(self) -> int:
        return self._int_or_default(self.TRIAL_PAID_OFFER_PRICE_KOPEKS, 100, minimum=1)

    def get_trial_paid_offer_access_days(self) -> int:
        return self._int_or_default(self.TRIAL_PAID_OFFER_ACCESS_DAYS, 3, minimum=1)

    def get_trial_paid_offer_plan_code(self) -> str:
        return (self.TRIAL_PAID_OFFER_PLAN_CODE or "solo").strip().lower() or "solo"

    def get_trial_paid_offer_renewal_period_days(self) -> int:
        return self._int_or_default(self.TRIAL_PAID_OFFER_RENEWAL_PERIOD_DAYS, 30, minimum=1)

    def get_trial_paid_offer_recurring_hours_before(self) -> int:
        return self._int_or_default(self.TRIAL_PAID_OFFER_RECURRING_HOURS_BEFORE, 1, minimum=0)

    def get_trial_paid_offer_fallback_trial_minutes(self) -> int:
        """0 — неоплатившим ничего не выдаём; N>0 — через N минут даём обычный триал."""
        return self._int_or_default(self.TRIAL_PAID_OFFER_FALLBACK_TRIAL_MINUTES, 0, minimum=0)

    def is_year_upsell_enabled(self) -> bool:
        return bool(self.YEAR_UPSELL_ENABLED)

    def get_year_upsell_percent(self) -> int:
        return self._int_or_default(self.YEAR_UPSELL_PERCENT, 50, minimum=0, maximum=100)

    def is_renewal_autopay_enabled(self) -> bool:
        return bool(self.RENEWAL_AUTOPAY_ENABLED)

    def get_renewal_autopay_percent(self) -> int:
        return self._int_or_default(self.RENEWAL_AUTOPAY_PERCENT, 50, minimum=0, maximum=100)

    def get_trial_paid_offer_fallback_max_age_hours(self) -> int:
        """Старше скольких часов регистрации фолбэк-триал уже не выдаём (защита от
        массовой раздачи всему бэклогу при включении настройки)."""
        return self._int_or_default(self.TRIAL_PAID_OFFER_FALLBACK_MAX_AGE_HOURS, 24, minimum=1)
    
    def is_yookassa_enabled(self) -> bool:
        return (self.YOOKASSA_ENABLED and
                self.YOOKASSA_SHOP_ID is not None and
                self.YOOKASSA_SECRET_KEY is not None)

    def is_nalogo_enabled(self) -> bool:
        return (self.NALOGO_ENABLED and
                self.NALOGO_INN is not None and
                self.NALOGO_PASSWORD is not None)

    def is_support_topup_enabled(self) -> bool:
        return bool(self.SUPPORT_TOPUP_ENABLED)
    
    def get_yookassa_return_url(self) -> str:
        if self.YOOKASSA_RETURN_URL:
            return self.YOOKASSA_RETURN_URL
        elif self.WEBHOOK_URL:
            return f"{self.WEBHOOK_URL}/payment-success"
        return "https://t.me/"

    def is_cryptobot_enabled(self) -> bool:
        return (self.CRYPTOBOT_ENABLED and
                self.CRYPTOBOT_API_TOKEN is not None)

    def is_heleket_enabled(self) -> bool:
        """Whether Heleket is enabled on Telegram-bot payment surfaces."""
        return (
            self.HELEKET_ENABLED
            and self.HELEKET_MERCHANT_ID is not None
            and self.HELEKET_API_KEY is not None
        )

    def is_heleket_cabinet_enabled(self) -> bool:
        """Whether Heleket can be offered by the personal cabinet.

        HELEKET_ENABLED is kept as a backwards-compatible global switch: an
        existing installation that enabled Heleket before the scoped flag was
        introduced continues to expose it in the cabinet as well.
        """
        return (
            (self.HELEKET_CABINET_ENABLED or self.HELEKET_ENABLED)
            and self.HELEKET_MERCHANT_ID is not None
            and self.HELEKET_API_KEY is not None
        )

    def is_heleket_service_enabled(self) -> bool:
        """Whether shared Heleket API/webhook infrastructure must run."""
        return self.is_heleket_enabled() or self.is_heleket_cabinet_enabled()

    def is_mulenpay_enabled(self) -> bool:
        return (
            self.MULENPAY_ENABLED
            and self.MULENPAY_API_KEY is not None
            and self.MULENPAY_SECRET_KEY is not None
            and self.MULENPAY_SHOP_ID is not None
        )

    def get_mulenpay_display_name(self) -> str:
        name = (self.MULENPAY_DISPLAY_NAME or "").strip()
        if not name:
            return "Mulen Pay"
        return name

    def get_mulenpay_display_name_html(self) -> str:
        return html.escape(self.get_mulenpay_display_name())

    def get_mulenpay_expected_origin(self) -> Optional[str]:
        override = (self.MULENPAY_IFRAME_EXPECTED_ORIGIN or "").strip()
        if override:
            return override

        base_url = (self.MULENPAY_BASE_URL or "").strip()
        if not base_url:
            return None

        parsed = urlparse(base_url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
        return None

    def is_pal24_enabled(self) -> bool:
        return (
            self.PAL24_ENABLED
            and self.PAL24_API_TOKEN is not None
            and self.PAL24_SHOP_ID is not None
        )

    def is_platega_enabled(self) -> bool:
        return (
            self.PLATEGA_ENABLED
            and self.PLATEGA_MERCHANT_ID is not None
            and self.PLATEGA_SECRET is not None
        )

    def is_platega_universal_enabled(self) -> bool:
        return self.is_platega_enabled() and bool(self.PLATEGA_UNIVERSAL_ENABLED)

    def get_platega_display_name(self) -> str:
        name = (self.PLATEGA_DISPLAY_NAME or "").strip()
        if not name:
            return "Platega"
        return name

    def get_platega_display_name_html(self) -> str:
        return html.escape(self.get_platega_display_name())

    def get_platega_return_url(self) -> Optional[str]:
        if self.PLATEGA_RETURN_URL:
            return self.PLATEGA_RETURN_URL
        if self.WEBHOOK_URL:
            return f"{self.WEBHOOK_URL}/payment-success"
        return None

    def get_platega_failed_url(self) -> Optional[str]:
        if self.PLATEGA_FAILED_URL:
            return self.PLATEGA_FAILED_URL
        if self.WEBHOOK_URL:
            return f"{self.WEBHOOK_URL}/payment-failed"
        return None

    def get_platega_active_methods(self) -> List[int]:
        raw_value = str(self.PLATEGA_ACTIVE_METHODS or "")
        normalized = raw_value.replace(";", ",")
        methods: list[int] = []
        seen: set[int] = set()
        for part in normalized.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                method_code = int(part)
            except ValueError:
                logger.warning("Некорректный код метода Platega: %s", part)
                continue
            if method_code in {2, 10, 11, 12, 13} and method_code not in seen:
                methods.append(method_code)
                seen.add(method_code)

        if not methods:
            return [2]

        return methods

    @staticmethod
    def get_platega_method_definitions() -> Dict[int, Dict[str, str]]:
        return {
            6: {"name": "Регулярный платёж по СБП", "title": "🕑 СБП — регулярно"},
            2: {"name": "СБП по QR коду", "title": "🏦 СБП по QR коду"},
            10: {"name": "Банковские карты (RUB)", "title": "💳 Карты (RUB)"},
            11: {"name": "Банковские карты", "title": "💳 Банковские карты"},
            12: {"name": "Международные карты", "title": "🌍 Международные карты"},
            13: {"name": "Криптовалюта", "title": "🪙 Криптовалюта"},
        }

    def get_platega_method_display_name(self, method_code: int) -> str:
        if not method_code:
            return ""
        definitions = self.get_platega_method_definitions()
        info = definitions.get(method_code)
        if info and info.get("name"):
            return info["name"]
        return f"Метод {method_code}"

    def get_platega_method_display_title(self, method_code: int) -> str:
        if not method_code:
            return self.get_platega_display_name()
        definitions = self.get_platega_method_definitions()
        info = definitions.get(method_code)
        if not info:
            return f"Platega {method_code}"
        return info.get("title") or info.get("name") or f"Platega {method_code}"

    def is_wata_enabled(self) -> bool:
        return (
            self.WATA_ENABLED
            and self.WATA_ACCESS_TOKEN is not None
            and self.WATA_TERMINAL_PUBLIC_ID is not None
        )

    def get_wata_extra_terminals(self) -> Dict[str, Dict[str, str]]:
        """Отдельные терминалы витрин по имени; запись без токена или ID терминала отбрасывается."""
        raw = (self.WATA_EXTRA_TERMINALS or "").strip()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            logger.error("WATA_EXTRA_TERMINALS: не JSON, терминалы витрин не подключены")
            return {}
        if not isinstance(data, dict):
            logger.error("WATA_EXTRA_TERMINALS: ожидался объект {имя: ключи}")
            return {}
        terminals: Dict[str, Dict[str, str]] = {}
        for name, creds in data.items():
            name = str(name).strip().lower()
            if not name or name == "default":
                logger.error("WATA_EXTRA_TERMINALS: имя %r занято основным терминалом", name)
                continue
            if not isinstance(creds, dict):
                logger.error("WATA_EXTRA_TERMINALS[%s]: ожидался объект с ключами", name)
                continue
            entry = {
                key: str(creds.get(key) or "").strip()
                for key in ("access_token", "terminal_public_id", "success_url", "fail_url")
            }
            if not entry["access_token"] or not entry["terminal_public_id"]:
                logger.error(
                    "WATA_EXTRA_TERMINALS[%s]: нужны access_token и terminal_public_id", name
                )
                continue
            terminals[name] = entry
        return terminals

    # --- Наличие учётных данных, независимо от флага ENABLED ---
    # Вебхук-роуты регистрируются один раз при старте, поэтому гейтить их надо
    # по «настроен», а не по «включён»: иначе выключение шлюза в рантайме
    # осиротит уже выставленные счета («оплачено, но не зачислено»).

    def is_platega_configured(self) -> bool:
        return (
            self.PLATEGA_MERCHANT_ID is not None
            and self.PLATEGA_SECRET is not None
        )

    def is_wata_configured(self) -> bool:
        return (
            self.WATA_ACCESS_TOKEN is not None
            and self.WATA_TERMINAL_PUBLIC_ID is not None
        )

    def is_yookassa_configured(self) -> bool:
        return (
            self.YOOKASSA_SHOP_ID is not None
            and self.YOOKASSA_SECRET_KEY is not None
        )

    # --- AuraPay ---

    def is_aurapay_configured(self) -> bool:
        return bool(
            self.AURAPAY_SHOP_ID and self.AURAPAY_API_KEY and self.AURAPAY_SECRET_KEY
        )

    def is_aurapay_enabled(self) -> bool:
        return bool(self.AURAPAY_ENABLED) and self.is_aurapay_configured()

    def get_aurapay_extra_shops(self) -> Dict[str, Dict[str, str]]:
        """Отдельные кассы витрин по имени; запись без какого-либо ключа отбрасывается."""
        raw = (self.AURAPAY_EXTRA_SHOPS or "").strip()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            logger.error("AURAPAY_EXTRA_SHOPS: не JSON, кассы витрин не подключены")
            return {}
        if not isinstance(data, dict):
            logger.error("AURAPAY_EXTRA_SHOPS: ожидался объект {имя: ключи}")
            return {}
        shops: Dict[str, Dict[str, str]] = {}
        for name, creds in data.items():
            name = str(name).strip().lower()
            if not name or name == "default":
                logger.error("AURAPAY_EXTRA_SHOPS: имя %r занято основной кассой", name)
                continue
            if not isinstance(creds, dict):
                logger.error("AURAPAY_EXTRA_SHOPS[%s]: ожидался объект с ключами", name)
                continue
            entry = {
                key: str(creds.get(key) or "").strip()
                for key in ("shop_id", "api_key", "secret_key")
            }
            if not all(entry.values()):
                logger.error("AURAPAY_EXTRA_SHOPS[%s]: нужны shop_id, api_key и secret_key", name)
                continue
            shops[name] = entry
        return shops

    def get_aurapay_display_name(self) -> str:
        name = (self.AURAPAY_DISPLAY_NAME or "").strip()
        return name or "AuraPay"

    def get_aurapay_webhook_url(self) -> Optional[str]:
        if self.WEBHOOK_URL:
            return f"{self.WEBHOOK_URL.rstrip('/')}{self.AURAPAY_WEBHOOK_PATH}"
        return None

    # --- 1Payment ---

    def is_onepayment_configured(self) -> bool:
        return (
            self.ONEPAYMENT_PARTNER_ID is not None
            and self.ONEPAYMENT_PROJECT_ID is not None
            and self.ONEPAYMENT_API_KEY is not None
        )

    def is_onepayment_enabled(self) -> bool:
        return bool(self.ONEPAYMENT_ENABLED) and self.is_onepayment_configured()

    def is_onepayment_recurring_enabled(self) -> bool:
        return self.is_onepayment_enabled() and bool(self.ONEPAYMENT_RECURRING_ENABLED)

    def get_onepayment_display_name(self) -> str:
        name = (self.ONEPAYMENT_DISPLAY_NAME or "").strip()
        return name or "1Payment"

    def get_onepayment_init_method(self) -> str:
        value = (self.ONEPAYMENT_INIT_METHOD or "form").strip().lower()
        return "gate" if value == "gate" else "form"

    def get_onepayment_router_sources(self) -> set:
        raw = self.ONEPAYMENT_ROUTER_SOURCES or ""
        return {part.strip() for part in raw.split(",") if part.strip()}

    def get_onepayment_webhook_url(self) -> Optional[str]:
        if self.WEBHOOK_URL:
            return f"{self.WEBHOOK_URL}{self.ONEPAYMENT_WEBHOOK_PATH}"
        return None

    def get_onepayment_shop_url(self) -> Optional[str]:
        if self.ONEPAYMENT_SHOP_URL:
            return self.ONEPAYMENT_SHOP_URL
        return self.WEBHOOK_URL or None

    def get_onepayment_success_url(self) -> Optional[str]:
        if self.ONEPAYMENT_SUCCESS_URL:
            return self.ONEPAYMENT_SUCCESS_URL
        if self.WEBHOOK_URL:
            return f"{self.WEBHOOK_URL}/payment-success"
        return None

    def get_onepayment_failure_url(self) -> Optional[str]:
        if self.ONEPAYMENT_FAILURE_URL:
            return self.ONEPAYMENT_FAILURE_URL
        if self.WEBHOOK_URL:
            return f"{self.WEBHOOK_URL}/payment-failed"
        return None

    def get_onepayment_recurring_days_before(self) -> int:
        try:
            return max(0, int(self.ONEPAYMENT_RECURRING_DAYS_BEFORE))
        except (TypeError, ValueError):
            return 1

    def is_onepayment_card_button_enabled(self) -> bool:
        """Показывать ли на счёте 1Payment (СБП) кнопку разовой оплаты через Platega."""
        return bool(self.ONEPAYMENT_CARD_BUTTON_ENABLED) and self.is_platega_enabled()

    def get_onepayment_recurring_max_attempts(self) -> int:
        try:
            return max(1, int(self.ONEPAYMENT_RECURRING_MAX_ATTEMPTS))
        except (TypeError, ValueError):
            return 3

    def is_yookassa_receipt_required(self) -> bool:
        """Нужно ли собирать объект чека 54-ФЗ при создании платежа.

        Чек обязателен только если фискализация магазина идёт через ЮKassa.
        Если нет — receipt не передаётся вовсе, и контакт покупателя не нужен.
        """
        return bool(self.YOOKASSA_SEND_RECEIPT)

    def is_yookassa_receipt_satisfiable(self) -> bool:
        """Сможем ли мы вообще создать платёж YooKassa.

        ЮKassa доставляет чек только на e-mail и сама его у покупателя не
        запрашивает, поэтому без адреса по умолчанию платёж с чеком не создать.
        """
        if not self.is_yookassa_receipt_required():
            return True
        return bool((self.YOOKASSA_DEFAULT_RECEIPT_EMAIL or "").strip())

    # --- Роутер платежей ---

    def is_payment_router_enabled(self) -> bool:
        return bool(self.PAYMENT_ROUTER_ENABLED)

    def get_payment_router_surfaces(self) -> set:
        raw = self.PAYMENT_ROUTER_SURFACES or ""
        return {part.strip() for part in raw.split(",") if part.strip()}

    def is_payment_router_surface_enabled(self, surface: str) -> bool:
        if not self.is_payment_router_enabled():
            return False
        return surface in self.get_payment_router_surfaces()

    def get_payment_router_weights(self) -> dict:
        raw = {
            "platega": self.PAYMENT_ROUTER_WEIGHT_PLATEGA,
            "wata": self.PAYMENT_ROUTER_WEIGHT_WATA,
            "yookassa": self.PAYMENT_ROUTER_WEIGHT_YOOKASSA,
            "onepayment": self.PAYMENT_ROUTER_WEIGHT_ONEPAYMENT,
            "aurapay": self.PAYMENT_ROUTER_WEIGHT_AURAPAY,
            "smerch": self.PAYMENT_ROUTER_WEIGHT_SMERCH,
        }
        weights = {}
        for gateway, value in raw.items():
            try:
                weight = int(value)
            except (TypeError, ValueError):
                logger.warning(
                    "Некорректный вес роутера для %s: %s", gateway, value
                )
                weight = 0
            weights[gateway] = max(0, weight)
        return weights

    def is_cloudpayments_enabled(self) -> bool:
        return (
            self.CLOUDPAYMENTS_ENABLED
            and self.CLOUDPAYMENTS_PUBLIC_ID is not None
            and self.CLOUDPAYMENTS_API_SECRET is not None
        )

    def is_payment_verification_auto_check_enabled(self) -> bool:
        return self.PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED

    def get_payment_verification_auto_check_interval(self) -> int:
        try:
            minutes = int(self.PAYMENT_VERIFICATION_AUTO_CHECK_INTERVAL_MINUTES)
        except (TypeError, ValueError):  # pragma: no cover - защитная проверка конфигурации
            minutes = 10

        if minutes <= 0:
            logger.warning(
                "Некорректный интервал автопроверки платежей: %s. Используется значение по умолчанию 10 минут.",
                self.PAYMENT_VERIFICATION_AUTO_CHECK_INTERVAL_MINUTES,
            )
            return 10

        return minutes

    def get_cryptobot_base_url(self) -> str:
        if self.CRYPTOBOT_TESTNET:
            return "https://testnet-pay.crypt.bot"
        return self.CRYPTOBOT_BASE_URL
    
    def get_cryptobot_assets(self) -> List[str]:
        try:
            assets = self.CRYPTOBOT_ASSETS.strip()
            if not assets:
                return ["USDT", "TON"]
            return [asset.strip() for asset in assets.split(',') if asset.strip()]
        except (ValueError, AttributeError):
            return ["USDT", "TON"]
    
    def get_cryptobot_invoice_expires_seconds(self) -> int:
        return self.CRYPTOBOT_INVOICE_EXPIRES_HOURS * 3600

    def get_heleket_markup_percent(self) -> float:
        try:
            return float(self.HELEKET_MARKUP_PERCENT)
        except (TypeError, ValueError):
            return 0.0

    def get_heleket_lifetime(self) -> int:
        try:
            value = int(self.HELEKET_INVOICE_LIFETIME)
        except (TypeError, ValueError):
            value = 3600
        return max(300, min(43200, value))

    def get_heleket_callback_url(self) -> Optional[str]:
        if self.HELEKET_CALLBACK_URL:
            return self.HELEKET_CALLBACK_URL
        if self.WEBHOOK_URL:
            return f"{self.WEBHOOK_URL}{self.HELEKET_WEBHOOK_PATH}"
        return None

    def is_happ_cryptolink_mode(self) -> bool:
        return self.CONNECT_BUTTON_MODE == "happ_cryptolink"

    def is_happ_download_button_enabled(self) -> bool:
        return self.is_happ_cryptolink_mode() and self.CONNECT_BUTTON_HAPP_DOWNLOAD_ENABLED

    def should_hide_subscription_link(self) -> bool:
        """Returns True when subscription links must be hidden from the interface."""

        if self.is_happ_cryptolink_mode():
            return False
        return self.HIDE_SUBSCRIPTION_LINK

    def is_contests_enabled(self) -> bool:
        if getattr(self, "CONTESTS_ENABLED", False):
            return True
        # legacy fallback
        return bool(getattr(self, "REFERRAL_CONTESTS_ENABLED", False))

    def is_referral_contests_enabled(self) -> bool:
        # kept for backward compatibility
        return self.is_contests_enabled()

    def get_happ_cryptolink_redirect_template(self) -> Optional[str]:
        brand_template = (self._current_brand().happ_redirect_template or "").strip()
        if brand_template:
            return brand_template
        template = (self.HAPP_CRYPTOLINK_REDIRECT_TEMPLATE or "").strip()
        return template or None

    def get_incy_download_link(self) -> str:
        """Ссылка на Incy в App Store (iOS/macOS)."""

        link = (self.INCY_APP_DOWNLOAD_LINK_IOS or "").strip()
        return link or DEFAULT_INCY_APP_DOWNLOAD_LINK_IOS

    def get_happ_download_link(self, platform: str) -> Optional[str]:
        platform_key = platform.lower()

        if platform_key == "pc":
            platform_key = "windows"

        # Incy выпилили из RU App Store — на Apple-платформах снова Happ.
        # # Apple-платформы переехали на Incy — Happ там больше не отдаём.
        # if platform_key in ("ios", "macos"):
        #     return self.get_incy_download_link()
        if platform_key in ("ios", "macos"):
            links_apple = {
                "ios": (self.HAPP_DOWNLOAD_LINK_IOS or "").strip(),
                "macos": (self.HAPP_DOWNLOAD_LINK_MACOS or "").strip(),
            }
            return links_apple[platform_key] or HAPP_APP_DOWNLOAD_LINK_IOS

        links = {
            "ios": (self.HAPP_DOWNLOAD_LINK_IOS or "").strip(),
            "android": (self.HAPP_DOWNLOAD_LINK_ANDROID or "").strip(),
            "macos": (self.HAPP_DOWNLOAD_LINK_MACOS or "").strip(),
            "windows": (
                (self.HAPP_DOWNLOAD_LINK_WINDOWS or "").strip()
                or (self.HAPP_DOWNLOAD_LINK_PC or "").strip()
            ),
        }
        link = links.get(platform_key)
        return link if link else None

    def get_app_update_manifest(self, platform: str) -> Optional[dict]:
        """Манифест автообновления приложения для указанной платформы.

        None — канал обновлений выключен или не заполнен (версия/ссылка).
        Пока поддерживается только Windows: для новой платформы достаточно
        добавить блок APP_UPDATE_<PLATFORM>_* и ветку здесь.
        """

        platform_key = platform.strip().lower()
        if platform_key == "pc":
            platform_key = "windows"
        if platform_key != "windows":
            return None

        if not self.APP_UPDATE_WINDOWS_ENABLED:
            return None

        version = (self.APP_UPDATE_WINDOWS_VERSION or "").strip()
        url = (self.APP_UPDATE_WINDOWS_URL or "").strip()
        if not version or not url:
            return None

        mirrors = [
            item.strip()
            for item in (self.APP_UPDATE_WINDOWS_MIRRORS or "").split(",")
            if item.strip()
        ]

        return {
            "platform": "windows",
            "version": version,
            "url": url,
            "mirrors": mirrors,
            "sha256": (self.APP_UPDATE_WINDOWS_SHA256 or "").strip().lower() or None,
            "min_supported_version": (self.APP_UPDATE_WINDOWS_MIN_VERSION or "").strip() or None,
            "notes": (self.APP_UPDATE_WINDOWS_NOTES or "").strip() or None,
        }

    def get_share_platform_map(self) -> dict:
        """Платформенная карта share-страницы: ОС -> метод + ссылки магазинов.

        Отдаётся эндпоинтом /api/share/resolve как есть; сайт только детектит
        платформу по User-Agent и рендерит. Дефолты повторяют захардкоженные
        ссылки онбординга (get_onboarding_connection_keyboard).
        """

        def _clean(value: Optional[str]) -> Optional[str]:
            value = (value or "").strip()
            return value or None

        # Happ has no RU App Store listing at the moment, so both Apple platforms
        # get the single international one.
        happ_defaults = {
            "ios": [
                {"kind": "app_store", "url": HAPP_APP_DOWNLOAD_LINK_IOS},
            ],
            "android": [
                {"kind": "google_play", "url": "https://play.google.com/store/apps/details?id=com.happproxy&hl=ru"},
            ],
            "windows": [
                {"kind": "direct", "url": "https://github.com/Happ-proxy/happ-desktop/releases/latest/download/setup-Happ.x64.exe"},
            ],
            "macos": [
                {"kind": "app_store", "url": HAPP_APP_DOWNLOAD_LINK_IOS},
            ],
        }
        leto_links = {
            "ios": [{"kind": "app_store", "url": _clean(self.LETO_APP_DOWNLOAD_LINK_IOS)}],
            "android": [
                {"kind": "google_play", "url": _clean(self.LETO_APP_DOWNLOAD_LINK_ANDROID)},
                {"kind": "apk", "url": _clean(self.LETO_APP_DOWNLOAD_LINK_ANDROID_APK)},
            ],
            "windows": [{"kind": "direct", "url": _clean(self.LETO_APP_DOWNLOAD_LINK_WINDOWS)}],
            "macos": [{"kind": "app_store", "url": _clean(self.LETO_APP_DOWNLOAD_LINK_MACOS)}],
        }
        incy_links = {
            "ios": [{"kind": "app_store_ru", "url": self.get_incy_download_link()}],
            "macos": [{"kind": "app_store_ru", "url": self.get_incy_download_link()}],
        }
        methods = {
            "ios": self.SHARE_PLATFORM_IOS,
            "android": self.SHARE_PLATFORM_ANDROID,
            "windows": self.SHARE_PLATFORM_WINDOWS,
            "macos": self.SHARE_PLATFORM_MACOS,
        }

        result = {}
        for platform, method in methods.items():
            method = (method or "").strip().lower()
            # Витрина без собственного приложения не предлагает его скачать —
            # такой копикэт живёт на Happ/Incy, и leto_code для него не вариант.
            if method == "leto_code" and not self.brand_has_own_app():
                method = "happ_link"

            # Incy выпилили из RU App Store — incy_link отдаём как happ_link.
            # if method == "incy_link" and platform in incy_links:
            #     store = incy_links[platform]
            # elif method == "leto_code":
            if method == "leto_code":
                store = [entry for entry in leto_links[platform] if entry["url"]]
            else:
                method = "happ_link"
                happ_link = self.get_happ_download_link(platform)
                if platform in ("ios", "macos"):
                    # Всегда две кнопки App Store (RU + International) —
                    # как в онбординге бота; HAPP_DOWNLOAD_LINK_* их не заменяет.
                    store = happ_defaults[platform]
                elif happ_link:
                    store = [{"kind": "custom", "url": happ_link}]
                else:
                    store = happ_defaults[platform]
            result[platform] = {"method": method, "store": store}
        return result

    def get_share_site_base_url(self) -> Optional[str]:
        base = (self.SHARE_SITE_BASE_URL or "").strip().rstrip("/")
        return base or None

    def is_maintenance_mode(self) -> bool:
        return self.MAINTENANCE_MODE
    
    def get_maintenance_message(self) -> str:
        return self.MAINTENANCE_MESSAGE
    
    def get_maintenance_check_interval(self) -> int:
        return self.MAINTENANCE_CHECK_INTERVAL

    def get_maintenance_retry_attempts(self) -> int:
        try:
            attempts = int(self.MAINTENANCE_RETRY_ATTEMPTS)
        except (TypeError, ValueError):
            attempts = 1
        return max(1, attempts)

    def is_base_promo_group_period_discount_enabled(self) -> bool:
        return self.BASE_PROMO_GROUP_PERIOD_DISCOUNTS_ENABLED

    def get_base_promo_group_period_discounts(self) -> Dict[int, int]:
        try:
            config_str = (self.BASE_PROMO_GROUP_PERIOD_DISCOUNTS or "").strip()
            if not config_str:
                return {}

            discounts: Dict[int, int] = {}
            for part in config_str.split(','):
                part = part.strip()
                if not part:
                    continue

                period_and_discount = part.split(':')
                if len(period_and_discount) != 2:
                    continue

                period_str, discount_str = period_and_discount
                try:
                    period_days = int(period_str.strip())
                    discount_percent = int(discount_str.strip())
                except ValueError:
                    continue

                discounts[period_days] = max(0, min(100, discount_percent))

            return discounts
        except Exception:
            return {}

    def get_base_promo_group_period_discount(self, period_days: Optional[int]) -> int:
        if not period_days or not self.is_base_promo_group_period_discount_enabled():
            return 0

        discounts = self.get_base_promo_group_period_discounts()
        return discounts.get(period_days, 0)

    def is_maintenance_auto_enable(self) -> bool:
        return self.MAINTENANCE_AUTO_ENABLE

    def is_maintenance_monitoring_enabled(self) -> bool:
        return self.MAINTENANCE_MONITORING_ENABLED

    def get_available_subscription_periods(self) -> List[int]:
        try:
            periods_str = self.AVAILABLE_SUBSCRIPTION_PERIODS
            if not periods_str.strip():
                return [30, 90, 180] 
            
            periods = []
            for period_str in periods_str.split(','):
                period_str = period_str.strip()
                if period_str:
                    period = int(period_str)
                    if hasattr(self, f'PRICE_{period}_DAYS'):
                        periods.append(period)
            
            return periods if periods else [30, 90, 180]
            
        except (ValueError, AttributeError):
            return [30, 90, 180]
    
    def get_available_renewal_periods(self) -> List[int]:
        try:
            periods_str = self.AVAILABLE_RENEWAL_PERIODS
            if not periods_str.strip():
                return [30, 90, 180] 
            
            periods = []
            for period_str in periods_str.split(','):
                period_str = period_str.strip()
                if period_str:
                    period = int(period_str)
                    if hasattr(self, f'PRICE_{period}_DAYS'):
                        periods.append(period)
            
            return periods if periods else [30, 90, 180]
            
        except (ValueError, AttributeError):
            return [30, 90, 180]

    def get_balance_payment_description(self, amount_kopeks: int, telegram_user_id: Optional[int] = None) -> str:
        # Базовое описание
        description = f"{self.PAYMENT_BALANCE_DESCRIPTION} на {self.format_price(amount_kopeks)}"
        
        # Если передан user_id, добавляем его
        if telegram_user_id is not None:
            description += f" (ID {telegram_user_id})"
        
        # Формируем финальную строку по шаблону
        return self.PAYMENT_BALANCE_TEMPLATE.format(
            service_name=self.PAYMENT_SERVICE_NAME,
            description=description
        )
    
    def get_subscription_payment_description(self, period_days: int, amount_kopeks: int) -> str:
        return self.PAYMENT_SUBSCRIPTION_TEMPLATE.format(
            service_name=self.PAYMENT_SERVICE_NAME,
            description=f"{self.PAYMENT_SUBSCRIPTION_DESCRIPTION} на {period_days} дней"
        )
    
    def get_custom_payment_description(self, description: str) -> str:
        return self.PAYMENT_BALANCE_TEMPLATE.format(
            service_name=self.PAYMENT_SERVICE_NAME,
            description=description
        )

    def get_stars_rate(self) -> float:
        return self.TELEGRAM_STARS_RATE_RUB
    
    def stars_to_rubles(self, stars: int) -> float:
        return stars * self.get_stars_rate()
    
    def rubles_to_stars(self, rubles: float) -> int:
        return max(1, math.ceil(rubles / self.get_stars_rate()))

    def get_admin_notifications_chat_id(self) -> Optional[int]:
        if not self.ADMIN_NOTIFICATIONS_CHAT_ID:
            return None
        
        try:
            return int(self.ADMIN_NOTIFICATIONS_CHAT_ID)
        except (ValueError, TypeError):
            return None
    
    def is_admin_notifications_enabled(self) -> bool:
        return (self.ADMIN_NOTIFICATIONS_ENABLED and
                self.get_admin_notifications_chat_id() is not None)

    def get_backup_send_chat_id(self) -> Optional[int]:
        if not self.BACKUP_SEND_CHAT_ID:
            return None

        try:
            return int(self.BACKUP_SEND_CHAT_ID)
        except (ValueError, TypeError):
            return None

    def is_backup_send_enabled(self) -> bool:
        return (self.BACKUP_SEND_ENABLED and
                self.get_backup_send_chat_id() is not None)

    def get_referral_settings(self) -> Dict:
        return {
            "program_enabled": self.is_referral_program_enabled(),
            "commission_percent": self.REFERRAL_COMMISSION_PERCENT,
            "notifications_enabled": self.REFERRAL_NOTIFICATIONS_ENABLED,
        }
    
    def is_referral_program_enabled(self) -> bool:
        return bool(self.REFERRAL_PROGRAM_ENABLED)
    
    def is_referral_notifications_enabled(self) -> bool:
        return self.REFERRAL_NOTIFICATIONS_ENABLED

    def is_rays_program_enabled(self) -> bool:
        return bool(self.RAYS_PROGRAM_ENABLED)

    def is_rays_shop_enabled(self) -> bool:
        return self.is_rays_program_enabled() and bool(self.RAYS_SHOP_ENABLED)

    def get_rays_for_period(self, period_days: int) -> int:
        """Сколько лучей даёт покупка на period_days. Высший тир, которому период
        удовлетворяет. Период < минимального тира → 0 (не квалифицирует)."""
        tiers = sorted([
            (self.RAYS_TIER_1_MIN_DAYS, self.RAYS_TIER_1_AMOUNT),
            (self.RAYS_TIER_2_MIN_DAYS, self.RAYS_TIER_2_AMOUNT),
            (self.RAYS_TIER_3_MIN_DAYS, self.RAYS_TIER_3_AMOUNT),
        ])
        rays = 0
        for min_days, amount in tiers:
            if period_days >= min_days:
                rays = amount
        return rays

    def get_traffic_packages(self) -> List[Dict]:
        import logging
        logger = logging.getLogger(__name__)
        
        try:
            packages = []
            config_str = self.TRAFFIC_PACKAGES_CONFIG.strip()
            
            logger.debug(f"CONFIG STRING: '{config_str}'")

            if not config_str:
                logger.debug("CONFIG EMPTY, USING FALLBACK")
                return self._get_fallback_traffic_packages()

            logger.debug("PARSING CONFIG...")
            
            for package_config in config_str.split(','):
                package_config = package_config.strip()
                if not package_config:
                    continue
                    
                parts = package_config.split(':')
                if len(parts) != 3:
                    continue
                    
                try:
                    gb = int(parts[0])
                    price = int(parts[1])
                    enabled = parts[2].lower() == 'true'
                    
                    packages.append({
                        "gb": gb,
                        "price": price,
                        "enabled": enabled
                    })
                except ValueError:
                    continue
            
            logger.debug(f"PARSED {len(packages)} packages from config")
            return packages if packages else self._get_fallback_traffic_packages()
            
        except Exception as e:
            logger.info(f"ERROR PARSING CONFIG: {e}")
            return self._get_fallback_traffic_packages()

    def is_version_check_enabled(self) -> bool:
        return self.VERSION_CHECK_ENABLED
    
    def get_version_check_repo(self) -> str:
        return self.VERSION_CHECK_REPO
    
    def get_version_check_interval(self) -> int:
        return self.VERSION_CHECK_INTERVAL_HOURS
    
    def _get_fallback_traffic_packages(self) -> List[Dict]:
        try:
            if self.TRAFFIC_PACKAGES_CONFIG.strip():
                packages = []
                for package_config in self.TRAFFIC_PACKAGES_CONFIG.split(','):
                    package_config = package_config.strip()
                    if not package_config:
                        continue
                        
                    parts = package_config.split(':')
                    if len(parts) != 3:
                        continue
                        
                    try:
                        gb = int(parts[0])
                        price = int(parts[1])
                        enabled = parts[2].lower() == 'true'
                        
                        packages.append({
                            "gb": gb,
                            "price": price,
                            "enabled": enabled
                        })
                    except ValueError:
                        continue
                
                if packages:
                    return packages
        except Exception as e:
            pass
        
        return [
            {"gb": 5, "price": self.PRICE_TRAFFIC_5GB, "enabled": True},
            {"gb": 10, "price": self.PRICE_TRAFFIC_10GB, "enabled": True},
            {"gb": 25, "price": self.PRICE_TRAFFIC_25GB, "enabled": True},
            {"gb": 50, "price": self.PRICE_TRAFFIC_50GB, "enabled": True},
            {"gb": 100, "price": self.PRICE_TRAFFIC_100GB, "enabled": True},
            {"gb": 250, "price": self.PRICE_TRAFFIC_250GB, "enabled": True},
            {"gb": 500, "price": self.PRICE_TRAFFIC_500GB, "enabled": True},
            {"gb": 1000, "price": self.PRICE_TRAFFIC_1000GB, "enabled": True},
            {"gb": 0, "price": self.PRICE_TRAFFIC_UNLIMITED, "enabled": True}, 
        ]
    
    def get_traffic_price(self, gb: Optional[int]) -> int:
        packages = self.get_traffic_packages()
        enabled_packages = [pkg for pkg in packages if pkg["enabled"]]

        if not enabled_packages:
            return 0

        if gb is None:
            gb = 0

        for package in enabled_packages:
            if package["gb"] == gb:
                return package["price"]

        unlimited_package = next((pkg for pkg in enabled_packages if pkg["gb"] == 0), None)

        if gb <= 0:
            return unlimited_package["price"] if unlimited_package else 0

        finite_packages = [pkg for pkg in enabled_packages if pkg["gb"] > 0]

        if not finite_packages:
            return unlimited_package["price"] if unlimited_package else 0

        max_package = max(finite_packages, key=lambda x: x["gb"])

        if gb >= max_package["gb"]:
            return unlimited_package["price"] if unlimited_package else max_package["price"]

        suitable_packages = [pkg for pkg in finite_packages if pkg["gb"] >= gb]

        if suitable_packages:
            nearest_package = min(suitable_packages, key=lambda x: x["gb"])
            return nearest_package["price"]

        return unlimited_package["price"] if unlimited_package else 0

    # --- Бренд текущего бота ---------------------------------------------
    # Ниже — тонкие обёртки над профилем бренда того бота, который сейчас
    # обрабатывает апдейт (или пользователя, для которого идёт рассылка).
    # Основной бот берёт значения из этих же настроек, копикет — из своей
    # записи в mirror_bots.yaml. См. app/branding.

    @staticmethod
    def _current_brand():
        from app.branding.context import current_brand

        return current_brand()

    def _clean_support_contact(self) -> str:
        return (self._current_brand().support or "").strip()

    def get_support_contact_url(self) -> Optional[str]:
        return self._current_brand().support_url

    def get_support_contact_display(self) -> str:
        return self._current_brand().support_display

    def get_support_contact_display_html(self) -> str:
        return self._current_brand().support_display_html

    def get_vpn_brand_name(self) -> str:
        """Имя приложения текущей витрины. По умолчанию — Leto."""
        return self._current_brand().name

    def is_rays_program_enabled_for_brand(self) -> bool:
        """Копикэт-витрина может продавать подписку без программы лучей."""
        return self._current_brand().rays_enabled

    def is_rebranded(self) -> bool:
        return self._current_brand().is_copycat

    def brand_has_own_app(self) -> bool:
        """Есть ли у витрины собственное приложение (иначе только Happ/Incy)."""
        return self._current_brand().has_own_app

    def is_brand_channel_enabled(self) -> bool:
        return self._current_brand().channel_enabled

    def get_privacy_policy_url(self) -> str:
        return self._current_brand().privacy_url

    def get_terms_url(self) -> str:
        return self._current_brand().terms_url

    def get_support_email(self) -> str:
        return (self.SUPPORT_EMAIL or "").strip()

    def get_server_status_mode(self) -> str:
        return self.SERVER_STATUS_MODE

    def is_server_status_enabled(self) -> bool:
        return self.get_server_status_mode() != "disabled"

    def get_server_status_external_url(self) -> Optional[str]:
        url = (self.SERVER_STATUS_EXTERNAL_URL or "").strip()
        return url or None

    def get_server_status_metrics_url(self) -> Optional[str]:
        url = (self.SERVER_STATUS_METRICS_URL or "").strip()
        return url or None

    def get_server_status_metrics_auth(self) -> Optional[tuple[str, str]]:
        username = (self.SERVER_STATUS_METRICS_USERNAME or "").strip()
        password_raw = self.SERVER_STATUS_METRICS_PASSWORD

        if not username:
            return None

        password = "" if password_raw is None else str(password_raw)
        return username, password

    def get_server_status_items_per_page(self) -> int:
        return max(1, self.SERVER_STATUS_ITEMS_PER_PAGE)

    def get_server_status_request_timeout(self) -> int:
        return max(1, self.SERVER_STATUS_REQUEST_TIMEOUT)

    def is_web_api_enabled(self) -> bool:
        return bool(self.WEB_API_ENABLED)

    def get_trial_hash_secret(self) -> Optional[str]:
        """None, если ключ не задан или короче 32 символов: стирание тогда недоступно."""
        secret = (self.TRIAL_HASH_SECRET or "").strip()
        return secret if len(secret) >= 32 else None

    def get_cabinet_jwt_secret(self) -> str:
        secret = (self.CABINET_JWT_SECRET or "").strip()
        if secret:
            return secret
        # Фолбэк: выводим стабильный секрет из BOT_TOKEN
        return f"cabinet:{self.BOT_TOKEN}"

    def get_cabinet_oauth_redirect_bases(self) -> list[str]:
        """Разрешённые базы redirect URI для OAuth-входа; первая — основная."""
        primary = (self.CABINET_OAUTH_REDIRECT_BASE or self.CABINET_BASE_URL or "").strip()
        extra = (self.CABINET_OAUTH_EXTRA_REDIRECT_BASES or "").split(",")
        bases: list[str] = []
        for raw in [primary, *extra]:
            base = raw.strip().rstrip("/")
            if base and base not in bases:
                bases.append(base)
        return bases

    def is_yandex_oauth_configured(self) -> bool:
        return bool(
            self.YANDEX_OAUTH_ENABLED
            and self.YANDEX_OAUTH_CLIENT_ID.strip()
            and self.YANDEX_OAUTH_CLIENT_SECRET.strip()
        )

    def is_vk_id_configured(self) -> bool:
        return bool(self.VK_ID_ENABLED and self.VK_ID_CLIENT_ID.strip())

    def is_max_auth_configured(self) -> bool:
        return bool(
            self.MAX_AUTH_ENABLED
            and self.MAX_BOT_TOKEN.strip()
            and self.MAX_BOT_USERNAME.strip()
        )

    def get_web_api_allowed_origins(self) -> list[str]:
        raw = (self.WEB_API_ALLOWED_ORIGINS or "").split(",")
        origins = [origin.strip() for origin in raw if origin.strip()]
        return origins or ["*"]

    def get_web_api_docs_config(self) -> Dict[str, Optional[str]]:
        if self.WEB_API_DOCS_ENABLED:
            return {
                "docs_url": "/docs",
                "redoc_url": "/redoc",
                "openapi_url": "/openapi.json",
            }

        return {"docs_url": None, "redoc_url": None, "openapi_url": None}

    def get_support_system_mode(self) -> str:
        mode = (self.SUPPORT_SYSTEM_MODE or "both").strip().lower()
        return mode if mode in {"tickets", "contact", "both"} else "both"
    
    def is_support_tickets_enabled(self) -> bool:
        return self.get_support_system_mode() in {"tickets", "both"}
    
    def is_support_contact_enabled(self) -> bool:
        return self.get_support_system_mode() in {"contact", "both"}

    def get_partner_link_secrets(self) -> list[bytes]:
        """Return the active HMAC secrets in priority order (current first, previous second).

        Empty entries are filtered out so the bot fails closed if no secret is configured.
        Validating against both current and previous enables zero-downtime rotation:
        rotate by setting PARTNER_LINK_SECRET_PREVIOUS to the old value before
        promoting the new one to PARTNER_LINK_SECRET.
        """
        secrets: list[bytes] = []
        for raw in (self.PARTNER_LINK_SECRET, self.PARTNER_LINK_SECRET_PREVIOUS):
            value = (raw or "").strip()
            if value:
                secrets.append(value.encode("utf-8"))
        return secrets

    def resolve_bot_logo(self, logo: str) -> str:
        logo = (logo or "").strip()
        if not logo:
            return self.LOGO_FILE
        path = Path(logo)
        if path.is_absolute() or len(path.parts) > 1:
            return str(path)
        candidate = Path(self.BOT_IMAGES_DIR) / path
        if candidate.exists():
            return str(candidate)
        if path.exists():
            return str(path)
        return str(candidate)

    def get_owner_price_period_multipliers(self) -> dict[int, float]:
        """{дней: множитель месячной цены} для цен владельцев на длинные периоды."""
        result: dict[int, float] = {}
        for chunk in (self.OWNER_PRICE_PERIOD_MULTIPLIERS or "").split(","):
            days, sep, factor = chunk.partition(":")
            if not sep:
                continue
            try:
                result[int(days.strip())] = float(factor.strip())
            except ValueError:
                logger.warning("Некорректный множитель цены владельца: %r", chunk)
        return result

    def is_owner_platform_bot(self, bot_id: int | None) -> bool:
        return bool(self.OWNER_PLATFORM_BOT_ID) and bot_id == self.OWNER_PLATFORM_BOT_ID

    def is_constructor_enabled(self) -> bool:
        """Конструктор работает поверх платформы владельцев: без неё ему некуда
        заводить аккаунты владельцев."""
        return bool((self.CONSTRUCTOR_BOT_TOKEN or "").strip()) and bool(self.OWNER_PLATFORM_BOT_ID)

    def is_copycat_admin_enabled(self) -> bool:
        return bool((self.COPYCAT_ADMIN_BOT_TOKEN or "").strip())

    def get_copycat_admin_user_ids(self) -> set[int]:
        ids: set[int] = set()
        for chunk in str(self.COPYCAT_ADMIN_USER_IDS or "").split(","):
            chunk = chunk.strip()
            if chunk.isdigit():
                ids.add(int(chunk))
        return ids

    def _load_mirror_bots_from_file(self) -> list[dict] | None:
        log = logging.getLogger(__name__)
        path = Path((self.MIRROR_BOTS_FILE or "").strip() or "mirror_bots.yaml")
        if not path.exists():
            return None
        try:
            import yaml
            with path.open("r", encoding="utf-8") as fh:
                data = yaml.safe_load(fh) or {}
        except Exception as exc:
            log.warning("MIRROR_BOTS_FILE %s parse failed, falling back to env: %s", path, exc)
            return None
        if isinstance(data, dict):
            items = data.get("bots") or data.get("mirrors") or []
        elif isinstance(data, list):
            items = data
        else:
            return []
        if not isinstance(items, list):
            return []
        return items

    def get_legacy_mirror_items(self) -> list[dict]:
        """Записи mirror_bots.yaml (или MIRROR_BOTS) как есть.

        Копикеты живут в БД (copycat_bots); файл читается только для
        первичного импорта, см. app/services/copycat_service.py.
        """
        import json
        log = logging.getLogger(__name__)

        items = self._load_mirror_bots_from_file()
        if items is None:
            raw = (self.MIRROR_BOTS or "").strip()
            if not raw or raw == "[]":
                return []
            try:
                items = json.loads(raw)
            except json.JSONDecodeError as exc:
                log.warning("MIRROR_BOTS invalid JSON, ignoring: %s", exc)
                return []
            if not isinstance(items, list):
                return []
        return [item for item in items if isinstance(item, dict)]

    def get_mirror_bots(self) -> list[dict]:
        items = self.get_legacy_mirror_items()

        from app.branding.profile import COPYCAT_CONFIG_KEYS

        result = []
        seen_tokens = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            token = (item.get("token") or "").strip()
            if not token or token in seen_tokens:
                continue
            seen_tokens.add(token)
            logo = self.resolve_bot_logo(item.get("logo") or self.LOGO_FILE)
            entry = {"token": token, "logo": logo}
            # Поля бренда копикета; неизвестные ключи (image_url и т.п.) отбрасываются.
            for key in COPYCAT_CONFIG_KEYS:
                if key in item and item[key] is not None:
                    entry[key] = item[key]
            result.append(entry)
        return result

    def get_apple_iap_products(self) -> dict[str, dict]:
        log = logging.getLogger(__name__)

        raw = (self.APPLE_IAP_PRODUCTS or "").strip()
        if not raw or raw == "{}":
            return {}
        try:
            items = json.loads(raw)
        except json.JSONDecodeError as exc:
            log.warning("APPLE_IAP_PRODUCTS invalid JSON, ignoring: %s", exc)
            return {}
        if not isinstance(items, dict):
            return {}

        result: dict[str, dict] = {}
        for product_id, mapping in items.items():
            if not isinstance(product_id, str) or not product_id.strip():
                continue
            if not isinstance(mapping, dict):
                continue
            plan_code = mapping.get("plan_code")
            period_days = mapping.get("period_days")
            if not isinstance(plan_code, str) or not plan_code.strip():
                log.warning("APPLE_IAP_PRODUCTS entry %s missing plan_code, ignoring", product_id)
                continue
            if not isinstance(period_days, int) or period_days <= 0:
                log.warning("APPLE_IAP_PRODUCTS entry %s has invalid period_days, ignoring", product_id)
                continue
            result[product_id] = {"plan_code": plan_code, "period_days": period_days}
        return result

    def get_bot_run_mode(self) -> str:
        mode = (self.BOT_RUN_MODE or "polling").strip().lower()
        if mode not in {"polling", "webhook", "both"}:
            return "polling"
        return mode

    def get_telegram_webhook_path(self) -> str:
        raw_path = (self.WEBHOOK_PATH or "/webhook").strip()
        if not raw_path:
            raw_path = "/webhook"
        if not raw_path.startswith("/"):
            raw_path = "/" + raw_path
        return raw_path

    def get_webhook_queue_maxsize(self) -> int:
        try:
            size = int(self.WEBHOOK_MAX_QUEUE_SIZE)
        except (TypeError, ValueError):
            size = 1024
        return max(1, size)

    def get_webhook_worker_count(self) -> int:
        try:
            workers = int(self.WEBHOOK_WORKERS)
        except (TypeError, ValueError):
            workers = 1
        return max(1, workers)

    def get_webhook_enqueue_timeout(self) -> float:
        try:
            timeout = float(self.WEBHOOK_ENQUEUE_TIMEOUT)
        except (TypeError, ValueError):
            timeout = 0.0
        return max(0.0, timeout)

    def get_webhook_shutdown_timeout(self) -> float:
        try:
            timeout = float(self.WEBHOOK_WORKER_SHUTDOWN_TIMEOUT)
        except (TypeError, ValueError):
            timeout = 30.0
        return max(1.0, timeout)

    def get_telegram_webhook_url(self) -> Optional[str]:
        base_url = (self.WEBHOOK_URL or "").strip()
        if not base_url:
            return None
        path = self.get_telegram_webhook_path()
        return f"{base_url.rstrip('/')}{path}"

    def get_miniapp_static_path(self) -> Path:
        raw_path = (self.MINIAPP_STATIC_PATH or "miniapp").strip()
        if not raw_path:
            raw_path = "miniapp"
        return Path(raw_path)

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore"
    }

    @field_validator("TIMEZONE")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception as exc:  # pragma: no cover - defensive validation
            raise ValueError(
                f"Некорректный идентификатор часового пояса: {value}"
            ) from exc
        return value


settings = Settings()
ENV_OVERRIDE_KEYS = set(settings.model_fields_set)

_PERIOD_PRICE_FIELDS: Dict[int, str] = {
    1: "PRICE_1_DAYS",
    5: "PRICE_5_DAYS",
    14: "PRICE_14_DAYS",
    15: "PRICE_15_DAYS",
    30: "PRICE_30_DAYS",
    60: "PRICE_60_DAYS",
    90: "PRICE_90_DAYS",
    180: "PRICE_180_DAYS",
    360: "PRICE_360_DAYS",
}


def refresh_period_prices() -> None:
    """Rebuild cached period price mapping using the latest settings."""

    PERIOD_PRICES.clear()
    PERIOD_PRICES.update(
        {
            days: getattr(settings, field_name, 0)
            for days, field_name in _PERIOD_PRICE_FIELDS.items()
        }
    )


PERIOD_PRICES: Dict[int, int] = {}
refresh_period_prices()

def get_traffic_prices() -> Dict[int, int]:
    packages = settings.get_traffic_packages()
    return {package["gb"]: package["price"] for package in packages}

TRAFFIC_PRICES = get_traffic_prices()

def refresh_traffic_prices():
    global TRAFFIC_PRICES
    TRAFFIC_PRICES = get_traffic_prices()

refresh_traffic_prices()

settings._original_database_url = settings.DATABASE_URL
settings.DATABASE_URL = settings.get_database_url()
