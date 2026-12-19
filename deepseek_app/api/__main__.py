"""Run the FastAPI adapter with Uvicorn."""
import os

import uvicorn


def main() -> None:
    os.environ.setdefault("JUBEN_PROJECT_ROOT", os.getcwd())
    host = os.environ.get("JUBEN_API_HOST", "127.0.0.1")
    os.environ["JUBEN_HOST"] = host
    uvicorn.run(
        "deepseek_app.api.app:create_default_app",
        host=host,
        port=int(os.environ.get("JUBEN_API_PORT", "8000")),
        reload=False,
        factory=True,
    )


if __name__ == "__main__":
    main()
