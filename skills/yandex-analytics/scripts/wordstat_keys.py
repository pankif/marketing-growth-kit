"""Wordstat credentials. Never write secrets to a file, argv, or program output."""

import getpass
import json
import os
import re
import sys
import warnings


FOLDER = "YANDEX_FOLDER_ID"
KEY = "YANDEX_SEARCH_API_KEY"
SERVICE = "marketing-growth-kit/wordstat"
ACCOUNT = "wordstat"


def validate(folder, key):
    if not isinstance(folder, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,50}", folder):
        raise RuntimeError(f"Проверьте ID каталога ({FOLDER}).")
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,1024}", key):
        raise RuntimeError(f"Проверьте секретный ключ ({KEY}) без префикса Api-Key.")
    return folder, key


def backend():
    if sys.platform == "win32":
        return "windows", windows
    if sys.platform == "darwin":
        return "macos", macos
    return None, None


def stored(store, data=None):
    try:
        return store(data)
    except (OSError, AttributeError, ValueError, TypeError):
        raise RuntimeError("Системное хранилище недоступно. Разблокируйте его или задайте "
                           f"{FOLDER} и {KEY} в окружении.") from None


def resolve():
    if FOLDER in os.environ or KEY in os.environ:
        return "environment", validate(os.getenv(FOLDER, "").strip(), os.getenv(KEY, "").strip())
    name, store = backend()
    data = stored(store) if store else None
    if data is None:
        return None, None
    try:
        pair = json.loads(data)
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError
        return name, validate(*pair)
    except (ValueError, TypeError):
        raise RuntimeError("Повреждена запись Вордстата. Запустите setup для замены.") from None


def credentials():
    _, pair = resolve()
    if pair is None:
        raise RuntimeError(f"Запустите wordstat.py setup или задайте {FOLDER} и {KEY}.")
    return pair


def status():
    source, pair = resolve()
    return {"configured": bool(pair), "source": source, "network_checked": False}


def setup():
    if not sys.stdin or not sys.stdin.isatty():
        raise RuntimeError("Откройте личный терминал и запустите setup без перенаправления ввода.")
    if FOLDER in os.environ or KEY in os.environ:
        raise RuntimeError(f"Действуют переменные окружения. Сначала уберите {FOLDER} и {KEY} из сеанса.")
    name, store = backend()
    if not store:
        raise RuntimeError(f"Используйте переменные {FOLDER} и {KEY}.")
    print(f"Мастер Вордстата • {SERVICE} • {name}\n"
          "Сохранится одна пара для всех проектов этого пользователя. "
          "Оба поля скрыты. Запросов к Яндексу не будет.", file=sys.stderr)
    try:
        if stored(store) is not None:
            print("Заменить существующий доступ? [да/нет] ", end="", file=sys.stderr, flush=True)
            answer = input()
            if answer.strip().lower() not in ("да", "yes"):
                raise RuntimeError("Замена отменена. Данные не изменены.")
        with warnings.catch_warnings():
            # Never let getpass fall back to an echoed password.
            warnings.simplefilter("error", getpass.GetPassWarning)
            folder = getpass.getpass("1/2 ID каталога Yandex Cloud (Folder ID): ").strip()
            key = getpass.getpass("2/2 Секретная часть API-ключа Search API: ").strip()
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        raise RuntimeError("Ввод прерван или скрытый ввод недоступен. Данные не изменены.") from None
    pair = validate(folder, key)
    data = json.dumps(pair).encode("utf-8")
    stored(store, data)
    if stored(store) != data:
        raise RuntimeError("Не удалось подтвердить сохранение. Проверьте системное хранилище.")
    print("Сохранено. Соединение и права в Яндексе не проверялись.", file=sys.stderr)
    return {"configured": True, "source": name, "network_checked": False}


