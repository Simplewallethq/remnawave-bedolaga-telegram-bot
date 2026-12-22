# Spec: account-deletion

## Purpose

Erases a user's account on request from the mobile app: personal data is removed or anonymized, access is revoked everywhere, payment records are kept without a link to the person, and one-way hashes prevent getting the free trial again.

## ADDED Requirements

### Requirement: Internal erase endpoint
The bot SHALL expose `POST /api/users/{user_id}/erase` protected by X-API-Key (`require_api_token`). It SHALL return 200 `{"status": "erased"}` when the user is erased or was already erased, 404 when no such user exists, and 503 when erasure could not be completed.

#### Scenario: Missing or invalid API key
- **WHEN** a request arrives without a valid X-API-Key
- **THEN** the endpoint returns 401/403 and nothing changes

#### Scenario: Erase an active user
- **WHEN** teleVpn calls erase for an existing user
- **THEN** the response is 200 and the user is erased as described below

#### Scenario: Repeated erase
- **WHEN** erase is called for a user already erased
- **THEN** the response is 200 and nothing else changes

#### Scenario: Unknown user
- **WHEN** `user_id` does not exist
- **THEN** the response is 404 with detail "user not found"

### Requirement: Personal data is removed from the user record
Erasure SHALL clear every personal or identifying field of the user record (email, Telegram id, names, username, passwords, panel uuid, referral code, VPN credentials, attribution) and set status `erased`. The record itself SHALL remain so that payment records keep a valid reference.

#### Scenario: Erased user record
- **WHEN** a user is erased
- **THEN** the user record has status `erased` and no field that identifies the person

#### Scenario: Sign in again with the same email
- **WHEN** the person signs in by email OTP with the same address after erasure
- **THEN** a new user is created; the erased record is not restored

#### Scenario: Telegram /start after erasure
- **WHEN** the person sends `/start` to the bot from the same Telegram account
- **THEN** the bot treats them as a new user; the erased record is not restored

### Requirement: Payment records are kept without a link to the person
Erasure SHALL keep payment and transaction records attached to the anonymized record, and SHALL delete Apple IAP transaction bindings so the same App Store subscription can be activated on a new account.

#### Scenario: Transactions after erasure
- **WHEN** a user with past payments is erased
- **THEN** the transaction and payment records still exist and reference only the anonymized record

#### Scenario: Restore an App Store subscription on a new account
- **WHEN** a person erased an account with an active App Store subscription and restores purchases on a new account
- **THEN** Apple IAP verification activates the subscription on the new account instead of answering 409

### Requirement: Access is revoked
Erasure SHALL delete the user's Remnawave HWID devices and the Remnawave user regardless of the configured delete mode, expire the subscription and clear its link, turn off autopay and cancel provider-side recurring payments, delete device links, bind codes, share tokens, email OTPs and OAuth identities, and reject cabinet tokens of erased users.

#### Scenario: Old subscription link
- **WHEN** the erased user's subscription link is requested
- **THEN** no VPN configuration is served

#### Scenario: Old cabinet token
- **WHEN** a cabinet JWT issued to the user before erasure is used
- **THEN** it is rejected as unauthenticated

#### Scenario: Old bind code or share link
- **WHEN** a bind code or share link created before erasure is used
- **THEN** it is not accepted

#### Scenario: Remnawave unavailable
- **WHEN** Remnawave fails while erasing
- **THEN** the endpoint returns 503, the database is unchanged except for recurring payments already cancelled, and a retry can complete the erasure

### Requirement: Non-financial personal content is deleted
Erasure SHALL delete the user's other non-financial records that may contain personal data, such as support tickets and messages, notifications and poll or feedback answers.

#### Scenario: User with a support ticket
- **WHEN** a user with support tickets is erased
- **THEN** the tickets and their messages no longer exist

### Requirement: Trial cannot be obtained again after erasure
Erasure SHALL store HMAC hashes of the user's device ids and Telegram id in a table that has no link to any user. When a new user signs up from a hashed device or Telegram id, the bot SHALL deny the free trial exactly as it does for a device already linked to a subscription.

#### Scenario: Same device, new email
- **WHEN** after erasure a new account is created by email OTP on the same device
- **THEN** no trial is granted and the user sees plans to buy

#### Scenario: Same Telegram account
- **WHEN** after erasure the same Telegram account starts the bot again
- **THEN** no trial is granted

#### Scenario: Hash table content
- **WHEN** the hash table is inspected
- **THEN** it contains only kind, hash and creation time, with no user, subscription or raw identifier

### Requirement: Internal device removal endpoint
The bot SHALL expose `POST /api/devices/{device_id}/remove` protected by X-API-Key. It SHALL remove the device's HWID from the subscription owner's Remnawave user, delete the device link, store the device id hash for trial protection and clear the device id from used bind codes, without changing the owner's account, subscription or payments. It SHALL return 200 `{"status": "removed"}` also when the device is not linked, and 503 when Remnawave fails.

#### Scenario: Guest device removed
- **WHEN** teleVpn removes a device that was bound with a share code to another person's subscription
- **THEN** the device link no longer exists, the owner's Remnawave user no longer lists that HWID, and the owner's account and subscription are unchanged

#### Scenario: Device not linked
- **WHEN** the device id has no device link
- **THEN** the response is 200 and nothing changes

#### Scenario: Trial after device removal
- **WHEN** a new account is later created by email on the removed device
- **THEN** no trial is granted

### Requirement: Erasure affects only the erased user
Erasure SHALL never change data of other users, including when the erased user has no subscription.

#### Scenario: User without a subscription
- **WHEN** a user who never had a subscription is erased
- **THEN** device links, share tokens, bind codes and temporary access of all other users are unchanged

### Requirement: Erased users are not served by internal APIs
Internal endpoints and payment handlers SHALL treat an erased user as not existing: no subscription activation, no IAP activation, no referral income credited to an erased referrer.

#### Scenario: Late payment webhook
- **WHEN** a payment started before erasure is confirmed after it
- **THEN** no subscription or balance is activated for the erased record

#### Scenario: Referral purchase
- **WHEN** a user referred by an erased user makes a purchase
- **THEN** no commission is credited to the erased record

### Requirement: Erased users are left alone by background jobs
Inactive-user cleanup and other jobs that change user status or delete users SHALL skip users with status `erased`.

#### Scenario: Nightly cleanup
- **WHEN** the inactive-user cleanup runs
- **THEN** erased users are neither soft-deleted nor hard-deleted

### Requirement: Telegram link flag in subscription responses
`GET /api/users/{id}/subscription` and `GET /api/devices/{device_id}/subscription` SHALL include `telegram_linked` (bool): true when the subscription owner has a Telegram id.

#### Scenario: Owner with Telegram
- **WHEN** the subscription owner has a Telegram id
- **THEN** the response has `telegram_linked: true`

#### Scenario: Email-only owner
- **WHEN** the owner has no Telegram id
- **THEN** the response has `telegram_linked: false`
