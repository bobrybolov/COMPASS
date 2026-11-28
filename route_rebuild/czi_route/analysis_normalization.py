"""Reference-supported scales. Physical/raw values always remain alongside them."""
import math,statistics
from .analysis_contracts import *

def normalized_metric(value,*,unit,target,acquisition_family=None,instrument=None,controls=None,metric_id=None,domain_id=None):
    out=dict(physical=value,unit=unit,calibrated=None,FC=None,log2FC=None,instrument_reason='UNCALIBRATED_INSTRUMENT',control_reason='NO_SHARED_CONTROL',biological_n=1)
    if value is None:return dict(out,state='MISSING',reason='SOURCE_METRIC_UNAVAILABLE')
    require(type(value) in (int,float) and math.isfinite(value),'ANALYSIS_NORMALIZATION','Нужно конечное исходное число.')
    if instrument:
        verify_sealed(instrument,'compass.analysis-instrument-reference/1')
        supported=instrument.get('target')==target and instrument.get('acquisition_family')==acquisition_family and instrument.get('linear_response') is True and instrument.get('saturated') is False and instrument.get('unit')=='ADU' and instrument.get('source_hashes') and all(isinstance(h,str) and len(h)==64 for h in instrument['source_hashes']) and all(type(instrument.get(k)) in (int,float) and math.isfinite(instrument[k]) and instrument[k]>0 for k in ('standard_net','master_net'))
        if supported:
            k=instrument['master_net']/instrument['standard_net'];calibrated=value*k
            if math.isfinite(k) and math.isfinite(calibrated):out.update(calibrated=calibrated,k_instrument=k,instrument_reference_id=instrument['id'],instrument_reason=None)
            else:out['instrument_reason']='CALIBRATION_NUMERIC_RANGE_UNSUPPORTED'
        else:out['instrument_reason']='STANDARD_ENCODING_LINEARITY_OR_ACQUISITION_UNSUPPORTED'
    if controls:
        verify_sealed(controls,'compass.analysis-control-reference/1');rows=controls.get('independent_units',[]);ids=[r['biological_unit_id'] for r in rows]
        require(len(ids)==len(set(ids)) and all(r.get('role')=='BIOLOGICAL_CONTROL' for r in rows),'ANALYSIS_CONTROL_IDENTITY','Нужен реестр независимых контрольных animals.')
        compatible=controls.get('scale') in ('PHYSICAL','INSTRUMENT_CALIBRATED') and controls.get('target')==target and controls.get('unit')==unit and controls.get('acquisition_family')==acquisition_family and controls.get('scale_compatible') is True and (metric_id is None or controls.get('metric_id')==metric_id and controls.get('domain_id')==domain_id and bool(controls.get('source_hashes'))) and rows and all(type(r.get('value')) in (int,float) and math.isfinite(r['value']) for r in rows)
        if compatible:
            reference=statistics.median(r['value'] for r in rows);current=out['calibrated'] if controls.get('scale')=='INSTRUMENT_CALIBRATED' else value
            if reference>0 and current is not None:
                fc=current/reference
                if math.isfinite(fc):out.update(FC=fc,log2FC=math.log2(fc) if fc>0 else None,control_reference_value=reference,control_units=len(rows),control_reference_id=controls['id'],control_reason=None if fc>0 else 'SIGNED_OR_ZERO_METRIC_LOG2_UNDEFINED')
                else:out['control_reason']='FOLD_CHANGE_NUMERIC_RANGE_UNSUPPORTED'
            else:out['control_reason']='NONPOSITIVE_OR_INCOMPATIBLE_CONTROL_REFERENCE'
        else:out['control_reason']='CONTROL_ACQUISITION_SCOPE_OR_UNIT_MISMATCH'
    return dict(out,state='OBSERVED',reason=None,independence='ONE_PROJECT; NO_CELL_BASED_BIOLOGICAL_CI')
