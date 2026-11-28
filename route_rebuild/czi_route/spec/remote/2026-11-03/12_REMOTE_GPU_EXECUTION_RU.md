> **Требование к реализации от 02.11.2026 — SEGMENTATION-IMPLEMENTATION-20261102-v1.** Прямое поручение владельца 02.11.2026: YX-маски с физической Z-сшивкой и пять оптимизаций обязательны к реализации; отдельный пилот не требуется. Разреженные ZX/ZY относятся только к ортогональному маршруту. Поправка уточняет требования к реализации; фактическая реализация и квалификация этим текстом не установлены. [Полный контракт](amendments/SEGMENTATION_IMPLEMENTATION_20261102_RU.md).

## Segmentation implementation delta — 02.11.2026

В existing server worker реализуются GPU tile batches и bounded resident model cache, минимизация array copies и durable fields/masks/link graph checkpoints. Кэш handle привязан к actual checkpoint/tensors/package/code, target, GPU UUID/device/dtype/runtime и worker lifetime; busy handles не evict. Allocator учитывает полный stage peak и UI reserve; число workers не выводится из свободной VRAM. Batch/precision/route не меняются silently после OOM. Warm/cold load, network/link/dynamics/I/O/checkpoint/export telemetry собирается при штатном выполнении, отдельный пилот не требуется.

Stitch dispatch содержит только acquired YX inference/2D masks/physical link graph; adaptive dispatch сохраняет acquired YX и sparse ZX/ZY с frozen plan. Перенос input/weights выполняется один раз по existing verified transfer; готовые server artifacts переиспользуются только по exact hashes. Server setup/qualification и зарегистрированный remote runner этой поправкой не устанавливаются; local CPU reference и запрет host scientific execution сохраняются.

> Принятие источников 22.10.2026: пакет P05 3.0 внесён зарегистрированными командами; текущий source fingerprint `8fb49a3411b901d961b84dad1c3f87d847ac388296e656a9f6bdd9a58f36071c`. Читатели документов и source bindings приведены к новой редакции. Численный prep executor не реализован этим изменением; квалификация SPITFIR/масок/биологии NOT_RUN. Фактические проверки и binding/readback — в `setup/receipts/ADAPTIVE_PREPARATION_ADOPTION_20261022.json`. Прежние отметки staging относятся к подготовке пакета.

# 12. Локальный Ubuntu UI и удалённые вычисления Ubuntu 26 GPU

> Редакция 2026-10-21.adaptive-preparation.v1 · документальное обновление; принятие в runtime NOT_RUN.

Численная подготовка обновлена до **P05 3.0**, см. [правила и принятие редакции](../ADAPTIVE_PREPARATION_REVISION_RU.md) и [полный расчёт параметров](13_ADAPTIVE_PREPARATION_RU.md). Эта scoped amendment заменяет прежний семистадийный порядок P05 2.2, слабые q/delta ограничения и запрет эмпирической Z-нормализации. Прочие формулы/маршруты, raw authority, TRAIN/CHECK, O04/O06/O12/O15, T63 и18GUI-сценариев сохранены. Исторические проверки ниже не переквалифицируют новую численную схему.


Редакция `REMOTE-UBUNTU26-GPU-20261020-v1`, 20.10.2026. Основание — прямое требование владельца и выбор: **интерфейс в локальной Ubuntu/UTM, вычисления на сервере**. Требование к возможности принято; реализация `NOT_IMPLEMENTED`, сервер `NOT_CONFIGURED`, транспорт/GPU/научная квалификация `NOT_RUN`. Это расширение действующего design, не свидетельство готового серверного режима.

## 1. Область и приоритет

Документ уточняет размещение компонентов, передачу данных и remote-профиль в 00–11, R02/R40–R44/R46/R49 и существующих T/V. При конфликте прежнего ограничения «только один локальный хост» с этим owner-требованием применяется этот раздел в области remote deployment. Научные P01–P19, их bytes/редакции/hashes, scientific source fingerprint, принятые D и открытые O этим не изменяются. CPUfloat32 остаётся reference; GPUfloat32 — отдельно квалифицируемый вариант. Установка новых зависимостей и выбор параметров методов не разрешаются этим текстом.

