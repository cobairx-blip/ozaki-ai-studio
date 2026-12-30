"""Submit one neutral Wan test to a trusted loopback ComfyUI.

A loopback SSH tunnel may lead to a metered machine. Submission requires
explicit confirmation, and is never retried. Completion does not prove LoRA
application. No provider access, image upload, or weight download is performed.
"""
from contextlib import closing
import http.client
import json
import math
import os
import re
import tempfile
from pathlib import Path
import time
import uuid

from gpu.wan_lora_workflow import make_graph
from internal.compute import _devices, _local, _port_ok, _GATE as _LOCK

_MAX_RESPONSE = 2 * 1024 * 1024
_SOCKET_TIMEOUT = 3.0
_GUARD_NAME = '.wan-submission-pending'


def guard_status(root):
    """Fail closed on unreadable or malformed paths. Existence is the journal."""
    try:
        folder = Path(root)
        if not folder.is_dir():
            return {'blocked': True, 'available': False}
        path = folder / _GUARD_NAME
        stat = path.lstat()
        data = ''
        if not path.is_symlink() and path.is_file() and stat.st_size <= 128:
            data = path.read_text(encoding='ascii')
        match = re.fullmatch(r'pending port=([0-9]{1,5})(?: job=([0-9a-f-]{36}))?\n', data)
        port = int(match.group(1)) if match and _port_ok(int(match.group(1))) else None
        job = match.group(2) if match and match.group(2) else ''
        try:
            job = job if job and str(uuid.UUID(job)) == job else ''
        except ValueError:
            job = ''
        return {'blocked': True, 'available': True, 'port':port, 'job':job}
    except FileNotFoundError:
        return {'blocked': False, 'available': True}
    except (OSError, TypeError, UnicodeError):
        return {'blocked': True, 'available': False}


def _mark_pending(root, port):
    # Exclusive creation makes the guard visible before any request is sent.
    path = Path(root) / _GUARD_NAME
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        payload = ('pending port=' + str(port) + '\n').encode('ascii')
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove_pending(root):
    (Path(root) / _GUARD_NAME).unlink(missing_ok=True)


def _record_job(root, port, job):
    # Replace the existing marker atomically so interruption cannot remove it.
    path = Path(root) / _GUARD_NAME
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', prefix='.wan-pending-', dir=root, delete=False) as f:
            temporary = Path(f.name)
            f.write(('pending port=' + str(port) + ' job=' + job + '\n').encode('ascii'))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def clear_guard(root, *, confirm=False):
    """Remove only on explicit operator acknowledgement, never while a run is active."""
    if confirm is not True:
        return {'ok': False, 'message': 'Нужно подтвердить проверку очереди.'}
    if not _LOCK.acquire(blocking=False):
        return {'ok': False, 'message': 'Дождитесь завершения текущей проверки.'}
    try:
        _remove_pending(root)
        if guard_status(root)['blocked']:
            raise OSError('Journal remains')
        return {'ok': True, 'message': 'Проверка очереди подтверждена.'}
    except OSError:
        return {'ok': False, 'message': 'Не удалось снять блокировку в каталоге студии.'}
    finally:
        _LOCK.release()


def _same_value(left, right):
    """Compare JSON values, allowing equivalent numeric representations only."""
    if type(left) in (int, float) and type(right) in (int, float):
        return (type(left) is int or math.isfinite(left)) and (type(right) is int or math.isfinite(right)) and left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_value(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_value(a, b) for a, b in zip(left, right))
    return left == right


def _canonical(graph):
    """Rebuild the allowed graph and validate every node, field, and value."""
    try:
        def i(node, name):
            return graph[node]['inputs'][name]
        steps = i('86', 'steps')
        if type(steps) is not int or steps not in (4, 20):
            raise ValueError('Unsupported sampling schedule')
        mode = 'lightning' if steps == 4 else 'standard'
        rebuilt = make_graph(image=i('97', 'image'), high_model=i('95', 'unet_name'),
                             low_model=i('96', 'unet_name'), high_lora=i('101', 'lora_name'),
                             low_lora=i('102', 'lora_name'), text_encoder=i('84', 'clip_name'),
                             vae=i('90', 'vae_name'), strength_high=i('101', 'strength_model'),
                             strength_low=i('102', 'strength_model'), width=i('98', 'width'),
                             height=i('98', 'height'), frames=i('98', 'length'),
                             seed=i('86', 'noise_seed'), mode=mode)
        if not _same_value(graph, rebuilt):
            raise ValueError('graph differs from the neutral test')
        return rebuilt
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError('Unsupported test graph') from exc


