from fastapi import Request


def session_token(request: Request, authorization: str | None):
    if authorization:
        scheme, _, token = authorization.partition(" ")
        return token if scheme.lower() == "bearer" else None
    return request.cookies.get("campusgo_session")
