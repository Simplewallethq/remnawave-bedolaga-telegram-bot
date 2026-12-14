# Design: add-account-erase

## Context

- Пользователь (`users`, `models.py:971`) может иметь и `telegram_id`, и `email`. OTP-регистрация создаёт пользователя с `telegram_id = NULL`, триал и `device_link` (`auth_otp.py:127-164`).
- Мягкое удаление `crud/user.py:1166` ставит `DELETED`, а OTP-вход (`auth_otp.py:200`) и `/start` (`start.py:1078, 2013, 2332`) возвращают `ACTIVE`.
- `user_service.delete_user_account` (`:610-1036`) удаляет платежи и `transactions`, не трогает `apple_iap_transactions`/`device_links`; шаги в `try/except` внутри одной транзакции Postgres.
- Платёжные таблицы и `transactions`: `user_id NOT NULL` без `ondelete`. `subscriptions.user_id` — `NOT NULL UNIQUE`.
- Доступность триала везде = «нет подписки» (`miniapp.py:3007` и аналоги); анти-абуз по устройству создаёт заглушку `create_trial_denied_subscription` (`auth_otp.py:155`, `start.py:483-490`).
- `device_links` — и активная привязка устройство → подписка (`devices.py:62`, `plans.py:191`, `/revoked`), и память о выданном триале (строки не удаляются).
- JWT кабинета без серверного хранения; `get_user_for_token` = `get_user_by_id` (`cabinet_auth_service.py:157`).
- Apple IAP: `apple_iap_transactions` — идемпотентность по `transaction_id` и привязка `original_transaction_id` → 409 для чужого (`iap.py:64-74`); активация пишет `transactions` с `amount_kopeks=0`, `external_id` = Apple `transaction_id`.

## Goals / Non-Goals

**Goals:**
- Стирание, которое нельзя «отменить» повторным входом, не ломает FK и учёт.
- Защита триала без хранения сырых идентификаторов, привязанных к человеку.

**Non-Goals:**
- Переделка админского `delete_user_account`.
- Миграции платёжных таблиц на nullable `user_id`.
- Удаление по запросу на support@ для других платформ (ручной процесс, использует тот же сервис позже).

## Decisions

### D1. Обезличивание вместо удаления строки
Строка `users` остаётся, все поля, кроме явного списка `KEEP` (`id`, `status`, `created_at`, `updated_at`, служебные счётчики без персональных данных), сбрасываются в `NULL`/default. Список `KEEP` — в коде сервиса; тест перебирает `User.__table__.columns` и падает, если колонка не в `KEEP` и не сбрасывается — новые колонки не «утекут».
Альтернативы: служебный «deleted user» с перевешиванием платежей — каждая новая платёжная таблица ломает стирание; nullable `user_id` с `SET NULL` — миграции десятка таблиц.

### D2. Порядок: Remnawave, затем одна транзакция БД
1. Пользователь `ERASED` → 200 сразу. Нет `TRIAL_HASH_SECRET` → 503.
2. Remnawave: удалить все HWID (существующая функция в `remnawave_api.py:975-1016`), затем `delete_user(uuid)`; 404 = уже удалён. Ошибка → 503, БД не тронута. Режим `REMNAWAVE_USER_DELETE_MODE` не учитывается.
3. Отмена рекуррентных подписок у провайдеров (Platega `cancel_subscription` и аналоги, где есть API); ошибка → 503.
4. Транзакция: хеши → удаление привязок/кодов/OAuth/OTP/`apple_iap_transactions`/`device_links`/не-финансового контента → гашение подписки (`subscription_url`, `remnawave_short_uuid` = NULL, `status=expired`, `end_date=now`, `autopay_enabled=False`) → обезличивание `users` → commit.
Повтор после сбоя на шаге 2–3 безопасен: удаление в Remnawave идемпотентно, БД ещё не менялась.

### D3. Инвентаризация FK на `users.id`
Каждая таблица с FK на `users.id` (или на `subscriptions.id`) классифицируется: **keep** (финансовые: `transactions`, `*_payments`, `referral_earnings`, `ray_transactions`, `withdrawal_requests`, события подписки), **delete** (тикеты и сообщения, уведомления, опросы, фидбек, OAuth, `apple_iap_transactions`, `device_links`, `device_binding_codes`, `share_tokens`), **cascade** (удаляется автоматически). Классификация — словарь в сервисе; тест сравнивает его со всеми FK из `Base.metadata` и падает на неклассифицированной таблице. Персональные колонки внутри keep-таблиц (например, `cloudpayments.email`) обнуляются.

### D4. `trial_usage_hashes`
Колонки: `id`, `kind` (`device` | `telegram`), `hash` (`String(64)`, unique с `kind`), `created_at`. `hash = HMAC-SHA256(TRIAL_HASH_SECRET, value)` hex. Вставка `ON CONFLICT DO NOTHING`. Никаких FK. Секрет хранится только в конфиге бота; утечка БД без секрета не раскрывает идентификаторы.
Секрет обязателен, запасного ключа (например, из `BOT_TOKEN`) нет. Пустой или короче 32 символов → при старте ERROR в лог, `/erase` отвечает 503 с `detail` «TRIAL_HASH_SECRET is not configured»; остальной бот работает. Ключ не меняется: смена делает старые хеши бесполезными (повторный триал снова доступен удалившим аккаунт), ротация не поддерживается.
Альтернативы: простой SHA-256 — перебор `telegram_id` (целые числа) тривиален; запасной ключ из `BOT_TOKEN` — удаление не падает без конфига, но перевыпуск токена или поздняя установка секрета тихо обнуляют защиту; ключ в БД — дамп содержит и хеши, и ключ.