def _submit(port, graph, deadline):
    timeout = min(_SOCKET_TIMEOUT, deadline-time.monotonic())
    if timeout <= 0:
        raise TimeoutError
    body = json.dumps({'prompt': graph}, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)) as conn:
        conn.request('POST', '/prompt', body=body,
                     headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                              'Connection': 'close'})
        with conn.getresponse() as response:
            if response.status != 200 or (response.length or 0) > _MAX_RESPONSE:
                raise ValueError('unexpected response')
            payload = bytearray()
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                part = response.read1(min(_MAX_RESPONSE+1-len(payload), 65536))
                if not part:
                    break
                payload.extend(part)
                if len(payload) > _MAX_RESPONSE:
                    raise ValueError('response too large')
            if response.length:
                raise ValueError('truncated response')
    result = json.loads(payload)
    if not isinstance(result, dict):
        raise ValueError('invalid result')
    job = result.get('prompt_id')
    if not isinstance(job, str) or str(uuid.UUID(job)) != job:
        raise ValueError('invalid job identifier')
    return job


def run(graph, port=8188, *, confirm=False, wait_seconds=600, guard_dir=None):
    """Run one neutral test. Check the queue before any repeat on unknown status."""
    def outcome(state, detail, job=''):
        return {'state': state, 'detail': detail, 'job': job,
                'submitted': state in ('submitted_unknown', 'completed', 'failed')}

    if confirm is not True:
        return outcome('confirmation_required', 'Нужна явная команда оператора.')
    if not _port_ok(port) or type(wait_seconds) is not int or not 5 <= wait_seconds <= 1800:
        return outcome('invalid_input', 'Проверьте порт и время ожидания от 5 до 1800 секунд.')
    try:
        graph = _canonical(graph)
    except ValueError:
        return outcome('invalid_graph', 'Разрешён только подготовленный нейтральный граф.')
    if not _LOCK.acquire(blocking=False):
        return outcome('busy', 'Другой тест ещё выполняется.')
    phase, job = 'preflight', ''
    try:
        if guard_dir is None or guard_status(guard_dir)['blocked']:
            return outcome('guard_blocked', 'Есть неопределённая задача или недоступен журнал. Проверьте очередь.')
        deadline = time.monotonic() + wait_seconds
        stats = _devices(_local(port, '/system_stats', deadline))
        if not stats['gpu']:
            return outcome('no_gpu', 'Узел не подтвердил доступный GPU.')
        queue = _local(port, '/prompt', deadline).get('exec_info')
        if not isinstance(queue, dict) or type(queue.get('queue_remaining')) is not int or queue['queue_remaining'] != 0:
            return outcome('busy', 'Очередь занята или её состояние неизвестно.')
        try:
            _mark_pending(guard_dir, port)
        except (OSError, TypeError):
            return outcome('guard_error', 'Журнал запуска недоступен. Задание не отправлено.')
        phase = 'submitted'
        job = _submit(port, graph, deadline)
        _record_job(guard_dir, port, job)
        while time.monotonic() < deadline:
            history = _local(port, '/history/' + job, deadline)
            item = history.get(job)
            if item is None:
                time.sleep(min(.5, max(0, deadline-time.monotonic())))
                continue
            if not isinstance(item, dict) or not isinstance(item.get('status'), dict):
                raise ValueError('invalid history')
            status = item['status']
            if status.get('status_str') == 'error':
                _remove_pending(guard_dir)
                return outcome('failed', 'ComfyUI сообщил об ошибке. Проверьте журнал.', job)
            if status.get('completed') is True and status.get('status_str') == 'success':
                _remove_pending(guard_dir)
                return outcome('completed', 'Задача выполнена. Загрузку LoRA проверьте по журналу.', job)
            if status.get('completed') is True:
                raise ValueError('unknown completion status')
            time.sleep(min(.5, max(0, deadline-time.monotonic())))
        raise TimeoutError
    except (OSError, ValueError, TypeError, http.client.HTTPException, RecursionError):
        if phase == 'submitted':
            return outcome('submitted_unknown', 'Статус неизвестен. Проверьте очередь до повторного запуска.', job)
        return outcome('preflight_error', 'Нет подтверждения готовности. Задание не отправлено.')
    finally:
        _LOCK.release()
