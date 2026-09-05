from ada.sessions.models import Session


def append_message(session: Session, message: dict[str, object]) -> None:
    session.messages.append(message)
