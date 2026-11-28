"""Distinguish an absent assigned label from an inestimable profile density."""
import csv
import json
from pathlib import Path

from window_publish import checksum,table


def publish(folder,out):
    source=json.loads((folder/'receipt.json').read_bytes())
    original=folder/'components.csv'
    if checksum(original)!=source['artifacts']['components.csv']:
        raise ValueError('The component source table changed')
    with original.open() as f:
        rows=list(csv.DictReader(f))
    statuses={}
    for row in rows:
        numerator=int(row['N'])
        eligible=int(row['eligible'])
        assigned=int(row['assigned'])
        if not 0<=numerator<=assigned<=eligible<=int(row['all_anchors']):raise ValueError('Invalid assignment coverage')
        state='OBSERVED' if assigned else 'NO_CONFIDENT_ASSIGNMENTS' if eligible else 'NO_ELIGIBLE_FEATURES'
        row['assigned_count']=numerator
        row['profile_status']=state
        row['N']=numerator if assigned else None
        row['density_mm3']=row['density_mm3'] if assigned else None
        row['fraction_assigned']=row['fraction_assigned'] if assigned else None
        row['fraction_eligible']=numerator/eligible if eligible else None
        statuses[state]=statuses.get(state,0)+1
    out.mkdir(exist_ok=True,parents=True)
    table(out/'components.csv',rows)
    (out/'receipt.json').write_text(json.dumps(dict(branch=source['branch'],fields=source['fields'],
        component_source_sha256=checksum(original),statuses=statuses,files={'components.csv':checksum(out/'components.csv')},
        rule='assigned_count records actual labels. Density and prevalence among assigned require at least one assignable object with confident assignment in the group. Fraction of eligible objects assigned to a component needs at least one eligible object.',
        qualification='DESCRIPTIVE_DETECTIONS_ON_RECORDED_MASKS'),indent=2)+'\n')
    return statuses
