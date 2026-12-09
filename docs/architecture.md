# Архитектура ядра и консенсуса

Документ описывает логическую архитектуру: структуру классов ядра (Record, Block, Blockchain), процессы вычисления хэшей, валидации цепочки и протокол консенсуса (голосование нод).

Физическая топология сети, выбор HTTP-протокола и вопросы безопасности описаны в отдельном документе — `docs/network-architecture.md`.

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

## 5. Архитектура консенсуса (Спринт 5)

В сети из трёх нод одна является **лидером**. Только лидер имеет право инициировать создание блока. Остальные ноды выступают в роли валидаторов.

```mermaid
sequenceDiagram
    participant L as Лидер (Node A)
    participant N1 as Нода B
    participant N2 as Нода C

    L->>L: 1. Формирует кандидата (PROPOSED)
    L->>N1: 2. POST /v1/consensus/propose (кандидат)
    L->>N2: 2. POST /v1/consensus/propose (кандидат)
    
    N1->>N1: 3. Валидация (хэши, связи)
    N2->>N2: 3. Валидация (хэши, связи)

    N1-->>L: 4. POST /v1/consensus/vote (confirm)
    N2-->>L: 4. POST /v1/consensus/vote (confirm)

    L->>L: 5. Подсчёт голосов (2 из 3)
    L->>L: 6. Фиксация блока в локальную цепочку
    L->>N1: 7. POST /v1/consensus/commit
    L->>N2: 7. POST /v1/consensus/commit

    N1->>N1: 8. Добавляет блок в цепочку
    N2->>N2: 8. Добавляет блок в цепочку
```
