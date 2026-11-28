import argparse,ipaddress
from pathlib import Path

def main():
    p=argparse.ArgumentParser(description='COMPASS headless execution service')
    p.add_argument('--workspace',type=Path,required=True);p.add_argument('--host',default='127.0.0.1');p.add_argument('--port',type=int,default=8765)
    p.add_argument('--test-fixtures',action='store_true',help='Explicit SYNTHETIC contract executor, never a qualified GPU')
    a=p.parse_args();assert ipaddress.ip_address(a.host).is_loopback and 0<a.port<65536
    from .api import create_app
    import uvicorn
    uvicorn.run(create_app(a.workspace,test_fixtures=a.test_fixtures,pairing_port=a.port),host=a.host,port=a.port,workers=1,log_level='warning')

if __name__=='__main__':main()
