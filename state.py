"""Сообщения меню и экранов, диалоги поддержки и ввод состава пака в памяти процесса."""

_menu_message: dict[int, int] = {}
_content_message: dict[int, int] = {}


def get_menu(user_id: int):
    return _menu_message.get(user_id)


def set_menu(user_id: int, message_id: int):
    _menu_message[user_id] = message_id


def get_content(user_id: int):
    return _content_message.get(user_id)


def set_content(user_id: int, message_id: int):
    _content_message[user_id] = message_id


def clear_content(user_id: int):
    _content_message.pop(user_id, None)


# ---------- Поддержка: ожидание вопроса + связка "сообщение админу -> пользователь" ----------

_awaiting_support: set[int] = set()          # user_id, кто сейчас печатает вопрос в поддержку
_support_threads: dict[int, int] = {}        # message_id (в чате админа) -> user_id, кому отвечать


def set_awaiting_support(user_id: int):
    _awaiting_support.add(user_id)


def is_awaiting_support(user_id: int) -> bool:
    return user_id in _awaiting_support


def clear_awaiting_support(user_id: int):
    _awaiting_support.discard(user_id)


def set_support_thread(admin_message_id: int, user_id: int):
    _support_threads[admin_message_id] = user_id


def get_support_thread(admin_message_id: int):
    return _support_threads.get(admin_message_id)


# ---------- Ожидание состава пака №4 ----------

_awaiting_pack4_setup: set[int] = set()


def set_awaiting_pack4_setup(user_id: int):
    _awaiting_pack4_setup.add(user_id)


def is_awaiting_pack4_setup(user_id: int) -> bool:
    return user_id in _awaiting_pack4_setup


def clear_awaiting_pack4_setup(user_id: int):
    _awaiting_pack4_setup.discard(user_id)