Основной дополнительный режим `REMOTE_SERVER_GPU`: локальный Qt/napari UI в Ubuntu/UTM; авторитетный application backend, project SQLite, очередь, ресурсы, workers и immutable artifacts — на удалённом Ubuntu 26. Локальный режим `LOCAL_UBUNTU_CPU` сохраняется. macOS остаётся host разработки/управления, не новой поддерживаемой платформой приложения. Полный удалённый рабочий стол, web UI, публичный сетевой API, несколько активных project controllers, multi-GPU/DDP и federated storage не входят в эту редакцию.

## 2. Топология и единственный writer

| Компонент | Локальная Ubuntu/UTM | Удалённый Ubuntu 26 |
|---|---|---|
| Qt/napari UI, ручные действия | Единственный клиентский интерфейс | Headless; QApplication не создаётся |
| Соединение | Локальный transport adapter и SSH forwarding на loopback | API слушает server loopback; отдельный service identity |
| Project metadata/SQLite/outbox | Не реплицируются как второй live writer | Один application controller; локальная persistent FS сервера |
| Raw/GT/models/results | Ограниченный derived cache и явные пользовательские экспорты | Авторитетное immutable хранилище рядом с controller |
| ML и scientific workers | Не запускаются автоматически из-за потери сервера | Изолированные environments и допуск по конкретному qualified профилю |
| Разработка Codex | Существующий host controller `.session` остаётся на DEV/APFS | Будущий зарегистрированный remote runner; не копия `.session` |

«Локальная файловая система» в T05 означает локальную FS **авторитетного сервера**, а не обязательное соседство с UI. SQLite/WAL не размещаются на SSHFS/NFS/SMB/9p; не открываются двумя machines. Серверная staging → fsync → same-FS rename → parent fsync → DB/outbox acceptance сохраняется. Передача по сети не считается атомарным rename или DB commit. Local cache никогда не принимает scientific result и не повышает readiness.

Смена server UUID/workspace/project/controller instance не переключает открытый проект автоматически. UI требует явного выбора правильного проекта/профиля и получает новый snapshot/cursor. Старый сервер с тем же alias не считается тем же target.

## 3. Профили, связь и доступ

Connection profile хранится локально у пользователя: alias, SSH port/user, ссылка на credential, pinned host-key fingerprint, ожидаемые server/project IDs и разрешённый server workspace. Secrets/private keys/passwords не входят в Git, project artifacts, diagnostic exports или общие receipts. Адрес/пользователь/GPU/VRAM/driver сейчас неизвестны; пример профиля — `DOCUMENT_ONLY`, не действующий connection.

UI обращается к локальному loopback endpoint туннеля; серверный HTTP API остаётся на server loopback, с прежней проверкой токена и полномочий. SSH peer identity и application project/token identity проверяются раздельно. Публичный bind `0.0.0.0`, отключение host-key verification, произвольный shell/argv endpoint и передача локального абсолютного пути как server locator не допускаются. Пользовательский поток содержит «Сервер», «Проверить соединение», «Профиль вычислений»; команды/порты показываются только в дополнительных настройках/диагностике.

Compatibility handshake возвращает API/schema range, server/service-instance ID, boot ID, project/workspace ID, application build + dirty-overlay digest, protocol/source fingerprint, execution-profile revision и runtime lock identities. Несовместимая версия, чужой workspace или неподтверждённая identity блокируют mutations. SSH login сам по себе не подтверждает совпадение исходников, GPU или научную готовность.

Для разработки существующий `desktop_client.py` поддерживает `host|guest`; remote dispatch пока **не реализован**. До отдельной реализации/проверки зарегистрированного remote adapter серверные команды через ad-hoc SSH не используются как обход. Bounded owner window, source revision gate, writer, scope, STOP/PAUSE/deadline сохраняются на всём remote эпизоде.

