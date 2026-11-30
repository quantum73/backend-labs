# Сервис оформления заказов (Checkout): гексагональная архитектура

Оформление заказа с промокодом, получение и отмена заказа. Сервис вырос из одного «толстого» файла `legacy.py`,
где цены, промокоды, SQL, HTTP и вызов сервиса писем были перемешаны. Его разложили на слои под защитой
характеризационных тестов, а потом на новой архитектуре починили три бага маленькими отдельными коммитами.
Ошибки отдаются в формате Problem Details (RFC 9457).

## Слои

```mermaid
flowchart TB
    main["main.py<br/>точка сборки: create_app"]

    subgraph entry["entrypoints/http"]
        routes["routes.py<br/>тонкие обработчики"]
        schemas["schemas.py<br/>запрос и ответ"]
        errors["errors.py<br/>ошибка → problem+json"]
    end

    subgraph adapters["adapters"]
        sql["sql/<br/>tables, repositories, SqlUnitOfWork"]
        notifier["notifier.py<br/>HttpNotifier"]
        clock["clock.py<br/>SystemClock"]
    end

    subgraph app["application"]
        handlers["place_order / cancel_order / get_order"]
        ports["ports.py<br/>UnitOfWork, репозитории, Notifier, Clock"]
    end

    domain["domain<br/>Money, Percent, Product, Promotion, Pricing, Order"]

    main --> entry
    main --> adapters
    entry --> app
    handlers --> ports
    app --> domain
    sql -. реализует .-> ports
    notifier -. реализует .-> ports
    clock -. реализует .-> ports
    sql --> domain
```

Сплошная стрелка — импорт, пунктирная — реализация порта. Направление зависимостей проверяют пять контрактов
import-linter в корневом `pyproject.toml` (`make lint`, CI):

| Контракт | Что запрещает |
|---|---|
| Домен не зависит от фреймворков и инфраструктуры | `domain` → `fastapi`, `starlette`, `pydantic`, `sqlalchemy`, `httpx`, `structlog`, `labkit` |
| Сценарии не знают про HTTP и БД | `application` → `fastapi`, `starlette`, `pydantic`, `sqlalchemy`, `httpx` |
| Слои | `main` → `entrypoints` \| `adapters` → `application` → `domain`; вход и адаптеры не импортируют друг друга |
| Адаптеры независимы (`independence`) | `adapters.sql`, `adapters.notifier`, `adapters.clock` не импортируют друг друга: связывает их только сценарий через порты |
| Нет циклов в домене (`acyclic_siblings`) | Циклические зависимости между модулями `domain`: `order` зависит от value objects, а не наоборот |

## Как запустить

Установить зависимости репозитория (`make install` в корне) и `Docker`.

**Тесты** запускаются из корня репозитория:
```bash
make check                                                  # всё: линтеры, типы, контракты, тесты
uv run pytest labs/04-checkout/checkout_tests/unit -q       # домен и сценарии: без Docker, < 1 с
uv run pytest labs/04-checkout -q                           # вместе с SQL и HTTP
```

| Каталог | Что проверяет | Нужен PostgreSQL |
|---|---|---|
| `checkout_tests/unit/domain` | Правила: деньги, корзина, доставка, промокод, окно отмены; инварианты цены на Hypothesis (⭐3) | нет |
| `checkout_tests/unit/application` | Сценарии на фейках: результат в хранилище, откат, гонка отмены | нет |
| `checkout_tests/unit/adapters`, `unit/entrypoints` | HTTP-уведомления, таблица ошибок | нет |
| `checkout_tests/integration` | Контрактные тесты: один набор для фейка и SQL; битые данные в БД | да |
| `checkout_tests/acceptance` | Характеризационные (поведение легаси), поведение части 4 и ⭐2 через HTTP | да |

PostgreSQL поднимается сам через `testcontainers`. Для частых прогонов быстрее БД из compose (порт `5434`):
```bash
docker compose -f labs/04-checkout/compose.yaml up -d --wait
CHECKOUT_TEST_DATABASE_URL=postgresql+asyncpg://checkout:checkout@localhost:5434/checkout uv run pytest labs/04-checkout
```
⚠️ Схема создаётся через `create_all`, а он не меняет существующие таблицы. После изменений схемы
(в части 4 добавились `CHECK (stock >= 0)` и `orders.version`) compose-БД нужно пересоздать:
`docker compose -f labs/04-checkout/compose.yaml down -v`.

