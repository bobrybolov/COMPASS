"""Plane-streaming native CZI measurement; exact source Z and XY footprints.

Integer digital distributions use a fixed 65536-bin exact weighted empirical
CDF. The original signal is never resampled or replaced by W/display images.
"""
from __future__ import annotations
from collections import OrderedDict
import numpy as np
from scipy import sparse
from .analysis_contracts import *
from .measurement_raw import overlap_matrix,weighted_statistics

class NativeReader:
    def __init__(self,binding,*,max_plane_bytes=128*1024**2):
        require(binding and binding['role']=='NATIVE_RAW' and binding['transform']=='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS','NATIVE_RAW_AUTHORITY_REQUIRED','Нужен независимый native raw.')
        self.binding=binding;self.source_z=binding['source_z'];self.cache=OrderedDict();self.reader=None;self.array=None
        if binding['kind']=='ORIGINAL_CZI':
            from aicspylibczi import CziFile
            from .czi import assert_source
            check_binding(binding['file']);self.reader=CziFile(str(assert_source(binding['file_record'])));self.shape=tuple(binding['scene']['shape_yx'])
        elif binding['kind']=='LEGACY_ANALYTIC_NPZ':
            require(binding['environment_kind']=='SYNTHETIC','NATIVE_RAW_AUTHORITY_REQUIRED','NPZ raw разрешён только для аналитического legacy fixture.')
            with np.load(check_binding(binding['file']),allow_pickle=False) as f:
                require(np.all(f['native_support']==1),'LEGACY_NATIVE_SUPPORT_INCOMPLETE','Неполный native support прежней версии.');self.array=f['native_raw']
            self.shape=self.array.shape[1:]
        elif binding['kind']=='SYNTHETIC_NPY':
            require(binding.get('environment_kind')=='SYNTHETIC','NATIVE_RAW_AUTHORITY_REQUIRED','NPY не является исходным CZI.')
            self.array=np.load(check_binding(binding['file']),allow_pickle=False,mmap_mode='r');require(self.array.ndim==3 and len(self.array)==len(self.source_z),'ANALYSIS_NATIVE_SHAPE','Неверная форма native.');self.shape=self.array.shape[1:]
        else:raise RouteError('NATIVE_RAW_AUTHORITY_REQUIRED','Неизвестный источник native.')
        require(np.prod(self.shape)*8<=max_plane_bytes,'ANALYSIS_NATIVE_RAM','Одна raw-плоскость превышает RAM бюджет.')
        self.pitch=np.array(binding['spacing_zyx_um'],float);self.origin=np.array(binding['origin_xyz_um'],float);self.voxel_volume=float(np.prod(self.pitch));self.unit=binding.get('unit','ADU')
        require(self.pitch.shape==(3,) and np.isfinite(self.pitch).all() and (self.pitch>0).all(),'ANALYSIS_NATIVE_GEOMETRY','Нет физического шага native.')
    def plane(self,z):
        require(z in self.source_z,'NATIVE_SOURCE_Z_MISMATCH','Нет приобретённой плоскости native.')
        if z in self.cache:self.cache.move_to_end(z);return self.cache[z]
        if self.array is not None:data=np.asarray(self.array[self.source_z.index(z)])
        else:
            b=self.binding;constraints=dict(b['scene']['selectors'],C=b['scene']['channel_map'][b['target']],Z=z);data,axes=self.reader.read_image(**constraints);names=[a for a,_ in axes]
            for index in range(len(names)-1,-1,-1):
                if names[index] not in ('Y','X'):
                    require(data.shape[index]==1,'UNSELECTED_BINARY_AXIS','Не выбрана CZI координата.');data=np.take(data,0,axis=index);names.pop(index)
            require(names==['Y','X'],'ANALYSIS_NATIVE_AXES','Неизвестны оси raw.')
        require(data.shape==self.shape and data.dtype==np.uint16,'ANALYSIS_NATIVE_DTYPE','Поддерживается исходный uint16 YX; raw не преобразуется.')
        self.cache[z]=data
        while len(self.cache)>2 and sum(v.nbytes for v in self.cache.values())>64*1024**2:self.cache.popitem(last=False)
        return data
    def close(self):self.cache.clear();self.reader=None;self.array=None
    def __enter__(self):return self
    def __exit__(self,*_):self.close()

