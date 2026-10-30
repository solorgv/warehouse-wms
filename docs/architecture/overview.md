# Архитектура warehouse-wms

`backend/app` и `frontend` — единственные текущие исходники приложения. Слои backend: interfaces → application → modules/infrastructure/shared. Между приложениями разрешён только HTTP-контракт; прямые Python-импорты и доступ к чужой БД запрещены. Рабочие данные, секреты, сборки и зависимости не входят в Git. Карта модулей и принятые исключения проверяются командой `python dev.py architecture`.