## 4. Ubuntu/GPU и замороженная среда

Базовая серверная цель — Ubuntu Server 26.04 LTS amd64/x86_64; point release/kernel/driver/GPU UUID и файловая система фиксируются фактически. Ubuntu 26.10/arm64/ROCm/другая GPU архитектура требуют отдельного профиля и qualification; они не наследуют PASS. Существующая UTM с Virtio GPU не объявляется CUDA-устройством и не требует GPU passthrough для этого режима.

Новый GPU environment отделён от установленных CPU environments. Прежние CPU locks, Cellpose/CPSAM v2 и microSAM scientific pins не перезаписываются. Наличие `gpu_candidate` в architecture pins — предложение, не installable lock. Точные Python/wheel/driver/CUDA-runtime/cuDNN/torch/torchvision/Cellpose и checkpoint hashes фиксируются новым полным hashed lock и receipt. Нельзя брать `latest`, подменять веса или считать современную CUDA-матрицу разрешением обновить проектные pins.

Первый GPU-профиль предполагает float32, `use_bfloat16=false`, AMP/BF16/FP16/TF32/compile/kernel backend задаются явно и не включаются библиотечным default. Фактическая политика точности/детерминизма и допустимые отклонения проходят отдельное принятие/qualification; перенос исполнения не разрешает менять scientific protocol. CPU↔GPU результаты не считаются побитово равными по одинаковому seed. GPU OOM не разрешает автоматически менять route, batch научной дозы, grid, halo, tile/profile, нормализацию или threshold.

Preflight T02 отдельно проверяет ОС/FS/identity, доступ к GPU, UUID/MIG identity при наличии, compute capability, полный driver/runtime inventory, CUDA visibility mapping, total/free VRAM, bounded allocation/kernel/synchronize и exact environment bytes. `nvidia-smi` или `torch.cuda.is_available()` по отдельности недостаточны. Preflight — engineering evidence; реальные загрузка весов/тензоров T13, обучение/inference и T58/T59 остаются отдельными gates. Нет GPU → `BLOCKED_GPU_UNAVAILABLE`, а не скрытый CPU fallback.

## 5. Размещение операций

Статус `QUALIFIED_FOR_DECLARED_SCOPE` в handshake допустим только вместе с qualification records: точная область, evidence IDs, profile/build/overlay/source/runtime hashes и применимые model-load receipts. GPU UUID обязателен для qualified GPU. Runtime проверяет соответствие этих записей именно текущему snapshot; простой текстовый статус не выдаёт разрешение на произвольный расчёт.

| Операция | Размещение и инвариант |
|---|---|
| Просмотр, navigation, ручные правки | Локальный UI; bounded slices/chunks через API, физические координаты и revisions сохранены |
| Import/native reader/ranking/window/preparation | На сервере в разрешённых CPU environments; исходный CPU C++/SImgLib и MCLAHE roles не переписываются в CUDA |
| microSAM prompts | Отдельный headless серверный environment, только если qualified; локальный UI передаёт versioned prompt/plane/transform/session refs, отвергает stale response |
| Cellpose fine-tune и inference | Серверный qualified GPU profile; target-specific actual fine-tuned weights и runtime load receipt обязательны |
| Измерения/QC/отчёты/research | Сервер; native raw и physical support остаются источником измерений; GPU применяется только к квалифицированной операции |

Все три маршрута — adaptive orthogonal/common dynamics, anisotropic slice linking и dense reference — сохраняют собственные frozen route/profile/plan и qualification. Remote placement не включает 3D stitching масок в preparation, не меняет slice footprints и не исправляет split/merge кандидатов. Для paired A/B/C одинаковый план и execution profile либо заранее определённое отдельное hardware comparison. CHECK не используется для выбора GPU-параметров, AMP, batch, планов, thresholds или прекращения обучения. Biological n и GT budget неизменны.

## 6. Данные, перенос и кэш