class Stats:
    def __init__(self,*,dense=False):self.hist=np.zeros(65536,np.float64) if dense else {};self.sumw2=0.;self.pixels=0;self.Z=set()
    def add(self,raw,weights,z):
        use=weights>0;w=np.asarray(weights[use],float);v=raw[use]
        require(v.dtype==np.uint16 and np.isfinite(w).all() and (w>=0).all() and (w<=1+1e-9).all(),'ANALYSIS_RAW_WEIGHTS','Некорректные веса native.')
        if not len(w):return
        if isinstance(self.hist,dict):
            values,inverse=np.unique(v,return_inverse=True);mass=np.bincount(inverse,weights=w,minlength=len(values))
            for value,total in zip(values,mass):self.hist[int(value)]=self.hist.get(int(value),0.)+float(total)
        else:self.hist+=np.bincount(v,weights=w,minlength=65536)
        self.sumw2+=float(np.dot(w,w));self.pixels+=len(w);self.Z.add(z)
    def values(self):
        if isinstance(self.hist,dict):v=np.array(sorted(self.hist),np.uint16);w=np.array([self.hist[int(x)] for x in v],float)
        else:use=self.hist>0;v=np.flatnonzero(use).astype(np.uint16);w=self.hist[use]
        return v,w
    def result(self,vv,unit):
        v,w=self.values();result=weighted_statistics(v,w,vv,unit,65535);result['native_pixels']=self.pixels;result['Neff']=float(w.sum()**2/self.sumw2) if self.sumw2 else 0.;result['acquired_Z_count']=len(self.Z);result['streaming']='EXACT_UINT16_WEIGHTED_HISTOGRAM';return result
    def mad(self,median):
        v,w=self.values();values=np.abs(v.astype(float)-median);order=np.argsort(values,kind='stable');c=np.cumsum(w[order]);return float(values[order[np.searchsorted(c,.5*c[-1],side='left')]]) if len(c) else None

class Transfer:
    def __init__(self,grid,shape,reader):
        self.grid=grid;self.shape=shape;self.reader=reader;p=np.array(grid['spacing_zyx_um']);o=np.array(grid['origin_xyz_um']);n=reader.pitch
        require(np.isclose(n[0],p[0],rtol=1e-12,atol=1e-12) and np.isclose(reader.origin[2],o[2],rtol=1e-12,atol=1e-12),'NATIVE_SOURCE_Z_MISMATCH','Нельзя интерполировать acquired Z.')
        self.Y=sparse.csr_matrix(overlap_matrix(reader.shape[0],n[1],reader.origin[1],shape[1],p[1],o[1]));self.X=sparse.csr_matrix(overlap_matrix(reader.shape[1],n[2],reader.origin[0],shape[2],p[2],o[0]));self.label_vv=float(np.prod(p))
    def weights(self,mask):
        result=self.X.dot(self.Y.dot(np.asarray(mask,float)).T).T
        require(np.isfinite(result).all() and result.min(initial=0)>=-1e-12 and result.max(initial=0)<=1+1e-9,'RAW_FOOTPRINT_OVERLAP','Веса footprint вне [0,1].');return np.clip(result,0,1)

    def object_window(self,row):
        lo,hi=np.asarray(row['context']['bbox_xyz_edges_um']);pitch=np.array(self.grid['spacing_zyx_um'])[::-1];origin=np.array(self.grid['origin_xyz_um']);lower=np.rint((lo-origin)/pitch).astype(int);upper=np.rint((hi-origin)/pitch).astype(int)
        ys=slice(int(lower[1]),int(upper[1]));xs=slice(int(lower[0]),int(upper[0]));ny=self.Y[:,ys].nonzero()[0];nx=self.X[:,xs].nonzero()[0]
        ry=slice(int(ny.min()),int(ny.max())+1) if len(ny) else slice(0,0);rx=slice(int(nx.min()),int(nx.max())+1) if len(nx) else slice(0,0)
        return ys,xs,ry,rx
    def cropped(self,mask,window):
        ys,xs,ry,rx=window;result=self.X[rx,xs].dot(self.Y[ry,ys].dot(np.asarray(mask,float)).T).T;return np.clip(result,0,1)
    def region(self,mask,ry,rx):return np.clip(self.X[rx,:].dot(self.Y[ry,:].dot(np.asarray(mask,float)).T).T,0,1)

