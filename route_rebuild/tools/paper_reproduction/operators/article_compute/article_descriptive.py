"""Write the descriptive manuscript result from a completed local-final-mask cohort."""
from study_inputs import study_value
import csv
import math
from pathlib import Path
from window_publish import WEEKS
def read(p):
    with p.open(encoding='utf8') as f:return list(csv.DictReader(f))
def num(v,precision=0):
    return f'{float(v):,.{precision}f}'.replace(',',' ').replace('.',',') if v not in ('',None) else '—'

def dapi_profile_frequencies(folder):
    from window_publish import checksum
    import json
    path=folder/'components.csv'
    receipt=json.loads((folder/'receipt.json').read_bytes())
    if checksum(path)!=receipt['files'][path.name]:
        raise ValueError('DAPI frequencies do not match the published component table')
    selected=[r for r in read(path) if (r['target'],r['space'],r['zone'],r['qc'])==
              ('DAPI_nucleus','MORPHOLOGY_PLUS_RELATIVE_PERCENTILE','inner','UNION_4')]
    if not selected:
        return ['',study_value('article_descriptive.l21c19')]
    assert len({r['model'] for r in selected})==1
    out=['',study_value('article_descriptive.l23c12'),
         '', study_value('article_descriptive.l24c13'),'|---:|---:|---:|---:|---:|---:|']
    for component in sorted({r['component'] for r in selected},key=int):
        by_mouse={r['animal']:r for r in selected if r['component']==component}
        assert set(by_mouse)==set(WEEKS)
        values=[];detected=0;evaluable=0
        for animal in WEEKS:
            row=by_mouse[animal]
            if row['profile_status']!='OBSERVED':
                values.append(study_value('article_descriptive.l32c30'))
                continue
            count=int(row['assigned_count']);eligible=int(row['eligible'])
            assert eligible>0 and math.isclose(float(row['fraction_eligible']),count/eligible)
            evaluable+=1;detected+=count>0
            values.append(f'{num(count)} ({num(100*count/eligible,1)}%)')
        out.append('| '+component+' | '+' | '.join(values)+f' | {detected}/{evaluable} |')
    out+=['',study_value('article_descriptive.l39c13')]
    return out

