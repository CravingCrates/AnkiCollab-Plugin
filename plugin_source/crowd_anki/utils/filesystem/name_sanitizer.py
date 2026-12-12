from functional import seq

ascii_control_chars = "".join([chr(x) for x in range(0, 32)])
invalid_filename_chars = set(':*?"<>|/\\ \n' + ascii_control_chars)
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_anki_deck_name(name: str, replace_char="_"):
    """
    Get name that conforms to fs standards from deck name
    """
    sanitized = (
        seq(list(name))
        .map(lambda c: replace_char if c in invalid_filename_chars else c)
        .make_string("")
    )
    sanitized = sanitized.rstrip(" .")
    if not sanitized or sanitized in (".", ".."):
        return replace_char
    stem = sanitized.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        return f"{replace_char}{sanitized}"
    return sanitized
