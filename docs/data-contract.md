```markdown
# Соглашение о формате данных

**Версия схемы:** 2.
**Кодировка:** UTF-8.
**Канонизация:** JCS, RFC 8785.
**Хэш:** SHA-256, 64 шестнадцатеричных символа в нижнем регистре.

## История версий

| Версия | Спринт | Изменения |
|---|---|---|
| 1 | 1–2 | Базовый формат Record и Block; хэш записи отсутствует |
| 2 | 3 | Добавлен `record_hash` в `Record`; импорт v1 отклоняется |

Примеры в `examples/` соответствуют версии 2. Пример документа
`examples/issued-document.json` остаётся версии 1 — его `schema_version`
относится к формату документа, а не к формату записи в цепочке.

## 1. Общие правила

- Обмен и экспорт: JSON в UTF-8.
- Все перечисленные поля обязательны. Лишние поля, повторяющиеся ключи JSON,
  `null` и неизвестная версия отклоняются.
- Идентификаторы: UUID в нижнем регистре, `8-4-4-4-12`.
- Время: UTC, строго `YYYY-MM-DDTHH:mm:ss.SSSZ`, с проверкой календарной
  корректности. Пример: `2026-09-24T10:00:00.000Z`.
- Хэши: SHA-256, 64 hex-символа в нижнем регистре.
- Перед хэшированием JSON канонизируется по JCS (RFC 8785). Обычной сортировки
  ключей недостаточно для общего случая.
- `schema_version` — целое `2`. Индекс — целое от 0 до 9007199254740991.
- Порядок элементов массивов значим и сохраняется. Канонизация не должна
  изменять содержимое строк.

## 2. Запись `Record`

| Поле | Тип | Значение |
|---|---|---|
| `schema_version` | integer | `2` |
| `record_id` | string (UUID) | Уникальный идентификатор события во всей цепочке |
| `prescription_id` | string (UUID) | UUID рецепта, общий для его событий |
| `event_type` | string | `ISSUED`, `DISPENSED` или `CANCELLED` |
| `actor_id` | string (UUID) | Автор; сам по себе не удостоверяет личность |
| `created_at` | string | Время события |
| `document_ref` | string (UUID) | UUID неизменяемого документа события |
| `document_hash` | string (64 hex) | Хэш канонического документа события |
| `record_hash` | string (64 hex) | SHA-256 от JCS всех полей записи, кроме `record_hash` |

`document_hash` — отдельный хэш содержимого внешнего документа; он **не заменяет**
`record_hash`.

### Внешние документы событий (справочно)

Формат документа зависит от события. Полностью документ описан в будущем
сервисе рецептов; ядро проверяет только форму `document_hash`.

- `ISSUED`: `schema_version`, `prescription_id`, `event_type`, `patient_id`,
  `doctor_id`, `medication_code`, `dosage_text`, `quantity`, `unit`,
  `issued_at`, `expires_at`, `nonce`.
- `DISPENSED`: `schema_version`, `prescription_id`, `event_type`,
  `pharmacist_id`, `pharmacy_id`, `dispensed_at`, `nonce`.
- `CANCELLED`: `schema_version`, `prescription_id`, `event_type`,
  `doctor_id`, `cancelled_at`, `reason`, `nonce`.

`nonce` — случайные 32 байта в виде 64 hex-символов. Хранится только
с закрытым документом и включается в его хэш. Это не шифрование.

## 3. Блок `Block`

| Поле | Тип | Правило |
|---|---|---|
| `schema_version` | integer | `2` |
| `index` | integer | `0` у genesis, далее последовательно |
| `timestamp` | string | Время формирования блока |
| `previous_hash` | string (64 hex) | Хэш предыдущего блока |
| `records` | array of Record | Упорядоченный массив событий |
| `hash` | string (64 hex) | Хэш блока, вычисленный без этого поля |

### Формула
block.hash = hex_lower(SHA256(UTF8(JCS({
schema_version, index, timestamp, previous_hash, records
}))))

text

Хэш покрывает все поля всех записей, включая `record_hash`. Дерево Меркла,
майнинг, сложность и `nonce` блока не используются.

### Genesis

| Поле | Значение |
|---|---|
| `schema_version` | `2` |
| `index` | `0` |
| `timestamp` | `2026-01-01T00:00:00.000Z` |
| `previous_hash` | 64 нуля |
| `records` | `[]` |
| `hash` | вычисляется общей формулой |

Импорт проверяет точное соответствие этому определению.

### Ограничения на время

- Время нового блока не раньше предыдущего.
- Время каждой записи не позже времени своего блока.
- Равные временные метки допустимы.
- Проверка не зависит от текущих часов компьютера: исторические тестовые
  данные воспроизводимы.

## 4. Цепочка `Blockchain`

| Поле | Тип | Значение |
|---|---|---|
| `schema_version` | integer | `2` |
| `blocks` | array of Block | Genesis + добавленные блоки |

Формат экспорта `export_json()` и импорта `import_json()`.

## 5. Контракты методов

| Метод | Вход | Результат |
|---|---|---|
| `add_block` | непустой список `Record`, `timestamp` | новый `Block` либо `ValueError`; цепочка не меняется при ошибке |
| `validate_chain` | — | `{valid, error_block_index, error_record_id, reason}` |
| `get_prescription_history` | UUID рецепта | список `Record` в порядке цепочки; для неизвестного — `[]` |
| `verify_external_document` | путь к JSON, `record_id` | `bool` |
| `export_json` | имя файла | файл `{schema_version: 2, blocks: [...]}` |
| `import_json` | имя файла | новая проверенная цепочка либо `ValueError`; при ошибке текущая цепочка не меняется |

## 6. Коды ошибок

| Код | Причина |
|---|---|
| `UNSUPPORTED_SCHEMA_VERSION` | неподдерживаемая версия схемы |
| `INVALID_RECORD` | некорректная запись |
| `INVALID_RECORD_FIELD` | неверное поле записи |
| `INVALID_BLOCK` | некорректный блок |
| `EMPTY_BLOCK` | список записей пуст |
| `DUPLICATE_RECORD` | повтор `record_id` |
| `INVALID_GENESIS` | нарушены обязательные поля genesis-блока |
| `INDEX_MISMATCH` | индекс блока не соответствует позиции |
| `PREVIOUS_HASH_MISMATCH` | нарушена связь с предыдущим блоком |
| `HASH_MISMATCH` | хэш блока не совпадает с пересчитанным |
| `RECORD_HASH_MISMATCH` | хэш содержимого записи не совпадает |

Сетевые и консенсусные коды — в `docs/contracts/network-contract.md`.

Формат ошибки на внешней границе:
`{"code": "...", "message": "...", "path": "..."}`. Детали закрытого документа
в сообщение не включаются.
