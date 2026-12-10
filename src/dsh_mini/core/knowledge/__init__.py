"""小型知识层：目前放网络热梗表（数据可维护，逻辑零改动）。"""

from __future__ import annotations

from .memes import MEMES, Meme, find_meme, find_memes, meme_context

__all__ = ["MEMES", "Meme", "find_meme", "find_memes", "meme_context"]
