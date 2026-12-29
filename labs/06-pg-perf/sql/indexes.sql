-- Твои индексы (части 1, 2 и 4). Применяются командой `uv run pgperf indexes` и в тестах.
--
-- Правила файла:
-- - каждая команда заканчивается `;` в конце строки — файл выполняется по одной команде, не одной транзакцией;
-- - индексы создаются так, как их создавали бы на живой таблице в проде (§7 и §12 теории);
-- - файл можно применить повторно без ошибок.
SET lock_timeout = '5s';
-- Создаём индекс для Q1 (часть 1.2)
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_orders_customer_id_and_created_at_and_id ON orders (customer_id, created_at, id);
-- Создаём частичный индекс для Q2 (часть 1.3): работает, пока в запросе литерал status = 'paid', а не параметр
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_orders_sellers_paid_queue ON orders (seller_id, created_at, id) WHERE status = 'paid';
-- Создаём покрывающий индекс для Q3 (часть 1.4): поле id нужно для Q5
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_orders_seller_id_and_created_at_with_total_kopecks ON orders (seller_id, created_at, id) INCLUDE (total_kopecks);
-- Удаляем лишние индексы (часть 4.3), после создания новых: иначе запросы остались бы без индекса на время построения.
-- Дубль: seller_id — первая колонка ix_orders_seller_id_and_created_at_with_total_kopecks
DROP INDEX CONCURRENTLY IF EXISTS ix_orders_seller_id;
-- Использовался только в count(*) по всей таблице как самый маленький; для status = 'paid' есть частичный индекс
DROP INDEX CONCURRENTLY IF EXISTS ix_orders_status;

-- Проверка в конце файла: новые индексы добавлять выше.
-- Упавший CREATE INDEX CONCURRENTLY оставляет невалидный индекс, а IF NOT EXISTS при повторе его молча пропускает.
-- Удалить его здесь нельзя: DROP INDEX CONCURRENTLY не работает внутри DO. Поэтому падаем, а удаляем вручную.
-- Внутри блока `;` не должна стоять в конце строки: по ней файл режется на команды.
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_index WHERE indrelid = 'orders'::regclass AND NOT indisvalid)
    THEN RAISE EXCEPTION 'На orders есть невалидный индекс(-ы): DROP INDEX CONCURRENTLY и применить файл заново'; END IF; END $$;
