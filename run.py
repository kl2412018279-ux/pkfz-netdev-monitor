"""Start the monitor and open it in the browser."""

import logging
import threading
import webbrowser

import uvicorn

from app import config


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    url = f"http://{config.HOST}:{config.PORT}/"
    print(f"\n  {config.APP_NAME} is starting at {url}")
    print("  Keep this window open while monitoring. Close it (or press Ctrl+C) to stop.\n")
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, log_level="warning")


if __name__ == "__main__":
    main()
