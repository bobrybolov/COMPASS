"""Audit TH contrasts after changing the reference class at fixed field/depth support."""
from study_inputs import study_value
import csv
import hashlib
import json
import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

DATA = Path(__file__).resolve().parents[1] / "07_tables/data"
SOURCE = DATA / "four_th_in_neun_20261128"
OUT = DATA / "four_th_partner_common_support"
CONTRASTS = ("zero", "not_qualified")
MEMBERS = {"zero": {"zero"}, "not_qualified": {"zero", "weak", "ambiguous"}}
KEY = ("week", "animal", "czi", "field", "acquired_z")


def read(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_csv(path, rows):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def same(a, b):
    if not math.isclose(float(a), float(b), rel_tol=0, abs_tol=1e-12):
        raise ValueError(f"Expected numerical agreement: {a} vs {b}")


def archive_key(row):
    return (int(row["week"]), row["animal"], row["czi"], row["field"], int(row["acquired_z"]))


def validated_strata():
    by_stratum = defaultdict(lambda: defaultdict(list))
    object_ids = set()
    for row in read(SOURCE / "object.csv"):
        identity = row["object_key"]
        if identity in object_ids:
            raise ValueError(f"Duplicate NeuN anchor {identity}")
        object_ids.add(identity)
        if int(row["acquired_z"]) >= 3 and row["net_th"]:
            net = float(row["net_th"])
            if not math.isfinite(net):
                raise ValueError(identity)
            same(net, float(row["raw_th_mean"]) - float(row["background"]))
            by_stratum[archive_key(row)][row["state"]].append(net)
    if len(object_ids) != study_value('four_th_partner_common_support.l59c26'):
        raise ValueError("Unexpected anchor denominator")

    archived = {}
    for row in read(SOURCE / "strata.csv"):
        if row["scope"]!="ge3" or row["comparator"] not in CONTRASTS:
            continue
        key = archive_key(row), row["comparator"]
        if key in archived:
            raise ValueError(f"Non-unique joint stratum key {key}")
        archived[key] = row

    validated = {which:{} for which in CONTRASTS}
    independent = set()
    for key, classes in by_stratum.items():
        first = classes["qualified"]
        for which in CONTRASTS:
            ref = sorted(x for cls in MEMBERS[which] for x in classes[cls])
            if not first or not ref:
                continue
            independent.add((key,which))
            old = archived[key,which]
            n,m = len(first),len(ref)
            # Counts follow from the rank interval of each qualified object among
            # reference objects. This is independent of the archived pair enumeration.
            wins = sum(bisect_left(ref, x) for x in first)
            ties = sum(bisect_right(ref,x) - bisect_left(ref,x) for x in first)
            archived_counts = [int(old[x]) for x in ("n_qualified","n_reference","pairs","higher_net","ties_net")]
            if archived_counts != [n,m,n*m,wins,ties]:
                raise ValueError(f"Object ranks disagree with saved counts for {key}, {which}")
            prob = Fraction(2*wins+ties,2*n*m)
            same(prob, old["p_net"])
            validated[which][key] = dict(n_qualified=n,n_reference=m,pairs=n*m,win=wins,tie=ties,p=prob,
                                         mode=old["mode_TH"])
    if independent != set(archived):
        raise ValueError("Different matched support after independent reconstruction")
    return validated


def average(values):
    return sum(values,Fraction(0))/len(values)


def summarize(rows):
    grouped = defaultdict(lambda: defaultdict(list))
    for key, values in rows.items():
        _,_,czi,field,_ = key
        grouped[czi][field].append(values["p"])
    estimates = [average([average(depths) for depths in g.values()]) for g in grouped.values()]
    return dict(czi=len(grouped), fields=sum(len(g) for g in grouped.values()), strata=len(rows),
                n_qualified=sum(v["n_qualified"] for v in rows.values()),
                n_reference=sum(v["n_reference"] for v in rows.values()),pairs=sum(v["pairs"] for v in rows.values()),
                p=average(estimates) if estimates else None)


def analyze():
    data = validated_strata()
    strict, broad = data["zero"],data["not_qualified"]
    if not strict.keys() <= broad.keys():
        raise ValueError("A qualified-to-zero stratum is absent from the broader comparison")
    baseline = {(int(x["week"]),x["comparator"]):x for x in read(SOURCE/"animal.csv")
                if x["scope"]=="ge3" and x["comparator"] in CONTRASTS}
    strata, animals = [],[]
    for week,animal in sorted({k[:2] for k in broad}):
        old = {k:v for k,v in strict.items() if k[:2]==(week,animal)}
        whole = {k:v for k,v in broad.items() if k[:2]==(week,animal)}
        common = {k:v for k,v in whole.items() if k in old}
        extra = {k:v for k,v in whole.items() if k not in old}
        for k in sorted(whole):
            v = whole[k]
            u = old.get(k)
            if u and (u["mode"]!=v["mode"] or u["n_qualified"]!=v["n_qualified"] or u["n_reference"]>v["n_reference"]):
                raise ValueError(f"Contrasts disagree on qualified anchors, mode or nested denominators for {k}")
            strata.append(dict(zip(KEY,k), mode_TH=v["mode"], support="common" if u else "extra_only",
                               n_qualified=v["n_qualified"],n_zero=u["n_reference"] if u else 0,
                               n_weak_or_ambiguous=v["n_reference"]-(u["n_reference"] if u else 0),
                               pairs_zero=u["pairs"] if u else 0,pairs_all_unqualified=v["pairs"],
                               p_zero=float(u["p"]) if u else None,p_all_unqualified=float(v["p"])))
        subsets = {name:summarize(values) for name,values in
                   (("zero_common",old),("broad_common",common),("broad_extra_only",extra),("broad_full",whole))}
        for which,label in (("zero","zero_common"),("not_qualified","broad_full")):
            target = baseline[week,which]
            actual = subsets[label]
            for x in ("czi","fields","strata","n_qualified","n_reference","pairs"):
                if actual[x] != int(target[x]):
                    raise ValueError(f"Independent denominator differs for {week}, {which}, {x}")
            same(actual["p"],target["p_net"])
        # Extra-only strata may occur in a field or CZI already represented at another Z.
        common_fields = {(k[2],k[3]) for k in common}
        broad_fields = {(k[2],k[3]) for k in whole}
        record = dict(week=week,animal=animal)
        for label,group in subsets.items():
            for indicator,value in group.items():
                record[label+"_"+indicator] = float(value) if isinstance(value,Fraction) else value
        cls = subsets["broad_common"]["p"] - subsets["zero_common"]["p"]
        support = subsets["broad_full"]["p"] - subsets["broad_common"]["p"]
        record.update(reference_change_on_common_pp=float(100*cls), support_and_weights_change_pp=float(100*support),
                      total_change_pp=float(100*(cls+support)),new_distinct_fields=len(broad_fields-common_fields),
                      new_distinct_czi=len({k[2] for k in whole}-{k[2] for k in common}))
        animals.append(record)
    if len(animals)!=study_value('four_th_partner_common_support.l159c21'):
        raise ValueError("Expected four mice")
    return animals,strata


def main():
    animals,strata = analyze()
    OUT.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=OUT) as temp:
        stage=Path(temp)
        save_csv(stage/"animal.csv",animals)
        save_csv(stage/"strata.csv",strata)
        note=dict(schema="compass.article.th-partner-common-support/1",branch="LOCAL",animals=study_value('four_th_partner_common_support.l171c94'),
                  source_version="COMPASS 0.54.5rc3, original TH in NeuN anchors",
                  source_morphometry="Complete UNION_4 NeuN anchors in P10, paired in the same CZI, field and exact number of occupied Z (at least 3).",
                  outcome="Probability that a NeuN soma with qualified TH partner has higher mean raw TH minus local shell median than a reference soma, ties count half.",
                  support="zero_common compares with zero TH overlap. broad_common compares with all unqualified on exactly those strata. broad_extra_only uses only other field-by-Z strata. broad_full spans all available strata. Distinct fields/CZI may contribute to both subsets at different Z and their counts are not additive.",
                  weights="Equal pairs within a stratum, equal strata within a field, equal fields within CZI, equal CZI within animal, applied anew for each subset. The full estimate need not be a simple volume- or pair-weighted mixture of the two subset summaries.",
                  difference="reference_change_on_common_pp and support_and_weights_change_pp provide an ordered descriptive decomposition in percentage points. The second term includes changes to hierarchical weights, with no causal or time interpretation.",
                  independent_verification=study_value('four_th_partner_common_support.l178c43'),
                  source_dir=SOURCE.name,inputs={n:digest(SOURCE/n) for n in ("object.csv","strata.csv","animal.csv","receipt_compare.json")},
                  implementation_sha256=digest(Path(__file__)),artifacts={n:digest(stage/n) for n in ("animal.csv","strata.csv")})
        (stage/"receipt.json").write_text(json.dumps(note,ensure_ascii=False,indent=2)+"\n")
        for file in stage.iterdir():
            file.replace(OUT/file.name)


if __name__=="__main__":
    main()
