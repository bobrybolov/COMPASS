(() => {
    "use strict";

    const graph = document.getElementById("plot");
    const data = JSON.parse(document.getElementById("plot-input").textContent);
    const selection = new Promise(resolve => {
        new QWebChannel(qt.webChannelTransport, channel => resolve(channel.objects.selection));
    });

    function config(labels) {
        return {
            responsive: true, displaylogo: false, showTips: false, locale: labels.language,
            locales: {[labels.language]: {dictionary: labels.toolbar}},
        };
    }

    function showSelection(key) {
        if (!key) return Promise.resolve();
        const indices = graph.data.map(trace => (trace.customdata || []).indexOf(key));
        graph.dataset.selectedKey = key;
        return Plotly.restyle(graph, {selectedpoints: indices.map(index => index < 0 ? null : [index])});
    }

    const layout = {
        margin: {t: 20, b: 110},
        xaxis: {automargin: true, title: {text: data.labels.x}},
        yaxis: {automargin: true, title: {text: data.labels.y}},
        separators: data.labels.separators,
        uirevision: data.generation,
    };
    document.documentElement.lang = data.labels.language;
    let pending = Plotly.newPlot(graph, data.traces, layout, config(data.labels)).then(() => {
        graph.on("plotly_click", event => {
            const key = event.points[0]?.customdata;
            if (typeof key !== "string" || !key) return;
            pending = pending.then(() => showSelection(key));
            selection.then(bridge => bridge.choose(data.generation, key));
        });
        return showSelection(data.selected);
    });

    // Reuse the live data and layout, including changes the user made after opening.
    window.compassPlotLocale = (generation, labels) => {
        if (generation !== data.generation) return;
        pending = pending.then(async () => {
            if (document.documentElement.lang === labels.language) return;
            const traces = graph.data.map((trace, i) => ({
                ...trace, name: labels.names[i], hovertemplate: labels.hover[i],
            }));
            const axis = (which, text) => ({...which, title: {...which.title, text}});
            const translated = {
                ...graph.layout,
                xaxis: axis(graph.layout.xaxis, labels.x),
                yaxis: axis(graph.layout.yaxis, labels.y),
                separators: labels.separators,
            };
            await Plotly.react(graph, traces, translated, config(labels));
            document.documentElement.lang = labels.language;
        });
    };
})();
