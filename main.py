from app.core.config import Settings
from app.core.database import create_database_engine
from app.factory import create_app

settings = Settings()
engine = create_database_engine(settings.DATABASE_URL, echo=settings.DEBUG)
app = create_app(settings, engine)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
    )

