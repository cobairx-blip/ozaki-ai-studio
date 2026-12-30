#!/usr/bin/env bash
# Explicit, foreground-only startup from local official Git objects.
set -euo pipefail
umask 077
die() { printf '%s\n' "$*" >&2; exit 1; }
if [[ $# != 4 || ! $1 =~ ^(verify|setup|start)$ ]]; then
  die "bash gpu/node.sh verify|setup|start /path/ComfyUI /path/venv /absolute/new-workspace"
fi
[[ $(uname -s) = Linux && $EUID -ne 0 ]] || die "Используйте Linux и отдельного обычного пользователя."
action=$1
repo=$(realpath -e -- "$2")
venv=$(realpath -e -- "$3")
[[ $4 == /* && $4 != / && ! -L $4 ]] || die "Укажите отдельную абсолютную папку."
base=$(realpath -m -- "$4")
python=$venv/bin/python
[[ -x "$python" && -f "$venv/pyvenv.cfg" ]] || die "Задайте готовый Python venv ComfyUI."
rev=908b255d84823bcd8449ce149bdd1ef3706a6490
# Local objects only, including in partial clones.
unset PYTHONPATH PYTHONHOME GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
export GIT_NO_LAZY_FETCH=1 GIT_ALLOW_PROTOCOL='' GIT_TERMINAL_PROMPT=0
export HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 TRANSFORMERS_OFFLINE=1 PIP_NO_INDEX=1
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
gitlocal() { git --no-replace-objects -c protocol.allow=never -C "$repo" "$@"; }
[[ "$(gitlocal rev-parse --verify "$rev^{commit}")" == "$rev" ]] || die "В локальном клоне нет ComfyUI v0.50.0."
gitlocal cat-file -e "$rev:main.py" || die "В релизе нет main.py."
requirements=$(gitlocal show "$rev:requirements.txt")
"$python" -I -B - "$requirements" <<'PY'
import importlib.metadata as md
import sys
try:
    from packaging.requirements import Requirement
except ImportError:
    from pip._vendor.packaging.requirements import Requirement
if sys.prefix == sys.base_prefix:
    raise SystemExit("Требуется venv.")
missing = []
for line in sys.argv[1].splitlines():
    line = line.split('#')[0].strip()
    if not line:
        continue
    req = Requirement(line)
    if req.marker and not req.marker.evaluate():
        continue
    try:
        if not req.specifier.contains(md.version(req.name), prereleases=True):
            missing.append(req.name)
    except md.PackageNotFoundError:
        missing.append(req.name)
if missing:
    raise SystemExit("Проверьте пакеты venv для закреплённого релиза: " + ", ".join(missing))
import torch
if not torch.cuda.is_available():
    raise SystemExit("PyTorch не видит совместимый GPU через CUDA.")
print("ComfyUI v0.50.0 · зависимости найдены · GPU доступен через PyTorch")
PY
if [[ $action == verify ]]; then exit 0; fi
if [[ $action == setup ]]; then
  [[ ! -e $base ]] || die "Укажите новую папку. Существующая не изменена."
  mkdir -m 700 -- "$base"
  mkdir -m 700 -- "$base"/{models,input,output,user,runs}
  printf '%s\n' "$rev" > "$base/.ozaki-comfy-revision"
  printf '%s\n' "Папка подготовлена. Сервис не запущен."
  exit 0
fi
[[ -O $base && -d $base && -f $base/.ozaki-comfy-revision && $(<"$base/.ozaki-comfy-revision") == "$rev" ]] ||
  die "Папка не подготовлена для этой ревизии."
for folder in "$base" "$base"/{models,input,output,user,runs}; do
  [[ -d $folder && -O $folder && ! -L $folder && $(stat -c %a -- "$folder") == 700 ]] ||
    die "Проверьте владельца и права рабочих папок (700)."
done
run=$(mktemp -d "$base/runs/session.XXXXXXXX")
# New clean source tree per invocation. The checkout, its plugins and its temp folder stay untouched.
trap 'rm -rf -- "$run"' EXIT
mkdir "$run/src" "$run/scratch"
gitlocal archive --format=tar "$rev" | tar --extract --no-same-owner -C "$run/src"
cd "$run/src"
"$python" -B -s main.py --listen 127.0.0.1 --port 8188 --base-directory "$base" \
  --temp-directory "$run/scratch" --disable-auto-launch --disable-all-custom-nodes \
  --offline --disable-metadata
