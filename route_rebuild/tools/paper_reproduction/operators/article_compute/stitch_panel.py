"""Draw two z assemblies of identical local XY detections on the same native planes."""
from study_inputs import study_value
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import ListedColormap
import numpy as np

from window_publish import checksum


def main(folder,paper):
    prior=json.loads((folder/'receipt.json').read_text())
    assert all(checksum(folder/n)==sha for n,sha in prior['files'].items())
    example=prior['example']
    with (folder/'fields.csv').open() as f:fields=list(csv.DictReader(f))
    row=next(r for r in fields if (r['case'],r['target'])==(example['case'],example['target']))
    with np.load(folder/'example.npz',allow_pickle=False) as z:
        a,b,zz,spacing=(z[k] for k in ('G0','G1','source_z','spacing_zyx_um'))
    assert np.array_equal(a>0,b>0)
    parent=None
    for u in np.unique(a):
        if not u:continue
        ids,n=np.unique(b[a==u],return_counts=True)
        children=[int(i) for i,intersection in zip(ids,n) if i and intersection>=.2*min(np.sum(a==u),np.sum(b==i))]
        if len(children)>1:parent=int(u);break
    if parent is None:raise ValueError('No split in the declared example')
    label_a=(a==parent).astype(np.uint8)
    label_b=np.zeros_like(label_a)
    for i,k in enumerate(children,2):label_b[b==k]=i
    coords=np.where((label_a>0)|(label_b>0))
    y0,x0=np.maximum([np.min(coords[1]),np.min(coords[2])],5)-5
    y1,x1=np.minimum([np.max(coords[1])+6,np.max(coords[2])+6],a.shape[1:])
    planes=np.unique(coords[0])
    palette=ListedColormap(['#f2f3f3','#3a5873','#b66f31','#258a81','#79577d','#aa9760'])
    fig,axs=plt.subplots(2,len(planes),figsize=(max(7,1.48*len(planes)),4.3),squeeze=False)
    fig.subplots_adjust(left=.10,right=.995,bottom=.23,top=.77,wspace=.05,hspace=.06)
    for col,i in enumerate(planes):
        for j,src in enumerate((label_a,label_b)):
            ax=axs[j,col]
            ax.imshow(src[i,y0:y1,x0:x1],cmap=palette,vmin=0,vmax=palette.N-1,interpolation='nearest')
            ax.set(xticks=[],yticks=[])
            for side in ax.spines.values():side.set_visible(False)
            if j==0:ax.set_title('Z '+str(zz[i]),fontsize=9)
            if col==0:ax.set_ylabel('G0' if j==0 else 'G1',rotation=0,labelpad=16)
    width=float(x1-x0)*spacing[2];height=float(y1-y0)*spacing[1]
    fig.suptitle(('NeuN, ' + f"{example['case']}" + study_value('stitch_panel.l50c17part2')))
    fig.text(.5,.095,(study_value('stitch_panel.l51c21part0') + f'{width:.1f}' + ' × ' + f'{height:.1f}' + study_value('stitch_panel.l51c21part4') + f'{spacing[0]:.1f}' + study_value('stitch_panel.l51c21part6') + f"{row['n_all_masks_before']}" + ' → ' + f"{row['n_all_masks_after']}" + study_value('stitch_panel.l51c21part10') + f"{row['assigned_comparable']}" + study_value('stitch_panel.l51c21part12') + f"{row['switched_profile']}" + '.'),
         ha='center',va='center',fontsize=9)
    directory=paper/'06_figures/export'
    for ext in ['svg','png']:fig.savefig(directory/('four_stitch_ID_example.'+ext),dpi=170,bbox_inches='tight')
    plt.close(fig)
    print('Selected first split of first eligible NeuN CHECK',example['case'],parent,children,row['switched_profile'],row['assigned_comparable'])


if __name__=='__main__':
    import sys
    main(Path(sys.argv[1]),Path(sys.argv[2]))
