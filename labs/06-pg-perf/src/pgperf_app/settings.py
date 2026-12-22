from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict

from labkit.settings import AppSettings


class PgPerfSettings(AppSettings):
    model_config = SettingsConfigDict(env_prefix="PGPERF_", env_file=".env", frozen=True, hide_input_in_errors=True)

    # PostgreSQL из compose.yaml. Пароль в URL — секрет, поэтому SecretStr: не попадёт в repr и логи.
    database_url: SecretStr = SecretStr("postgresql+asyncpg://pgperf:pgperf@localhost:5436/pgperf")
