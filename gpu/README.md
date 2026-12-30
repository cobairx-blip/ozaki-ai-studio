# Локальный узел ComfyUI для Linux

Этот комплект подключает существующую установку на собственном компьютере с GPU. Он не арендует оборудование, не устанавливает зависимости, не скачивает веса, не отправляет графы и не создаёт фоновых служб.

## Что нужно заранее

- Обычная учётная запись Linux с Bash, Git, GNU tar, coreutils и отдельным Python venv. Нужен совместимый GPU, доступный через `torch.cuda`.
- Доверенный полный клон [ComfyUI v0.50.0](https://github.com/Comfy-Org/ComfyUI/commit/908b255d84823bcd8449ce149bdd1ef3706a6490) и готовое окружение с зависимостями его `requirements.txt`. Подойдёт и клон с другой текущей веткой, если зафиксированный коммит доступен локально. Скрипт не переключает ветку.
- Для отдельной подготовки окружения у [официального comfy-cli](https://github.com/Comfy-Org/comfy-cli) есть команда `comfy install --skip-manager`. Она использует сеть и сама по себе не гарантирует требуемую версию. В сценарии ниже установки через CLI нет.

## Запуск на GPU-машине

На GPU-машине скачайте [исходники](https://github.com/cobairx-blip/ozaki-ai-studio/archive/refs/heads/main.zip) и работайте из корня распакованного репозитория. Переносимая сборка Windows содержит только документацию узла и шаблоны. Замените первые два пути на каталог клона и корень доверенного venv. Третий путь должен быть новым, его родительский каталог должен существовать. Выполняйте команды по отдельности.

```bash
bash gpu/node.sh verify /srv/ComfyUI /srv/comfy-venv "$HOME/ozaki-node"
bash gpu/node.sh setup  /srv/ComfyUI /srv/comfy-venv "$HOME/ozaki-node"
bash gpu/node.sh start  /srv/ComfyUI /srv/comfy-venv "$HOME/ozaki-node"
```

1. **verify** проверяет Git-ревизию, требования пакетов и доступность GPU в PyTorch. Проверка не измеряет скорость генерации и не подтверждает наличие моделей.
2. **setup** однократно создаёт закрытые каталоги. Повторная команда останавливается, сохраняя существующие файлы. Папка `models` изначально пуста.
3. **start** извлекает чистый код из локального Git во временную папку сеанса и запускает [ComfyUI](https://github.com/Comfy-Org/ComfyUI/blob/908b255d84823bcd8449ce149bdd1ef3706a6490/comfy/cli_args.py) в этом терминале на `127.0.0.1:8188`. Автозапуск браузера, пользовательские узлы и внешние партнёрские узлы отключены. Manager не включается. Для остановки нажмите Ctrl+C. Папки моделей, пользовательских настроек, входа и выдачи остаются на месте.

В другом терминале на той же машине из корня студии выполните `python3 -m internal.compute probe`. Для проверки с собственного ноутбука через уже настроенный SSH можно привязать локальный туннель только к петлевому интерфейсу компьютера.

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8188:127.0.0.1:8188 user@gpu-host
```

На ноутбуке используйте порт 8188. При его занятости замените первое число на 8189 и укажите `--port 8189` при проверке. Закрытие туннеля не завершает сервер. Публичный доступ к порту 8188 не требуется. Параметр `--offline` ограничивает интерфейс и партнёрские узлы. Полную изоляцию исходящего трафика настраивают на уровне сети.

## Примеры без исполнения

Официальные JSON уже включены в `gpu/workflows/wan` и `gpu/workflows/flux` вместе с лицензией и ведомостью SHA-256. Команды ниже проверяют их без сети. Файлы рабочего процесса можно открыть вручную в интерфейсе ComfyUI. Это формат интерфейса, отправлять их напрямую в API не следует. Изображение для примера и веса берутся отдельно.

```bash
python3 gpu/examples.py verify wan gpu/workflows/wan
python3 gpu/examples.py verify flux gpu/workflows/flux
```


Утилита работает отдельно от сервера. При явном вызове `fetch` она получает из [workflow_templates v0.11.144](https://github.com/Comfy-Org/workflow_templates/commit/413543c5d469526da711a17f47ca27565c129525) только выбранный JSON и LICENSE по HTTPS. Ссылки внутри графа не открываются. Нужна новая папка для каждого примера.

```bash
python3 gpu/examples.py fetch wan ./wan-check
python3 gpu/examples.py verify wan ./wan-check
python3 gpu/examples.py fetch flux ./flux-check
python3 gpu/examples.py verify flux ./flux-check
```

Для полностью локального получения добавьте к `fetch` параметр `--repo /srv/workflow_templates`. При `verify` этот параметр также сравнит файлы с зафиксированными объектами Git. Без него сверяются только структура графа, наличие ожидаемых узлов и хеши из локальной квитанции. Подтверждение структуры не гарантирует безопасность исполнения.

[Wan 2.2 I2V](https://docs.comfy.org/tutorials/video/wan/wan2_2) и [FLUX.1 Schnell](https://docs.comfy.org/tutorials/flux/flux-1-text-to-image) служат примерами. [ComfyUI](https://github.com/Comfy-Org/ComfyUI/blob/master/LICENSE) и [comfy-cli](https://github.com/Comfy-Org/comfy-cli/blob/main/LICENSE) распространяются по GPL-3.0. [Шаблоны](https://github.com/Comfy-Org/workflow_templates/blob/main/LICENSE) используют MIT. Сохраняйте их LICENSE вместе с JSON. Веса не входят в комплект. Для исходных [Wan](https://huggingface.co/Wan-AI/Wan2.2-I2V-A14B) и [FLUX.1 Schnell](https://huggingface.co/black-forest-labs/FLUX.1-schnell) указана Apache-2.0. Для конкретных сборок, кодировщиков и адаптеров проверяйте условия отдельно.

## Автономная проверка комплекта

```bash
bash -n gpu/node.sh
python3 -B gpu/check.py -v
python3 -B -m unittest test_compute
```

Тесты используют имитаторы. Установка на конкретной GPU-машине, загрузка двух ревизий и исполнение модели требуют отдельной проверки.