def main(paper):
    data=paper/'07_tables/data'
    available=[(study_value('article_descriptive.l44c16'),data/'four_registered')]+[(int(p.name.rsplit('_',1)[1]),p) for p in data.glob('four_domains_LOCAL_*') if (p/'receipt.json').exists()]
    n,folder=max(available,key=lambda v:v[0])
    domain=read(folder/'animal-domains.csv')
    def get(a,t,d,z='whole'):
        return next(x for x in domain if x['animal']==a and x['channel']==t and x['domain']==d and x['zone']==z and x['qc']=='UNION_4'
              and x['donor_qc']==('UNION_4' if d=='DONOR_MASK' else 'ALL_IDS') and x['min_z']=='3')
    doc=[study_value('article_descriptive.l50c9'),'',
         (study_value('article_descriptive.l51c9part0') + f'{n}' + study_value('article_descriptive.l51c9part2')),
         '', study_value('article_descriptive.l52c13'),'',
         study_value('article_descriptive.l53c9'),
         '', study_value('article_descriptive.l54c13'),
         '|---:|---|---:|---:|---:|---:|---:|---:|']
    for a,w in WEEKS.items():
        for t in ('TH','NeuN','DAPI'):
            whole=get(a,t,'GEOMETRIC');inner=get(a,t,'GEOMETRIC','inner');edge=get(a,t,'GEOMETRIC','edge')
            assert int(whole['N'])==int(inner['N'])+int(edge['N'])
            vals=[num(x) for x in [whole['density_mm3'],inner['N'],edge['N']]]
            doc.append(('| ' + f'{w}' + study_value('article_descriptive.l61c23part2') + f'{t}' + ' | ' + f"{num(whole['N'])}" + ' | ' + f"{num(float(whole['V_um3']) / 1000000000.0, 6)}" + ' | ')+' | '.join(vals)+f" | {num(whole['N40'],1)} |")
    doc+=['',study_value('article_descriptive.l62c13'),
          '', study_value('article_descriptive.l63c14'),'',
          study_value('article_descriptive.l64c10'),
          '|---:|---|---:|---:|---:|']
    for a,w in WEEKS.items():
        for t,donor in [('TH','NeuN'),('NeuN','DAPI')]:
            v=get(a,t,'DONOR_MASK');doc.append(('| ' + f'{w}' + study_value('article_descriptive.l68c47part2') + f'{t}' + ' → ' + f'{donor}' + ' | ' + f"{num(v['N'])}" + ' | ' + f"{num(float(v['V_um3']) / 1000000000.0, 6)}" + ' | ' + f"{num(v['density_mm3'])}" + ' |'))
    doc+=['',study_value('article_descriptive.l69c13'),
          '', study_value('article_descriptive.l70c14'),'',
          study_value('article_descriptive.l71c10'),
          '', study_value('article_descriptive.l72c14'),
          '|---:|---:|---:|---:|']
    ad=data/('four_associations' if n==study_value('article_descriptive.l74c39') else 'four_associations_'+str(n));assoc=read(ad/'animals.csv')
    for a,w in WEEKS.items():
        v=next(x for x in assoc if x['animal']==a and x['measure']=='DAPI_both' and x['zone']=='inner' and x['state']=='zero_both' and x['stage']=='strict_anchors_all_partners')
        doc.append(('| ' + f'{w}' + study_value('article_descriptive.l77c19part2') + f"{num(v['n'])}" + '/' + f"{num(v['n_anchor'])}" + ' | ' + f"{num(100 * float(v['fraction']), 1)}" + '% | ' + f"{num(v['density_mm3'])}" + ' |'))
    doc+=['',study_value('article_descriptive.l78c13'),
          '', study_value('article_descriptive.l79c14')+folder.name+study_value('article_descriptive.l79c154')]
    flags=read(folder/'qc-intersections.csv')
    doc+=['',study_value('article_descriptive.l81c13'),'',
          study_value('article_descriptive.l82c10'),
          '', study_value('article_descriptive.l83c14'),'|---:|---:|---:|---:|']
    for a,w in WEEKS.items():
        cells=[]
        for t in ('TH','NeuN','DAPI'):
            selected=[v for v in flags if v['animal']==a and v['channel']==t and v['zone']=='whole']
            all_n=sum(int(v['N']) for v in selected)
            missing=sum(int(v['N']) for v in selected if 'LOW_MARGIN' in v['unknown_flags'].split('|'))
            cells.append(num(all_n-missing)+' / '+num(all_n))
        doc.append(('| ' + f'{w}' + study_value('article_descriptive.l91c19part2'))+' | '.join(cells)+' |')
    doc+=['',study_value('article_descriptive.l92c13')+folder.name+'/qc-intersections.csv)']
    margin_dir=data/f'four_margin_sensitivity_LOCAL-{n}'
    if not (margin_dir/'receipt.json').is_file():
        margin_dir=data/'four_margin_sensitivity'
    if (margin_dir/'receipt.json').exists():
        import json
        from window_publish import checksum
        margin_proof=json.loads((margin_dir/'receipt.json').read_bytes())
        for name in ('margin-coverage.csv','animal-domains.csv'):
            assert checksum(margin_dir/name)==margin_proof['files'][name]
        audit=read(margin_dir/'margin-coverage.csv')
        source=[r for r in audit if r['zone'] in ('inner','edge')]
        old=sum(int(v['N']) for v in source if v['archived']!='UNKNOWN')
        known=sum(int(v['N']) for v in source if v['direct']!='UNKNOWN')
        below=sum(int(v['N']) for v in source if v['direct']=='TRUE')
        expected=sum(int(v['N']) for v in source)
        change=[r for r in read(margin_dir/'animal-domains.csv') if r['qc']=='UNION_4' and r['delta_N']]
        def equal_density(row):
            if 'delta_density_mm3' in row:
                return row['delta_density_mm3'] in ('',None) or math.isclose(float(row['delta_density_mm3']),0,abs_tol=2e-6)
            before,after=row['archived_density_mm3'],row['direct_density_mm3']
            return (not before and not after) or bool(before and after and math.isclose(float(before),float(after),rel_tol=2e-9,abs_tol=2e-6))
        unchanged=bool(change) and all(int(r['delta_N'])==0 and equal_density(r) for r in change)
        effect=study_value('article_descriptive.l115c15') if unchanged else study_value('article_descriptive.l115c161')
        margin_size=margin_proof.get('fields',study_value('article_descriptive.l116c46'))
        doc+=['',(study_value('article_descriptive.l117c17part0') + f'{num(margin_size)}' + study_value('article_descriptive.l117c17part2') + f'{num(expected)}' + study_value('article_descriptive.l117c17part4') + f'{num(known)}' + study_value('article_descriptive.l117c17part6') + f'{num(known - old)}' + study_value('article_descriptive.l117c17part8') + f'{num(below)}' + '. ')+effect,
              '', (study_value('article_descriptive.l118c18part0') + f'{margin_dir.name}' + study_value('article_descriptive.l118c18part2') + f'{margin_dir.name}' + '/animal-domains.csv)')]
    profile_folder=data/('four_profiles_LOCAL-'+str(n))
    estimates=data/('four_profile_estimates_LOCAL-'+str(n))
    coverage=read(profile_folder/'coverage.csv')
    doc+=['',study_value('article_descriptive.l122c13'),'',
          study_value('article_descriptive.l123c10'),
          '', study_value('article_descriptive.l124c14'),
          '|---:|---|---:|---:|---:|']
    targets={'488_soma':'TH','647_soma':'NeuN','DAPI_nucleus':'DAPI'}
    for a,w in WEEKS.items():
        for t,mark in targets.items():
            row={r['space']:r for r in coverage if r['animal']==a and r['target']==t and r['zone']=='inner' and r['qc']=='UNION_4'}
            form=row['MORPHOLOGY'];joint=row['MORPHOLOGY_PLUS_RELATIVE_PERCENTILE']
            assert form['all_anchors']==joint['all_anchors']
            def display(x):
                return num(x['assigned'])+' / '+num(x['eligible']) if int(x['eligible']) else study_value('article_descriptive.l133c94')
            doc.append(('| ' + f'{w}' + study_value('article_descriptive.l134c23part2') + f'{mark}' + ' | ' + f"{num(form['all_anchors'])}" + ' | ' + f'{display(form)}' + ' | ' + f'{display(joint)}' + ' |'))
    doc+=['', study_value('article_descriptive.l135c14'),
          '', study_value('article_descriptive.l136c14')+estimates.name+study_value('article_descriptive.l136c130')+profile_folder.name+'/rank-reference.json)']
    zone_figure=f'four_profile_domains_LOCAL-{n}.svg'
    if (paper/'06_figures/export'/zone_figure).is_file():
        doc+=['',(study_value('article_descriptive.l139c17part0') + f'{zone_figure}' + ')')]
    mask_profile=data/('four_profile_mask_LOCAL-'+str(n))/'animal-components.csv'
    if mask_profile.is_file():
        doc+=['', study_value('article_descriptive.l142c18'), '',
              study_value('article_descriptive.l143c14')+mask_profile.parent.name+'/animal-components.csv)']
    historical=data/'four_historical_profiles'
    if (historical/'receipt.json').is_file():
        import json
        from window_publish import checksum
        prior=json.loads((historical/'receipt.json').read_text())
        assert checksum(historical/'transfer.csv')==prior['results']
        transfers=read(historical/'transfer.csv')
        doc+=['',study_value('article_descriptive.l151c17'),'',
              study_value('article_descriptive.l152c14'),
              '', study_value('article_descriptive.l153c18'),'|---|---|---|---:|---:|---:|']
        for marker,basis,title in [('DAPI','RELATIVE_RAW_RANKS',study_value('article_descriptive.l154c64')),('NeuN','MORPHOLOGY',study_value('article_descriptive.l154c150'))]:
            cells=[];evaluable=0
            for animal in WEEKS:
                selected=[r for r in transfers if (r['channel'],r['basis'],r['frame'],r['candidate_pair'],r['receiver'])==(marker,basis,'P10_common','1',animal)]
                assert selected
                if all(r['state']=='ORIGINAL_PROFILE_NOT_EVALUABLE_ACQUISITION_MODE' for r in selected):
                    cells.append(study_value('article_descriptive.l160c33'))
                else:
                    row=next(r for r in selected if r['donor']==animal and r['state']=='OBSERVED');evaluable+=1
                    cells.append(f"{row['profile_n']}/{row['retained']} ({num(100*float(row['fraction_retained']),1)}%)")
            doc.append('| '+title+' | '+' | '.join(cells)+f' | {evaluable}/4 |')
        doc+=['',study_value('article_descriptive.l165c17'),
              '', study_value('article_descriptive.l166c18')]
    common_tag='BASE-'+str(n)
    common_profile=data/('four_profiles_'+common_tag)
    common_estimates=data/('four_profile_estimates_'+common_tag)
    if (common_profile/'receipt.json').is_file() and (common_estimates/'receipt.json').is_file():
        common_rows=read(common_profile/'coverage.csv')
        doc+=['',study_value('article_descriptive.l172c17'),'',
              (study_value('article_descriptive.l173c14part0') + f'{n}' + study_value('article_descriptive.l173c14part2')),
              '', study_value('article_descriptive.l174c18'),'|---|---|---:|---:|---:|---:|']
        for target,label in targets.items():
            for kind,title in [('MORPHOLOGY',study_value('article_descriptive.l176c45')),('MORPHOLOGY_PLUS_RELATIVE_PERCENTILE',study_value('article_descriptive.l176c98'))]:
                counts=[]
                for animal in WEEKS:
                    row=next(v for v in common_rows if (v['target'],v['space'],v['zone'],v['qc'],v['animal'])==(target,kind,'inner','UNION_4',animal))
                    counts.append(num(row['assigned'])+' / '+num(row['eligible']) if int(row['eligible']) else study_value('article_descriptive.l180c111'))
                doc.append('| '+label+' | '+title+' | '+' | '.join(counts)+' |')
        joint=[r for r in common_rows if (r['space'],r['zone'],r['qc'])==('MORPHOLOGY_PLUS_RELATIVE_PERCENTILE','inner','UNION_4')]
        unsupported=[targets[t] for t in targets if all(r['fit_state']=='INSUFFICIENT_SUPPORT' for r in joint if r['target']==t)]
        if unsupported:
            doc+=['',study_value('article_descriptive.l185c21')+', '.join(unsupported)+study_value('article_descriptive.l185c54')]
        dapi_four=next(r for r in joint if (r['target'],r['animal'])==('DAPI_nucleus',study_value('article_descriptive.l186c86')))
        if dapi_four['fit_state']=='FITTED' and int(dapi_four['eligible'])==0:
            import gzip,json
            from collections import Counter
            from window_publish import checksum
            assignments=common_profile/'assignments.csv.gz'
            assert checksum(assignments)==json.loads((common_profile/'receipt.json').read_bytes())['artifacts'][assignments.name]
            with gzip.open(assignments,'rt') as stream:
                reasons=Counter(r['rank_status'] for r in csv.DictReader(stream) if (r['animal'],r['target'],r['space'],r['inner'],r['strict'],r['complete'])==
                                (study_value('article_descriptive.l195c33'),'DAPI_nucleus','MORPHOLOGY_PLUS_RELATIVE_PERCENTILE','True','True','True'))
            absent=reasons['RAW_MISSING_OR_DIGITAL_LIMIT'];small=reasons['MODE_REFERENCE_BELOW_50_OBJECTS_OR_3_FIELDS']
            assert absent+small==sum(reasons.values())
            doc+=['',(study_value('article_descriptive.l198c21part0') + f'{num(absent + small)}' + study_value('article_descriptive.l198c21part2') + f'{num(absent)}' + study_value('article_descriptive.l198c21part4') + f'{num(small)}' + study_value('article_descriptive.l198c21part6'))]
        doc+=['',study_value('article_descriptive.l199c17'),
              '', study_value('article_descriptive.l200c18')+common_tag+study_value('article_descriptive.l200c131')+common_estimates.name+'/components.csv)']
        common_zones=f'four_profile_domains_{common_tag}.svg'
        if (paper/'06_figures/export'/common_zones).is_file():
            doc+=['',(study_value('article_descriptive.l203c21part0') + f'{common_zones}' + ')')]
        doc+=dapi_profile_frequencies(common_estimates)
    window_folder=data/f'four_windows_{n}'
    if (window_folder/'receipt.json').is_file():
        import json
        from window_publish import checksum
        source=json.loads((window_folder/'receipt.json').read_bytes())
        if source['fields']!=n or checksum(window_folder/'animals.csv')!=source['table_sha256']:
            raise ValueError('Window summary does not match the admitted cohort')
        gains=read(window_folder/'animals.csv')
        central={(r['animal'],r['channel']):r for r in gains if r['contrast']=='delta_central'}
        doc+=['',study_value('article_descriptive.l214c17'),'',
              study_value('article_descriptive.l215c14'),
              '', study_value('article_descriptive.l216c18'),
              '', study_value('article_descriptive.l217c18'),'|---:|---:|---:|---:|']
        for animal,week in WEEKS.items():
            values=[]
            for channel in ('TH','NeuN','DAPI'):
                row=central[animal,channel]
                values.append(f"{row['better']}/{row['observed']} ({num(100*float(row['better_fraction']),1)}%)")
            doc.append(('| ' + f'{week}' + study_value('article_descriptive.l223c23part2'))+' | '.join(values)+' |')
        th=[central[a,'TH'] for a in WEEKS]
        matched=sum(int(r['matches_current_P03']) for r in th)
        mean_rows=[r for r in gains if r['channel']=='TH' and r['contrast']=='delta_mean']
        doc+=['',(study_value('article_descriptive.l227c17part0') + f"{sum((int(r['better']) for r in mean_rows))}" + study_value('article_descriptive.l227c17part2') + f"{sum((int(r['observed']) for r in mean_rows))}" + study_value('article_descriptive.l227c17part4') + f'{n - matched}' + study_value('article_descriptive.l227c17part6')),
              '', (study_value('article_descriptive.l228c18part0') + f'{window_folder.name}' + study_value('article_descriptive.l228c18part2') + f'{n}' + '.svg)')]
    extent_proof=data/'four_technical_extent_verification.json'
    if extent_proof.is_file():
        import json
        from window_publish import checksum
        extent=json.loads(extent_proof.read_bytes())
        if extent['full_acquired']==extent['fields']==study_value('article_descriptive.l234c54'):
            extent_fields=data/'four_technical_extent_fields.csv'
            assert checksum(extent_fields)==extent['files'][str(extent_fields.relative_to(paper))]
            rows=read(extent_fields)
            assert len({(r['animal'],r['case']) for r in rows})==study_value('article_descriptive.l238c65') and all(r['state']=='FULL_ACQUIRED_COMPARISON' for r in rows)
            full_depths=[int(r['full_acquired_planes']) for r in rows]
            depth=str(full_depths[0]) if len(set(full_depths))==1 else f'{min(full_depths)}–{max(full_depths)}'
            outside={target:sum(int(r['N_outside_exclusive']) for r in rows if r['target']==target) for target in targets}
            doc+=['',study_value('article_descriptive.l242c21'),'',
                  (study_value('article_descriptive.l243c18part0') + f'{depth}' + study_value('article_descriptive.l243c18part2') + f"{extent['full_pairs_delta_P10_zero']}" + study_value('article_descriptive.l243c18part4') + f"{extent['all_pairs_AP50_unchanged']}" + study_value('article_descriptive.l243c18part6')),
                  '', study_value('article_descriptive.l244c22')+', '.join(f'{num(outside[target])} {label}' for target,label in targets.items())+study_value('article_descriptive.l244c219'),
                  '', study_value('article_descriptive.l245c22')]
    prep=data/'four_preparation/comparison.json'
    if prep.is_file():
        import json
        sample=json.loads(prep.read_bytes())
        changes={targets[c['target']]:c for c in sample['channels']}
        doc+=['',study_value('article_descriptive.l251c17'),'',
              study_value('article_descriptive.l252c14')+', '.join(m+' '+num(changes[m]['mean_abs_normalized'],6) for m in ('TH','NeuN','DAPI'))+study_value('article_descriptive.l252c713')+num(100*changes['DAPI']['normalized_gt_001_fraction'],2)+study_value('article_descriptive.l252c870'),
              '', study_value('article_descriptive.l253c18')]
    training=data/'four_technical_training_summary.csv'
    archive=data/'four_technical_verification.json'
    if training.is_file() and archive.is_file():
        import json
        from window_publish import checksum
        source=json.loads(archive.read_bytes())['outputs'][str(training.relative_to(paper))]
        assert checksum(training)==source['sha256']
        rows=read(training)
        chosen={(r['animal'],r['target']):r for r in rows if r['animal'] in WEEKS and r['model_sha256'] and r['selected_epochs']}
        assert len(chosen)==study_value('article_descriptive.l263c28') and all(r['CHECK_used']=='False' for r in chosen.values())
        search=next(r for r in rows if (r['animal'],r['target'],r['state'])==(study_value('article_descriptive.l264c78'),'647_soma','NO_INNER_GAIN'))
        fixed=chosen[study_value('article_descriptive.l265c21'),'647_soma']
        doc+=['',study_value('article_descriptive.l266c17'),'',
              study_value('article_descriptive.l267c14'),
              '', study_value('article_descriptive.l268c18'),'|---:|---:|---:|---:|']
        for animal,week in WEEKS.items():
            doc.append(('| ' + f'{week}' + study_value('article_descriptive.l270c23part2'))+' | '.join(chosen[animal,t]['selected_epochs'] for t in targets)+' |')
        doc+=['',(study_value('article_descriptive.l271c17part0') + f"{search['observed_search_last_epoch']}" + study_value('article_descriptive.l271c17part2') + f"{fixed['selected_epochs']}" + study_value('article_descriptive.l271c17part4')),
              '', study_value('article_descriptive.l272c18')]
    technical=data/'four_technical_server_20261127_v2/check'
    if (technical/'report-commit.json').is_file():
        import json
        from window_publish import checksum
        commit=json.loads((technical/'report-commit.json').read_bytes())
        if commit['completed']==commit['expected']==study_value('article_descriptive.l278c52'):
            metrics=technical/'metric_summary.csv'
            assert checksum(metrics)==commit['files'][metrics.name]
            results={(r['animal'],r['target'],r['model'],r['input']):r for r in read(metrics)
                     if r['space']=='3D' and r['IoU_threshold']=='0.5'}
            def score(a,t,m,i='W'):
                return float(results[a,t,m,i]['AP_micro_full'])
            pairs=[(a,t) for a in WEEKS for t in targets]
            improved=sum(score(a,t,'LOCAL_'+a)>score(a,t,'BASE') for a,t in pairs)
            w_gain=sum(score(a,t,'LOCAL_'+a)>score(a,t,'LOCAL_'+a,'RAW') for a,t in pairs)
            doc+=['',study_value('article_descriptive.l288c21'),'',
                  (study_value('article_descriptive.l289c18part0') + f'{improved}' + study_value('article_descriptive.l289c18part2') + f'{w_gain}' + study_value('article_descriptive.l289c18part4')),
                  '', study_value('article_descriptive.l290c22'),
                  '|---:|---|---:|---:|---:|']
            for a,t in pairs:
                b=results[a,t,'BASE','W']
                l=results[a,t,'LOCAL_'+a,'W']
                doc.append(('| ' + f'{WEEKS[a]}' + study_value('article_descriptive.l295c27part2') + f'{targets[t]}' + ' | ' + f"{num(b['AP_micro_full'], 3)}" + ' | ' + f"{num(l['AP_micro_full'], 3)}" + ' | ' + f"{num(b['count_absolute_error_sum'])}" + ' → ' + f"{num(l['count_absolute_error_sum'])}" + ' |'))
            doc+=['', study_value('article_descriptive.l296c22'),
                  '', study_value('article_descriptive.l297c22'),
                  '|---:|---|---:|---:|---:|']
            contrasts=[('B3600','A'),('C','D'),('B7200','B3600')]
            for a,t in pairs:
                diffs=[score(a,t,m)-score(a,t,b) for m,b in contrasts]
                doc.append(('| ' + f'{WEEKS[a]}' + study_value('article_descriptive.l302c27part2') + f'{targets[t]}' + ' | ')+' | '.join(num(v,3) for v in diffs)+' |')
            gain=[sum(score(a,t,m)>score(a,t,b) for a,t in pairs) for m,b in contrasts]
            doc+=['', (study_value('article_descriptive.l304c22part0') + f'{gain[0]}' + study_value('article_descriptive.l304c22part2') + f'{gain[1]}' + study_value('article_descriptive.l304c22part4') + f'{gain[2]}' + study_value('article_descriptive.l304c22part6')),
                  '', study_value('article_descriptive.l305c22'),
                  '', study_value('article_descriptive.l306c22')]
    selection=data/'four_stitch_decision/receipt.json'
    paired=data/'four_stitch_paired'
    if selection.is_file() and (paired/'receipt.json').is_file():
        import json
        from window_publish import checksum
        guard=json.loads(selection.read_text());proof=json.loads((paired/'receipt.json').read_text())
        ref=paired/'animals.csv'
        assert checksum(ref)==proof['files'][str(ref.relative_to(paper))] and proof['fields']==study_value('article_descriptive.l314c95')
        comparison=read(ref)
        better=sum(float(r['delta_AP50_micro'])>0 for r in comparison)
        th4=next(r for r in comparison if r['animal']==study_value('article_descriptive.l317c55') and r['marker']=='TH')
        doc+=['',study_value('article_descriptive.l318c17'),'',
              (study_value('article_descriptive.l319c14part0') + f"{guard['candidates']}" + study_value('article_descriptive.l319c14part2') + f"{guard['admitted']}" + study_value('article_descriptive.l319c14part4')),
              '',(study_value('article_descriptive.l320c17part0') + f'{better}' + study_value('article_descriptive.l320c17part2') + f"{th4['method']}" + study_value('article_descriptive.l320c17part4') + f"{th4['default_G0_N_pred']}" + study_value('article_descriptive.l320c17part6') + f"{th4['selected_N_pred']}" + study_value('article_descriptive.l320c17part8') + f"{th4['selected_N_GT']}" + study_value('article_descriptive.l320c17part10') + f"{num(th4['default_G0_AP50_micro'], 3)}" + study_value('article_descriptive.l320c17part12') + f"{num(th4['selected_AP50_micro'], 3)}" + '.'),
              '',study_value('article_descriptive.l321c17')]
    from shape_brightness_publish import manuscript_text, include_in_gallery
    (paper/'build/four_mouse_results_ru.md').write_text(manuscript_text('\n'.join(doc)+'\n',paper),encoding='utf8')
    include_in_gallery(paper)
if __name__=='__main__':
    import sys;main(Path(sys.argv[1]))
