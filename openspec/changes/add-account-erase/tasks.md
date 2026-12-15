# Tasks: add-account-erase

## 1. Модель и конфиг (design D4)

- [x] 1.1 `UserStatus.ERASED = "erased"`; проверить, что `grep -rn "UserStatus\." app` не содержит исчерпывающих `match`/словарей, которые сломаются на новом значении
- [ ] 1.2 Модель `TrialUsageHash` + Alembic-миграция `trial_usage_hashes` (unique `kind`+`hash`); `alembic upgrade head` и `downgrade -1` проходят на локальной БД
- [x] 1.3 Настройка `TRIAL_HASH_SECRET` в `config.py` и `.env.example` (комментарий: `openssl rand -hex 32`, обязателен, не менять — смена сбрасывает защиту от повторного триала); при старте пустой или короче 32 символов → ERROR в лог; CRUD `add_hash`/`hash_exists` с HMAC-SHA256; unit-тесты: одинаковый вход → одинаковый хеш, разный `kind` не пересекается, повторная вставка не падает, без секрета `/erase` → 503 с `detail` про секрет

## 2. Анти-абуз по хешам (design D5)

- [x] 2.1 Helper `is_device_trial_used`; заменить проверку в `auth_otp.py:155`, `start.py:483` и прочих местах, где `get_device_link` решает про триал; тест: устройство только в хешах → заглушка без триала
- [x] 2.2 Helper `deny_trial_if_erased`; вызвать после `create_user` в `start.py` (3 места), `owner_platform/create.py`, `constructor/service.py`; тест: Telegram id в хешах → заглушка, триал в боте не предлагается; синк из панели не затронут

## 3. Сервис стирания (design D1–D3, D7)

- [x] 3.1 Инвентаризация FK на `users.id`/`subscriptions.id` в словарь keep/delete/cascade + персональные колонки keep-таблиц; тест сравнивает словарь с `Base.metadata` и падает на неклассифицированной таблице
- [x] 3.2 `account_erase_service.erase_user`: Remnawave (удалить все HWID → `delete_user`, 404 = ok, без учёта `REMNAWAVE_USER_DELETE_MODE`) → отмена рекуррентных подписок провайдеров → одна транзакция по D2; тесты с моками Remnawave: успех, повтор (уже `ERASED`), сбой Remnawave (БД не изменена), сбой провайдера
- [x] 3.3 Обезличивание по списку `KEEP`; тест перебирает `User.__table__.columns`: после стирания все колонки вне `KEEP` пусты/default
- [x] 3.4 Тест: после стирания OTP-вход тем же email создаёт нового пользователя без триала; `/start` тем же `telegram_id` — нового пользователя без триала
- [x] 3.5 Тест: Apple IAP verify той же транзакции на новом аккаунте активирует подписку (не 409), `transactions` старого пользователя на месте
- [x] 3.6 `monitoring_service` и `cleanup_inactive_users` пропускают `ERASED`; тест на выборку кандидатов

## 4. API и сессии (design D6, D8)

- [x] 4.1 `POST /api/users/{user_id}/erase` в `app_users.py`: 200 `{"status": "erased"}`, 404 `{"detail": "user not found"}`, 503 при сбое или без секрета; тесты маршрута с API-ключом и без
- [x] 4.2 `get_user_for_token` отклоняет `ERASED`; тест: JWT кабинета после стирания → 401
- [x] 4.3 `telegram_linked` в `SubscriptionResponse`, заполнение в `get_user_subscription` и `get_device_subscription`; тесты обоих маршрутов для пользователя с Telegram и без
- [x] 4.4 Документация внутреннего API: `docs/` — контракт `/erase`, поле `telegram_linked`, порядок выкладки (бот раньше teleVpn), `TRIAL_HASH_SECRET`

## 5. Правки после ревью и удаление устройства (design D9–D10)

- [x] 5.1 Блокер: в цикле `DELETE_TABLES` пропускать таблицу без условий; `SADeprecationWarning` → error в конфиге pytest; тест: стирание пользователя без подписки не меняет `device_links`/`share_tokens`/`device_binding_codes`/`subscription_temporary_access` других пользователей
- [x] 5.2 Порядок отмена подписок → Remnawave → БД, все ошибки отмены → 503; `FOR UPDATE` + повторная проверка статуса; тесты: сбой отмены не трогает Remnawave, повтор после сбоя
- [x] 5.3 `ERASED` = нет пользователя в `iap.verify_apple_iap`, `_require_user`, `auth_otp`, обработчиках платёжных webhooks; рефералы не начисляются стёртому; тесты на IAP и реферальное начисление
- [x] 5.4 Дочистка: `constructor_start_sources`, `onepayment_bindings.token`, JSON-поля платежей, логи с `telegram_id`; освобождение IP-слота; тест на отсутствие сырого `telegram_id` после стирания в перечисленных таблицах
- [x] 5.5 Admin `PATCH` не ставит и не снимает `erased`; SSE-тикет проверяет `ERASED`; отдельный текст отказа в триале по Telegram-хешу; `.DS_Store` в `.gitignore`; тесты
- [x] 5.6 `POST /api/devices/{device_id}/remove` по D9; тесты: гостевое устройство удалено, владелец не изменён, нет ссылки → 200, сбой Remnawave → 503 и БД без изменений, триал на устройстве после удаления не выдаётся
- [x] 5.7 `docs/account-erase.md`: контракт `/remove`, что сохраняется как учётные данные; прогнать новые тесты и весь набор, сравнить с базовыми 12 падениями
- [x] 5.8 Доводка: webhook Smerch по счёту стёртого пользователя закрывает счёт без зачисления; отзыв привязки в кабинете только в своей подписке; `GET /api/users/{id}/subscription` стёртого владельца → 404 `user not found`; `user.status` вместо `getattr`; стёртому рефереру не растёт `qualified_referrals_count`; admin `PATCH` стёртого пользователя → 400; тесты

## 6. Интеграция

- [ ] 6.1 Стейдж с Remnawave и teleVpn `add-account-deletion`: email-аккаунт → DELETE из iOS → в панели нет пользователя и HWID, ссылка подписки не работает, в БД бота строка `ERASED` без персональных данных, `transactions` на месте, хеши устройства записаны
- [ ] 6.2 Аккаунт, созданный в Telegram и привязанный к iPhone кодом: после удаления `/start` создаёт нового пользователя без триала, старый код привязки не работает

## Workflow follow-up

- Сгенерировать `openssl rand -hex 32`, задать `TRIAL_HASH_SECRET` в проде до выкладки и не менять; проверить лог старта.
- Выкладка: бот раньше teleVpn.
- Архивировать изменение после выкладки и прохождения App Review.
