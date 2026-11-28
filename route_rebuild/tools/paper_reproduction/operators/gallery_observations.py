"""Build the annotated reading of the selected panels, with their source measurements."""
from study_inputs import study_value
from collections import Counter, defaultdict
from hashlib import sha256
from html import escape
from pathlib import Path
from urllib.parse import quote

from gallery_review_markers import NOTES as MARKERS
from gallery_review_shapes import NOTES as SHAPES
from gallery_review_technical import NOTES as METHODS

TOPICS = [
    ("size", study_value('gallery_observations.l13c13'), {1, 2, 7, 8, 12}),
    ("contacts", study_value('gallery_observations.l14c17'), {5, 6, 11, 13, 14, 15}),
    ("shape", study_value('gallery_observations.l15c14'), {3, 4, 9, 10, 16}),
    ("method", study_value('gallery_observations.l16c15'), {17, 18, 19}),
]

CSS = """
:root{font-family:system-ui,Arial,sans-serif;color:#21393a;background:#fbfcf9;line-height:1.5}
*{box-sizing:border-box}body{margin:0}main,header{max-width:1080px;margin:auto;padding:20px clamp(16px,4vw,52px)}
header{padding-top:32px}a{color:#145953;text-underline-offset:3px}h1,h2{color:#203e3b;font-family:Georgia,serif;font-weight:500;line-height:1.12}
h1{font-size:clamp(2.2rem,5vw,3.7rem);letter-spacing:-.03em;margin:16px 0 10px}h2{font-size:clamp(1.5rem,3vw,2.1rem);margin:0 0 14px}
header p{max-width:79ch;margin:4px 0}nav{display:flex;flex-wrap:wrap;gap:5px 18px;margin:17px 0 0}
section{margin:0 0 35px;padding-top:15px;border-top:2px solid #819f95;scroll-margin-top:12px}
article{display:grid;grid-template-columns:minmax(185px,32%) minmax(0,1fr);gap:20px;background:white;border:1px solid #d5ded9;border-radius:8px;padding:16px;margin:12px 0}
figure{margin:0}figure img{display:block;object-fit:contain;width:100%;max-height:235px}figcaption{line-height:1.35;margin:8px 0;font-size:.88em}
h3{font-size:1.09rem;line-height:1.28;margin:0 0 6px}p{margin:0 0 7px}.note+.note{border-top:1px solid #dce3df;margin-top:14px;padding-top:14px}
.tag{font-weight:660;color:#245e55;font-size:.81rem;margin-bottom:4px}.source{font-size:.82rem}.source a{overflow-wrap:anywhere;display:inline-block;margin:0 .85em 3px 0}
:target{scroll-margin-top:15px}.note:target{box-shadow:inset 3px 0 #328477;padding-left:9px}footer{margin-bottom:22px}a:focus-visible{outline:2px solid #267b71}
@media(max-width:700px){article{grid-template-columns:1fr;gap:5px}figure img{max-height:210px}figure{border-bottom:1px solid #e1e7e2;margin-bottom:7px}}
@media print{nav,footer,.source{display:none}article{break-inside:avoid}a{color:inherit}}
"""


def observations(figures, root):
    notes = sorted(MARKERS + SHAPES + METHODS, key=lambda row: min(row[0]))
    ids = Counter(n for numbers, *_ in notes for n in numbers)
    if set(ids) != set(range(1, study_value('gallery_observations.l39c32'))):
        raise ValueError(f"Unexpected browser annotation IDs: {ids}")
    assets, table_paths = {}, {}
    resolved = defaultdict(list)
    for numbers, stem, title, text, paths in notes:
        # Refer to the exact rendered plate (same filenames may occur in CHECK snapshots).
        candidates = [f for f in figures if f.name==stem or any(s.endswith(f"/{stem}.svg") or s.endswith(f"/{stem}.png") for s in f.sources)]
        if len(candidates)!=1:
            raise ValueError(f"Ambiguous plate for annotations {numbers}: {stem}")
        figure = candidates[0]
        sources=[]
        for original in paths:
            path = (root / original).resolve()
            if path not in table_paths:
                data = path.read_bytes()
                relative = Path("evidence") / sha256(data).hexdigest()[:study_value('gallery_observations.l54c72')] / path.name
                assets[relative.as_posix()] = data
                table_paths[path] = quote(relative.as_posix())
            sources.append((table_paths[path], path.name, str(original)))
        resolved[figure.name].append((numbers, title, text, sources))

    pages={f.name:f for f in figures}
    groups = defaultdict(dict)
    figure_links={}
    for key, entries in resolved.items():
        figure_links[key] = sorted({n for numbers, *_ in entries for n in numbers})
        for entry in entries:
            topic = next(slug for slug, _, ns in TOPICS if entry[0][0] in ns)
            groups[topic].setdefault(key, []).append(entry)
    if sum(map(len, figure_links.values())) != len(ids):
        raise ValueError("One selection resolved to multiple figures")

    blocks = []
    anchors = Counter()
    for slug, heading, _ in TOPICS:
        cards=[]
        for key, entries in groups[slug].items():
            f=pages[key]
            img=f"assets/{key}.{f.ext}"
            plate_link="index.html#figure-"+key[:study_value('gallery_observations.l78c49')]
            lines=[]
            for numbers, title, text, sources in entries:
                ids_text=", ".join(map(str,numbers))
                numbered_anchors = []
                for n in numbers:
                    anchors[n] += 1
                    suffix = "" if anchors[n] == 1 else f"-{anchors[n]}"
                    numbered_anchors.append(f"note-{n}{suffix}")
                aliases = "".join(f'<span id="{anchor}"></span>' for anchor in numbered_anchors[1:])
                refs="".join(f'<a href="{url}" title="{escape(original)}" target="_blank" rel="noopener">{escape(Path(original).parent.name + "/" + name) if name in {"animal.csv", "group.csv", "animals.csv", "receipt.json"} else escape(name)}</a>' for url,name,original in sources)
                lines.append(('<div class="note" id="' + f'{numbered_anchors[0]}' + '">' + f'{aliases}' + study_value('gallery_observations.l89c29part4') + f'{ids_text}' + '</p><h3>' + f'{escape(title)}' + '</h3><p>' + f'{escape(text)}' + '</p><div class="source">' + f'{refs}' + '</div></div>'))
            cards.append(f'<article><figure><a href="{img}" target="_blank" rel="noopener"><img loading="lazy" src="{img}" alt="{escape(f.title)}"></a>'
                         f'<figcaption><a href="{plate_link}">{escape(f.title)}</a></figcaption></figure><div>{"".join(lines)}</div></article>')
        blocks.append(f'<section id="{slug}"><h2>{escape(heading)}</h2>{"".join(cards)}</section>')

    nav="".join(f'<a href="#{slug}">{escape(title)}</a>' for slug,title,_ in TOPICS)
    page=((study_value('gallery_observations.l96c10part0') + f'{CSS}' + study_value('gallery_observations.l96c10part2') + f'{nav}' + '</nav></header><main>' + f"{''.join(blocks)}" + study_value('gallery_observations.l96c10part6')))
    return page, assets, figure_links
