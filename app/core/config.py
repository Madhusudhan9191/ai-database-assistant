from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    groq_api_key: str
    jwt_secret: str = "ai-database-assistant-super-secret-key-change-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expiry: int = 60

    # Default DB environment credentials (user-connected database)
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "ai_database_assistant"
    db_user: str = "ai_readonly"
    db_password: str = "readonly123"

    # Healthcare Claims DB (read-only access via ai_readonly role)
    hc_db_host: str = "localhost"
    hc_db_port: int = 5432
    hc_db_name: str = "healthcare_claims"
    hc_db_user: str = "ai_readonly"
    hc_db_password: str = "readonly_secure_pw_change_me"

    # MCP Server
    mcp_server_url: str = "http://localhost:8080/mcp"
    mcp_config_path: str = "mcp_config.yaml"

    # CORS configurations
    cors_origins: str = "http://localhost:5173,http://localhost:5174,http://127.0.0.1:5173,http://127.0.0.1:5174,http://localhost:3000"

    # Deployment & Metadata
    app_version: str = "2.0.0"
    environment: str = "development"

    # Admin Seeding
    admin_username: str = ""
    admin_email: str = ""
    admin_password: str = ""

    # Azure Speech (voice layer) -- optional. Voice endpoints return 503 with
    # a clear message if these aren't set, everything else keeps working.
    azure_speech_key: str = ""
    azure_speech_region: str = ""
    azure_speech_voice: str = "en-US-JennyNeural"

    # Settings configuration to look for .env file and ignore extra variables
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

settings = Settings()