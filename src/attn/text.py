"""How message length is counted (M1 决定 3). Standard library only: attn-hook imports it.

A "char" is one character after trimming leading and trailing whitespace, so a Chinese
character and a Latin letter both count as one. The reading-speed threshold
(rules config, chars per second) uses the same unit.
"""
from __future__ import annotations


def count_chars(value: str) -> int:
    return len(value.strip())
