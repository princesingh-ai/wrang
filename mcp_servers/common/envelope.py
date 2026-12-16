def ok(**data) -> dict:
    return {"ok": True, **data}


def err(message: str) -> dict:
    return {"ok": False, "error": message}
