# WMS «СкладOS»

Самостоятельный приватный репозиторий. **Бэкенд находится в `backend/app/`, фронтенд — в `frontend/`.** Исходники второго приложения не нужны для сборки, запуска и собственных тестов.

Связанный отдельный проект: [mesto-marketplace](https://github.com/solorgv/mesto-marketplace). Взаимодействие только через HTTP API; общей базы данных и Python-импортов между проектами нет.

## Быстрый запуск

Python 3.12+ и Node.js 22.12+:

```shell
python dev.py bootstrap
python dev.py build
python dev.py checks
python dev.py test architecture
python tools/testing/standalone_smoke.py
python dev.py test
python dev.py serve --demo
```

Адрес: http://127.0.0.1:8768. Если порт занят, используйте `--port 8788` или другой свободный порт. Существующие службы и базы команды не заменяют. Новые данные хранятся в `.local/data/wms/`.

Ключ `--demo` создаёт отдельную учебную базу. 500 поставок можно подготовить командой `PYTHONPATH=backend python -m app.interfaces.cli.demo_receipts --help` (на Windows задайте `$env:PYTHONPATH="backend"`).

## Структура

| Папка | Содержимое |
|---|---|
| `backend/app/interfaces/http/server.py` | HTTP-сервер и API |
| `backend/app/application/` | Прикладные команды и фоновые обработчики |
| `backend/app/modules/` | Бизнес-логика |
| `backend/app/infrastructure/` | БД и внешние адаптеры |
| `backend/tests/` | Собственные тесты бэкенда |
| `frontend/src/` | Исходники интерфейса |
| `frontend/public/` | Статические ресурсы и инструкции |
| `packages/contracts/` | Версионированные API-контракты |
| `tools/` | Проверки, сборка, выпуск и команды разработки |
| `docs/` | Архитектура и инструкции разработчика |
| `infra/` | Docker и сборка Windows |

## Связь двух приложений

Запускайте оба проекта отдельно. В маркетплейсе администратор подключает адрес WMS и выделенную служебную учётную запись с ограничением клиентов/складов. Ключи и пароли в репозиторий не помещаются. Онлайн-платежи остаются отключены.

Это разделение исходного проекта, а не утверждение полной промышленной готовности. Реальное оборудование, внешние интеграции и целевой масштаб требуют отдельной приёмки. Полная история исходного ТЗ, 299 требований и 123 сценария сохраняются в WMS-репозитории; финансовые операции не подключены.

Происхождение: [манифест переноса](docs/architecture/split-provenance.json). Общий репозиторий сохранён как исходная копия: [warehouse-platform](https://github.com/solorgv/warehouse-platform).
