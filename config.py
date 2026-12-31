import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"

# SQLite cannot create missing parent directories itself.
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
DATABASE_FILE = INSTANCE_DIR / "chitfund.db"

class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "change-this-secret-key")
    SQLALCHEMY_DATABASE_URI = DATABASE_FILE.as_uri().replace("file:///", "sqlite:///")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "")
    RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "")
APP_VERSION = "Samuh-1%-minimum-bid-v3"
