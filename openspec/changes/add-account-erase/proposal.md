# Proposal: add-account-erase

## Why

App Review отклонил iOS 1.02 (9) по Guideline 5.1.1(v): аккаунт создаётся в приложении, а удалить его нельзя. iOS (leto-split-ios, `ios-account-deletion`) добавляет Settings → Account → Delete account, teleVpn (`add-account-deletion`) — публичный `DELETE /api/v1/account`. Бот — источник правды по пользователям и подпискам, поэтому настоящее удаление данных человека живёт здесь. Существующие механизмы не подходят: мягкое удаление (`status=DELETED`) снимается при следующем OTP-входе или `/start`, а админское жёсткое удаление (`delete_user_account`) стирает платежи и падает на FK (`apple_iap_transactions`, `device_links`). Trello #170 (`NZB3myZA`).

## What Changes

- Новый внутренний endpoint `POST /api/users/{user_id}/erase` (X-API-Key, `require_api_token`), вызывает только teleVpn. Идемпотентен: уже стёртый пользователь → 200.
- **Обезличивание строки `users`** вместо удаления: все персональные и учётные поля (email, telegram_id, имена, username, пароли, `remnawave_uuid`, реферальный код, VPN-пароли/uuid, атрибуция и т. д.) обнуляются, статус — новый `ERASED`. Строка остаётся якорем для платёжных записей, которые сохраняются без связи с человеком.
- **Remnawave**: удалить все HWID пользователя (существующая функция «удалить все HWID»), затем пользователя целиком — независимо от `REMNAWAVE_USER_DELETE_MODE`; старая ссылка подписки перестаёт работать.
- **Подписка** остаётся строкой, но гасится: ссылка и short uuid обнуляются, статус `expired`, автоплатёж выключается, рекуррентные подписки у провайдеров отменяются.
- **Удаляются**: `device_links`, `device_binding_codes`, `share_tokens`, `cabinet_otps` (по email), `user_oauth_identities`, `apple_iap_transactions` (записи `transactions` остаются), прочие не-финансовые данные пользователя (тикеты, уведомления, ответы опросов и т. п. — по инвентаризации FK).
- **Анти-абуз триала без связи с человеком**: новая таблица `trial_usage_hashes` (`kind` = `device` | `telegram`, HMAC, `created_at`) — как `guest_trials` в teleVpn. При стирании туда пишутся хеши `device_id` всех устройств и `telegram_id`. Проверка хеша добавляется рядом с существующей проверкой `device_links` (OTP-вход, `/start` с устройством) и после создания Telegram-пользователя (`/start`, owner platform, конструктор) — при совпадении создаётся существующая заглушка `create_trial_denied_subscription`.
- **Отзыв сессий ЛК**: JWT кабинета для пользователя со статусом `ERASED` не принимается.
- **Фоновые задачи не трогают `ERASED`**: ночная мягкая чистка и `cleanup_inactive_users` пропускают таких пользователей.
- **Удаление только устройства** (сессии iOS, вошедшие по коду, share-коду или ссылке подписки): новый внутренний `POST /api/devices/{device_id}/remove` — убрать HWID устройства у Remnawave-пользователя владельца, удалить строку `device_links` и записать хеш `device_id`, обнулить `used_device_id` в кодах привязки. Аккаунт владельца, подписка и платежи не меняются. Идемпотентен.
- `telegram_linked` (bool) в ответах `GET /api/users/{id}/subscription` и `GET /api/devices/{id}`.

Вне скоупа: изменения админского `delete_user_account`; дедупликация Apple-платежей в отчётах (в `transactions` они с суммой 0, `external_id` = Apple `transaction_id` — дедуплицировать по нему, если понадобится); текст Privacy Policy (сайт).

## Capabilities

### New Capabilities
- `account-deletion`: стирание аккаунта по запросу пользователя — что удаляется и обезличивается, что сохраняется для учёта, отзыв доступа, защита от повторного триала через хеши, признак связи с Telegram.

### Modified Capabilities
<!-- Нет: openspec/specs/ пуст (apple-iap-verify ещё в незаархивированном add-apple-iap-verify). -->

## Impact

- Код: новый маршрут в `app/webapi/routes/app_users.py`, новый сервис стирания (`app/services/account_erase_service.py`), `UserStatus.ERASED`, модель и CRUD `trial_usage_hashes`, проверка хешей в `app/webapi/routes/auth_otp.py`, `app/handlers/start.py`, `app/handlers/owner_platform/create.py`, `app/constructor/service.py`, `app/services/cabinet_auth_service.py`, фильтры в `monitoring_service.py` и `user_service.cleanup_inactive_users`, сериализация подписки в `app_users.py`/`devices.py`.
- БД: Alembic-миграция — таблица `trial_usage_hashes`; новое значение статуса (строковая колонка, миграции не требует).
- Конфиг: новый секрет `TRIAL_HASH_SECRET` (HMAC); без него стирание отвечает 503.
- Внешние системы: Remnawave (удаление HWID и пользователей), Platega и др. (отмена рекуррентных подписок).
- Потребитель: teleVpn `add-account-deletion`. Выкладывать бот раньше teleVpn.
