"""Read-only Vidu balance adapter. No task, purchase, or upload API."""
from __future__ import annotations

import ctypes as ct
import hmac
import json
import os
import re
import socket
import ssl
import threading
from contextlib import closing
from ctypes import wintypes as wt
from http.client import HTTPSConnection

TARGET = 'Ozaki/AI_Studio/api.vidu.com'
_OPERATION = threading.Lock()
_KEY = re.compile(r'vda_[a-zA-Z0-9_-]{14,180}')


# Generic credentials scoped to this Windows user and this computer.
class Entry(ct.Structure):
    _fields_ = [('flags',wt.DWORD), ('type',wt.DWORD), ('target',wt.LPWSTR),
                ('comment',wt.LPWSTR), ('written',wt.FILETIME), ('size',wt.DWORD),
                ('data',ct.c_void_p), ('persist',wt.DWORD), ('count',wt.DWORD),
                ('attrs',ct.c_void_p), ('alias',wt.LPWSTR), ('user',wt.LPWSTR)]


def vault():
    if os.name != 'nt':
        raise OSError('Windows required')
    api = ct.WinDLL('Advapi32.dll', use_last_error=True)
    api.CredReadW.argtypes = [wt.LPWSTR,wt.DWORD,wt.DWORD,ct.POINTER(ct.POINTER(Entry))]
    api.CredWriteW.argtypes = [ct.POINTER(Entry),wt.DWORD]
    api.CredFree.argtypes = [ct.c_void_p]
    api.CredFree.restype = None
    return api


def get_key():
    api = vault()
    ptr = ct.POINTER(Entry)()
    if not api.CredReadW(TARGET,1,0,ct.byref(ptr)):
        if ct.get_last_error() == 1168:
            return None
        raise OSError('Credential unavailable')
    try:
        row = ptr.contents
        if not row.data or row.size % 2 or row.size > 400:
            raise ValueError('Invalid entry')
        key = ct.wstring_at(row.data,row.size//2)
        if not _KEY.fullmatch(key):
            raise ValueError('Invalid entry')
        return key
    finally:
        if ptr.contents.data:
            ct.memset(ptr.contents.data,0,ptr.contents.size)
        api.CredFree(ptr)


def save(key):
    if not _KEY.fullmatch(key) or get_key() is not None:
        raise ValueError('Invalid or existing credential')
    buf = ct.create_unicode_buffer(key)
    row = Entry(type=1, target=TARGET, user='Vidu API', comment='Ozaki AI Studio',
                size=len(key)*2, data=ct.cast(buf,ct.c_void_p), persist=2)
    try:
        if not vault().CredWriteW(ct.byref(row),0):
            raise OSError('Write failed')
    finally:
        ct.memset(buf,0,ct.sizeof(buf))
    if not hmac.compare_digest(key,get_key() or ''):
        raise OSError('Verification failed')


def _fail(message):
    return dict(ok=False, message=message, credits=None)


def total(data):
    if not isinstance(data,dict) or data.get('error') or data.get('err_code'):
        raise ValueError()
    rows = data.get('remaining_credits', data.get('remains'))
    if not isinstance(rows,list):
        raise ValueError()
    result = 0
    for row in rows:
        if not isinstance(row,dict) or row.get('type') not in ('metered','test','concurrent'):
            raise ValueError()
        n = row.get('credit_remain')
        if type(n) is not int or not 0 <= n <= 10**12:
            raise ValueError()
        if row['type'] != 'concurrent':
            result += n
    return result


def probe(key=None):
    """One authenticated GET after local opt-in. Never echo exceptions or raw replies."""
    if not _OPERATION.acquire(blocking=False):
        return _fail('Уже проверяем Vidu.')
    try:
        link = key is not None
        if link and (not isinstance(key,str) or not _KEY.fullmatch(key)):
            return _fail('Нужен полный ключ из кабинета Vidu.')
        try:
            stored = get_key()
        except Exception:
            return _fail('Не удалось прочитать запись студии в Windows.')
        if link and stored is not None:
            return _fail('Ключ уже сохранён. Используйте проверку баланса.')
        if not link:
            key = stored
        if not key:
            return _fail('Ключ не подключён. Запустите студию с параметром --setup-vidu.')
        try:
            context = ssl.create_default_context()
            if hasattr(context, 'keylog_filename'):
                context.keylog_filename = None
            with closing(HTTPSConnection('api.vidu.com',timeout=12,context=context)) as conn:
                conn.request('GET','/ent/v2/credits',
                             headers={'Authorization':'Token '+key,'Accept':'application/json',
                                      'Content-Type':'application/json'})
                response = conn.getresponse()
                if response.status in (401,403):
                    return _fail('Vidu отклонил ключ или ограничил доступ.')
                if response.status == 429:
                    return _fail('Vidu временно ограничил число запросов.')
                if response.status != 200:
                    return _fail('Vidu не подтвердил подключение.')
                raw = response.read(262145)
                if len(raw) > 262144:
                    raise ValueError()
                credits = total(json.loads(raw))
        except (ValueError,RecursionError):
            return _fail('Vidu вернул неизвестный формат баланса.')
        except ssl.SSLCertVerificationError:
            return _fail('Сертификат Vidu не прошёл проверку Windows.')
        except ssl.SSLError:
            return _fail('Не удалось согласовать TLS с Vidu.')
        except socket.gaierror:
            return _fail('Не удалось найти api.vidu.com через DNS.')
        except TimeoutError:
            return _fail('Vidu не ответил за 12 секунд.')
        except OSError as exc:
            code = getattr(exc,'winerror',None) or exc.errno
            return _fail('Ошибка соединения с Vidu. Код ОС '+str(code if type(code) is int else 0)+'.')
        except Exception as exc:
            category = type(exc).__name__
            if category not in ('RuntimeError','AttributeError','TypeError','LookupError','ModuleNotFoundError',
                                'ImportError','ConnectionError','BadStatusLine','IncompleteRead','HTTPException'):
                category = 'Unknown'
            return _fail('Ошибка клиента Vidu ('+category+').')
        if link:
            try:
                save(key)
            except Exception:
                return _fail('Vidu ответил, но Windows не подтвердила сохранение ключа.')
        prefix = 'Ключ сохранён в Windows.' if link else 'Vidu на связи.'
        return dict(ok=True,credits=credits,message=f'{prefix} Кредиты API — {credits}.')
    finally:
        _OPERATION.release()
