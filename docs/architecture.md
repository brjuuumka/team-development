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

