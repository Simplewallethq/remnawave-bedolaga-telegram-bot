# Продвижение конструктора VPN (@VPNConstructorApp) в Leto

Trello: [#153](https://trello.com/c/RjHeqIwI) (общая), [#164](https://trello.com/c/i9JKGvgU) (бот, рассылки, атрибуция).
Android, Happ и сайт (`leto_android`, `leto_happ`, `leto_site`) делает Андрей.

Всё показывается только в Leto: основной бот и зеркала (`is_copycat=false`).
Копикеты и бот-платформа владельцев (`OWNER_PLATFORM_BOT_ID`) мимо.

## Включение

**Включено 09.12.2026 ~18:10 UTC** (по команде пользователя): в прод `.env`
дописаны `OWNER_DEFAULT_REVSHARE_PERCENT=70` (было не задано, то есть 60) и
`CONSTRUCTOR_PROMO_ENABLED=true`. Копия до правки —
`.env.bak-constructor-promo-20261209`. Первые авто-рассылки — 10.12 в 19:00 МСК.
Процент считается задним числом от всего оборота: переход на 70% добавил
владельцам ~136 ₽ по прошлым продажам (4 владельца с продажами, выплат не было).

Откат: убрать обе строки из прод `.env` и
`docker compose up -d --force-recreate bot`. Процент вернётся к 60 тоже задним
числом.

| Настройка | По умолчанию | Что делает |
|---|---|---|
| `CONSTRUCTOR_PROMO_ENABLED` | `false` | Главный выключатель: экран рефералки, уведомление о доходе, обе авто-рассылки. Включать, когда в конструкторе станет 70%. |
| `OWNER_DEFAULT_REVSHARE_PERCENT` | `60` | Процент владельца в текстах промо берётся отсюда — «70%» появится сам, когда здесь будет 70. |
| `CONSTRUCTOR_PROMO_BULK_DAILY_LIMIT` | `0` | Разовая досылка старой базе: сколько человек в день на каждую рассылку. 0 — нет досылки. |
| `CONSTRUCTOR_PROMO_BOT_USERNAME` | `VPNConstructorApp` | Username для ссылок, если бот конструктора не поднят в процессе (обычно берётся из него). |

## Места и метки

| Метка | Где | Код |
|---|---|---|
| `leto_ref` | Экран «Пригласить друзей»: блок «🚀 Есть свой канал или чат?» в конце и кнопка над «Магазином наград» | `app/handlers/menu.py` `handle_referral`, `app/keyboards/inline.py` `get_referral_keyboard` |
| `leto_notify` | Каждое «💰 +N ₽ … оплатил — твои X% уже на балансе»: строка в конец и кнопка «🚀 Свой VPN-бот» | `app/services/referral_service.py` `process_referral_topup` |
| `leto_mail` | Авто-рассылка платящим | `app/services/constructor_promo_mailing_service.py` |
| `leto_free` | Авто-рассылка бесплатникам | там же |

## Авто-рассылки

Слот `constructor_promo` в `interactive_notification_service` в 19:00 МСК,
работа идёт в фоне. Один раз на пользователя: строка в
`interactive_notification_logs` со `slot_key` рассылки пишется до отправки
(`queued` → `sent`/`failed`). Не доставленным (заблокировал бота) второй раз
не пишем.

**Платящим** (`constructor_promo_paid`): 14-й день по МСК после первой оплаты
подписки (самая ранняя завершённая `subscription_payment` больше 1 ₽).
Подписка сейчас активна, платная, не триал и не партнёрская.

**Бесплатникам** (`constructor_promo_free`): 4-й день по МСК после конца
триала (`subscriptions.end_date` у `is_trial`/`is_paid_trial`), было
подключение (`has_connected_to_vpn`), оплат не было (`cold_solo_offer_service.has_paid`).

**Обеим:**
- мимо тех, кто уже завёл бота в конструкторе (`bot_owners` с тем же Telegram ID);
- мимо тех, кто сейчас в цепочке: A — активный оффер `cold_solo_990`; B
  («Горячие») — идёт кампания или неоплаченный счёт за 7 дней; C — касание
  `expired_subscription_c_*` за 7 дней; бонус 10₽→100₽ — живая кампания;
- если сегодня уже ушла другая авто-рассылка (`interactive_notification_logs`
  или `sent_notifications` за день по МСК) — ждём до завтра;
- день рассылки догоняется ещё 7 дней (занят, перезапуск в 19:00). Дальше
  пользователь уходит в разовую досылку;
- строка-итог дня `constructor_promo_paid:<дата>` / `constructor_promo_free:<дата>`
  (без `user_id`) с `sent/failed/skipped`. Есть строка — сегодня повторно не запускается.

**Разовая досылка** старой базе — тот же прогон в 19:00. Берёт тех, у кого день
рассылки прошёл больше 7 дней назад, и шлёт не больше
`CONSTRUCTOR_PROMO_BULK_DAILY_LIMIT` в день на рассылку, пока база не
кончится. В логе у таких `payload.mode = 'bulk'`. Окна авто и досылки не
пересекаются.

Решение 09.12.2026: досылку не делаем (база уже получила рассылку «Стань боссом» 07.12), `CONSTRUCTOR_PROMO_BULK_DAILY_LIMIT=0`.

**Объём на 09.12.2026** (прод, без фильтров цепочек и «сегодня уже писали» —
это верхняя граница):

| | В день | Первый прогон (окно 8 дней) | База для досылки |
|---|---|---|---|
| Платящие | ~19 | 173 | 2 761 |
| Бесплатники | ~304 | 1 992 | 38 420 |

## Атрибуция в конструкторе

`/start <метка>` в боте конструктора пишет строку в `constructor_start_sources`:
одна на пару (Telegram ID, метка), `first_at`, `last_at`, `starts`. Telegram ID
тот же, что у пользователя в Leto и у владельца в платформе. Покупатели в
ботах конструктора — обычные `users` с `bot_id` бота владельца, их Telegram ID
и платежи уже лежат в базе.

## SQL

Воронка по месту: открыли конструктор → создали бота → продажи в этих ботах.

```sql
WITH starts AS (
  SELECT telegram_id, source, first_at FROM constructor_start_sources WHERE source LIKE 'leto\_%'
), owner_bots AS (
  SELECT u.telegram_id, cb.telegram_bot_id, cb.created_at
  FROM copycat_bots cb JOIN users u ON u.id = cb.owner_user_id
), funnel AS (
  SELECT s.source, s.telegram_id,
         bool_or(ob.created_at >= s.first_at) AS created_bot,
         array_agg(ob.telegram_bot_id) FILTER (WHERE ob.created_at >= s.first_at) AS bot_ids
  FROM starts s LEFT JOIN owner_bots ob USING (telegram_id)
  GROUP BY 1, 2
)
SELECT f.source,
       count(*)                                   AS opened_constructor,
       count(*) FILTER (WHERE f.created_bot)      AS created_bot,
       count(DISTINCT t.user_id)                  AS buyers_in_their_bots,
       coalesce(sum(t.amount_kopeks), 0) / 100    AS revenue_rub
FROM funnel f
LEFT JOIN users b ON b.bot_id = ANY (f.bot_ids)
LEFT JOIN transactions t ON t.user_id = b.id AND t.is_completed AND t.type = 'subscription_payment'
GROUP BY 1 ORDER BY 2 DESC;
```

Рассылки: отправлено → открыли конструктор по ссылке из неё → создали бота.

```sql
WITH sent AS (
  SELECT slot_key, telegram_id, payload->>'mode' AS mode, created_at AS sent_at
  FROM interactive_notification_logs
  WHERE slot_key IN ('constructor_promo_paid', 'constructor_promo_free') AND status = 'sent'
)
SELECT s.slot_key, s.mode, count(*) AS sent,
       count(cs.id) AS opened_constructor,
       count(DISTINCT s.telegram_id) FILTER (WHERE EXISTS (
         SELECT 1 FROM copycat_bots cb JOIN users u ON u.id = cb.owner_user_id
         WHERE u.telegram_id = s.telegram_id AND cb.created_at >= s.sent_at)) AS created_bot
FROM sent s
LEFT JOIN constructor_start_sources cs
  ON cs.telegram_id = s.telegram_id
 AND cs.source = CASE s.slot_key WHEN 'constructor_promo_paid' THEN 'leto_mail' ELSE 'leto_free' END
GROUP BY 1, 2 ORDER BY 1, 2;
```

Каннибализация:

```sql
-- Реферальный доход владельца в Leto за 30 дней до и после запуска первого бота.
WITH owners AS (
  SELECT u.telegram_id, min(cb.created_at) AS first_bot_at
  FROM copycat_bots cb JOIN users u ON u.id = cb.owner_user_id
  WHERE u.telegram_id IN (SELECT telegram_id FROM constructor_start_sources WHERE source LIKE 'leto\_%')
  GROUP BY 1
)
SELECT o.telegram_id,
       sum(re.amount_kopeks) FILTER (WHERE re.created_at BETWEEN o.first_bot_at - interval '30 days' AND o.first_bot_at) / 100 AS ref_rub_before,
       sum(re.amount_kopeks) FILTER (WHERE re.created_at > o.first_bot_at AND re.created_at <= o.first_bot_at + interval '30 days') / 100 AS ref_rub_after
FROM owners o
JOIN users lu ON lu.telegram_id = o.telegram_id
             AND lu.bot_id NOT IN (SELECT telegram_bot_id FROM copycat_bots WHERE telegram_bot_id IS NOT NULL)
LEFT JOIN referral_earnings re ON re.user_id = lu.id
GROUP BY 1;

-- Наши прямые платящие, которые покупают в ботах конструктора.
SELECT count(DISTINCT b.telegram_id) AS leto_payers_buying_in_constructor_bots
FROM copycat_bots cb
JOIN users b ON b.bot_id = cb.telegram_bot_id
JOIN transactions bt ON bt.user_id = b.id AND bt.is_completed AND bt.type = 'subscription_payment'
JOIN users lu ON lu.telegram_id = b.telegram_id AND lu.id <> b.id
JOIN transactions lt ON lt.user_id = lu.id AND lt.is_completed AND lt.type = 'subscription_payment'
WHERE cb.owner_user_id IS NOT NULL;
```

Панели в Grafana (борда «vpn», генератор на проде) — отдельным шагом после
деплоя, когда появятся таблица и данные.
