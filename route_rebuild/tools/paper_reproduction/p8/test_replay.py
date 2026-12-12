"""Small public fixture using the same matching and G0 implementation as the article."""
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path
import numpy as np
from check_masks import assemble,volume_metrics
from replay import same_csv

class Matching(unittest.TestCase):
    def test_one_missing(self):
        gt=np.zeros((3,8,8),np.uint32);gt[:,1:3,1:3]=21;gt[:,5:7,5:7]=103
        prediction=gt.copy();prediction[prediction==21]=0
        m=volume_metrics(gt,prediction,np.ones_like(gt),[2.5,0.2,0.2])
        for k in ("AP50","AP75"):
            s=m['metrics'][k]
            self.assertEqual([s['TP'],s['FP'],s['FN']],[1,0,1])
        self.assertEqual(m['absolute_count_error'],1)
    def test_g0_acquired_grid(self):
        xy=np.zeros((3,8,8),np.uint32)
        xy[0,2:4,2:4]=3;xy[1,2:4,2:4]=5;xy[2,2:4,2:4]=7
        settings=dict(tau_iou=0.15,L_max_um=5.,Z_max_um=2.500001,ambiguity_margin_iou=0.02,
                      ambiguity_cost=0.02,birth_cost=1.,edge_weights=[2.,0.25,0.25],
                      maximum_variables=30000,numeric_tolerance=1e-8,solver_nodes=100000,
                      solver_seconds=30.,triple_weight=0.5)
        labels=assemble(xy,[1,2,3],[0,1,2],[2.5,0.2,0.2],dict(method='G0',parameters=settings))
        self.assertEqual(len(np.unique(labels[labels>0])),1)
        self.assertTrue(np.array_equal(labels>0,xy>0))
    def test_csv_tolerance(self):
        with TemporaryDirectory() as d:
            a,b=Path(d)/'a',Path(d)/'b'
            a.write_text('key,n\nTH,2.0\n');b.write_text('key,n\nTH,2.000000000001\n')
            self.assertEqual(same_csv(a,b),1)
            b.write_text('key,n\nTH,3\n')
            with self.assertRaises(ValueError):same_csv(a,b)
if __name__=="__main__":unittest.main()
