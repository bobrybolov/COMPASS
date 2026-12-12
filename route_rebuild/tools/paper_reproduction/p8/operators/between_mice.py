"""Compare descriptive differences between the four mice, preserving zero/tie states."""
import csv
from collections import defaultdict
from itertools import combinations
from statistics import mean

from summarize_biology import ROOT, write_csv


SPEC = (
    ('morphometry','MORPHOMETRY.csv',('cohort','marker','feature'),'median'),
    ('mask_volume','MASK_VOLUMES.csv',('domain','marker'),'mask_um3'),
    ('cross_channel','CORRESPONDENCES.csv',('domain','direction','category'),'percent'),
    ('overlap','OVERLAP_VOLUMES.csv',('domain','pair'),'foreground_IoU'),
    ('mask_density','CONDITIONAL_DENSITY.csv',('domain','pair'),'density_mm3')
)


def read(file):
    with (ROOT/file).open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f))


def val(s):
    return float(s) if s!='' else None


def diff(a,b):
    return b-a if a is not None and b is not None else None


def main():
    details=[]
    summary=[]
    for family,file,keys,metric in SPEC:
        groups=defaultdict(dict)
        for row in read(file):
            groups[tuple(row[k] for k in keys)][(int(row['week']),row['branch'])]=val(row[metric])
        for group,values in groups.items():
            assert len(values)==12
            key=dict(family=family,**dict(zip(keys,group)),measurement=metric)
            for branch in ('LOCAL','COMMON'):
                part=[]
                for a,b in combinations((1,4,6,8),2):
                    g=diff(values[a,'GT'],values[b,'GT'])
                    v=diff(values[a,branch],values[b,branch])
                    e=diff(g,v)
                    correct=int(v*g>0) if g not in (None,0) and v is not None else None
                    part.append(dict(**key,branch=branch,week_a=a,week_b=b,GT_difference=g,model_difference=v,
                                    signed_error=e,absolute_error=abs(e) if e is not None else None,correct_direction=correct))
                details.extend(part)
                error=[r['absolute_error'] for r in part if r['absolute_error'] is not None]
                directions=[r['correct_direction'] for r in part if r['correct_direction'] is not None]
                summary.append(dict(**key,branch=branch,mean_absolute_difference_error=mean(error) if error else None,
                                    defined_errors=len(error),correct_directions=sum(directions),non_tie_defined_pairs=len(directions)))
    write_csv('BETWEEN_MOUSE_CONTRASTS.csv',details)
    write_csv('BETWEEN_MOUSE_SUMMARY.csv',summary)


if __name__=='__main__':
    main()
