
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import model_validator


class Settings(BaseSettings):
    APP_NAME: str = "PaySplit"
    APP_ENV: str = "development"
    DEBUG: bool = True

    DATABASE_URL: str = "sqlite:///./paysplit.db"
    MIGRATION_DATABASE_URL: str | None = None

    JWT_SECRET_KEY: str = "development-only-change-this-secret"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    CORS_ORIGINS: str = ""

    SMTP_HOST: str = "smtp.zeptomail.com"
    SMTP_PORT: int = 465
    SMTP_USERNAME: str = "emailapikey"
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = "no-reply@talentnation.ai"
    SMTP_USE_SSL: bool = True

    DOJAH_APP_ID: str = ""
    DOJAH_PUBLIC_KEY: str = ""
    DOJAH_PRIVATE_KEY: str = ""
    DOJAH_WIDGET_ID: str = ""
    DOJAH_FLOW_URL: str = ""
    DOJAH_WEBHOOK_SECRET: str = ""

    HEPAID_SECRET_KEY: str = ""
    HEPAID_BASE_URL: str = "https://hepaid-be-dev-14573850302.europe-west1.run.app/v1"
    HEPAID_WEBHOOK_SECRET: str = ""
    HEPAID_TEST_IDENTITY_TYPE: str = ""
    HEPAID_TEST_IDENTITY_NUMBER: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @model_validator(mode="after")
    def require_production_secret(self):
        if self.APP_ENV.lower() in {"production", "prod"}:
            unsafe_secrets = {
                "development-only-change-this-secret",
                "replace-with-a-long-random-secret",
                "change-me",
            }
            if self.JWT_SECRET_KEY in unsafe_secrets or len(self.JWT_SECRET_KEY) < 32:
                raise ValueError("Set JWT_SECRET_KEY to a unique random secret of at least 32 characters in production")
        return self


settings = Settings()
