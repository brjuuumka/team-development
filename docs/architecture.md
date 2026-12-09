# Архитектура ядра

Документ описывает архитектуру **ядра** блокчейна (спринты 1–3). Сеть нод и консенсус
описаны в отдельных файлах: `docs/architecture/network-architecture.md`,
`docs/architecture/consensus-architecture.md`.

## 1. Компоненты

Целевая схема. В спринтах 1–3 реализуется ядро и тесты в памяти.
Интерфейс, HTTP API, контроль доступа, постоянное хранение, несколько нод
и электронные подписи — последующие этапы.

Граница: ядро проверяет структуру записей, хэши, связи и уникальность
идентификаторов событий. Сервис рецептов (будущий) проверяет полномочия
и допустимость действий с конкретным рецептом.

```mermaid
flowchart LR
    Users[Врач / фармацевт / пациент] --> UI[Интерфейс]
    UI --> API[API и контроль доступа]
    API --> Service[Сервис рецептов]
    Service --> Rules[Проверка бизнес-правил]
    Service --> Store[Закрытое хранилище документов]
    Service --> Core[Ядро: Record, Block, Blockchain]
    Core --> ChainStore[Хранилище цепочки]
```
## 2.Классы ядра

```mermaid
classDiagram
    class Record {
        +schema_version
        +record_id
        +prescription_id
        +event_type
        +actor_id
        +created_at
        +document_ref
        +document_hash
        +record_hash
        +content_dict()
        +calculate_hash()
        +validate()
        +to_dict()
    }
    class Block {
        +schema_version
        +index
        +timestamp
        +previous_hash
        +records
        +hash
        +calculate_hash()
        +validate()
    }
    class Blockchain {
        +blocks
        +add_block(records, timestamp)
        +validate_chain()
        +get_prescription_history(prescription_id)
        +verify_external_document(document_path, record_id)
        +export_json(filename)
        +import_json(filename)
    }
    Blockchain "1" *-- "1..*" Block
    Block "1" *-- "0..*" Record
```

Только genesis-блок может содержать ноль записей. Добавленный блок и его записи
нельзя менять через публичный интерфейс: add_block сохраняет copy.deepcopy
входных записей.

## 3.Поток добавления блока

```mermaid
sequenceDiagram
    participant Caller as Вызывающий код
    participant BC as Blockchain
    participant Rec as Record
    participant Blk as Block
    Caller->>BC: add_block(records, timestamp)
    BC->>BC: проверить, что records непустой
    BC->>BC: проверить, что все элементы — Record
    loop для каждой записи
        BC->>BC: проверить отсутствие record_id в цепочке
        BC->>Rec: validate()
        Rec-->>BC: OK / ValueError
    end
    BC->>BC: deepcopy(records)
    BC->>Blk: создать новый Block(index+1, prev_hash=last.hash)
    Blk->>Blk: calculate_hash()
    BC->>BC: append в blocks
    BC-->>Caller: new_block
```
При любой ошибке валидации цепочка не меняется (атомарность, CORE-10).

## 4. Поток валидации цепочки

```mermaid
sequenceDiagram
    participant Caller
    participant BC as Blockchain
    Caller->>BC: validate_chain()
    BC->>BC: проверить genesis
    loop для каждого блока по порядку
        BC->>BC: schema_version, index
        loop для каждой записи
            BC->>BC: уникальность record_id
            BC->>BC: record.validate()
        end
        BC->>BC: previous_hash == blocks[i-1].hash
        BC->>BC: block.calculate_hash() == block.hash
    end
    BC-->>Caller: {valid, error_block_index, error_record_id, reason}
```
Метод не выбрасывает исключение на обнаруженном повреждении, а возвращает
словарь результата (CORE-12). Проверки идут от genesis к последнему блоку;
возвращается первая ошибка.

## 5. Границы модулей
Модуль	Отвечает за	Не отвечает за
Record	формат и валидация записи, record_hash	последовательность событий рецепта
Block	хэш блока, структура	валидацию записей внутри (делегирует Record.validate)
Blockchain	добавление, валидация цепочки, импорт/экспорт, история, проверка внешнего файла	бизнес-правила рецепта (BR-*)
Сервис рецептов (будущий)	BR-01…BR-07, полномочия, атомарность погашения	хэши и связи блоков
Ядро допускает технически корректное событие DISPENSED без предшествующего ISSUED:
предметную последовательность проверяет будущий сервис рецептов. Этот предел
прямо отражён здесь и в docs/requirements.md.