`TransferCreateCommand` передаёт сам типизированный manifest и его canonical SHA, включая `FileEntry`/`PartEntry` с размерами и hashes. Одна transfer session передаёт **один файл**; `whole_sha256` означает SHA256 всех bytes этого файла, не content-tree hash из T05. Многофайловый model bundle имеет внешний manifest и отдельные file transfers; скрытое склеивание файлов не допускается. Сервер сверяет manifest SHA, суммы размеров, непрерывность/уникальность индексов частей, каждый part SHA и полный file SHA до завершения. Проверки равенств и permissions обязательны в runtime, а не подразумеваются JSON Schema.

Local chooser создаёт upload/import intent, а не server path. Transfer manifest содержит project/owner/session, source locator scope, immutable file IDs, relative names, sizes, whole-file SHA256, chunk inventory/hashes и expiry. Пути ограничены выбранным workspace, без traversal/symlink escape. Завершённый upload проверяется полным readback/hash на сервере, затем регистрируется как immutable input. Partial/corrupt/missing/cancelled transfer не является зарегистрированным raw/GT/model и не даёт готового импорта.

Поддерживаются заранее зарегистрированные server-local inputs с явно разрешёнными locators. Одинаковый content hash позволяет повторно использовать verified server copy; не создаёт новое biological n/GT/model generation. Передаются только разрешённые для операции immutable inputs. TRAIN/CHECK и raw/preparation mask firewall действуют на обеих сторонах. Server-side model cache не скачивает другую модель по имени и не заменяет отсутствующий custom checkpoint базовой моделью.

Chunk upload/download resumable по исходному transfer ID, content identity и подтверждённому offset/part ledger. После потери ответа клиент сначала запрашивает состояние этого ID; не повторяет создание научного job. Нельзя считать частичный TIFF или model bundle полным по размеру/наличию файла. Disk-full/quota/permission/integrity ошибки обеих machines имеют причины и сохранённые counters. Raw/GT/weights не перезаписываются при повторе.

Viewer остаётся на bounded artifact descriptor/slice/chunk API; локальный cache имеет явный byte budget, LRU и identity из artifact/generation/hash/grid/transform. Кэш не означает скачивание полного стека или доступность offline scientific editing. Offline UI показывает последнюю snapshot с давностью, не отправляет mutating команды и не объявляет server job stopped. Reconnect сначала сверяет target/project/build, получает snapshot + event cursor и reconcile pending command IDs.

Отчёт/модель/артефакт экспортируются по отдельному явному download. Локальный файл становится экспортом после full hash/readback и atomic local publication. Это копия server COMMITTED artifact, не второй project writer. Filesystem locators обеих machines и network transfer hashes не подменяют grid/axes/dtype/physical units/support.

## 7. Jobs, identity и потеря связи

Авторитетные job/spec/attempt/intent/lease/fence/outbox остаются в серверной application DB. Создание/intent/retry используют существующий command_id + exact payload/revision semantics. Freeze spec включает execution target/profile digest, source/contracts/build manifest, runtime lock, actual model identities и data manifests. Server worker identity расширяется server/service-instance + boot + PID birth/UID/owned process group; локальный PID клиента не доказывает server process.

Connection state UI не является observed job state. CONNECTING/STAGING/REMOTE_RUNNING/DOWNLOADING/RECONCILING — дополнительные представления; wire enum существующего Job не меняется без versioned DTO. Потеря SSH/API/событий даёт `REMOTE_OUTCOME_UNKNOWN` и read-only stale snapshot. Timeout/lease expiry/локальное закрытие окна не доказывают exit и не разрешают второй worker. Сначала query исходных command/job/attempt IDs, проверка серверного journal/process/checkpoint и fences; ровно один authoritative commit, без обещания physical exactly-once.

PAUSE — durable desired intent; UI показывает ожидание safe boundary до подтверждения checkpoint/остановки. CANCEL/STOP действует только на принадлежащие project/session процессы. Нельзя убивать чужой GPU workload. Resume требует квалифицированного полного checkpoint, обоих fold/controller/optimizer/RNG/CUDA-RNG/sampler/LR/event states и тех же source/profile/model/data identities. Перезапуск на другом device/profile/host не разрешается совпадением пути; явно квалифицируется и создаёт новую lineage, при неизвестном resume остаётся `restart_required`.

