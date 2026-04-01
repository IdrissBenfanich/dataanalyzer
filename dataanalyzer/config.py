"""config.py – Application configuration"""
import os

BASE_DIR = os.path.dirname(__file__)

class Config:
    SECRET_KEY         = os.environ.get("SECRET_KEY", "change-me-in-production")
    UPLOAD_FOLDER      = os.path.join(BASE_DIR, "uploads")
    USERS_DB_PATH      = os.path.join(BASE_DIR, "users.json")
    DEFAULT_ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
    DEFAULT_ADMIN_PASS = os.environ.get("ADMIN_PASS", "admin123")
    UPLOAD_CHUNK_SIZE  = 64 * 1024 * 1024
    # Groq API key — replace with your own key from console.groq.com/keys
    GROQ_API_KEY       = os.environ.get("GROQ_API_KEY", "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")