def measure_stream(labels,support,grid,rows,native,*,all_masks=None,boundary=lambda:None,domain_weight=None):
    from .measurement_background import measure_background
    if not native or native.get('kind')=='REGISTERED_NATIVE_GEOMETRY':
        reason=(native or {}).get('raw_reason') or 'NATIVE_RAW_NOT_AVAILABLE'
        for row in rows:row['fluorescence']=dict(state='MISSING',reason=reason,core=None,context=None,background=None,net=None)
        return dict(state='MISSING',reason=reason,whole_core=None,object_core=None,complement_core=None)
    with NativeReader(native) as reader:
        transfer=Transfer(grid,labels.shape,reader);stats={r['id']:{k:Stats() for k in ('context','core')} for r in rows};totals={k:Stats(dense=True) for k in ('whole_core','object_core','complement_core')};expected={r['id']:{k:0. for k in ('context','core')} for r in rows};total_expected=0.;core=set(grid['core_source_z']);missing=set();windows={r['id']:transfer.object_window(r) for r in rows}
        for i,z in enumerate(grid['context_source_z']):
            boundary()
            if z not in reader.source_z:missing.add(z);continue
            raw=reader.plane(z)
            for value in np.unique(labels[i]):
                if not value or int(value) not in stats:continue
                n=int(value);window=windows[n];ys,xs,ry,rx=window;mask=(labels[i,ys,xs]==value)&support[i,ys,xs].astype(bool);w=transfer.cropped(mask,window);stats[n]['context'].add(raw[ry,rx],w,z);expected[n]['context']+=float(mask.sum()*transfer.label_vv)
                if z in core:stats[n]['core'].add(raw[ry,rx],w,z);expected[n]['core']+=float(mask.sum()*transfer.label_vv)
            if z in core:
                dom=support[i].astype(float) if domain_weight is None else support[i]*domain_weight[i];w=transfer.weights(dom);wm=transfer.weights(dom*(labels[i]>0));wc=w-wm
                require(wc.min(initial=0)>-1e-9,'RAW_PARTITION_MISMATCH','Не согласованы маски и дополнение.')
                totals['whole_core'].add(raw,w,z);totals['object_core'].add(raw,wm,z);totals['complement_core'].add(raw,np.clip(wc,0,1),z);total_expected+=float(dom.sum()*transfer.label_vv)
        def result(stat,volume):
            v=stat.result(reader.voxel_volume,reader.unit)
            if not np.isclose(v['V_um3'],volume,rtol=1e-9,atol=1e-8):return None,'NATIVE_RAW_SUPPORT_INCOMPLETE'
            return v,None
        for row in rows:
            values={};reasons={}
            for k in ('context','core'):values[k],reasons[k]=result(stats[row['id']][k],expected[row['id']][k])
            if missing:
                for k in ('context','core'):
                    if any(z in missing for z in (row['context']['occupied_source_z'] if k=='context' else row['core']['occupied_source_z'])):values[k]=None;reasons[k]='NATIVE_RAW_SUPPORT_INCOMPLETE'
            try:bg=measure_background(labels,support,grid,row,reader,transfer,all_masks,boundary=boundary)
            except RouteError as error:bg=dict(state='UNSUPPORTED',reason=error.code,median=None,MAD=None,coverage=None)
            net={}
            for k in ('context','core'):
                v=values[k]
                net[k]=dict(mean_net=v['mean']-bg['median'],J_net=v['J_raw']-bg['median']*v['V_um3'],q_net=v['q_raw_J_over_V']-bg['median'],V_um3=v['V_um3'],unit=reader.unit) if v and v['V_um3'] and bg['state']=='OBSERVED' else None
            row['fluorescence']=dict(state='OBSERVED' if values['core'] is not None else 'MISSING',reason=reasons['core'],**values,background=bg,net=net,net_reason=None if any(net.values()) else 'BACKGROUND_UNSUPPORTED',context_scope='COMPLETE_OBSERVED_MASK' if row['observed_complete'] else 'OBSERVED_FRAGMENT_ONLY',source_identity=native['file']['sha256'],unit=reader.unit)
        result_totals={k:s.result(reader.voxel_volume,reader.unit) for k,s in totals.items()}
        full=result_totals['whole_core'];good=not missing and np.isclose(full['V_um3'],total_expected,rtol=1e-9,atol=1e-8)
        require(np.isclose(result_totals['object_core']['J_raw']+result_totals['complement_core']['J_raw'],full['J_raw'],rtol=1e-10,atol=1e-7),'RAW_PARTITION_MISMATCH','J mask+complement не равен whole.')
        check_binding(native['file'])
        check_binding(native['file']);return dict(state='OBSERVED' if good else 'MISSING',reason=None if good else 'NATIVE_RAW_SUPPORT_INCOMPLETE',**result_totals,integral_partition_reconciled=True,source_Z_interpolated=False,raw_interpolated=False,source_identity=native['file']['sha256'],unit=reader.unit,acquisition=native.get('acquisition'),acquisition_comparability='NOT_QUALIFIED')