У app job есть явный server-side budget/lease и проверенные stop semantics; disconnect клиента не создаёт бесконечный запуск. В штатной app-сессии server job может продолжаться в пределах своего принятого бюджета, а UI показывает отсутствие связи. Для development-owned jobs абсолютный owner deadline обязателен и на сервере; clock uncertainty закрывает допуск, lease TTL привязана к серверной monotonic/boot identity. Продление/перезапуск по reconnect запрещены. Служебный controller не объявляет STOPPED, пока свои remote процессы неизвестны; STOPPING/BLOCKED и причина сохраняются. Тесты прежнего host/UTM Stop не являются remote Stop evidence.

## 8. Ресурсы и несколько проектов

T07 учитывает раздельно local UI CPU/RAM/cache/IO и server CPU/RAM/VRAM/GPU UUID/disk/IO. Серверный scheduler — единственный allocator своих workers; видит held reservations, actual device mapping и внешний VRAM pressure. Свободная VRAM не является гарантией размещения следующего model peak. Неизвестный peak/нет qualified capacity → WAIT/BLOCKED с reason, не численный default.

Interactive prompt reserve на сервере и локальный viewer reserve различны; remote batch не расходует интерактивный резерв. Несколько открытых проектов используют общий согласованный server allocator и изолированные project namespaces. Один server process не получает два leases по локальному и remote имени. OOM/потеря GPU/смена driver сохраняют исходный failure; повтор возможен только по принятой retry policy, без CHECK tuning и silent profile swap. Performance pilot отдельно измеряет upload/cache/network/queue/GPU/CPU/checkpoint/export wall time и peak memory. Ранее предложенные24GiB VRAM/64GiB RAM/2TB не считаются фактическим сервером или минимумом без измерений.

## 9. UI и совместимость API

S15: выбор local/remote режима, server identity, соединение, fingerprint/versions, profile/preflight/qualification/resources, явная причина недоступности и reconnect. S02: источник «локальный upload»/«зарегистрированный на сервере», transfer progress/integrity/quota. S07/S08/S09: место выполнения, remote prompt/session или training/model identity, stale/blocked states. S10: authoritative remote job/attempt/desired/observed state, соединение отдельно, server checkpoint и pending command IDs. S11–S14: server provenance и bounded data/export availability.

Пользователь не должен вручную переносить SQL или исполнять SSH-команды для штатного расчёта. Потеря связи не разрешает кнопки повторного scientific запуска. Переключение target не изменяет immutable plan на месте. Все15 экранов/101 представление и18 заключительных CU сохраняются. T63 дополнен remote controls/blocked/fixture states и contract linkage; technical draft не требует притворного server/GPU PASS. Release с заявлением remote scientific support требует actual server-specific evidence.

Новые DTO описаны в [remote schema](contracts/remote-execution.schema.json); шесть proposed операций transfer/target добавлены к общему OpenAPI/operations, всего100. Они не существуют в действующем Foundation API1.13.x до реализации T04/T05/T06/T07. Строгие существующие DTO и enum не получают неизвестные поля без negotiated schema revision. У старого клиента remote capability `UNSUPPORTED`, без default routing на local CPU. `contracts/foundation.openapi.json` и application source этим выпуском не изменяются.

## 10. План реализации в существующих T

