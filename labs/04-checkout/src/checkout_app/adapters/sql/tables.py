from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    Table,
    Text,
    Uuid,
)

metadata = MetaData()

products = Table(
    "products",
    metadata,
    Column("sku", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("price_kopecks", BigInteger, nullable=False),
    Column("stock", Integer, nullable=False),
    CheckConstraint("stock >= 0", name="products_stock_non_negative"),
)

promo_codes = Table(
    "promo_codes",
    metadata,
    Column("code", Text, primary_key=True),
    Column("percent_off", Integer, nullable=False),
    Column("min_subtotal_kopecks", BigInteger, nullable=False),
    Column("max_discount_kopecks", BigInteger, nullable=False),
    Column("valid_until", DateTime(timezone=True), nullable=False),
    Column("max_uses", Integer, nullable=False),
    Column("used_count", Integer, nullable=False, server_default="0"),
)

promo_redemptions = Table(
    "promo_redemptions",
    metadata,
    Column("code", Text, ForeignKey("promo_codes.code"), primary_key=True),
    Column("customer_id", Uuid, primary_key=True),
    Column("order_id", Uuid, nullable=False),
)

orders = Table(
    "orders",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("customer_id", Uuid, nullable=False),
    Column("email", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("subtotal_kopecks", BigInteger, nullable=False),
    Column("discount_kopecks", BigInteger, nullable=False),
    Column("delivery_fee_kopecks", BigInteger, nullable=False),
    Column("total_kopecks", BigInteger, nullable=False),
    Column("promo_code", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("cancelled_at", DateTime(timezone=True), nullable=True),
    Column("version", Integer, nullable=False, server_default="0"),
)

order_lines = Table(
    "order_lines",
    metadata,
    Column("order_id", Uuid, ForeignKey("orders.id"), primary_key=True),
    Column("line_no", Integer, primary_key=True),
    Column("sku", Text, nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price_kopecks", BigInteger, nullable=False),
)
