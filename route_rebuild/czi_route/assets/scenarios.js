"use strict";
const $ = id => document.getElementById(id);
const named = new Map([["488_soma", "AF488 · TH"], ["647_soma", "AF647 · NeuN"], ["DAPI_nucleus", "DAPI"]]);
let data, exactRows = [], revision = 0, section = "Сценарии";
const text = (tag, value) => Object.assign(document.createElement(tag), {textContent: value});
const format = value => value === null || value === undefined ? "—" : Number(value).toLocaleString("ru", {maximumSignificantDigits: 7});
function option(select, value, label) {
    const node = text("option", label);
    node.value = value;
    select.append(node);
}
async function inflate(base64) {
    const bytes = Uint8Array.from(atob(base64), ch => ch.charCodeAt(0));
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Response(stream).text();
}
async function scenarioCatalogue(base64) {
    try {
        data = JSON.parse(await inflate(base64));
        start();
    } catch (error) {
        $("summary").textContent = "Каталог не удалось прочитать. " + error.message;
    }
}
function start() {
    $("summary").textContent = `${data.scenes} сцен · ${data.units} поканальных единиц · ${data.objects} исходных ID`;
    if (data.parent_html) {
        $("parent").href = data.parent_html;
        $("parent").hidden = false;
    }
    option($("recipe"), "", "Все сценарии панели");
    for (const r of data.recipes) option($("recipe"), r.scenario_id, r.label);
    option($("channel"), "", "Все каналы");
    for (const [id, name] of named) option($("channel"), id, name);
    const hash = new URLSearchParams(location.hash.slice(1));
    const sections = [...new Set(data.frames.map(p => p.section || "Сценарии"))];
    for (const name of sections) {
        const button = text("button", name);
        button.type = "button";
        button.addEventListener("click", () => setSection(name));
        $("sections").append(button);
    }
    if (data.recipes.some(r => r.scenario_id === hash.get("recipe"))) $("recipe").value = hash.get("recipe");
    for (const id of ["panel", "recipe", "channel"]) $(id).addEventListener("change", show);
    for (const [id, t] of Object.entries(data.tables)) option($("exact-table"), id, `${id} (${t.rows})`);
    $("exact-table").addEventListener("change", parts);
    $("exact-part").addEventListener("change", clearExact);
    $("exact-query").addEventListener("input", showExact);
    $("load-exact").addEventListener("click", () => loadExact());
    $("save-json").addEventListener("click", () => download(false));
    $("save-csv").addEventListener("click", () => download(true));
    $("copy").addEventListener("click", async () => {
        const id = $("recipe").value || data.numeric_id;
        try { await navigator.clipboard.writeText(id); }
        catch { $("scope").append(text("code", id)); }
    });
    for (const id of ["preview-pair", "preview-a", "preview-b"]) $(id).addEventListener("input", preview);
    if ([...$("channel").options].some(o => o.value === hash.get("channel"))) $("channel").value = hash.get("channel");
    parts();
    setSection(sections.includes(hash.get("section")) ? hash.get("section") : sections[0], hash.get("panel"));
}
function setSection(name, panel) {
    section = name;
    for (const node of $("sections").children) node.setAttribute("aria-pressed", node.textContent === section);
    $("panel").replaceChildren();
    const unique = new Map();
    for (const p of data.frames.filter(p => (p.section || "Сценарии") === section)) {
        if (!unique.has(p.panel_id)) unique.set(p.panel_id, p.title.split(" · ")[0]);
    }
    for (const [id, label] of unique) option($("panel"), id, label);
    if (unique.has(panel)) $("panel").value = panel;
    const disabled = section !== "Сценарии";
    $("recipe").disabled = disabled;
    $("channel").disabled = section === "Доступность";
    show();
}
function showCoverage(sid) {
    const area = $("coverage");
    const rows = (data.ledger || []).filter(r => !sid || !r.scenario_id || r.scenario_id === sid);
    $("coverage-card").hidden = !rows.length;
    area.replaceChildren();
    if (!rows.length) return;
    const table = document.createElement("table");
    const header = table.createTHead().insertRow();
    for (const name of ["Измерение", "Область", "Статус / значение", "Строка"]) header.append(text("th", name));
    for (const r of rows) {
        const row = table.insertRow();
        row.insertCell().textContent = r.label;
        row.insertCell().textContent = r.scope;
        row.insertCell().textContent = r.detail;
        if (r.ref) {
            const button = text("button", "Открыть");
            button.addEventListener("click", () => jump(r.ref));
            row.insertCell().append(button);
        } else row.insertCell().textContent = "—";
    }
    area.append(table);
}
function show() {
    const id = $("panel").value, sid = $("recipe").disabled ? "" : $("recipe").value,
        target = $("channel").disabled ? "" : $("channel").value;
    const r = data.recipes.find(x => x.scenario_id === sid);
    const filters = new URLSearchParams({section, panel: id, recipe: sid, channel: target});
    $("permalink").href = "#" + filters;
    $("scope").textContent = r ? `${r.label} · ${r.summary.retained ?? "недоступно"} сцен · ${r.recipe.domain} · ${r.recipe.count_rule} · ${r.summary.reason || r.scenario_id}`
        : "Показаны опубликованные серии выбранной панели.";
    const list = data.frames.filter(p => (p.section || "Сценарии") === section && p.panel_id === id &&
        (!sid || !p.query.scenario_ids.length || p.query.scenario_ids.includes(sid)) &&
        (!target || !p.points.some(pt => pt.target) || p.points.some(pt => pt.target?.split("/").includes(target))));
    const area = $("frames");
    area.replaceChildren();
    if (!list.length) area.append(text("p", "Для выбранной конфигурации панель недоступна. Смените фильтр или откройте точные строки."));
    for (const p of list) {
        const figure = document.createElement("figure");
        figure.id = p.frame_id;
        figure.append(text("figcaption", p.title), text("p", p.scope + (sid ? " · Общий график сравнения" : "")));
        if (p.pdf_page) {
            const link = text("a", `Страница ${p.pdf_page} PDF`);
            link.href = `report.pdf#page=${p.pdf_page}`;
            figure.append(link);
        }
        // SVG is written by the same frozen renderer that supplies the PDF.
        const pic = new DOMParser().parseFromString(p.svg, "image/svg+xml").documentElement;
        figure.append(pic);
        const rows = p.points.filter(pt => (!sid || (pt.scenario_ids ? pt.scenario_ids.includes(sid) :
            !pt.scenario_id || pt.scenario_id === sid)) &&
            (!target || !pt.target || pt.target.split("/").includes(target)));
        if (rows.length) {
            const details = document.createElement("details");
            details.append(text("summary", `Точки и исходные строки · ${rows.length}`));
            details.addEventListener("toggle", () => {
                if (!details.open || details.querySelector("table")) return;
                const table = document.createElement("table");
                const header = table.createTHead().insertRow();
                for (const name of ["Подпись", "Значение", "Формула и покрытие", "Строка"]) header.append(text("th", name));
                const tbody = table.createTBody();
                for (const pt of rows.slice(0, 2000)) {
                    const row = tbody.insertRow();
                    row.title = JSON.stringify(pt);
                    row.insertCell().textContent = [pt.label, pt.series].filter(Boolean).join(" · ");
                    row.insertCell().textContent = `${(pt.quantiles || [pt.value]).map(format).join(" / ")} ${p.unit}`;
                    row.insertCell().textContent = [pt.formula, pt.count_rule, pt.state, pt.reason,
                        pt.numerator == null ? "" : "числитель " + format(pt.numerator),
                        pt.denominator == null ? "" : "знаменатель " + format(pt.denominator),
                        pt.coverage ? `сцены ${pt.coverage.numeric ?? "—"}/${pt.coverage.expected ?? "—"}` : ""].filter(Boolean).join(" · ");
                    const cell = row.insertCell();
                    if (pt.ref) {
                        const button = text("button", "Открыть");
                        button.addEventListener("click", () => jump(pt.ref));
                        cell.append(button);
                    }
                }
                details.append(table);
            });
            figure.append(details);
        }
        area.append(figure);
    }
    showCoverage(sid);
    preview();
}
function clearExact() {
    revision++;
    exactRows = [];
    $("exact-results").replaceChildren();
    $("exact-state").textContent = "";
    for (const id of ["save-json", "save-csv"]) $(id).disabled = true;
}
function parts() {
    clearExact();
    $("exact-part").replaceChildren();
    for (const [i, p] of data.tables[$("exact-table").value].chunks.entries()) {
        option($("exact-part"), i, `${i + 1} · ${p.rows} строк`);
    }
}
let pending;
function scenarioChunk(base64) {
    if (pending) pending(base64);
}
let queued = Promise.resolve();
function readChunk(file) {
    function read() {
        return new Promise((resolve, reject) => {
            const script = document.createElement("script");
            script.src = file;
            pending = encoded => {
                pending = null;
                script.remove();
                inflate(encoded).then(resolve, reject);
            };
            script.onerror = () => {
                pending = null;
                script.remove();
                reject(new Error("Недоступна порция таблицы."));
            };
            document.head.append(script);
        });
    }
    const result = queued.then(read);
    queued = result.catch(() => {});
    return result;
}
async function loadExact(index) {
    const chunk = data.tables[$("exact-table").value].chunks[Number($("exact-part").value)];
    clearExact();
    if (!chunk) return;
    const mine = revision;
    $("exact-state").textContent = "Чтение порции…";
    try {
        const value = await readChunk(chunk.file);
        if (mine !== revision) return;
        exactRows = value.trim().split("\n");
        showExact(index);
    } catch (error) {
        if (mine === revision) $("exact-state").textContent = error.message;
    }
}
function selectedRows() {
    const query = $("exact-query").value.toLowerCase().trim();
    return exactRows.filter(s => !query || s.toLowerCase().includes(query));
}
function showExact(index) {
    const rows = selectedRows();
    const area = $("exact-results");
    area.replaceChildren();
    $("exact-state").textContent = `${rows.length} строк в выбранной порции. Ниже первые ${Math.min(rows.length, 15)}.`;
    for (const id of ["save-json", "save-csv"]) $(id).disabled = !rows.length;
    if (Number.isInteger(index) && exactRows[index]) area.append(text("pre", JSON.stringify(JSON.parse(exactRows[index]), null, 2)));
    for (const raw of rows.slice(0, 15)) {
        const item = JSON.parse(raw), d = document.createElement("details");
        d.append(text("summary", [item.scene_id, named.get(item.target) || item.target, item.metric_id, item.id,
            item.state, item.reason].filter(x => x != null).join(" · ") || "Открыть строку"), text("pre", JSON.stringify(item, null, 2)));
        const unit = item.source_unit_key || item.unit_key;
        if (/^[a-f0-9]{64}$/.test(unit) && (!item.object_key || /^[a-f0-9]{64}$/.test(item.object_key))) {
            const inspect = text("a", "Открыть исходные XY/XZ/YZ в COMPASS");
            inspect.href = "../inspect/" + unit + "/" + (item.object_key || "unit");
            d.append(inspect);
        }
        area.append(d);
    }
}
function jump(ref) {
    if (!ref) return;
    const [name, file, row] = ref;
    const index = data.tables[name]?.chunks.findIndex(p => p.shard === file);
    if (index == null || index < 0) return;
    $("exact-table").value = name;
    parts();
    $("exact-part").value = index;
    $("exact-query").value = "";
    $("exact-title").scrollIntoView();
    loadExact(row);
}
function download(csv) {
    const raw = selectedRows();
    if (!raw.length) return;
    let data = raw.join("\n") + "\n";
    if (csv) {
        const rows = raw.map(x => JSON.parse(x));
        const keys = [...new Set(rows.flatMap(x => Object.keys(x)))];
        const quote = x => '"' + (typeof x === "string" ? x : x == null ? "" : JSON.stringify(x)).replaceAll('"', '""') + '"';
        data = "\ufeff" + [keys, ...rows.map(r => keys.map(k => r[k]))].map(r => r.map(quote).join(",")).join("\r\n");
    }
    const url = URL.createObjectURL(new Blob([data], {type: csv ? "text/csv;charset=utf-8" : "application/x-ndjson"}));
    const link = document.createElement("a");
    link.href = url;
    link.download = $("exact-table").value.toLowerCase() + (csv ? ".csv" : ".jsonl");
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 15000);
}
let previewRevision = 0;
async function preview() {
    const mine = ++previewRevision;
    const target = $("preview-pair").selectedIndex === 0 ? "488_soma/647_soma" : "647_soma/DAPI_nucleus";
    const kA = $("preview-a").valueAsNumber, kB = $("preview-b").valueAsNumber;
    const sid = $("recipe").value || data.recipes[0].scenario_id;
    const chunk = data.tables.COUNT_SENSITIVITY.chunks.find(p => p.shard.startsWith(sid));
    if (!chunk) { $("preview").textContent = "Нет подходящей пары на общей опоре."; return; }
    try {
        const raw = await readChunk(chunk.file);
        if (mine !== previewRevision) return;
        const item = raw.trim().split("\n").map(JSON.parse).find(x => x.target === target);
        const a = item?.N_A_observed, b = item?.N_B_observed;
        if (a == null || b == null) { $("preview").textContent = "Нет подходящей пары на общей опоре."; return; }
        const m = compassScenarioMath.coefficientValue(a, b, kA, kB);
        $("preview").textContent = `Исходные N: ${format(a)} / ${format(b)}. Гипотеза: ${format(m.N_A)} / ${format(m.N_B)} · Δ ${format(m.delta)} · отношение ${format(m.ratio)}.`;
    } catch (error) { if (mine === previewRevision) $("preview").textContent = error.message; }
}
