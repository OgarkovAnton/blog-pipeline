"""Media helpers (ffmpeg/ffprobe wrappers live here).

The stage owners add format-specific helpers; this package keeps process
execution and probing in one place so every stage logs the same way.
"""

from __future__ import annotations
