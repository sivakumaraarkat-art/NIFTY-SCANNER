"""Backward-compatible import shim. Canonical Telegram layer is telegram_gui.py."""
from telegram_gui import TelegramGUI, get_telegram_gui

__all__ = ["TelegramGUI", "get_telegram_gui"]