def measure_domain_signals(labels,support,grid,rows,native,domains,*,boundary=lambda:None):
    """One extra native pass for named exact supports; no background refitting."""
    from .analysis_domains import weights
    from .analysis_native_domains import clipped_transfer,z_fraction,PROFILE
    if not native or native.get('kind')=='REGISTERED_NATIVE_GEOMETRY':return {k:dict(state='MISSING',reason=(native or {}).get('raw_reason') or 'NATIVE_RAW_NOT_AVAILABLE') for k in domains}
    results={}
    with NativeReader(native) as reader:
        transfer=Transfer(grid,labels.shape,reader)
        for name,item in domains.items():
            domain=item['frame'];tissue=item.get('tissue');w=weights(grid,labels.shape,domain)*support
            if tissue is not None:w*=tissue
            exact=clipped_transfer(transfer,domain)
            totals={k:Stats(dense=True) for k in ('whole','mask','complement')};eligible=item['summary']['object_ids'];obj={value:Stats() for value in eligible};windows={r['id']:transfer.object_window(r) for r in rows if r['id'] in obj};depth=[]
            for i,z in enumerate(grid['context_source_z']):
                boundary()
                if not np.any(w[i]):continue
                if z not in reader.source_z:continue
                fraction=z_fraction(reader,z,domain);mask=support[i].astype(float)
                if tissue is not None:mask*=tissue[i]
                raw=reader.plane(z);allw=exact.weights(mask)*fraction;mw=exact.weights(mask*(labels[i]>0))*fraction;totals['whole'].add(raw,allw,z);totals['mask'].add(raw,mw,z);totals['complement'].add(raw,np.clip(allw-mw,0,1),z)
                depth.append(dict(source_z=z,V_um3=float(allw.sum()*reader.voxel_volume),J_whole_raw=float(np.sum(raw*allw)*reader.voxel_volume),J_mask_raw=float(np.sum(raw*mw)*reader.voxel_volume),unit=reader.unit+'*um3'))
                for value in np.unique(labels[i]):
                    if int(value) in obj:
                        window=windows[int(value)];ys,xs,ry,rx=window;obj[int(value)].add(raw[ry,rx],exact.cropped(mask[ys,xs]*(labels[i,ys,xs]==value),window)*fraction,z)
            stats={k:v.result(reader.voxel_volume,reader.unit) for k,v in totals.items()};expected=float(w.sum()*transfer.label_vv);good=np.isclose(stats['whole']['V_um3'],expected,rtol=1e-9,atol=1e-8)
            rawJ=rawV=netJ=netV=0.;n_raw=n_net=0;by_id={r['id']:r for r in rows}
            for value,stat in obj.items():
                v=stat.result(reader.voxel_volume,reader.unit)
                if not v['V_um3']:continue
                rawJ+=v['J_raw'];rawV+=v['V_um3'];n_raw+=1;bg=by_id[value].get('fluorescence',{}).get('background') or {}
                if bg.get('state')=='OBSERVED':netJ+=v['J_raw']-bg['median']*v['V_um3'];netV+=v['V_um3'];n_net+=1
            require(np.isclose(stats['mask']['J_raw']+stats['complement']['J_raw'],stats['whole']['J_raw'],rtol=1e-10,atol=1e-7),'RAW_PARTITION_MISMATCH','Нарушен J named domain.')
            N=len(eligible);results[name]=dict(state='OBSERVED' if good else 'MISSING',reason=None if good else 'NATIVE_RAW_SUPPORT_INCOMPLETE',integration_profile=PROFILE,statistics=stats if good else None,depth=depth,unit=reader.unit,C=dict(ids=eligible,N=N,raw_numeric=n_raw,net_numeric=n_net,J_raw=rawJ,V_raw_um3=rawV,J_net=netJ,V_net_um3=netV,raw_contribution_J_over_domain=rawJ/expected if expected and good else None,net_contribution_J_over_domain=netJ/expected if expected and good and n_net==N else None,decomposition_raw=[N/expected,rawV/N,rawJ/rawV] if expected and N and rawV and good else None),physical_domain_volume_um3=expected)
    return results