def windows(data=None):
    """Generic Credential Manager item, current Windows user on this computer."""
    import ctypes as c
    from ctypes.wintypes import BOOL, DWORD, FILETIME, LPWSTR

    class Credential(c.Structure):
        _fields_ = [
            ("Flags", DWORD), ("Type", DWORD), ("TargetName", LPWSTR), ("Comment", LPWSTR),
            ("LastWritten", FILETIME), ("CredentialBlobSize", DWORD), ("CredentialBlob", c.c_void_p),
            ("Persist", DWORD), ("AttributeCount", DWORD), ("Attributes", c.c_void_p),
            ("TargetAlias", LPWSTR), ("UserName", LPWSTR),
        ]

    api = c.WinDLL("advapi32", use_last_error=True)
    pointer = c.POINTER(Credential)
    generic, local_machine = 1, 2
    if data is not None:
        api.CredWriteW.argtypes = [pointer, DWORD]
        api.CredWriteW.restype = BOOL
        blob = c.create_string_buffer(data)
        item = Credential(Type=generic, TargetName=SERVICE, UserName=ACCOUNT,
                          CredentialBlobSize=len(data), CredentialBlob=c.addressof(blob),
                          Persist=local_machine)
        if not api.CredWriteW(c.byref(item), 0):
            raise OSError(c.get_last_error())
        return
    api.CredReadW.argtypes = [LPWSTR, DWORD, DWORD, c.POINTER(pointer)]
    api.CredReadW.restype = BOOL
    api.CredFree.argtypes = [c.c_void_p]
    api.CredFree.restype = None
    item = pointer()
    if not api.CredReadW(SERVICE, generic, 0, c.byref(item)):
        error = c.get_last_error()
        if error == 1168:  # ERROR_NOT_FOUND
            return None
        raise OSError(error)
    try:
        return c.string_at(item.contents.CredentialBlob, item.contents.CredentialBlobSize)
    finally:
        api.CredFree(item)


def macos(data=None):
    """SecItem generic password. Pass bytes in memory, never as command arguments."""
    import ctypes as c

    cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    sec = c.CDLL("/System/Library/Frameworks/Security.framework/Security")
    ref = c.c_void_p
    owned = []

    def function(lib, name, result, *args):
        fun = getattr(lib, name)
        fun.argtypes = args
        fun.restype = result
        return fun

    def own(obj):
        if not obj:
            raise OSError("CoreFoundation")
        owned.append(obj)
        return obj

    release = function(cf, "CFRelease", None, ref)
    create = function(cf, "CFDictionaryCreateMutable", ref, ref, c.c_long, ref, ref)
    set_value = function(cf, "CFDictionarySetValue", None, ref, ref, ref)
    string = function(cf, "CFStringCreateWithCString", ref, ref, c.c_char_p, c.c_uint32)

    def put(dictionary, name, value):
        set_value(dictionary, ref.in_dll(sec, name), value)

    def dictionary():
        return own(create(None, 0, c.byref(c.c_byte.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
                          c.byref(c.c_byte.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))))

    try:
        query = dictionary()
        put(query, "kSecClass", ref.in_dll(sec, "kSecClassGenericPassword"))
        for attr, text in (("kSecAttrService", SERVICE), ("kSecAttrAccount", ACCOUNT)):
            put(query, attr, own(string(None, text.encode(), 0x08000100)))  # kCFStringEncodingUTF8
        if data is None:
            put(query, "kSecReturnData", ref.in_dll(cf, "kCFBooleanTrue"))
            result = ref()
            code = function(sec, "SecItemCopyMatching", c.c_int32, ref, c.POINTER(ref))(query, c.byref(result))
            if code == -25300:  # errSecItemNotFound
                return None
            if code:
                raise OSError(code)
            own(result)
            size = function(cf, "CFDataGetLength", c.c_long, ref)(result)
            content = function(cf, "CFDataGetBytePtr", ref, ref)(result)
            return c.string_at(content, size)

        blob = own(function(cf, "CFDataCreate", ref, ref, c.c_char_p, c.c_long)(None, data, len(data)))
        changes = dictionary()
        put(changes, "kSecValueData", blob)
        code = function(sec, "SecItemUpdate", c.c_int32, ref, ref)(query, changes)
        if code == -25300:
            put(query, "kSecValueData", blob)
            code = function(sec, "SecItemAdd", c.c_int32, ref, ref)(query, None)
        if code:
            raise OSError(code)
    finally:
        for obj in reversed(owned):
            release(obj)
