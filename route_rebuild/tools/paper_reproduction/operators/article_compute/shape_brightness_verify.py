"Study-dependent module description is in the Dataset."
from study_inputs import study_value
from collections import Counter, defaultdict
import argparse
import gzip
import json
import math
from pathlib import Path
from urllib.parse import unquote, urlsplit
from html.parser import HTMLParser
import xml.etree.ElementTree as ET

import numpy as np
from scipy.stats import kendalltau
from shape_brightness import MARKERS, TAG, WEEKS, read_csv, sha


def require(condition, problem):
    if not condition:
        raise ValueError(problem)


def verify(paper, returned):
    data = paper/"07_tables/data"
    out = data/TAG
    proof = json.loads((out/"receipt.json").read_bytes())
    for base, inputs in ((data, proof["inputs"]), (out, proof["artifacts"])):
        for name, digest in inputs.items():
            require(sha(base/name) == digest, name)
    previous = data/study_value('shape_brightness_verify.l29c20')
    fields = json.loads((previous/"receipt.json").read_bytes())["field_files"]
    exclude = set(json.loads((previous/"field-split.json").read_bytes())["excludes_check_CZI"])
    modes = {(r["scene"],r["channel"]):r["mode"] for r in read_csv(data/"four_window_photometry/modes.csv")}
    objects = list(read_csv(out/"object-percentiles.csv.gz"))
    expected_ids = set()
    ref = defaultdict(lambda:defaultdict(list))
    for info in fields:
        a,s=info["animal"],info["scene"]
        file=returned/"biology"/a/(s+".json.gz")
        if not file.exists():
            file=returned/"extra-biology/LOCAL"/a/(s+".json.gz")
        require(sha(file)==info["sha256"],s)
        with gzip.open(file,"rt") as fp:
            field=json.load(fp)
        czi=field["source_sha256"]
        for channel, card in field["channels"].items():
            marker=MARKERS[channel]
            mode=modes[s,marker]
            for o in card["objects"]:
                q=o.get("q_net")
                flags=[v for k,v in o["rules"].items() if k!="LOW_AXIAL_SUPPORT"]
                if not (o["complete"] and o["core"] and q is not None and math.isfinite(q)
                        and o["background"].get("state")=="OBSERVED" and o["digital_endpoint_fraction"]==0 and "TRUE" not in flags):
                    continue
                nz=len(set(o["z"]))
                if nz>=3:
                    expected_ids.add((a,s,marker,o["key"]))
                for minz in (2,3):
                    if nz>=minz and czi not in exclude:
                        ref[a,marker,mode,minz][czi].append((s,q))
    require(expected_ids == {(o["animal"],o["scene"],o["marker"],o["object_key"]) for o in objects}
            and len(expected_ids)==len(objects), "Object roster changed")
    by_field=defaultdict(list)
    by_source=defaultdict(list)
    for o in objects:
        require(int(o["occupied_z"])>=3,"Shape measured below three acquired planes")
        by_field[o["animal"],o["marker"],o["scene"]].append(o)
        by_source[o["animal"],o["marker"],o["mode"],o["czi"]].append(o)
    memberships = {(r["animal"],r["marker"],r["mode"],r["target_czi"],int(r["reference_min_z"])):r
                   for r in read_csv(out/"reference-groups.csv.gz")}
    checks = 0
    for (a,m,mode,czi), targets in by_source.items():
        for minz in (2,3):
            donor = {d:xs for d,xs in ref[a,m,mode,minz].items() if d!=czi}
            rows = [pair for values in donor.values() for pair in values]
            scenes = {s for s,_ in rows}
            member = memberships[a,m,mode,czi,minz]
            require(set(filter(None,member["source_czi"].split("|"))) == set(donor)
                    and set(filter(None,member["scenes"].split("|"))) == scenes, "Reference provenance disagrees")
            values = np.array([q for _,q in rows])
            for target in targets:
                query = float(target["q_net"])
                for minimum in (20,50):
                    key = f"r{minimum}_z{minz}"
                    if len(values)>=minimum and len(scenes)>=3:
                        rank = (np.count_nonzero(values<query)+.5*np.count_nonzero(values==query))*100/len(values)
                        require(target[key+"_state"]=="OBSERVED" and math.isclose(float(target[key]),rank,abs_tol=1e-10), "Rank disagrees")
                    else:
                        require(target[key]=="" and target[key+"_state"]!="OBSERVED","Unsupported reference published")
                    checks+=1
    czi_stats=defaultdict(list)
    field_count=0
    for row in read_csv(out/"field-pairs.csv.gz"):
        a,m,s,zone,feature=(row[k] for k in ("animal","marker","scene","zone","feature"))
        group=[o for o in by_field[a,m,s] if zone=="whole" or (o["inner"]=="True")==(zone=="inner")]
        valid=[o for o in group if o[feature] and math.isfinite(float(o[feature]))]
        x=[float(o[feature]) for o in valid]
        y=[float(o["q_net"]) for o in valid]
        total=len(x)*(len(x)-1)//2
        ties=lambda seq:sum(n*(n-1)//2 for n in Counter(seq).values())
        nx=total-ties(x)
        ny=total-ties(y)
        require(len(group)==int(row["eligible_objects"]) and nx==int(row["pairs"]),"Pair denominator disagrees")
        if nx:
            # Kendall tau-b independently yields the signed number of concordant minus discordant pairs.
            diff=kendalltau(x,y).statistic*math.sqrt(nx*ny) if ny else 0.
            value=.5+diff/(2*nx)
            require(math.isclose(float(row["concordance"]),value,abs_tol=1e-10),"Field concordance disagrees")
            czi_stats[a,m,zone,feature,row["czi"]].append(value)
        else:
            require(row["concordance"]=="","Numeric concordance without a pair")
        field_count+=1
    strata=defaultdict(list)
    for (a,m,z,f,czi),values in czi_stats.items():
        strata[a,m,z,f].append(np.mean(values))
    for r in read_csv(out/"animal-concordance.csv"):
        vals=strata[tuple(r[k] for k in ("animal","marker","zone","feature"))]
        require((not vals and not r["concordance"]) or math.isclose(float(r["concordance"]),np.mean(vals),abs_tol=1e-10),
                "CZI weighting differs")
    # The lower support gate must leave ranks unchanged on shared objects.
    for o in objects:
        for z in (2,3):
            require(not o[f"r50_z{z}"] or o[f"r50_z{z}"]==o[f"r20_z{z}"],"Non-nested threshold result")
    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.refs=[]
            self.ids=set()
        def handle_starttag(self,tag,attrs):
            d=dict(attrs)
            if "id" in d:self.ids.add(d["id"])
            if tag in ("img","a"):self.refs.append(d.get("src") or d.get("href") or "")
    page=paper/"build/four_shape_brightness.html"
    parser=Links();parser.feed(page.read_text())
    for url in parser.refs:
        u=urlsplit(url)
        file=(page.parent/unquote(u.path)).resolve() if u.path else page
        require(file.is_file() and file.is_relative_to(paper),"Broken gallery link: "+url)
        if file==page and u.fragment:require(u.fragment in parser.ids,"Broken anchor: "+url)
    for kind in ("within","ranks","sensitivity"):
        file=paper/"06_figures/export"/('four_shape_brightness_' + f'{kind}' + study_value('shape_brightness_verify.l140c39part2'))
        ET.parse(file)
        require(file.with_suffix(".png").is_file(),"Missing raster export")
    for name in ("four_article_20261127.html","four_mouse_results_ru.md","manuscript_ru.md"):
        text=(paper/"build"/name).read_text()
        require(study_value('shape_brightness_verify.l145c16') in text and "../06_figures/export/four_shape_brightness_within" in text, "Missing figure in "+name)
    print(f"{len(fields)} fields, {len(objects)} identical target IDs, {checks} rank checks, "
          f"{field_count} field/domain/shape checks, {len(strata)} mouse-level estimates; all published links verified.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("returned", type=Path)
    parser.add_argument("--paper", type=Path, default=Path(__file__).resolve().parents[2])
    args=parser.parse_args()
    verify(args.paper.resolve(), args.returned)