| T/V | Дополнение, без повышения прежней приёмки |
|---|---|
| T02/V02 | Серверный exact runtime/driver/preflight и separate CPU/GPU locks |
| T04/V04 | Target/handshake/transfer DTO, negotiated compatibility и typed remote errors |
| T05/V05 | Server-local single writer, staged verified transfer, authoritative commit; cache/export отдельно |
| T06/V06 | Server identity/leases/intents/fences, reconnect/query original command, two-host recovery |
| T07/V07 | Separate client/server budgets, GPU UUID/VRAM/admission и interactive reserve |
| T08/T09, V08/V09 | Local UI remote mode и local-upload/server-local locator, no local-path confusion |
| T12/T13/T22/T23 | Изолированные server CP/microSAM environments, actual load/checkpoint/prompt identity |
| T31/T34/T35 | Полный training/inference checkpoint, route/profile pins и server resource/stop gates |
| T44/T48/T55/T57 | Просмотр/экспорт/очередь/платформа через bounded remote API и честные unknown states |
| T58/V58 | Реальные numerical/model/scientific qualification конкретного GPU профиля; O06/O15 сохраняются |
| T59/V59 | Измеренные end-to-end server throughput/capacity/transfer/VRAM; CHECK не выбирает параметры |
| T60–T63 | Два узла установки/миграции/recovery, local full UI и remote capability limitations |
| T64–T67 / CU01–CU18 | После T63 — настоящий локальный Ubuntu UI; remote runtime evidence отдельно; fault cases дополняют прежние сценарии |
| T68–T70 | Честные release grades, client+server manifests/locks/runbooks, scope-specific support |

Новый параллельный backlog/T71 не создаётся. Дополнения входят в карточки и verification variants. Адрес/SSH access/GPU/driver/disk/server owner, approved exact GPU lock, clock/stop controls и исходные scientific prerequisites ещё нужны; соответствующие O01/O02/O16/O18 не закрыты. До квалификации можно реализовывать transport/contracts/UI states, но не объявлять remote science ready.

## 11. Квалификационные варианты и evidence

Новые remote variants существующих V проверяют: правильный/чужой server identity и token; несовместимые source/build/schema/lock; host-key change; server restart и UI/UTM suspend; drop/duplicate/out-of-order events; lost POST reply и query исходного command; heartbeat/lease partition; PAUSE/CANCEL/deadline без связи; unknown old process; partial/corrupt/reordered transfer; disk/quota на обеих сторонах; GPU loss/OOM/foreign pressure; stale prompt/GT revision; model checksum mismatch; cache invalidation и export full hash; CPU↔GPU resume rejection. Проверки сначала SYNTHETIC/DOCUMENT_ONLY, затем actual hardware/model/science по gate. Test plan — не PASS.

Evidence всегда указывает два host identities и boot IDs, UTC/monotonic scopes, project/build/source/contracts/profile/lock hashes, GPU UUID/driver/runtime/dtype, operation/command/job/attempt/fence IDs, immutable input/output lineage, исходный failure/unknown и предел утверждения. Engineering connection/transfer/tensor probe, implementation acceptance, scientific equivalence, actual dataset execution, resource capacity и GUI evidence — отдельные оси. GT/reference/route/physical units и CHECK-use history сохраняются.

## 12. Официальные основания и пределы

Проверено20.10.2026: [NVIDIA CUDA Linux guide](https://docs.nvidia.com/cuda/cuda-installation-guide-linux/index.html) перечисляет Ubuntu26.04 для текущей13.4; это не qualification проектного cu132-кандидата. [CUDA compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/minor-version-compatibility.html) различает driver/runtime и ограничения minor compatibility. [Ubuntu NVIDIA drivers](https://ubuntu.com/server/docs/how-to/graphics/install-nvidia-drivers/) и [OpenSSH](https://ubuntu.com/server/docs/how-to/security/openssh-server/) задают платформенные способы настройки, не научные defaults. [PyTorch CUDA availability](https://docs.pytorch.org/docs/2.14/generated/torch.cuda.is_available.html) — лишь availability; [reproducibility](https://docs.pytorch.org/docs/2.14/notes/randomness.html) не обещает одинаковые результаты CPU/GPU. [Cellpose installation](https://cellpose.readthedocs.io/en/latest/installation.html) описывает GPU установку; exact scientific pins по-прежнему из реестра COMPASS. Архитектура этого раздела — проектное решение из owner-сценария и single-writer constraints, а не цитата из внешних docs.
