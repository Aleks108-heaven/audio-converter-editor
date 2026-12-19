"""Ukrainian (українська) interface catalogue. Format: see tonewright/i18n.py."""
from . import uk_part1, uk_part2, uk_part3, uk_part4, uk_part5, uk_part6, uk_part7, uk_part8, uk_part9

MESSAGES: dict = {}
for _part in (uk_part1, uk_part2, uk_part3, uk_part4, uk_part5, uk_part6, uk_part7, uk_part8, uk_part9):
    MESSAGES.update(_part.MESSAGES)
