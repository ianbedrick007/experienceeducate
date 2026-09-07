import os
import sys
import logging
from logging.handlers import RotatingFileHandler

LOGS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "logs")
os.makedirs(LOGS_DIR, exist_ok=True)
LOG_FILE = os.path.join(LOGS_DIR, "app.log")


def setup_logger(name: str = "experience_educate") -> logging.Logger:
    """
    Sets up a standardized logger with both Console and Rotating File outputs.
    Ensures UTF-8 encoding and clean timestamps.
    """
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)

    # Avoid duplicate handlers if already initialized
    if logger.handlers:
        return logger

    # Format: [2026-09-02 17:55:00] [INFO] [email_workflow] Message here
    formatter = logging.Formatter(
        fmt="[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    # 1. Console Handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # 2. Rotating File Handler (Max 10MB per file, up to 5 backups)
    try:
        file_handler = RotatingFileHandler(
            filename=LOG_FILE,
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8"
        )
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except Exception as e:
        print(f"[Logger Setup Warning] Could not initialize file handler: {e}")

    logger.propagate = False
    return logger


# Pre-configured instance
app_logger = setup_logger("app")
