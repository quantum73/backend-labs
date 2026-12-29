from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict

from labkit.settings import AppSettings


class PgScaleSettings(AppSettings):
    """Адреса стенда из compose.yaml. Пароль в URL — секрет, поэтому SecretStr."""

    model_config = SettingsConfigDict(env_prefix="PGSCALE_", env_file=".env", frozen=True, hide_input_in_errors=True)

    # Приложение: через PgBouncer. shop → primary, shop_ro → реплика.
    app_url: SecretStr = SecretStr("postgresql+asyncpg://app:app@localhost:6437/shop")
    app_ro_url: SecretStr = SecretStr("postgresql+asyncpg://app:app@localhost:6437/shop_ro")
    # Приложение напрямую, мимо PgBouncer: для сравнения в части 1.
    app_direct_url: SecretStr = SecretStr("postgresql+asyncpg://app:app@localhost:5437/shop")

    # Администратор, всегда напрямую: миграции, подготовка данных, диагностика.
    admin_url: SecretStr = SecretStr("postgresql+asyncpg://postgres:postgres@localhost:5437/shop")
    admin_replica_url: SecretStr = SecretStr("postgresql+asyncpg://postgres:postgres@localhost:5438/shop")