**Сервер** отдельно не запускается: `create_app(settings, *, notifier_transport=None)` принимает настройки снаружи,
а точки входа, которая читает их из окружения, в лабе нет (см. [ограничения](#известные-ограничения)).

## Ключевые решения

### Границы агрегатов
[`Order`](src/checkout_app/domain/order.py#L63) вместе со строками — один агрегат: заказ создаётся
[`Order.place`](src/checkout_app/domain/order.py#L77) сразу со строками и итогом, а меняется только
[`cancel(now)`](src/checkout_app/domain/order.py#L110), который проверяет правило перехода.
[`Product`](src/checkout_app/domain/catalog.py#L8) и [`Promotion`](src/checkout_app/domain/promotion.py#L18) —
отдельные объекты: их меняют разные заказы, и держать их внутри заказа значило бы блокировать каталог на время
каждого оформления. Время и id — параметры домена, поэтому граница «ровно 30 минут» и `valid_until == now`
проверяются точно, без `sleep` и «запаса».

### Одна транзакция на три таблицы
Оформление меняет остатки, заказ со строками и использование промокода. Это одно бизнес-событие: списание без
заказа или заказ без списания — потерянные деньги. Всё лежит в одной БД, поэтому достаточно одной локальной
транзакции: [`SqlUnitOfWork`](src/checkout_app/adapters/sql/uow.py#L14) держит одно соединение и одну
транзакцию на сценарий, без `commit()` откатывает и всегда возвращает соединение в пул. Сценарий
([`PlaceOrderHandler`](src/checkout_app/application/place_order.py#L37)) только задаёт порядок шагов и
вызывает `commit()`; правил в нём нет.

### Атомарное обновление или версия
Обе проблемы — гонки «прочитал → решил → записал», но инструменты разные.

| | Остатки | Отмена заказа |
|---|---|---|
| Где правило | «Не меньше нуля» — одно сравнение | Переход статуса и окно 30 минут — в агрегате |
| Инструмент | Условный `UPDATE … SET stock = stock - :q WHERE stock >= :q` ([`reserve`](src/checkout_app/adapters/sql/repositories.py#L91)) | Оптимистическая блокировка: `UPDATE … WHERE id = :id AND version = :v` ([`save`](src/checkout_app/adapters/sql/repositories.py#L192)) |
| Почему так | Списание коммутативно, проверка и запись выполняются в БД под блокировкой строки. Версия здесь дала бы лишние конфликты на популярных товарах | Правило проверяется в Python. Перенести его в `WHERE` — значит продублировать домен в SQL. Версия проверяет, что заказ не изменился с момента чтения |
| Что получает проигравший | `409 insufficient-stock` | Сценарий [повторяется один раз](src/checkout_app/application/cancel_order.py#L36): заказ уже отменён, домен отвечает `409 order-not-cancellable`. Повторный конфликт — `409 concurrent-modification` |

Лимит промокода (⭐2) защищён так же, как остатки: правило — одно сравнение, поэтому
[`redeem`](src/checkout_app/adapters/sql/repositories.py#L129) делает
`UPDATE … SET used_count = used_count + 1 WHERE used_count < max_uses`. Ноль строк — `PromoExhaustedError`,
проигравший получает `409 promo-exhausted`, транзакция откатывается вместе со списанными остатками.

Оба механизма работают на READ COMMITTED: второй `UPDATE` той же строки ждёт коммита первого, затем PostgreSQL
перечитывает строку и заново проверяет `WHERE`.

Дедлок встречных заказов (`[A, B]` и `[B, A]`) исключён одинаковым порядком блокировок: `reserve` и `release`
обходят позиции по SKU. Между таблицами порядок тоже один: оформление и отмена сначала трогают `products`,
потом `promo_codes`. `reserve` работает «всё или ничего» через savepoint, даже если вызывающий код
закоммитит после ошибки. `CHECK (stock >= 0)` — последний рубеж в схеме.

### Гарантия доставки писем: не больше одного раза
Уведомление уходит [после `commit()`](src/checkout_app/application/place_order.py#L91), а не внутри транзакции:
письмо никогда не придёт о заказе, которого нет, и медленный сервис писем не держит блокировки и соединение с БД.
У вызова общий дедлайн [`asyncio.timeout(notifier_timeout_s)`](src/checkout_app/adapters/notifier.py#L24):
таймаут httpx ограничивает каждую фазу запроса отдельно, а не весь вызов. Сбой или таймаут не меняет
результат: клиент получает `201`, в лог пишется `notification_failed` уровня `warning`.

Письмо теряется, если сервис писем недоступен или процесс упал между коммитом и отправкой. Когда письмо
терять нельзя (чек, юридически значимое уведомление), нужен **outbox**: событие пишется в таблицу в той же
транзакции, отдельный процесс отправляет его с повторами. Гарантия станет «хотя бы один раз», и получателю
понадобится идемпотентность по `order_id`.

### Битые данные в БД
В таблицах нет `CHECK` на проценты и суммы, а у домена есть инварианты (`Percent` 1..100, `Money` ≥ 0).
SQL-адаптер [переводит](src/checkout_app/adapters/sql/repositories.py#L18) такой `ValueError` при чтении в
[`StoredDataError`](src/checkout_app/application/ports.py#L17) с таблицей, ключом, полем и значением.
HTTP-слой [пишет](src/checkout_app/entrypoints/http/errors.py#L65) `stored_data_error` уровня `error`, а клиенту
отдаёт `500 internal-error` без подробностей: это не ошибка клиента. Промокод с `percent_off = 0` тоже считается
битым: он тратит лимит использований, не давая скидки.

### Ошибки
Доменные ошибки хранят данные (`InsufficientStockError` — `sku`, `requested`, `available`), а не только текст.
Перевод в HTTP — [одна таблица](src/checkout_app/entrypoints/http/errors.py#L44) «тип → статус, slug, title»;
тест проверяет, что в ней есть каждый наследник `DomainError` и `ApplicationError`.

## Известные ограничения

- **Нет идемпотентности `POST /v1/checkout`.** Повтор после таймаута создаст второй заказ. Решение —
  `Idempotency-Key` с claim-first, как в лабе 3.
- **IDOR.** Заказ читается и отменяется по одному `order_id`, без аутентификации. Решение — проверка
  `customer_id` текущего покупателя, на чужой заказ `404`.
- **Параллельный повтор промокода одним покупателем** упирается в первичный ключ `promo_redemptions`: второй
  запрос получает `500`, а не `409 promo-already-used`.
- **Нет таймаутов БД** (`statement_timeout`, таймаут подключения и ожидания пула): медленная БД — долгий ответ
  вместо быстрого `503`.
- **Нет `request_id`, access log и проб `/livez`, `/readyz`.** Из событий — только `notification_failed` и `stored_data_error`.
- **Схема через `create_all`**, без миграций: изменения схемы не применяются к существующей БД (Модуль 7).
  Старт без БД падает.
- **Письмо может потеряться** — гарантия «не больше одного раза», см. выше.
- **Нет точки входа для запуска сервера** с чтением настроек из окружения.
