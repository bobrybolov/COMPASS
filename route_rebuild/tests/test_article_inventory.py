"""The server's catalogue is evidence about metadata, including partial returns."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from czi_route.article_inventory import read_catalog
from czi_route.core import RouteError, TARGETS


def digest(text):
    return sha256(text.encode()).hexdigest()


def field(animal='mouse', scene='scene', week=1):
    selector = dict(H=0,S=0,T=0)
    grid = dict(axes='ZYX', coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',
                core_source_z=[1,2],context_source_z=[0,1,2],shape_yx=[4,4],
                origin_xyz_um=[0,0,0],spacing_zyx_um=[2,1,1])
    capture = dict(id=scene,selectors=selector,source_z=[0,1,2,3],shape_yx=[8,8],
                   spacing_xyz_um=[0.5,0.5,2],channel_map=dict(zip(TARGETS,(1,0,2))))
    result = []
    for t in TARGETS:
        key = animal+scene+t
        result.append(deepcopy(dict(animal=animal,week=week,snapshot=digest(animal),scene=scene,
            target=t,source_sha=digest(animal+scene),selector=selector,grid=grid,capture=capture,
            unit=digest('unit'+key),label=dict(bytes=200,sha256=digest('mask'+key),path='/remote'),
            support=None,authority='EXACT_SHA_RECOVERED_NATIVE_RECTANGLE',native_pitch=[2,0.5,0.5],
            uncertainty=[0,0,0], registration='VERIFIED_SAME_SOURCE_SCENE_AXES',
            model=digest(t),mode='FIXED_100' if t==TARGETS[1] else 'ADAPTIVE',method='G0')))
    return result


class Roster(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/'catalog.json'

    def load(self, rows, bindings=()):
        self.path.write_text(json.dumps(rows),encoding='utf-8')
        return read_catalog(self.path, bindings)

    def test_snapshot_ids_physical_coverage_and_source_bytes(self):
        rows = field() + field('future','scene',8)[:2]
        bindings = [dict(numeric_id=digest('mouse'),project_id='p1',scenes=1,label='renamed'),
                    dict(numeric_id=digest('obsolete'),project_id='p2',scenes=99,label='future'),
                    dict(numeric_id=None,project_id='p3',scenes=None,label='pending')]
        data = self.load(rows,bindings)
        self.assertEqual((data['fields'],data['rows'],data['czi']),(2,5,2))
        self.assertEqual(data['sha256'],sha256(self.path.read_bytes()).hexdigest())
        one, two = data['projects']
        self.assertEqual((one['complete'], one['binding']), (1,bindings[0]))
        self.assertEqual(one['supports'],[('EXACT_SHA_RECOVERED_NATIVE_RECTANGLE',False,3)])
        self.assertEqual((two['complete'],two['coverage'][TARGETS[-1]],two['binding']),(0,0,None))
        self.assertEqual(two['gaps'], [('scene', [TARGETS[-1]])])
        self.assertEqual(data['missing'],bindings[1:])
        self.assertEqual(self.load(rows[::-1],bindings)['projects'],data['projects'])

    def test_channel_duplicates_aliases_and_geometry(self):
        def reject(edit):
            rows = field()
            edit(rows)
            with self.assertRaises(RouteError) as error:
                self.load(rows)
            self.assertEqual(error.exception.code, 'ARTICLE_CATALOG_ROW')
        cases = [
            lambda r:r.append(deepcopy(r[0])),
            lambda r:r[1].update(target=r[0]['target']),
            lambda r:r[1].update(snapshot='a'*64),
            lambda r:r[1].update(source_sha='z'*64),
            lambda r:r[1].update(registration='UNKNOWN'),
            lambda r:r[1]['grid'].update(core_source_z=[2,3]),
            lambda r:r[0]['capture'].update(channel_map=dict.fromkeys(TARGETS,1)),
            lambda r:r[0]['grid'].update(origin_xyz_um=[1,0,0]),
            lambda r:r[0]['grid'].update(spacing_zyx_um=[2,0.9,1]),
            lambda r:r[0]['grid'].update(shape_yx=[0,4]),
            lambda r:r[0]['label'].update(sha256='wrong'),
            lambda r:r[0].update(uncertainty=[0,float('nan'),0]),
            lambda r:r[1].update(unit=r[0]['unit']),
        ]
        for edit in cases:
            with self.subTest(line=edit.__code__.co_firstlineno):
                reject(edit)
        alias=field('another','alias')
        for r in alias:
            r['source_sha']=digest('mousescene')
        with self.assertRaises(RouteError):
            self.load(field()+alias)

    def test_geometry_errors_shared_by_all_channels(self):
        for change in (dict(origin_xyz_um=[1000,0,0]),dict(spacing_zyx_um=[2.5,1,1]),
                       dict(core_source_z=[0,2])):
            rows = field()
            for row in rows:
                row['grid'].update(change)
            with self.subTest(change=change), self.assertRaises(RouteError):
                self.load(rows)

    def test_reported_and_expected_fields_remain_separate(self):
        binding=dict(label='sample',numeric_id=digest('mouse'),project_id='p',scenes=7)
        project=self.load(field(),[binding])['projects'][0]
        self.assertEqual((project['fields'],project['binding']['scenes']),(1,7))
        with self.assertRaises(RouteError):
            self.load(field(),[binding,dict(binding,project_id='p2')])

    def test_damaged_and_empty_files(self):
        for content in (b'[]',b'{}',b'[null]',b'[[1]]',b'[{"animal":"a","animal":"b"}]',b'bad'):
            self.path.write_bytes(content)
            with self.subTest(content=content),self.assertRaises(RouteError):
                read_catalog(self.path)
