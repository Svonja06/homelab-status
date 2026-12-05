"""Small string helpers shared by collectors and the notifier."""


def clip(value: object, limit: int = 200) -> str:
    text = str(value).replace("\n", " ").strip()
    if not text:
        return "unknown error"
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "..."


def redact(text: str, secrets: list[str]) -> str:
    redacted = text
    for secret in secrets:
        if secret and len(secret) >= 4:
            redacted = redacted.replace(secret, "***")
    return redacted
