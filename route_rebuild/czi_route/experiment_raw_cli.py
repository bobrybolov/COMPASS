"""CPU batch entry point for CZI inventory over a frozen experiment roster."""
import argparse
from pathlib import Path

from . import experiment_raw_inventory as R, experiment_raw_metadata as M, experiment_raw_backfill as B
from .analysis_contracts import read, require
from .core import atomic_json


def _archive(value):
    pid, mark, path = value.partition('=')
    if not pid or not mark or not path:
        raise argparse.ArgumentTypeError('use PROJECT_UUID=NUMERIC_SNAPSHOT_FOLDER')
    return pid,path


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    cmds=parser.add_subparsers(dest='action',required=True)
    req=cmds.add_parser('request')
    req.add_argument('--experiment',required=True)
    req.add_argument('--project',action='append')
    req.add_argument('--archive',type=_archive,action='append',default=[])
    scan=cmds.add_parser('scan')
    scan.add_argument('--request',required=True)
    scan.add_argument('--project',action='append')
    scan.add_argument('--czi-directory',action='append',default=[])
    scan.add_argument('--headers')
    scan.add_argument('--journal',action='append',default=[])
    scan.add_argument('--measure-native',action='store_true')
    combine=cmds.add_parser('combine')
    combine.add_argument('--request',required=True)
    combine.add_argument('--packet',action='append',required=True)
    combine.add_argument('--previous')
    prepare=cmds.add_parser('request-backfill',help='Freeze missing addresses from a saved RAW inventory')
    prepare.add_argument('--inventory',required=True)
    prepare.add_argument('--operation',choices=B.OPERATIONS,required=True)
    prepare.add_argument('--row',action='append')
    extract=cmds.add_parser('scan-backfill',help='Extract exact requested fields or a disjoint part')
    extract.add_argument('--request',required=True)
    extract.add_argument('--row',action='append')
    extract.add_argument('--czi-directory',action='append',default=[])
    extract.add_argument('--headers')
    for sub in (req,scan,combine,prepare,extract):
        sub.add_argument('--output',required=True)
    a=parser.parse_args()
    if a.action=='request':
        result=R.request(a.experiment,archives=dict(a.archive),project_ids=a.project)
    elif a.action=='scan':
        result=R.scan(read(a.request),directories=a.czi_directory,projects=a.project,
                      headers=R.load_headers(a.headers) if a.headers else None,
                      journals=[M.read_journal(p) for p in a.journal],measure=a.measure_native)
    elif a.action=='combine':
        previous=R.read_inventory(a.previous) if a.previous else None
        result=R.collect(read(a.request),[read(p) for p in a.packet],previous=previous)
    else:
        selected=set(a.row) if a.row else None
        if a.action=='request-backfill':
            result=B.plan(R.read_inventory(a.inventory),a.operation,selected=selected)['request']
            require(result['rows'],'RAW_BACKFILL_EMPTY','У выбранных полей нет адресуемых пропусков.')
        else:
            request=B.load(a.request,B.REQUEST)
            require(not a.headers or request['operation']==B.PASSPORT,'RAW_BACKFILL_HEADER',
                    'Для измерения CORE нужны исходные CZI.')
            result=B.scan(request,directories=a.czi_directory,
                          headers=R.load_headers(a.headers) if a.headers else None,selected=selected)
        B.save(a.output,result)
        print(result['id'])
        return
    target=Path(a.output).expanduser().resolve()
    require(not target.exists() or read(target)==result,'RAW_OUTPUT_EXISTS',
            'Выберите новый файл. Сохранённый паспорт имеет другую редакцию.')
    if not target.exists():
        atomic_json(target,result)
    print(result['id'])


if __name__=='__main__':
    main()
