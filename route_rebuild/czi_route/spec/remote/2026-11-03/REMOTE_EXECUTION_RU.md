> **Требование к реализации от 02.11.2026 — SEGMENTATION-IMPLEMENTATION-20261102-v1.** Прямое поручение владельца 02.11.2026: YX-маски с физической Z-сшивкой и пять оптимизаций обязательны к реализации; отдельный пилот не требуется. Разреженные ZX/ZY относятся только к ортогональному маршруту. Поправка уточняет требования к реализации; фактическая реализация и квалификация этим текстом не установлены. [Полный контракт](design/amendments/SEGMENTATION_IMPLEMENTATION_20261102_RU.md).

## Требуемые worker-оптимизации 02.11.2026

Реализовать GPU tile batches, persistent verified target-model handles, bounded views/buffers и atomic route-specific stage caches в существующем server worker/allocator. Stitch использует только YX 2D masks + adjacent-Z IoU/physical distance linking; sparse ZX/ZY относится к adaptive route. Actual timing/peak/cache telemetry входит в ordinary verification, отдельный пилот не требуется. Server/runtime qualification и source adoption по-прежнему отдельны; документация не объявляет GPU доступным.

# Удалённый Ubuntu26 GPU — инструкция разработки

Редакция `REMOTE-UBUNTU26-GPU-20261020-v1`. Принят сценарий: локальный Ubuntu/UTM UI, серверный application backend/SQLite/artifacts/workers. Полный нормативный контракт: [design12](design/12_REMOTE_GPU_EXECUTION_RU.md). Сервер не настроен; remote implementation/qualification NOT_RUN. Исторические host/UTM receipts не доказывают remote readiness.

1. Перед зависимой T прочитать design12, полную карточку T/V, текущие P, [execution targets](design/registers/execution_targets.proposed.json), открытые O01/O02/O06/O15/O16/O18 и действующие runtime/source revisions. Development source gate и bounded owner window обязательны.
2. Сохранить local CPU режим. UI остаётся в целевой Ubuntu; server profile — отдельный exact environment, без изменения установленных CPU locks и моделей. Локальный `.session` служебного controller не переносить на сервер.
3. Для будущей настройки получить server alias/SSH user/credential reference/host-key fingerprint, server UUID/workspace, фактические Ubuntu/GPU/driver/VRAM/disk данные и полномочия на этот target. В документации эти значения null/UNCONFIGURED; не создавать вымышленные credentials или hardware facts.
4. Реализовать зарегистрированный remote development adapter и проверить собственные процессы/идентичность/Stop/deadline/recovery до серверных development jobs. Текущие `host|guest` tools не поддерживают remote target. Наличие SSH не разрешает ad-hoc обход.
5. Application backend и single writer расположить на server-local persistent FS; local UI подключить через SSH forwarding к loopback API с отдельным token/project handshake. Не открывать публичный endpoint и не монтировать live SQLite по сети.
6. Реализовать typed resumable transfer и server-local import, bounded viewer cache, exact model load и существующие job/intents/outbox semantics. Unknown network outcome сначала reconcile исходного command/attempt; не replay научного job.
7. Выполнить инженерные проверки T02/T04–T07, затем actual GPU/model/science/capacity T13/T58/T59 по prerequisites. CHECK не настраивает параметры; O06/O15/T34 остаются blockers. UI forms/blocked states допустимы до фактического сервера с честной маркировкой.
8. Сверить документацию/контракты во всех development copies. Изменение AGENTS инвалидирует прежние readbacks; перед product dispatch требуются новый binding и подтверждения. Этот выпуск документации не является разрешением START продукта.

S15 показывает local/remote выбор и qualification; S02 — upload/server-local источник; S07–S10 — remote placement/connection отдельно от job state; S11–S14 — доступность server data/export. Все15 экранов/101 представление/18CU сохраняются, GUI только после T63. Нельзя обещать GPU ускорение, стабильность или поддержку ещё не проверенного сервера.
