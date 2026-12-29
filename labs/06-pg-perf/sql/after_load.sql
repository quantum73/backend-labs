-- Выполняется после генерации данных (`uv run pgperf setup`, тесты). Не меняй этот файл.

ALTER TABLE orders
    ADD CONSTRAINT orders_customer_id_fkey FOREIGN KEY (customer_id) REFERENCES customers (id),
    ADD CONSTRAINT orders_seller_id_fkey FOREIGN KEY (seller_id) REFERENCES sellers (id);

-- Индексы, которые «уже были в проде». Кто-то когда-то добавил их по одному на колонку.
CREATE INDEX ix_orders_seller_id ON orders (seller_id);
CREATE INDEX ix_orders_status ON orders (status);
CREATE INDEX ix_orders_created_at ON orders (created_at);
