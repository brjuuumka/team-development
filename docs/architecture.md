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
<img width="1586" height="3372" alt="deepseek_mermaid_20261209_0dc03a" src="https://github.com/user-attachments/assets/9131a7b6-00c3-4f3f-9195-cecf0879464a" />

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