### D5. Проверка хешей
- Устройство: helper `is_device_trial_used(db, device_id)` = `get_device_link(...) is not None or hash_exists('device', device_id)`; заменяет прямую проверку в `auth_otp.py:155` и `start.py:483` (и другие места, где `get_device_link` решает про триал).
- Telegram: helper `deny_trial_if_erased(db, user)` — если `hash_exists('telegram', user.telegram_id)` и у пользователя нет подписки → `create_trial_denied_subscription`. Вызывается после `create_user` в `start.py:2051, 2370, 2776`, `owner_platform/create.py:61`, `constructor/service.py:179`. Не вызывается в синке из панели (`remnawave_service.py:741` — следом создаётся подписка из панели, `subscriptions.user_id` unique) и в admin API `POST /api/users` (решение администратора).

### D6. Отзыв сессий кабинета
`get_user_for_token` возвращает `None` для `status == ERASED`. Telegram-сессии бота отзываются сами: `telegram_id` обнулён, следующий апдейт создаёт нового пользователя.

### D7. Фоновые задачи
`monitoring_service` (мягкая чистка, `:2369-2381`) и `cleanup_inactive_users` (`user_service.py:1054`) фильтруют `status != ERASED`. Иначе hard-delete попытается удалить строку с платежами, а мягкая чистка сотрёт маркер `ERASED`.

### D8. `telegram_linked`
Поле в `SubscriptionResponse`; заполняется в `app_users.get_user_subscription` и `devices.get_device_subscription` после `_serialize_subscription` (как `connected_devices`), где `subscription.user` загружен `selectinload`. В самом `_serialize_subscription` не заполняется — другие вызовы могут не загружать `user` (ленивая загрузка в async → ошибка).

### D9. Удаление только устройства
Гость, вошедший по коду/share-коду/ссылке подписки, не должен стирать аккаунт владельца. teleVpn для таких сессий вызывает `POST /api/devices/{device_id}/remove` (X-API-Key): найти `device_links` по `device_id`; нет — 200 (идемпотентно). Есть — `remove_device`-логика (HWID у Remnawave-пользователя владельца; 404 = уже удалён, иначе 503 и БД не тронута), затем в транзакции: хеш `device`, удалить строку `device_links`, `used_device_id = NULL` в `device_binding_codes`. Отличие от удаления устройства в ЛК (`revoked_at`) — строка удаляется: сырой IDFV гостя не остаётся на чужой подписке. Счётчики share-кодов не трогаем.

### D10. Правки после ревью
- Удаление по таблицам из `DELETE_TABLES` пропускает таблицу, если условий нет (пользователь без подписки): иначе `or_()` без аргументов даёт `DELETE` без `WHERE` по всем пользователям. `SADeprecationWarning` в pytest — ошибка.
- Порядок: отмена рекуррентных подписок → Remnawave → БД. Ошибки отмены (в т. ч. «провайдер не настроен», ошибки БД) — `AccountEraseError` → 503, Remnawave ещё не тронут.
- Стёртый пользователь = «нет пользователя» во внутренних API и обработчиках: `iap.verify_apple_iap`, `app_users._require_user`, `auth_otp` (`:245`), webhooks зависших платежей не активируют подписку на `ERASED`.
- Рефералы: `referral_service` не начисляет рефереру со статусом `ERASED`; описания в чужих `ray_transactions` с именем стёртого не переписываем (учёт), новые не пишем.
- Дочищаются: `constructor_start_sources` по `telegram_id`; `onepayment_bindings.token` → `""`; `metadata_json`, `callback_payload`, `last_callback_payload` в сохраняемых платёжных таблицах → NULL; строки логов с `telegram_id` (`ad_campaign_visits`, `interactive_notification_logs`, `android_rate_request_clicks`) удаляются. `invoice_id` и `description` платежей остаются как учётные данные (документировать).
- Выделенный IP-слот стёртого освобождается (`release_slot(..., sync_panel=False)`).
- Блокировка: `SELECT ... FOR UPDATE` строки пользователя и повторная проверка статуса в начале транзакции.
- Admin `PATCH /api/users/{id}` не принимает статус `erased` и не меняет статус стёртого. SSE-тикет кабинета проверяет `ERASED`.
- Текст отказа в триале по хешу Telegram — не «это устройство уже использовалось».
- `.gitignore`: `.DS_Store` в разрешённых папках игнорируется.

## Risks / Trade-offs

- [Отмена рекуррентных платежей у провайдера без API] → оставить `autopay_enabled=False` и удалить привязки карт; провайдеры без API отмены перечислить в задаче, проверить вручную.
- [Повторная активация Apple-подписки даёт вторую строку `transactions`] → сумма 0, выручка не искажается; отчёты по количеству дедуплицировать по `external_id`.
- [Ревьюер Apple после удаления не получит триал на том же устройстве] → согласовано: у ревьюера ключ с подпиской.
- [Хеш устройства на iOS обходится переустановкой (`identifierForVendor` меняется)] → известно и не ухудшается этим изменением.
- [Полнота инвентаризации] → тест D3 ловит новые таблицы.

## Migration Plan

1. Alembic-миграция `trial_usage_hashes` (+ модель для `create_all`).
2. Сгенерировать `openssl rand -hex 32` и задать `TRIAL_HASH_SECRET` в окружении прода до выкладки; после выкладки убедиться, что в логе старта нет ERROR про секрет. Ключ больше не менять.
3. Выложить бот, затем teleVpn (`add-account-deletion`).
4. Откат: маршрут не вызывается без teleVpn; таблица хешей безвредна.
